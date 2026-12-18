#!/usr/bin/env python3
"""Generate estimated cabinet IRs from reusable response and geometry profiles."""

import argparse
import base64
import binascii
import csv
import hashlib
import io
import itertools
import json
import math
import os
import platform
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import scipy
import soundfile as sf
from scipy.ndimage import gaussian_filter1d
from scipy.signal import butter, correlate, correlation_lags, fftconvolve, lfilter, resample_poly


ROOT = Path(__file__).resolve().parent
PROFILES = ROOT / "profiles"
VERSION = 1


def generator_info():
    return {
        "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "soundfile": sf.__version__,
    }


def load_profile(kind, name):
    path = Path(name)
    if not path.is_file():
        if path.name != name or path.suffix:
            raise ValueError(f"{kind} profile not found: {name}")
        path = PROFILES / kind / f"{name}.json"
    with path.open(encoding="utf-8") as file:
        profile = json.load(file)
    if profile.get("type") != kind:
        raise ValueError(f"{path}: expected profile type {kind!r}")
    return profile


def number(value, name, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and value < minimum or maximum is not None and value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return float(value)


def positive(value, name):
    result = number(value, name)
    if result <= 0:
        raise ValueError(f"{name} must be positive")
    return result


def validate_curve(points, name):
    if not isinstance(points, list) or len(points) < 2:
        raise ValueError(f"{name} must have at least two [frequency, dB] points")
    values = np.asarray(points, dtype=float)
    if values.ndim != 2 or values.shape[1] != 2 or not np.isfinite(values).all():
        raise ValueError(f"{name} must contain finite [frequency, dB] pairs")
    if values[0, 0] <= 0 or np.any(np.diff(values[:, 0]) <= 0):
        raise ValueError(f"{name} frequencies must be positive and strictly increasing")
    return values


def curve_response(freq, points, low_slope, high_slope):
    points = validate_curve(points, "response")
    safe = np.maximum(freq, 1)
    result = np.interp(np.log(safe), np.log(points[:, 0]), points[:, 1])
    result += np.where(freq < points[0, 0], low_slope * np.log10(safe / points[0, 0]), 0)
    result += np.where(freq > points[-1, 0], high_slope * np.log10(safe / points[-1, 0]), 0)
    return result - np.interp(1000, freq, result)


def minimum_phase(magnitude, fft_size):
    cepstrum = np.fft.irfft(np.log(np.maximum(magnitude, 1e-10)), n=fft_size)
    causal = np.zeros_like(cepstrum)
    causal[0] = cepstrum[0]
    causal[1:fft_size // 2] = 2 * cepstrum[1:fft_size // 2]
    causal[fft_size // 2] = cepstrum[fft_size // 2]
    return np.exp(np.fft.rfft(causal))


def high_shelf_response(freq, rate, center, gain, q):
    a = 10 ** (gain / 40)
    omega = 2 * np.pi * center / rate
    c = np.cos(omega)
    beta = 2 * np.sqrt(a) * np.sin(omega) / (2 * q)
    b = [a * ((a + 1) + (a - 1) * c + beta),
         -2 * a * ((a - 1) + (a + 1) * c),
         a * ((a + 1) + (a - 1) * c - beta)]
    denominator = [(a + 1) - (a - 1) * c + beta,
                   2 * ((a - 1) - (a + 1) * c),
                   (a + 1) - (a - 1) * c - beta]
    z = np.exp(-2j * np.pi * freq / rate)
    response = (b[0] + b[1] * z + b[2] * z**2) / (
        denominator[0] + denominator[1] * z + denominator[2] * z**2)
    return 20 * np.log10(np.abs(response))


def peaking_filter(rate, center, gain, q):
    a = 10 ** (gain / 40)
    omega = 2 * np.pi * center / rate
    alpha = np.sin(omega) / (2 * q)
    middle = -2 * np.cos(omega)
    return ([1 + alpha * a, middle, 1 - alpha * a],
            [1 + alpha / a, middle, 1 - alpha / a])


def normalize(samples):
    peak = np.max(np.abs(samples))
    if not np.isfinite(samples).all() or peak == 0:
        raise ValueError("Generated IR has non-finite or silent samples")
    return samples * (10 ** (-3 / 20) / peak)


def load_coloration_ir(name):
    path = Path(name)
    if not path.is_file():
        if path.name != name or path.suffix:
            raise ValueError(f"Coloration IR not found: {name}")
        path = ROOT / "profiles" / "coloration-irs" / f"{name}.wav"
    data = path.read_bytes()
    return {"name": path.stem, "sha256": hashlib.sha256(data).hexdigest(),
            "wav_base64": base64.b64encode(data).decode("ascii")}


def prepare_coloration_ir(model, rate):
    if not isinstance(model, dict) or not isinstance(model.get("wav_base64"), str):
        raise ValueError("coloration_ir requires embedded WAV data and mix_percent")
    mix = number(model.get("mix_percent"), "coloration_ir mix_percent", 0, 100) / 100
    try:
        data = base64.b64decode(model["wav_base64"], validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("coloration_ir contains invalid base64 WAV data") from error
    if hashlib.sha256(data).hexdigest() != model.get("sha256"):
        raise ValueError("coloration_ir WAV hash mismatch")
    try:
        with sf.SoundFile(io.BytesIO(data)) as file:
            if file.channels != 1 or file.samplerate < 8000 or not 0 < len(file) <= 10 * file.samplerate:
                raise ValueError("coloration_ir must be mono, non-empty, at least 8 kHz and at most 10 seconds")
            source_rate = file.samplerate
            samples = file.read(dtype="float64")
    except sf.LibsndfileError as error:
        raise ValueError(f"coloration_ir WAV cannot be decoded: {error}") from error
    if not np.isfinite(samples).all() or not np.any(samples):
        raise ValueError("coloration_ir must contain finite, non-silent samples")
    if rate != source_rate:
        common = math.gcd(rate, source_rate)
        samples = resample_poly(samples, rate // common, source_rate // common)
    reference = abs(np.dot(samples, np.exp(-2j * np.pi * 1000 * np.arange(len(samples)) / rate)))
    if reference < 1e-8 * np.sum(np.abs(samples)):
        raise ValueError("coloration_ir response at 1 kHz is too small to normalize")
    return samples / reference, mix


def align_mics(results, rate):
    reference = results[0]
    max_lag = min(len(reference) - 1, max(1, round(rate * 0.001)))
    lags = [0]
    for samples in results[1:]:
        correlation = correlate(samples, reference, mode="full", method="fft")
        offsets = correlation_lags(len(samples), len(reference), mode="full")
        within_limit = np.abs(offsets) <= max_lag
        lag = int(offsets[within_limit][np.argmax(correlation[within_limit])])
        if abs(lag) == max_lag:
            raise ValueError("Microphone alignment exceeded the 1 ms search range")
        lags.append(lag)
    latest = max(lags)
    aligned = []
    for samples, lag in zip(results, lags):
        delay = latest - lag
        if delay >= len(samples):
            raise ValueError("Microphone alignment delay exceeds the IR length")
        aligned.append(np.pad(samples, (delay, 0))[:len(samples)])
    return aligned


def enclosure_transfers(freq, centers, enclosure):
    dimensions = np.asarray(enclosure["interior_dimensions_m"], dtype=float)
    origin = np.asarray(enclosure["speaker_origin_m"], dtype=float)
    if (dimensions.shape != (3,) or origin.shape != (2,) or not np.isfinite(dimensions).all()
            or not np.isfinite(origin).all() or np.any(dimensions <= 0)):
        raise ValueError("Enclosure requires three positive dimensions and a finite 2D speaker origin")
    positions = centers + origin
    if np.any(positions < 0) or np.any(positions >= dimensions[:2]):
        raise ValueError("Speaker centers must be inside the enclosure dimensions")
    q = number(enclosure["mode_q"], "mode_q", 0.5, 30)
    strength = number(enclosure["strength_per_speaker"], "strength_per_speaker", 0, 0.25)
    second_depth_mode = enclosure.get("include_second_depth_mode", False)
    if not isinstance(second_depth_mode, bool):
        raise ValueError("include_second_depth_mode must be a boolean")
    transfers = np.ones((len(centers), len(freq)), dtype=complex)
    modes = list(itertools.product(range(2), repeat=3))
    if second_depth_mode:
        modes.append((0, 0, 2))
    for nx, ny, nz in modes:
        if not (nx or ny or nz):
            continue
        mode_hz = 343 / 2 * np.linalg.norm(np.array([nx, ny, nz]) / dimensions)
        ratio = freq / mode_hz
        response = (1j * ratio / q) / (1 - ratio**2 + 1j * ratio / q)
        shape = (np.cos(np.pi * nx * positions[:, 0] / dimensions[0])
                 * np.cos(np.pi * ny * positions[:, 1] / dimensions[1]))
        transfers += strength * (shape * np.sum(shape))[:, None] * response[None, :]
    return transfers


def render(recipe):
    if recipe.get("version") != VERSION:
        raise ValueError(f"Unsupported recipe version: {recipe.get('version')!r}")
    speaker, cabinet, eq = recipe["speaker"], recipe["cabinet"], recipe["eq"]
    mics, settings = recipe["mics"], recipe["settings"]
    if not mics:
        raise ValueError("Select at least one microphone")
    rate = settings["sample_rate"]
    length = settings["length"]
    fft = settings["fft_size"]
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (rate, length, fft)):
        raise ValueError("sample_rate, length, and fft_size must be integers")
    if rate < 8000 or length < 256 or fft < 2 * length or fft % 2:
        raise ValueError("Require sample rate >= 8000, length >= 256 and even FFT size >= 2 * length")
    freq = np.fft.rfftfreq(fft, 1 / rate)
    safe = np.maximum(freq, 1)
    speaker_db = curve_response(freq, speaker["response"], 24, -24)
    impulse_coloration = (prepare_coloration_ir(recipe["coloration_ir"], rate)
                          if "coloration_ir" in recipe else None)
    depth = positive(cabinet["effective_depth_m"], "effective_depth_m")
    centers = np.asarray(cabinet["speaker_centers_m"], dtype=float)
    positions = np.asarray(settings.get("mic_positions_m", [cabinet["mic_position_m"]] * len(mics)), dtype=float)
    if positions.shape != (len(mics), 2) or centers.ndim != 2 or centers.shape[1] != 2 or not len(centers):
        raise ValueError("Cabinet requires a 2D mic position and at least one 2D speaker center")
    if not np.isfinite(positions).all() or not np.isfinite(centers).all():
        raise ValueError("Cabinet positions must be finite")
    offsets = np.asarray(cabinet.get("speaker_depth_offsets_m", [0] * len(centers)), dtype=float)
    angles = np.asarray(cabinet.get("speaker_tilt_degrees", [0] * len(centers)), dtype=float)
    if (offsets.shape != (len(centers),) or angles.shape != (len(centers),)
            or not np.isfinite(offsets).all() or not np.isfinite(angles).all()):
        raise ValueError("Speaker depth offsets and tilt angles must have one finite value per speaker")
    depths = depth + offsets
    if np.any(depths <= 0) or np.any(np.abs(angles) >= 90):
        raise ValueError("Speaker effective depths must be positive and tilt angles must be between -90 and 90 degrees")
    secondary_attenuation = number(cabinet.get("secondary_speaker_attenuation_db", 0),
                                   "secondary_speaker_attenuation_db", 0, 120)
    secondary_gain = 10 ** (-secondary_attenuation / 20)
    align = settings.get("align_mics", False)
    if not isinstance(align, bool):
        raise ValueError("align_mics must be a boolean")
    coupling = settings.get("enclosure_coupling", False)
    if not isinstance(coupling, bool):
        raise ValueError("enclosure_coupling must be a boolean")
    if coupling and "enclosure_coupling" not in cabinet:
        raise ValueError("This cabinet does not have an enclosure coupling model")
    enclosure = enclosure_transfers(freq, centers, cabinet["enclosure_coupling"]) if coupling else None

    reflection_filter = None
    reflections = []
    if "early_reflections" in cabinet:
        model = cabinet["early_reflections"]
        if not isinstance(model, dict) or not isinstance(model.get("taps"), list) or not model["taps"]:
            raise ValueError("early_reflections requires lowpass_hz and a non-empty taps list")
        cutoff = positive(model.get("lowpass_hz"), "early_reflections lowpass_hz")
        if cutoff >= rate / 2:
            raise ValueError("early_reflections lowpass_hz must be below the Nyquist frequency")
        reflection_filter = butter(2, cutoff, fs=rate)
        for tap in model["taps"]:
            if not isinstance(tap, dict) or not all(key in tap for key in ("delay_ms", "gain_db", "polarity")):
                raise ValueError("early_reflections taps require delay_ms, gain_db, and polarity")
            delay_ms = positive(tap["delay_ms"], "early_reflections delay_ms")
            if delay_ms >= length / rate * 1000:
                raise ValueError("early_reflections delay must be shorter than the IR")
            delay = round(delay_ms * rate / 1000)
            if not 0 < delay < length:
                raise ValueError("early_reflections delay must be at least one sample and shorter than the IR")
            gain = number(tap["gain_db"], "early_reflections gain_db", -120, 12)
            polarity = tap["polarity"]
            if isinstance(polarity, bool) or polarity not in (-1, 1):
                raise ValueError("early_reflections polarity must be -1 or 1")
            reflections.append((delay, polarity * 10 ** (gain / 20)))

    mid_filter = None
    if "midrange_eq" in cabinet:
        mid_eq = cabinet["midrange_eq"]
        if not isinstance(mid_eq, dict) or not all(key in mid_eq for key in ("frequency_hz", "gain_db", "q")):
            raise ValueError("cabinet midrange_eq requires frequency_hz, gain_db, and q")
        mid_hz = positive(mid_eq["frequency_hz"], "midrange_eq frequency_hz")
        mid_gain = number(mid_eq["gain_db"], "midrange_eq gain_db", -60, 60)
        mid_q = positive(mid_eq["q"], "midrange_eq q")
        if mid_hz >= rate / 2:
            raise ValueError("midrange_eq frequency_hz must be below the Nyquist frequency")
        if mid_gain != 0:
            mid_filter = peaking_filter(rate, mid_hz, mid_gain, mid_q)

    resonance = positive(settings["resonance_hz"], "resonance_hz")
    boost = number(settings["bass_boost_db"], "bass_boost_db")
    box_gain = number(cabinet["base_resonance_db"], "base_resonance_db")
    width = positive(cabinet["resonance_width_octaves"], "resonance_width_octaves")
    box_db = (box_gain + boost) * np.exp(-0.5 * (np.log2(safe / resonance) / width) ** 2)
    open_corner = number(cabinet["open_back_corner_hz"], "open_back_corner_hz", 0)
    open_db = -4 / (1 + (freq / open_corner) ** 2) if open_corner else np.zeros_like(freq)
    cap_db = -3 * (freq / 3800) ** 2 / (1 + (freq / 3800) ** 2)
    low = number(eq["low_shelf_db"], "low_shelf_db")
    high = number(eq["high_shelf_db"], "high_shelf_db")
    low_hz = positive(eq["low_shelf_hz"], "low_shelf_hz")
    high_hz = positive(eq["high_shelf_hz"], "high_shelf_hz")
    shelves = low / (1 + (freq / low_hz) ** 2) + high * (freq / high_hz) ** 2 / (1 + (freq / high_hz) ** 2)

    # Older recipes contain none of these fields and must retain their original sound.
    fizz_fields = ("fizz_shelf_hz", "fizz_shelf_db", "fizz_shelf_q")
    if any(field in eq for field in fizz_fields):
        if not all(field in eq for field in fizz_fields):
            raise ValueError("Fizz shelf requires fizz_shelf_hz, fizz_shelf_db, and fizz_shelf_q")
        fizz_hz = positive(eq["fizz_shelf_hz"], "fizz_shelf_hz")
        fizz_gain = number(eq["fizz_shelf_db"], "fizz_shelf_db")
        fizz_q = positive(eq["fizz_shelf_q"], "fizz_shelf_q")
        if fizz_gain != 0:
            if fizz_hz >= rate / 2:
                raise ValueError("fizz_shelf_hz must be below the Nyquist frequency")
            shelves += high_shelf_response(freq, rate, fizz_hz, fizz_gain, fizz_q)

    results = []
    for mic, position in zip(mics, positions):
        distances = np.sqrt(np.sum((centers - position) ** 2, axis=1) + depths ** 2)
        if np.argmin(distances) != 0:
            raise ValueError("The first speaker center must be the nearest to the microphone")
        delays = (distances - distances[0]) / 343
        pattern_name = mic["pattern"]
        if pattern_name not in ("cardioid", "figure-eight", "omni"):
            raise ValueError(f"Unsupported microphone pattern: {pattern_name}")
        mic_db = curve_response(freq, mic["response"], 12, -18) if mic["response"] is not None else np.zeros_like(freq)
        proximity = number(mic["proximity_db"], "proximity_db") / (1 + (freq / 180) ** 2)
        base_db = speaker_db + mic_db + cap_db + box_db + open_db + proximity + shelves
        base_db = gaussian_filter1d(base_db, 1)
        base = minimum_phase(10 ** (base_db / 20), fft)
        combined = np.zeros_like(base)
        near_cos = depths[0] / distances[0]
        for index, distance in enumerate(distances):
            cos = depths[index] / distance
            pattern = {"cardioid": (1 + cos) / 2, "figure-eight": cos, "omni": 1}[pattern_name]
            near = {"cardioid": (1 + near_cos) / 2, "figure-eight": near_cos, "omni": 1}[pattern_name]
            gain = distances[0] / distance * pattern / near
            if index:
                gain *= secondary_gain
            angle = np.deg2rad(angles[index])
            speaker_cos = np.clip((depths[index] * np.cos(angle) +
                                   (position[1] - centers[index, 1]) * np.sin(angle)) / distance, 0, 1)
            off_axis = -8 * (1 - speaker_cos) * (freq / 1800) ** 2 / (1 + (freq / 1800) ** 2)
            if index == 0:
                off_axis = np.zeros_like(freq)
            contribution = base * minimum_phase(10 ** (off_axis / 20), fft) * gain * np.exp(-2j * np.pi * freq * delays[index])
            if enclosure is not None:
                contribution *= enclosure[index]
            combined += contribution
        samples = np.fft.irfft(combined, n=fft)[:length]
        taper = np.cos(np.linspace(0, np.pi / 2, 256)) ** 2
        samples[-256:] *= taper
        if reflection_filter is not None:
            damped = lfilter(*reflection_filter, samples)
            reflected = np.zeros_like(samples)
            for delay, gain in reflections:
                reflected[delay:] += gain * damped[:-delay]
            reflected[-256:] *= taper
            samples += reflected
        if mid_filter is not None:
            samples = lfilter(*mid_filter, samples)
        if impulse_coloration is not None:
            impulse, mix = impulse_coloration
            if mix:
                wet = fftconvolve(samples, impulse, mode="full")[:length]
                wet[-256:] *= taper
                samples = (1 - mix) * samples + mix * wet
        results.append(normalize(samples))
    if align and len(results) > 1:
        results = align_mics(results, rate)
    return normalize(np.mean(results, axis=0))


def write_new_output(path, samples, recipe):
    manifest = Path(str(path) + ".json")
    created = []
    try:
        with path.open("xb") as file:
            created.append(path)
            sf.write(file, samples, recipe["settings"]["sample_rate"], format="WAV", subtype="PCM_24")
        saved, rate = sf.read(path, dtype="float64")
        if (rate != recipe["settings"]["sample_rate"] or saved.shape != samples.shape
                or sf.info(path).subtype != "PCM_24" or not np.isfinite(saved).all()
                or np.max(np.abs(saved - samples)) > 2 / 2 ** 23):
            raise ValueError("Saved WAV failed validation")
        with manifest.open("x", encoding="utf-8") as file:
            created.append(manifest)
            json.dump(recipe, file, indent=2, allow_nan=False)
            file.write("\n")
    except (OSError, ValueError, TypeError):
        for created_path in created:
            created_path.unlink()
        raise


def check_output_paths(path, overwrite):
    manifest = Path(str(path) + ".json")
    for candidate in (path, manifest):
        if candidate.exists() or candidate.is_symlink():
            if not overwrite:
                raise FileExistsError(f"Refusing to overwrite {path} or {manifest}")
            if candidate.is_symlink() or not candidate.is_file():
                raise ValueError(f"Refusing to overwrite non-regular file: {candidate}")


def write_output(path, samples, recipe, overwrite=False):
    manifest = Path(str(path) + ".json")
    check_output_paths(path, overwrite)
    if overwrite:
        temp_dir = Path(tempfile.mkdtemp(prefix=".ir-simulator-", dir=path.parent))
        temp_wav = temp_dir / "output.wav"
        temp_manifest = Path(str(temp_wav) + ".json")
        backup = temp_dir / "original.wav"
        try:
            write_new_output(temp_wav, samples, recipe)
            check_output_paths(path, True)
            if path.exists():
                shutil.copy2(path, backup)
            try:
                os.replace(temp_wav, path)
            except OSError:
                backup.unlink(missing_ok=True)
                raise
            try:
                os.replace(temp_manifest, manifest)
            except OSError as error:
                try:
                    if backup.exists():
                        os.replace(backup, path)
                    else:
                        path.unlink()
                except OSError as restore_error:
                    raise OSError(f"Could not restore {path}; recovery files are in {temp_dir}") from restore_error
                raise OSError(f"Could not replace {manifest}; previous WAV state restored") from error
            backup.unlink(missing_ok=True)
        finally:
            temp_wav.unlink(missing_ok=True)
            temp_manifest.unlink(missing_ok=True)
            try:
                temp_dir.rmdir()
            except OSError:
                print(f"Preserved recovery files in {temp_dir}", file=sys.stderr)
    else:
        write_new_output(path, samples, recipe)
    print(f"Generated simulated IR: {path}\nRecipe: {manifest}")


def import_speaker(args):
    with args.csv.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file)
        header = next(reader, None)
        if header != ["frequency_hz", "db"]:
            raise ValueError("CSV header must be exactly frequency_hz,db")
        points = [[float(v) for v in row] for row in reader if row]
    validate_curve(points, "speaker response")
    profile = {"type": "speakers", "name": args.name, "response": points}
    if args.resonance_hz is not None:
        profile["resonance_hz"] = positive(args.resonance_hz, "resonance_hz")
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(profile, file, indent=2, allow_nan=False)
        file.write("\n")
    print(f"Created speaker profile: {args.output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="List built-in profiles")
    listing.add_argument("kind", choices=("speakers", "cabinets", "mics", "eq"))
    generate = sub.add_parser("generate", help="Generate an IR and self-contained recipe")
    generate.add_argument("--speaker", required=True, help="Speaker profile name or JSON path")
    generate.add_argument("--cabinet", required=True, help="Cabinet profile name or JSON path")
    generate.add_argument("--mic", action="append", required=True, help="Microphone profile; repeat for an equal mix")
    generate.add_argument("--mic-position-m", action="append", nargs=3, metavar=("MIC", "X", "Y"),
                          help="Override a selected microphone's position in meters")
    generate.add_argument("--align-mics", action="store_true", help="Time-align microphones before mixing")
    coupling = generate.add_mutually_exclusive_group()
    coupling.add_argument("--enclosure-coupling", dest="enclosure_coupling", action="store_true",
                          default=None, help="Enable the cabinet's experimental internal acoustic coupling")
    coupling.add_argument("--no-enclosure-coupling", dest="enclosure_coupling", action="store_false",
                          help="Disable the cabinet's experimental internal acoustic coupling")
    generate.add_argument("--eq", help="EQ profile name or JSON path (default: cabinet's current EQ)")
    coloration = generate.add_mutually_exclusive_group()
    coloration.add_argument("--coloration-ir", help="Coloration WAV name or path (overrides cabinet default)")
    coloration.add_argument("--no-coloration-ir", action="store_true", help="Bypass cabinet coloration IR")
    generate.add_argument("--coloration-ir-mix", type=float, metavar="PERCENT",
                          help="Dry/wet coloration IR blend, 0-100 (overrides cabinet default)")
    generate.add_argument("--resonance-hz", type=float, help="Override speaker/cabinet resonance")
    generate.add_argument("--bass-boost-db", type=float, default=3)
    generate.add_argument("--low-shelf-db", type=float)
    generate.add_argument("--high-shelf-db", type=float)
    generate.add_argument("--fizz-cut-db", type=float, help="Override the fizz shelf gain")
    generate.add_argument("--sample-rate", type=int, default=48000)
    generate.add_argument("--length", type=int, default=4096, help="IR length in samples")
    generate.add_argument("--output", type=Path, required=True)
    generate.add_argument("--overwrite", action="store_true", help="Replace an existing WAV and recipe")
    rerender = sub.add_parser("render", help="Regenerate from a saved recipe")
    rerender.add_argument("--recipe", type=Path, required=True)
    rerender.add_argument("--output", type=Path, required=True)
    rerender.add_argument("--overwrite", action="store_true", help="Replace an existing WAV and recipe")
    importer = sub.add_parser("import-speaker", help="Create a speaker profile from CSV")
    importer.add_argument("--csv", type=Path, required=True)
    importer.add_argument("--name", required=True)
    importer.add_argument("--resonance-hz", type=float, help="Estimated speaker/cabinet resonance")
    importer.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    if args.command == "list":
        for path in sorted((PROFILES / args.kind).glob("*.json")):
            print(f"{path.stem}: {load_profile(args.kind, path.name.removesuffix('.json'))['name']}")
    elif args.command == "import-speaker":
        import_speaker(args)
    elif args.command == "render":
        with args.recipe.open(encoding="utf-8") as file:
            recipe = json.load(file)
        if recipe.get("generator") != generator_info():
            print("warning: generator or dependency versions differ from the saved recipe", file=sys.stderr)
        write_output(args.output, render(recipe), recipe, overwrite=args.overwrite)
    else:
        speaker = load_profile("speakers", args.speaker)
        cabinet = load_profile("cabinets", args.cabinet)
        mics = [load_profile("mics", name) for name in args.mic]
        eq_name = args.eq or cabinet["default_eq"]
        # The P12Q closed 1x12 was explicitly excluded from the low-shelf boost.
        if args.eq is None and cabinet.get("p12q_default_eq") and speaker.get("id") == "p12q":
            eq_name = cabinet["p12q_default_eq"]
        eq = load_profile("eq", eq_name)
        if args.low_shelf_db is not None:
            eq["low_shelf_db"] = args.low_shelf_db
        if args.high_shelf_db is not None:
            eq["high_shelf_db"] = args.high_shelf_db
        if args.fizz_cut_db is not None:
            eq["fizz_shelf_db"] = args.fizz_cut_db
        speaker_resonance = cabinet.get("resonance_by_speaker_hz", {}).get(speaker.get("id"))
        resonance = (args.resonance_hz if args.resonance_hz is not None else
                     speaker_resonance if speaker_resonance is not None else
                     cabinet.get("resonance_hz", speaker.get("resonance_hz")))
        fft = max(32768, 2 ** (2 * args.length - 1).bit_length()) if args.length > 0 else 32768
        recipe = {
            "version": VERSION, "description": "Simulated, not a measured cabinet IR",
            "generator": generator_info(),
            "speaker": speaker, "cabinet": cabinet, "mics": mics, "eq": eq,
            "settings": {"resonance_hz": resonance, "bass_boost_db": args.bass_boost_db,
                         "sample_rate": args.sample_rate, "length": args.length, "fft_size": fft},
        }
        ir_default = cabinet.get("coloration_ir")
        if ir_default is not None and (not isinstance(ir_default, dict)
                                       or not isinstance(ir_default.get("name"), str)
                                       or not ir_default["name"]):
            raise ValueError("cabinet coloration_ir requires a name and mix_percent")
        if args.no_coloration_ir and args.coloration_ir_mix is not None:
            raise ValueError("--coloration-ir-mix cannot be combined with --no-coloration-ir")
        ir_name = args.coloration_ir or (ir_default["name"] if ir_default is not None else None)
        if args.coloration_ir_mix is not None and not ir_name:
            raise ValueError("--coloration-ir-mix requires a coloration IR")
        if ir_name and not args.no_coloration_ir:
            ir_mix = (args.coloration_ir_mix if args.coloration_ir_mix is not None else
                      ir_default.get("mix_percent", 50) if ir_default is not None else 50)
            recipe["coloration_ir"] = load_coloration_ir(ir_name)
            recipe["coloration_ir"]["mix_percent"] = number(ir_mix, "coloration_ir mix_percent", 0, 100)
        if args.mic_position_m:
            positions = [list(cabinet["mic_position_m"]) for _ in mics]
            assigned = set()
            for name, x, y in args.mic_position_m:
                indices = [index for index, selected in enumerate(args.mic) if selected == name]
                if len(indices) != 1 or name in assigned:
                    raise ValueError(f"Mic position must identify exactly one selected microphone: {name}")
                positions[indices[0]] = [float(x), float(y)]
                assigned.add(name)
            recipe["settings"]["mic_positions_m"] = positions
        if args.align_mics:
            recipe["settings"]["align_mics"] = True
        coupling_default = cabinet.get("default_enclosure_coupling", False)
        if not isinstance(coupling_default, bool):
            raise ValueError("default_enclosure_coupling must be a boolean")
        if args.enclosure_coupling is not None or coupling_default:
            recipe["settings"]["enclosure_coupling"] = (
                coupling_default if args.enclosure_coupling is None else args.enclosure_coupling)
        write_output(args.output, render(recipe), recipe, overwrite=args.overwrite)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
