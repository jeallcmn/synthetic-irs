import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf
from scipy.signal import butter, fftconvolve, lfilter, resample_poly


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "ir_simulator.py"
SPEC = importlib.util.spec_from_file_location("ir_simulator", CLI)
simulator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(simulator)


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)

    def run_cli(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, str(CLI), *map(str, args)], capture_output=True, text=True
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def generate(self, name, *options):
        output = self.directory / f"{name}.wav"
        self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                     *options, "--output", output)
        return output

    def test_mic_7_profile_is_available_and_generates(self):
        listed = self.run_cli("list", "mics")
        self.assertIn("mic-7", listed.stdout)

        output = self.generate("mic-7", "--mic", "mic-7")
        recipe = json.loads(Path(str(output) + ".json").read_text())
        self.assertEqual(recipe["mics"][0]["name"], "Mic 7")
        self.assertEqual(recipe["mics"][0]["pattern"], "cardioid")

    def test_scripts_work_from_another_directory(self):
        generated = subprocess.run(
            [sys.executable, str(CLI), "generate", "--speaker", "c8r",
             "--cabinet", "open-1x8", "--mic", "mic-7", "--output", "portable.wav"],
            cwd=self.directory, capture_output=True, text=True,
        )
        self.assertEqual(generated.returncode, 0, generated.stderr)
        output = self.directory / "portable.wav"
        samples, rate = sf.read(output)
        self.assertEqual(samples.shape, (4096,))
        self.assertEqual(rate, 48000)
        recipe = json.loads(output.with_suffix(".wav.json").read_text())
        self.assertEqual(recipe["coloration_ir"]["name"], "open-108")

        preview = subprocess.run(
            ["bash", str(ROOT / "generate-all.sh"), "--dry-run", "batch"],
            cwd=self.directory, capture_output=True, text=True,
            env=dict(os.environ, PYTHON=sys.executable),
        )
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("batch/c8r--open-1x8--mic-7.wav", preview.stdout)
        self.assertFalse((self.directory / "batch").exists())

    def test_roundtrip_and_equal_mic_mix(self):
        sm = self.generate("sm", "--mic", "mic-57")
        a, rate = sf.read(sm)
        for mic in ("mic-121", "mic-421"):
            source = self.generate(mic, "--mic", mic)
            mixed = self.generate(f"mixed-{mic}", "--mic", "mic-57", "--mic", mic)
            b, _ = sf.read(source)
            actual, _ = sf.read(mixed)
            expected = (a + b) / 2
            expected *= 10 ** (-3 / 20) / np.max(np.abs(expected))
            self.assertLess(np.max(np.abs(actual - expected)), 3 / 2**23)
            self.assertEqual(rate, 48000)
            self.assertEqual(sf.info(mixed).subtype, "PCM_24")
            self.assertEqual(actual.shape, (4096,))
            self.assertLess(np.max(np.abs(actual)), 1)
            recipe = json.loads(Path(str(mixed) + ".json").read_text())
            self.assertEqual([item["name"] for item in recipe["mics"]],
                             ["Mic 57", "Mic 121" if mic == "mic-121" else "Mic 421"])
            copy = self.directory / f"copy-{mic}.wav"
            self.run_cli("render", "--recipe", str(mixed) + ".json", "--output", copy)
            np.testing.assert_array_equal(sf.read(copy)[0], actual)

    def test_cabinet_default_coloration_irs(self):
        examples = (
            ("closed-1x12", "closed-112", "gb"),
            ("closed-2x12", "closed-212", "gb"),
            ("4x12a", "4x12a", "v-type"),
            ("4x12os", "4x12os", "v30"),
            ("open-1x8", "open-108", "c8r"),
            ("open-1x10", "open-110", "p10q"),
            ("open-1x12", "open-112", "p12q"),
            ("open-1x15", "open-115", "p15n-nb"),
            ("open-2x12", "open-212", "blue"),
            ("open-4x10", "open-410", "p10q"),
        )
        for cabinet, coloration, speaker in examples:
            with self.subTest(cabinet=cabinet):
                output = self.directory / f"{cabinet}.wav"
                self.run_cli("generate", "--speaker", speaker, "--cabinet", cabinet,
                             "--mic", "mic-57", "--output", output)
                actual, _ = sf.read(output)
                recipe = json.loads(Path(str(output) + ".json").read_text())
                self.assertEqual(recipe["cabinet"]["coloration_ir"],
                                 {"name": coloration, "mix_percent": 50})
                self.assertEqual(recipe["coloration_ir"]["name"], coloration)
                self.assertEqual(recipe["coloration_ir"]["mix_percent"], 50)
                data = (ROOT / "profiles" / "coloration-irs" / f"{coloration}.wav").read_bytes()
                self.assertEqual(recipe["coloration_ir"]["sha256"], simulator.hashlib.sha256(data).hexdigest())
                np.testing.assert_allclose(simulator.render(recipe), actual, atol=2 / 2**23)
                del recipe["coloration_ir"]
                dry = simulator.render(recipe)
                self.assertGreater(np.linalg.norm(actual - dry), 0.05)

    def test_coloration_ir_convolution_and_recipe(self):
        options = ("--speaker", "v-type", "--cabinet", "4x12a", "--mic", "mic-57")
        dry, default, full, zero = (self.directory / f"ir-{name}.wav"
                                    for name in ("dry", "default", "full", "zero"))
        self.run_cli("generate", *options, "--no-coloration-ir", "--output", dry)
        self.run_cli("generate", *options, "--output", default)
        self.run_cli("generate", *options, "--coloration-ir-mix", "100", "--output", full)
        self.run_cli("generate", *options, "--coloration-ir-mix", "0", "--output", zero)
        dry_samples, rate = sf.read(dry)
        np.testing.assert_array_equal(sf.read(zero)[0], dry_samples)
        recipe = json.loads(Path(str(default) + ".json").read_text())
        self.assertEqual(recipe["coloration_ir"]["name"], "4x12a")
        self.assertEqual(recipe["coloration_ir"]["mix_percent"], 50)
        impulse, impulse_rate = sf.read(ROOT / "profiles" / "coloration-irs" / "4x12a.wav")
        self.assertEqual(impulse_rate, rate)
        response = abs(np.dot(impulse, np.exp(-2j * np.pi * 1000 * np.arange(len(impulse)) / rate)))
        wet = fftconvolve(dry_samples, impulse / response)[:len(dry_samples)]
        wet[-256:] *= np.cos(np.linspace(0, np.pi / 2, 256)) ** 2
        for path, blend in ((default, (dry_samples + wet) / 2), (full, wet)):
            expected = blend * (10 ** (-3 / 20) / np.max(np.abs(blend)))
            np.testing.assert_allclose(sf.read(path)[0], expected, atol=3 / 2**23)
        self.assertGreater(np.linalg.norm(sf.read(default)[0] - dry_samples), 0.05)

        saved = self.directory / "ir-copy.wav"
        self.run_cli("render", "--recipe", str(default) + ".json", "--output", saved)
        np.testing.assert_array_equal(sf.read(saved)[0], sf.read(default)[0])
        legacy = copy.deepcopy(recipe)
        del legacy["coloration_ir"]
        np.testing.assert_allclose(simulator.render(legacy), dry_samples, atol=2 / 2**23)

        at_44100 = self.directory / "ir-44100.wav"
        self.run_cli("generate", *options, "--sample-rate", "44100", "--output", at_44100)
        other_recipe = json.loads(Path(str(at_44100) + ".json").read_text())
        actual_ir, mix = simulator.prepare_coloration_ir(other_recipe["coloration_ir"], 44100)
        expected_ir = resample_poly(impulse, 147, 160)
        expected_ir /= abs(np.dot(expected_ir, np.exp(-2j * np.pi * 1000 * np.arange(len(expected_ir)) / 44100)))
        np.testing.assert_allclose(actual_ir, expected_ir, atol=1e-12)
        self.assertEqual(mix, 0.5)

        invalid = copy.deepcopy(recipe)
        invalid["coloration_ir"]["sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            simulator.render(invalid)
        for extra in (("--coloration-ir-mix", "101"), ("--coloration-ir", "missing"),
                      ("--no-coloration-ir", "--coloration-ir-mix", "50")):
            self.run_cli("generate", *options, *extra, "--output", self.directory / "bad-ir.wav", success=False)

        custom = self.directory / "custom.wav"
        sf.write(custom, np.array([0.75, 0.25]), 48000, subtype="FLOAT")
        generated = self.directory / "custom-generated.wav"
        self.run_cli("generate", *options, "--coloration-ir", custom,
                     "--coloration-ir-mix", "100", "--output", generated)
        custom.unlink()
        rerendered = self.directory / "custom-rerendered.wav"
        self.run_cli("render", "--recipe", str(generated) + ".json", "--output", rerendered)
        np.testing.assert_array_equal(sf.read(generated)[0], sf.read(rerendered)[0])
        sf.write(custom, np.zeros(32), 48000)
        failure = self.run_cli("generate", *options, "--coloration-ir", custom,
                               "--output", self.directory / "silent.wav", success=False)
        self.assertIn("non-silent", failure.stderr)

    def test_independent_mic_positions_and_alignment(self):
        sm = self.generate("positioned-sm", "--mic", "mic-57", "--mic-position-m", "mic-57", "0.0527", "0")
        sm_samples, rate = sf.read(sm)
        sm_recipe = json.loads(Path(str(sm) + ".json").read_text())
        self.assertEqual(sm_recipe["settings"]["mic_positions_m"], [[0.0527, 0]])
        self.assertEqual(sm_recipe["cabinet"]["mic_position_m"], [0.0654, 0])
        for mic in ("mic-121", "mic-421"):
            other = self.generate(f"positioned-{mic}", "--mic", mic)
            mixed = self.generate(f"aligned-{mic}", "--mic", "mic-57", "--mic", mic,
                                  "--mic-position-m", "mic-57", "0.0527", "0", "--align-mics")
            other_samples, _ = sf.read(other)
            actual, _ = sf.read(mixed)
            recipe = json.loads(Path(str(mixed) + ".json").read_text())
            self.assertEqual(recipe["settings"]["mic_positions_m"], [[0.0527, 0], [0.0654, 0]])
            self.assertTrue(recipe["settings"]["align_mics"])
            correlation = np.correlate(other_samples, sm_samples, "full")
            offsets = np.arange(-len(sm_samples) + 1, len(other_samples))
            within_limit = np.abs(offsets) <= round(rate * 0.001)
            lag = offsets[within_limit][np.argmax(correlation[within_limit])]
            sm_delay, other_delay = max(0, lag), max(0, -lag)
            aligned_sm = np.pad(sm_samples, (sm_delay, 0))[:len(sm_samples)]
            aligned_other = np.pad(other_samples, (other_delay, 0))[:len(other_samples)]
            expected = (aligned_sm + aligned_other) / 2
            expected *= 10 ** (-3 / 20) / np.max(np.abs(expected))
            np.testing.assert_allclose(actual, expected, atol=3 / 2**23)
            copy = self.directory / f"aligned-copy-{mic}.wav"
            self.run_cli("render", "--recipe", str(mixed) + ".json", "--output", copy)
            np.testing.assert_array_equal(sf.read(copy)[0], actual)

        invalid = self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                               "--mic", "mic-57", "--mic-position-m", "mic-121", "0.0527", "0",
                               "--output", self.directory / "invalid-mic-position.wav", success=False)
        self.assertIn("exactly one selected microphone", invalid.stderr)

    def test_alignment_delays_earlier_signals_without_wraparound(self):
        reference = np.zeros(256)
        later = np.zeros(256)
        earlier = np.zeros(256)
        reference[8], later[12], earlier[5] = 1, 1, 1
        aligned = simulator.align_mics([reference, later, earlier], 48000)
        for samples in aligned:
            self.assertEqual(np.argmax(samples), 12)
            self.assertEqual(np.count_nonzero(samples), 1)

        too_late = np.zeros(256)
        too_late[56] = 1
        with self.assertRaisesRegex(ValueError, "1 ms search range"):
            simulator.align_mics([reference, too_late], 48000)

    def test_shelves_and_speaker_contributions(self):
        dry = self.generate("dry", "--mic", "mic-57", "--eq", "flat")
        eq = self.generate("eq", "--mic", "mic-57", "--eq", "both-shelves")
        a, sr = sf.read(dry)
        b, _ = sf.read(eq)
        frequencies = np.fft.rfftfreq(131072, 1 / sr)
        ratio = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(b, 131072)), 1e-12) /
                              np.maximum(np.abs(np.fft.rfft(a, 131072)), 1e-12))
        relative = np.interp([100, 500, 2000, 8000], frequencies, ratio) - np.interp(1000, frequencies, ratio)
        np.testing.assert_allclose(relative, [2.88, 1.32, -1.32, -2.81], atol=0.1)
        recipe = json.loads(Path(str(eq) + ".json").read_text())
        recipe["cabinet"]["speaker_centers_m"] = [[0, 0]]
        one = self.directory / "one.json"
        one.write_text(json.dumps(recipe))
        single = self.directory / "single.wav"
        self.run_cli("render", "--recipe", one, "--output", single)
        self.assertGreater(np.linalg.norm(sf.read(single)[0] - b), 0.05 * np.linalg.norm(b))

    def test_4x12os_resonance_increase(self):
        output = self.generate("4x12os-new", "--mic", "mic-57")
        current, rate = sf.read(output)
        recipe = json.loads(Path(str(output) + ".json").read_text())
        recipe["cabinet"]["base_resonance_db"] -= 2
        previous_recipe = self.directory / "previous-4x12os.json"
        previous_recipe.write_text(json.dumps(recipe))
        previous_ir = self.directory / "previous-4x12os.wav"
        self.run_cli("render", "--recipe", previous_recipe, "--output", previous_ir)
        previous, _ = sf.read(previous_ir)
        freq = np.fft.rfftfreq(131072, 1 / rate)
        ratio = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(current, 131072)), 1e-12) /
                              np.maximum(np.abs(np.fft.rfft(previous, 131072)), 1e-12))
        relative = np.interp([95, 1000], freq, ratio)
        self.assertAlmostEqual(relative[0] - relative[1], 2, delta=0.1)

    def test_4x12os_mic_position(self):
        output = self.generate("4x12os-new-position", "--mic", "mic-57")
        current, _ = sf.read(output)
        recipe = json.loads(Path(str(output) + ".json").read_text())
        position = recipe["cabinet"]["mic_position_m"]
        self.assertAlmostEqual(position[0] - 0.04, 0.0254)
        self.assertEqual(position[1], 0)
        recipe["cabinet"]["mic_position_m"] = [0.04, 0]
        previous_recipe = self.directory / "previous-position.json"
        previous_recipe.write_text(json.dumps(recipe))
        previous_ir = self.directory / "previous-position.wav"
        self.run_cli("render", "--recipe", previous_recipe, "--output", previous_ir)
        previous, _ = sf.read(previous_ir)
        self.assertGreater(np.linalg.norm(current - previous), 0.01 * np.linalg.norm(previous))

    def test_fizz_shelf_and_legacy_recipes(self):
        on = self.generate("fizz", "--mic", "mic-57", "--eq", "flat")
        off = self.generate("no-fizz", "--mic", "mic-57", "--eq", "flat", "--fizz-cut-db", "0")
        a, sr = sf.read(on)
        b, _ = sf.read(off)
        frequencies = np.fft.rfftfreq(131072, 1 / sr)
        ratio = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(a, 131072)), 1e-12) /
                              np.maximum(np.abs(np.fft.rfft(b, 131072)), 1e-12))
        relative = np.interp([5000, 10000, 15000, 20000], frequencies, ratio) - np.interp(1000, frequencies, ratio)
        np.testing.assert_allclose(relative, [-0.913, -8.0, -14.471, -15.956], atol=0.15)

        for path in (ROOT / "profiles" / "eq").glob("*.json"):
            eq = json.loads(path.read_text())
            self.assertEqual((eq["fizz_shelf_hz"], eq["fizz_shelf_db"], eq["fizz_shelf_q"]),
                             (10000, -16, 0.707))
        recipe = json.loads(Path(str(off) + ".json").read_text())
        for key in ("fizz_shelf_hz", "fizz_shelf_db", "fizz_shelf_q"):
            del recipe["eq"][key]
        old_recipe = self.directory / "old.json"
        old_recipe.write_text(json.dumps(recipe))
        old_ir = self.directory / "old.wav"
        self.run_cli("render", "--recipe", old_recipe, "--output", old_ir)
        np.testing.assert_array_equal(sf.read(old_ir)[0], b)

        recipe["eq"]["fizz_shelf_hz"] = 10000
        old_recipe.write_text(json.dumps(recipe))
        result = self.run_cli("render", "--recipe", old_recipe, "--output", self.directory / "partial.wav",
                              success=False)
        self.assertIn("Fizz shelf requires", result.stderr)

    def test_fizz_shelf_above_nyquist(self):
        output = self.directory / "low-rate.wav"
        result = self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                              "--mic", "mic-57", "--sample-rate", "16000", "--output", output, success=False)
        self.assertIn("below the Nyquist frequency", result.stderr)
        self.assertFalse(output.exists())
        self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                     "--mic", "mic-57", "--sample-rate", "16000", "--fizz-cut-db", "0", "--output", output)

    def test_slant_geometry_and_closed_2x12(self):
        outputs = {}
        for cabinet in ("4x12a", "closed-2x12"):
            output = self.directory / f"{cabinet}.wav"
            self.run_cli("generate", "--speaker", "dv77", "--cabinet", cabinet,
                         "--mic", "mic-57", "--output", output)
            samples, rate = sf.read(output)
            recipe = json.loads(Path(str(output) + ".json").read_text())
            self.assertEqual((rate, samples.shape, sf.info(output).subtype), (48000, (4096,), "PCM_24"))
            self.assertTrue(np.isfinite(samples).all())
            self.assertEqual(recipe["cabinet"]["open_back_corner_hz"], 0)
            self.assertEqual(recipe["eq"]["low_shelf_db"], 3)
            outputs[cabinet] = (samples, recipe)

        slant, recipe = outputs["4x12a"]
        for field in ("speaker_depth_offsets_m", "speaker_tilt_degrees"):
            original = recipe["cabinet"][field]
            recipe["cabinet"][field] = [0, 0, 0, 0]
            comparison_recipe = self.directory / f"{field}.json"
            comparison_recipe.write_text(json.dumps(recipe))
            comparison = self.directory / f"{field}.wav"
            self.run_cli("render", "--recipe", comparison_recipe, "--output", comparison)
            self.assertGreater(np.linalg.norm(sf.read(comparison)[0] - slant), 0.001 * np.linalg.norm(slant))
            recipe["cabinet"][field] = original

        recipe["cabinet"]["speaker_tilt_degrees"] = [0]
        invalid = self.directory / "invalid-geometry.json"
        invalid.write_text(json.dumps(recipe))
        result = self.run_cli("render", "--recipe", invalid, "--output", self.directory / "invalid.wav",
                              success=False)
        self.assertIn("one finite value per speaker", result.stderr)

        two, recipe = outputs["closed-2x12"]
        recipe["cabinet"]["speaker_centers_m"] = [[0, 0]]
        one = self.directory / "closed-single.json"
        one.write_text(json.dumps(recipe))
        single = self.directory / "closed-single.wav"
        self.run_cli("render", "--recipe", one, "--output", single)
        self.assertGreater(np.linalg.norm(sf.read(single)[0] - two), 0.01 * np.linalg.norm(two))

    def test_open_1x12(self):
        outputs = {}
        for cabinet in ("open-1x12", "closed-1x12"):
            output = self.directory / f"{cabinet}.wav"
            eq = ["--eq", "treble-cut"] if cabinet == "closed-1x12" else []
            self.run_cli("generate", "--speaker", "dv77", "--cabinet", cabinet,
                         "--mic", "mic-57", *eq, "--output", output)
            outputs[cabinet] = sf.read(output)[0]
        recipe = json.loads((self.directory / "open-1x12.wav.json").read_text())
        self.assertEqual(len(recipe["cabinet"]["speaker_centers_m"]), 1)
        self.assertEqual(recipe["cabinet"]["default_eq"], "treble-cut")
        self.assertEqual(recipe["eq"]["low_shelf_db"], 0)
        freq = np.fft.rfftfreq(131072, 1 / 48000)
        open_spectrum = np.abs(np.fft.rfft(outputs["open-1x12"], 131072))
        closed_spectrum = np.abs(np.fft.rfft(outputs["closed-1x12"], 131072))
        ratio = 20 * np.log10(np.maximum(open_spectrum, 1e-12) / np.maximum(closed_spectrum, 1e-12))
        self.assertAlmostEqual(np.interp(80, freq, ratio) - np.interp(1000, freq, ratio), -3.1, delta=0.15)
        copy = self.directory / "open-copy.wav"
        self.run_cli("render", "--recipe", self.directory / "open-1x12.wav.json", "--output", copy)
        np.testing.assert_array_equal(sf.read(copy)[0], outputs["open-1x12"])

    def test_secondary_speaker_attenuation_reduces_midrange_scoop(self):
        frequencies = np.fft.rfftfreq(131072, 1 / 48000)
        for cabinet, probe in (("4x12a", 630), ("4x12os", 630),
                               ("closed-2x12", 800), ("open-2x12", 800)):
            with self.subTest(cabinet=cabinet):
                output = self.directory / f"attenuated-{cabinet}.wav"
                self.run_cli("generate", "--speaker", "h150", "--cabinet", cabinet,
                             "--mic", "mic-121", "--no-enclosure-coupling", "--output", output)
                current = sf.read(output)[0]
                recipe = json.loads(Path(str(output) + ".json").read_text())
                original = copy.deepcopy(recipe)
                del original["cabinet"]["secondary_speaker_attenuation_db"]
                previous = simulator.render(original)
                original["cabinet"]["secondary_speaker_attenuation_db"] = 0
                np.testing.assert_array_equal(simulator.render(original), previous)
                primary = copy.deepcopy(recipe)
                primary["cabinet"]["speaker_centers_m"] = primary["cabinet"]["speaker_centers_m"][:1]
                for field in ("speaker_depth_offsets_m", "speaker_tilt_degrees"):
                    if field in primary["cabinet"]:
                        primary["cabinet"][field] = primary["cabinet"][field][:1]
                primary_ir = simulator.render(primary)
                primary_spectrum = np.abs(np.fft.rfft(primary_ir, 131072))

                def scoop(samples):
                    spectrum = np.abs(np.fft.rfft(samples, 131072))
                    ratio = 20 * np.log10(np.maximum(spectrum, 1e-12) / np.maximum(primary_spectrum, 1e-12))
                    return np.interp(probe, frequencies, ratio) - np.interp(50, frequencies, ratio)

                self.assertLess(scoop(previous), -2)
                self.assertGreater(scoop(current), -1.7)
                self.assertGreater(scoop(current) - scoop(previous), 1.5)
                recipe["cabinet"]["secondary_speaker_attenuation_db"] = -1
                with self.assertRaisesRegex(ValueError, "secondary_speaker_attenuation_db"):
                    simulator.render(recipe)

    def test_open_cabinet_early_reflections(self):
        examples = (("open-1x8", "c8r"), ("open-1x10", "p10q"),
                    ("open-4x10", "p10q"), ("open-1x12", "blue"),
                    ("open-2x12", "blue"))
        for cabinet, speaker in examples:
            with self.subTest(cabinet=cabinet):
                output = self.directory / f"{cabinet}-reflections.wav"
                self.run_cli("generate", "--speaker", speaker, "--cabinet", cabinet,
                             "--mic", "mic-57", "--output", output)
                actual, rate = sf.read(output)
                recipe = json.loads(Path(str(output) + ".json").read_text())
                model = recipe["cabinet"]["early_reflections"]
                dry_recipe = copy.deepcopy(recipe)
                del dry_recipe["cabinet"]["early_reflections"]
                dry = simulator.render(dry_recipe)
                self.assertGreater(np.linalg.norm(actual - dry), 0.05 * np.linalg.norm(dry))
                rerendered = self.directory / f"{cabinet}-copy.wav"
                self.run_cli("render", "--recipe", str(output) + ".json", "--output", rerendered)
                np.testing.assert_array_equal(sf.read(rerendered)[0], actual)

                if cabinet == "open-1x12":
                    damped = lfilter(*butter(2, model["lowpass_hz"], fs=rate), dry)
                    reflected = np.zeros_like(dry)
                    for tap in model["taps"]:
                        delay = round(tap["delay_ms"] * rate / 1000)
                        reflected[delay:] += tap["polarity"] * 10 ** (tap["gain_db"] / 20) * damped[:-delay]
                    reflected[-256:] *= np.cos(np.linspace(0, np.pi / 2, 256)) ** 2
                    expected = dry + reflected
                    expected *= 10 ** (-3 / 20) / np.max(np.abs(expected))
                    np.testing.assert_allclose(actual, expected, atol=2 / 2**23)

                    inverted = copy.deepcopy(recipe)
                    inverted["cabinet"]["early_reflections"]["taps"][0]["polarity"] = 1
                    self.assertGreater(np.linalg.norm(simulator.render(inverted) - actual), 0.05)

        invalid = copy.deepcopy(recipe)
        for model in (None, {}, {"lowpass_hz": 6000, "taps": []},
                      {"lowpass_hz": 24000, "taps": [{"delay_ms": 1, "gain_db": -7, "polarity": -1}]},
                      {"lowpass_hz": 6000, "taps": [{"delay_ms": 0.001, "gain_db": -7, "polarity": -1}]},
                      {"lowpass_hz": 6000, "taps": [{"delay_ms": 100, "gain_db": -7, "polarity": -1}]},
                      {"lowpass_hz": 6000, "taps": [{"delay_ms": 1e308, "gain_db": -7, "polarity": -1}]},
                      {"lowpass_hz": 6000, "taps": [{"delay_ms": 1, "gain_db": float("nan"), "polarity": -1}]},
                      {"lowpass_hz": 6000, "taps": [{"delay_ms": 1, "gain_db": -7, "polarity": True}]}):
            with self.subTest(invalid_model=model):
                invalid["cabinet"]["early_reflections"] = model
                with self.assertRaisesRegex(ValueError, "early_reflections"):
                    simulator.render(invalid)

    def test_10_inch_cabinet_midrange_and_geometry(self):
        omega = 2 * np.pi * 400 / 48000
        amplitude = 10 ** (6 / 40)
        alpha = np.sin(omega) / 2
        middle = -2 * np.cos(omega)
        b = [1 + alpha * amplitude, middle, 1 - alpha * amplitude]
        a = [1 + alpha / amplitude, middle, 1 - alpha / amplitude]
        for cabinet in ("open-1x10", "open-4x10"):
            for mic in ("mic-57", "mic-121"):
                with self.subTest(cabinet=cabinet, mic=mic):
                    output = self.directory / f"{cabinet}-{mic}.wav"
                    position = ["--mic-position-m", "mic-57", "0.0527", "0"] if mic == "mic-57" else []
                    self.run_cli("generate", "--speaker", "p10q", "--cabinet", cabinet,
                                 "--mic", mic, "--low-shelf-db", "0", *position, "--output", output)
                    actual, rate = sf.read(output)
                    recipe = json.loads(Path(str(output) + ".json").read_text())
                    self.assertEqual(recipe["cabinet"]["midrange_eq"],
                                     {"frequency_hz": 400, "gain_db": 6, "q": 1})
                    if cabinet == "open-4x10":
                        self.assertEqual(recipe["cabinet"]["secondary_speaker_attenuation_db"], 18)
                    no_eq = copy.deepcopy(recipe)
                    del no_eq["cabinet"]["midrange_eq"]
                    previous = simulator.render(no_eq)
                    expected = lfilter(b, a, previous)
                    expected *= 10 ** (-3 / 20) / np.max(np.abs(expected))
                    np.testing.assert_allclose(actual, expected, atol=2 / 2**23)
                    bypass = copy.deepcopy(recipe)
                    bypass["cabinet"]["midrange_eq"]["gain_db"] = 0
                    np.testing.assert_array_equal(simulator.render(bypass), previous)
                    rerendered = self.directory / f"{cabinet}-{mic}-copy.wav"
                    self.run_cli("render", "--recipe", str(output) + ".json", "--output", rerendered)
                    np.testing.assert_array_equal(sf.read(rerendered)[0], actual)

                    if cabinet == "open-4x10" and mic == "mic-57":
                        legacy = copy.deepcopy(no_eq)
                        del legacy["cabinet"]["secondary_speaker_attenuation_db"]
                        primary = copy.deepcopy(no_eq)
                        primary["cabinet"]["speaker_centers_m"] = primary["cabinet"]["speaker_centers_m"][:1]
                        freq = np.fft.rfftfreq(131072, 1 / rate)
                        primary_spectrum = np.maximum(np.abs(np.fft.rfft(simulator.render(primary), 131072)), 1e-12)
                        def dip(samples):
                            ratio = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(samples, 131072)), 1e-12)
                                                  / primary_spectrum)
                            return np.interp(750, freq, ratio) - np.interp(100, freq, ratio)
                        self.assertLess(dip(simulator.render(legacy)), -8)
                        self.assertGreater(dip(previous), -2)

        mixed = self.directory / "open-4x10-mixed.wav"
        self.run_cli("generate", "--speaker", "p10q", "--cabinet", "open-4x10",
                     "--mic", "mic-57", "--mic", "mic-121", "--mic-position-m", "mic-57", "0.0527", "0",
                     "--low-shelf-db", "0", "--output", mixed)
        sm = sf.read(self.directory / "open-4x10-mic-57.wav")[0]
        mic121 = sf.read(self.directory / "open-4x10-mic-121.wav")[0]
        expected = (sm + mic121) / 2
        expected *= 10 ** (-3 / 20) / np.max(np.abs(expected))
        np.testing.assert_allclose(sf.read(mixed)[0], expected, atol=3 / 2**23)

        invalid = copy.deepcopy(recipe)
        for eq in (None, {"frequency_hz": 400, "gain_db": 6},
                   {"frequency_hz": 400, "gain_db": 6, "q": 0},
                   {"frequency_hz": 24000, "gain_db": 6, "q": 1},
                   {"frequency_hz": 400, "gain_db": float("nan"), "q": 1}):
            with self.subTest(invalid_eq=eq):
                invalid["cabinet"]["midrange_eq"] = eq
                with self.assertRaisesRegex(ValueError, "midrange_eq"):
                    simulator.render(invalid)

    def test_4x12a_enclosure_coupling(self):
        baseline = self.directory / "4x12a-uncoupled.wav"
        coupled = self.directory / "4x12a-coupled.wav"
        options = ("--speaker", "h150", "--cabinet", "4x12a",
                   "--mic", "mic-121", "--low-shelf-db", "0")
        self.run_cli("generate", *options, "--no-enclosure-coupling", "--output", baseline)
        self.run_cli("generate", *options, "--enclosure-coupling", "--output", coupled)
        plain, rate = sf.read(baseline)
        modeled, _ = sf.read(coupled)
        recipe = json.loads(Path(str(coupled) + ".json").read_text())
        self.assertTrue(recipe["settings"]["enclosure_coupling"])
        freq = np.fft.rfftfreq(131072, 1 / rate)
        ratio = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(modeled, 131072)), 1e-12) /
                              np.maximum(np.abs(np.fft.rfft(plain, 131072)), 1e-12))

        model = recipe["cabinet"]["enclosure_coupling"]
        for mode_hz in (343 / (2 * model["interior_dimensions_m"][2]),
                        343 / model["interior_dimensions_m"][2]):
            boost = np.interp(mode_hz, freq, ratio) - np.interp(50, freq, ratio)
            self.assertGreater(boost, 5.5)
            self.assertLess(boost, 6.5)
        centers = np.asarray(recipe["cabinet"]["speaker_centers_m"])
        modes = simulator.enclosure_transfers(np.array([343 / (2 * model["interior_dimensions_m"][2])]),
                                              centers, model)
        single = simulator.enclosure_transfers(np.array([343 / (2 * model["interior_dimensions_m"][2])]),
                                               centers[:1], model)
        self.assertGreater(abs(modes[0, 0] - single[0, 0]), 0.15)
        self.assertGreater(abs(single[0, 0]), 1)

        legacy = copy.deepcopy(recipe)
        del legacy["cabinet"]["enclosure_coupling"]["include_second_depth_mode"]
        seven_modes = simulator.render(legacy)
        legacy["cabinet"]["enclosure_coupling"]["include_second_depth_mode"] = False
        np.testing.assert_array_equal(simulator.render(legacy), seven_modes)
        harmonic_ratio = 20 * np.log10(
            np.maximum(np.abs(np.fft.rfft(modeled, 131072)), 1e-12) /
            np.maximum(np.abs(np.fft.rfft(seven_modes, 131072)), 1e-12))
        harmonic_hz = 343 / model["interior_dimensions_m"][2]
        self.assertGreater(np.interp(harmonic_hz, freq, harmonic_ratio)
                           - np.interp(900, freq, harmonic_ratio), 1.5)
        self.assertGreater(np.interp(harmonic_hz, freq, harmonic_ratio)
                           - np.interp(1500, freq, harmonic_ratio), 1.5)
        legacy["cabinet"]["enclosure_coupling"]["include_second_depth_mode"] = 1
        with self.assertRaisesRegex(ValueError, "include_second_depth_mode must be a boolean"):
            simulator.render(legacy)

        copy_path = self.directory / "coupled-copy.wav"
        self.run_cli("render", "--recipe", str(coupled) + ".json", "--output", copy_path)
        np.testing.assert_array_equal(sf.read(copy_path)[0], modeled)
        recipe["settings"].pop("enclosure_coupling")
        np.testing.assert_array_equal(simulator.render(recipe), simulator.render(
            json.loads(Path(str(baseline) + ".json").read_text())))

        invalid = self.run_cli("generate", "--speaker", "h150", "--cabinet", "closed-2x12",
                               "--mic", "mic-57", "--enclosure-coupling", "--output", self.directory / "bad.wav",
                               success=False)
        self.assertIn("does not have an enclosure coupling model", invalid.stderr)
        recipe["settings"]["enclosure_coupling"] = True
        recipe["cabinet"]["enclosure_coupling"]["interior_dimensions_m"][2] = 0
        with self.assertRaisesRegex(ValueError, "positive dimensions"):
            simulator.render(recipe)

    def test_4x12_coupling_defaults_and_overrides(self):
        for cabinet in ("4x12a", "4x12os"):
            with self.subTest(cabinet=cabinet):
                options = ("--speaker", "h150", "--cabinet", cabinet,
                           "--mic", "mic-121", "--low-shelf-db", "0")
                default = self.directory / f"{cabinet}-default.wav"
                explicit = self.directory / f"{cabinet}-explicit.wav"
                uncoupled = self.directory / f"{cabinet}-uncoupled.wav"
                self.run_cli("generate", *options, "--output", default)
                self.run_cli("generate", *options, "--enclosure-coupling", "--output", explicit)
                self.run_cli("generate", *options, "--no-enclosure-coupling", "--output", uncoupled)
                modeled, rate = sf.read(explicit)
                plain = sf.read(uncoupled)[0]
                np.testing.assert_array_equal(sf.read(default)[0], plain)
                default_recipe = json.loads(Path(str(default) + ".json").read_text())
                self.assertFalse(default_recipe["settings"].get("enclosure_coupling", False))
                recipe = json.loads(Path(str(explicit) + ".json").read_text())
                self.assertIs(recipe["settings"]["enclosure_coupling"], True)
                self.assertIs(json.loads(Path(str(uncoupled) + ".json").read_text())
                              ["settings"]["enclosure_coupling"], False)
                legacy = copy.deepcopy(recipe)
                legacy["settings"].pop("enclosure_coupling")
                np.testing.assert_allclose(simulator.render(legacy), plain, atol=2 / 2**23)

                freq = np.fft.rfftfreq(131072, 1 / rate)
                ratio = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(modeled, 131072)), 1e-12) /
                                      np.maximum(np.abs(np.fft.rfft(plain, 131072)), 1e-12))
                depth = recipe["cabinet"]["enclosure_coupling"]["interior_dimensions_m"][2]
                for mode_hz in (343 / (2 * depth), 343 / depth):
                    boost = np.interp(mode_hz, freq, ratio) - np.interp(50, freq, ratio)
                    self.assertGreater(boost, 5.5)
                    self.assertLess(boost, 6.5)

        unsupported = self.directory / "unsupported-default.wav"
        self.run_cli("generate", "--speaker", "h150", "--cabinet", "closed-2x12",
                     "--mic", "mic-121", "--output", unsupported)
        recipe = json.loads(Path(str(unsupported) + ".json").read_text())
        self.assertNotIn("enclosure_coupling", recipe["settings"])

    def test_profile_defaults_and_all_speakers(self):
        for path in (ROOT / "profiles" / "speakers").glob("*.json"):
            out = self.directory / f"{path.stem}.wav"
            self.run_cli("generate", "--speaker", path.stem, "--cabinet", "4x12os",
                         "--mic", "mic-57", "--output", out)
            self.assertEqual(sf.info(out).frames, 4096)
        out = self.directory / "p12q-special.wav"
        self.run_cli("generate", "--speaker", "p12q", "--cabinet", "closed-1x12",
                     "--mic", "mic-121", "--output", out)
        recipe = json.loads(Path(str(out) + ".json").read_text())
        self.assertEqual(recipe["eq"]["low_shelf_db"], 0)
        self.assertAlmostEqual(recipe["settings"]["resonance_hz"], 132.03610166487474)
        out = self.directory / "p10q-special.wav"
        self.run_cli("generate", "--speaker", "p10q", "--cabinet", "open-4x10",
                     "--mic", "none", "--output", out)
        recipe = json.loads(Path(str(out) + ".json").read_text())
        self.assertEqual(recipe["eq"]["low_shelf_db"], 0)
        self.assertEqual(recipe["eq"]["high_shelf_db"], -3)

    def test_h_anniversary_profile(self):
        output = self.directory / "h30.wav"
        self.run_cli("generate", "--speaker", "h30", "--cabinet", "open-1x12",
                     "--mic", "mic-57", "--mic", "mic-121", "--align-mics", "--output", output)
        samples, rate = sf.read(output)
        recipe = json.loads(Path(str(output) + ".json").read_text())
        self.assertEqual((rate, samples.shape), (48000, (4096,)))
        self.assertTrue(np.isfinite(samples).all())
        self.assertEqual(recipe["settings"]["resonance_hz"], 85)
        response = np.asarray(recipe["speaker"]["response"])
        dip, peak = np.interp([1500, 2400], response[:, 0], response[:, 1])
        self.assertGreater(peak - dip, 10)
        copy = self.directory / "h-copy.wav"
        self.run_cli("render", "--recipe", str(output) + ".json", "--output", copy)
        np.testing.assert_array_equal(sf.read(copy)[0], samples)

    def test_swamp_thang_profile(self):
        output = self.directory / "sthg.wav"
        self.run_cli("generate", "--speaker", "sthg", "--cabinet", "closed-1x12",
                     "--mic", "mic-57", "--mic", "mic-121", "--align-mics", "--output", output)
        samples, rate = sf.read(output)
        recipe = json.loads(Path(str(output) + ".json").read_text())
        self.assertEqual((rate, samples.shape), (48000, (4096,)))
        self.assertTrue(np.isfinite(samples).all())
        self.assertEqual(recipe["settings"]["resonance_hz"], 97)
        response = np.asarray(recipe["speaker"]["response"])
        dip, peak = np.interp([1450, 2400], response[:, 0], response[:, 1])
        self.assertGreater(peak - dip, 10)
        copy = self.directory / "swamp-copy.wav"
        self.run_cli("render", "--recipe", str(output) + ".json", "--output", copy)
        np.testing.assert_array_equal(sf.read(copy)[0], samples)

    def test_legend_gb128_profile(self):
        output = self.directory / "gb128.wav"
        self.run_cli("generate", "--speaker", "gb128", "--cabinet", "closed-1x12",
                     "--mic", "mic-57", "--mic", "mic-421", "--align-mics", "--output", output)
        samples, rate = sf.read(output)
        recipe = json.loads(Path(str(output) + ".json").read_text())
        self.assertEqual((rate, samples.shape), (48000, (4096,)))
        self.assertTrue(np.isfinite(samples).all())
        self.assertEqual(recipe["settings"]["resonance_hz"], 86)
        response = np.asarray(recipe["speaker"]["response"])
        dip, peak = np.interp([1450, 2400], response[:, 0], response[:, 1])
        self.assertGreater(peak - dip, 10)
        copy = self.directory / "legend-copy.wav"
        self.run_cli("render", "--recipe", str(output) + ".json", "--output", copy)
        np.testing.assert_array_equal(sf.read(copy)[0], samples)

    def test_import_custom_speaker_and_validate_input(self):
        csv_path = self.directory / "response.csv"
        csv_path.write_text("frequency_hz,db\n50,80\n1000,100\n10000,85\n")
        profile = self.directory / "speaker.json"
        self.run_cli("import-speaker", "--csv", csv_path, "--name", "Example",
                     "--resonance-hz", "90", "--output", profile)
        output = self.directory / "custom.wav"
        self.run_cli("generate", "--speaker", profile, "--cabinet", "open-1x10",
                     "--mic", "mic-57", "--output", output)
        csv_path.write_text("frequency_hz,db\n100,80\n50,90\n")
        invalid = self.directory / "invalid.json"
        result = self.run_cli("import-speaker", "--csv", csv_path, "--name", "Invalid",
                              "--output", invalid, success=False)
        self.assertIn("strictly increasing", result.stderr)
        self.assertFalse(invalid.exists())

    def test_no_overwrite_and_invalid_parameters(self):
        output = self.generate("existing", "--mic", "mic-57")
        original = output.read_bytes()
        self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                     "--mic", "mic-57", "--output", output, success=False)
        self.assertEqual(output.read_bytes(), original)
        invalid = self.directory / "invalid.wav"
        result = self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                              "--mic", "mic-57", "--resonance-hz", "0", "--output", invalid, success=False)
        self.assertIn("resonance_hz must be positive", result.stderr)
        self.assertFalse(invalid.exists())

    def test_generate_and_render_overwrite(self):
        output = self.generate("overwrite", "--mic", "mic-57")
        original = output.read_bytes()
        self.run_cli("generate", "--speaker", "dv77", "--cabinet", "4x12os",
                     "--mic", "mic-121", "--output", output, "--overwrite")
        self.assertNotEqual(output.read_bytes(), original)
        manifest = Path(str(output) + ".json")
        recipe = json.loads(manifest.read_text())
        self.assertEqual(recipe["mics"][0]["name"], "Mic 121")
        current = sf.read(output)[0]
        self.run_cli("render", "--recipe", manifest, "--output", output, "--overwrite")
        np.testing.assert_array_equal(sf.read(output)[0], current)
        self.assertFalse(list(self.directory.glob(".ir-simulator-*")))

        linked = self.directory / "linked.wav"
        linked.symlink_to(output)
        result = self.run_cli("render", "--recipe", manifest, "--output", linked, "--overwrite", success=False)
        self.assertIn("non-regular file", result.stderr)
        np.testing.assert_array_equal(sf.read(output)[0], current)

    def test_overwrite_restores_original_on_write_failure(self):
        output = self.generate("preserved", "--mic", "mic-57")
        manifest = Path(str(output) + ".json")
        wav_before, recipe_before = output.read_bytes(), manifest.read_bytes()
        recipe = json.loads(recipe_before)
        samples = sf.read(output)[0]

        with mock.patch.object(simulator.sf, "write", side_effect=ValueError("write failed")):
            with self.assertRaisesRegex(ValueError, "write failed"):
                simulator.write_output(output, samples, recipe, overwrite=True)
        self.assertEqual(output.read_bytes(), wav_before)
        self.assertEqual(manifest.read_bytes(), recipe_before)

        real_replace = simulator.os.replace

        def fail_manifest(source, destination):
            if Path(source).name == "output.wav.json":
                raise OSError("manifest replacement failed")
            return real_replace(source, destination)

        with mock.patch.object(simulator.os, "replace", side_effect=fail_manifest):
            with self.assertRaisesRegex(OSError, "previous WAV state restored"):
                simulator.write_output(output, samples, recipe, overwrite=True)
        self.assertEqual(output.read_bytes(), wav_before)
        self.assertEqual(manifest.read_bytes(), recipe_before)
        output.unlink()
        with mock.patch.object(simulator.os, "replace", side_effect=fail_manifest):
            with self.assertRaisesRegex(OSError, "previous WAV state restored"):
                simulator.write_output(output, samples, recipe, overwrite=True)
        self.assertFalse(output.exists())
        self.assertEqual(manifest.read_bytes(), recipe_before)
        self.assertFalse(list(self.directory.glob(".ir-simulator-*")))

    def test_batch_preview_and_collision_preflight(self):
        batch = ROOT / "generate-all.sh"
        output = self.directory / "batch with spaces"
        command = ["bash", str(batch), "--dry-run", str(output)]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        paths = result.stdout.splitlines()[:-1]
        speakers = {path.stem for path in (ROOT / "profiles" / "speakers").glob("*.json")}
        mics = {path.stem for path in (ROOT / "profiles" / "mics").glob("*.json")} - {"none"}
        mics.update({"mic-57-mic-421-50-50", "mic-57-mic-121-50-50"})
        combinations = set()
        for path in paths:
            speaker, cabinet, mic = Path(path).stem.split("--")
            combinations.add((speaker, cabinet, mic))
        expected = set()
        speaker_cabinets = json.loads(
            (ROOT / "profiles" / "speaker-cabinets.json").read_text()
        )["speaker_cabinets"]
        for speaker in speakers:
            cabinets = speaker_cabinets[speaker]
            expected.update((speaker, cabinet, mic) for cabinet in cabinets for mic in mics)
        self.assertEqual(combinations, expected)
        self.assertEqual(len(paths), len(expected))
        self.assertFalse(output.exists())

        custom_config = self.directory / "custom-speaker-cabinets.json"
        custom_mapping = json.loads(json.dumps(speaker_cabinets))
        custom_mapping["c8r"] = ["open-1x12"]
        custom_config.write_text(json.dumps({"speaker_cabinets": custom_mapping}))
        custom_result = subprocess.run(
            ["bash", str(batch), "--dry-run", "--cabinet-config", str(custom_config), str(output)],
            capture_output=True, text=True, check=True,
        )
        self.assertIn(f"{output}/c8r--open-1x12--mic-57.wav", custom_result.stdout)
        self.assertNotIn("c8r--open-1x8--", custom_result.stdout)

        invalid_mapping = dict(custom_mapping)
        invalid_mapping.pop("c8r")
        custom_config.write_text(json.dumps({"speaker_cabinets": invalid_mapping}))
        invalid_result = subprocess.run(
            ["bash", str(batch), "--dry-run", "--cabinet-config", str(custom_config), str(output)],
            capture_output=True, text=True,
        )
        self.assertNotEqual(invalid_result.returncode, 0)
        self.assertIn("missing or invalid cabinet mapping for speaker c8r", invalid_result.stderr)

        output.mkdir()
        collision = Path(paths[-1] + ".json")
        collision.write_text("existing")
        result = subprocess.run(["bash", str(batch), str(output)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to overwrite", result.stderr)
        self.assertEqual(list(output.iterdir()), [collision])
        self.assertEqual(collision.read_text(), "existing")

    def test_batch_low_shelf_default_and_override(self):
        output = self.directory / "batch"
        log = self.directory / "calls.log"
        fake_python = self.directory / "fake-python"
        fake_python.write_text('#!/bin/sh\nif [ "$1" = "-" ]; then exec "$REAL_PYTHON" "$@"; fi\n'
                               'printf "%s\\n" "$*" >> "$BATCH_LOG"\n')
        fake_python.chmod(0o755)
        env = dict(os.environ, PYTHON=str(fake_python), REAL_PYTHON=sys.executable, BATCH_LOG=str(log))
        batch = ["bash", str(ROOT / "generate-all.sh")]
        preview = subprocess.run([*batch, "--dry-run", str(output)], capture_output=True, text=True, check=True)
        expected_count = len(preview.stdout.splitlines()) - 1
        mic_count = len(list((ROOT / "profiles" / "mics").glob("*.json"))) - 1 + 2

        for options, gain in (([], "0"), (["--low-shelf-db", "3"], "3"),
                              (["--no-enclosure-coupling"], "0")):
            log.write_text("")
            result = subprocess.run([*batch, *options, str(output)], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = log.read_text().splitlines()
            self.assertEqual(len(calls), expected_count)
            self.assertTrue(all(f"--low-shelf-db {gain} " in call for call in calls))
            self.assertTrue(all(("--no-enclosure-coupling " in call) ==
                                ("--no-enclosure-coupling" in options) for call in calls))
            self.assertTrue(any("--cabinet closed-2x12 " in call for call in calls))
            self.assertTrue(any("--cabinet 4x12a " in call for call in calls))
            for mic in ("mic-421", "mic-121"):
                pair_calls = [call for call in calls if f"--mic mic-57 --mic {mic} " in call]
                self.assertEqual(len(pair_calls), expected_count // mic_count)
                self.assertTrue(all(f"--mic-57-{mic}-50-50.wav" in call for call in pair_calls))
            for call in calls:
                if "--mic mic-57 " in call:
                    self.assertIn("--mic-position-m mic-57 0.0527 0 ", call)
                else:
                    self.assertNotIn("--mic-position-m", call)
                self.assertEqual("--align-mics " in call, call.count("--mic ") == 2)

    def test_batch_overwrite_preserves_outputs_on_failure(self):
        batch = ["bash", str(ROOT / "generate-all.sh")]
        output = self.directory / "batch"
        preview = subprocess.run([*batch, "--dry-run", str(output)], capture_output=True, text=True, check=True)
        first = Path(preview.stdout.splitlines()[0])
        first_recipe = Path(str(first) + ".json")
        output.mkdir()
        first.write_text("original wav")
        first_recipe.write_text("original recipe")

        rejected = subprocess.run([*batch, "--dry-run", str(output)], capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        allowed = subprocess.run([*batch, "--overwrite", "--dry-run", str(output)], capture_output=True, text=True)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(first.read_text(), "original wav")
        self.assertEqual(first_recipe.read_text(), "original recipe")

        fake_python = self.directory / "fake-python-overwrite"
        fake_python.write_text('#!/bin/sh\nexit 1\n')
        fake_python.chmod(0o755)
        env = dict(os.environ, PYTHON=str(fake_python), REAL_PYTHON=sys.executable)
        failed = subprocess.run([*batch, "--overwrite", str(output)], env=env, capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(first.read_text(), "original wav")
        self.assertEqual(first_recipe.read_text(), "original recipe")
        self.assertFalse(list(output.glob(".ir-simulator-*")))

        fake_python.write_text('#!/bin/sh\nif [ "$1" = "-" ]; then exec "$REAL_PYTHON" "$@"; fi\n'
                               'case " $* " in *" --overwrite "*) ;; *) exit 1 ;; esac\n'
                               'for arg do output=$arg; done\n'
                               'printf new-wav > "$output"\nprintf new-recipe > "$output.json"\n')

        unrelated = output / "unrelated.txt"
        unrelated.write_text("keep")
        replaced = subprocess.run([*batch, "--overwrite", str(output)], env=env, capture_output=True, text=True)
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertEqual(first.read_text(), "new-wav")
        self.assertEqual(first_recipe.read_text(), "new-recipe")
        self.assertEqual(unrelated.read_text(), "keep")
        self.assertFalse(list(output.glob(".ir-simulator-*")))

        first.unlink()
        first.symlink_to(unrelated)
        rejected = subprocess.run([*batch, "--overwrite", "--dry-run", str(output)], capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("non-regular file", rejected.stderr)
        self.assertEqual(unrelated.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
