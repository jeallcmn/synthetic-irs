# Architecture

## Scope and layout

This is a Python command-line project, not an installed package or an emulator
plugin. The only execution entry points are the Python CLI and the Bash batch
wrapper. No application build system or firmware is involved.

```text
ir_simulator.py                 CLI, profile loading, DSP, importers, output I/O
generate-all.sh                 batch planning, preflight, sequential generation
requirements.txt               NumPy, SciPy, SoundFile runtime dependencies
profiles/
  speakers/                    frequency curves and estimated resonance
  cabinets/                    geometry, resonance, optional effects
  mics/                        frequency curves, polar patterns, proximity
  eq/                          shelf parameters
  speaker-cabinets.json         batch speaker-to-cabinet mapping
  coloration-irs/              convolution WAVs
tests/test_ir_simulator.py      unittest DSP, CLI, persistence, and batch tests
docs/                          independent developer reference
```

`ROOT` is the resolved directory containing `ir_simulator.py`, and `PROFILES`
is `ROOT / "profiles"`. The batch wrapper resolves its own directory similarly.
Neither script needs the process working directory to be the project root.
Explicit relative file paths, however, refer to the caller's working directory.

## Code map

All Python functions currently live in [ir_simulator.py](../ir_simulator.py).
Search by function name rather than relying on historical line numbers.

| Function | Responsibility |
| --- | --- |
| `main` | argparse commands, precedence, recipe construction, dispatch |
| `load_profile` | JSON path or built-in stem lookup, profile type check |
| `number`, `positive`, `validate_curve` | numeric and response-curve validation |
| `curve_response` | logarithmic interpolation, extrapolation, 1 kHz reference |
| `minimum_phase` | real-cepstrum minimum-phase reconstruction |
| `high_shelf_response`, `peaking_filter` | RBJ-style shelf magnitude and peaking biquad |
| `enclosure_transfers` | optional internal rectangular-cavity interaction |
| `load_coloration_ir`, `prepare_coloration_ir` | embed, hash-check, decode, resample, normalize coloration WAV |
| `render` | recipe validation and full signal chain, returns floating samples |
| `align_mics`, `normalize` | bounded cross-correlation alignment and -3 dBFS peak normalization |
| `check_output_paths` | collision and non-regular-file rejection |
| `write_new_output`, `write_output` | validated PCM WAV and recipe persistence, replacement/recovery |
| `import_speaker` | CSV-to-speaker JSON conversion |
| `generator_info` | script SHA-256 and Python/library version metadata |

These are internal functions, not a separately versioned public library API.
Tests import the script using `importlib.util`; invoking it as a CLI runs
`main()` under the `__name__ == "__main__"` guard.

## Generation path

1. Load the selected speaker, cabinet, microphone(s), and EQ profiles.
2. Resolve EQ and resonance overrides, mic positions, and coupling choice.
3. If coloration convolution is active, read the WAV and embed its bytes and
   SHA-256 in the recipe.
4. Build a version-1 recipe containing the actual profiles and effective settings.
5. Pass that recipe to `render`.
6. Validate and write a mono PCM-24 WAV and adjacent JSON recipe.

The CLI chooses `fft_size = max(32768, next_power_of_two(2 * length))`.
Rendering requires integer sample rate, length, and FFT size; rate >= 8000 Hz,
length >= 256, and an even FFT size >= twice the output length.
Individual effects impose stricter Nyquist or delay limits.

## Signal chain

### Shared frequency-domain preparation

- Construct the linear FFT frequency grid. Curves interpolate in log frequency.
- Speaker curves are referenced to 1 kHz and extrapolated at +24 dB/decade below
  the chart and -24 dB/decade above it. Microphone slopes are +12 and -18.
- Model cabinet resonance as a Gaussian in log2 frequency, with peak gain equal
  to `base_resonance_db + bass_boost_db`.
- Add the optional open-back low-frequency attenuation, the fixed primary
  cap-edge approximation, shelf EQ, and microphone proximity response.
- When requested, add the legacy cabinet coloration curve in dB. Outside its
  sampled range this residual contributes zero.

### Per microphone

1. Compute each speaker's distance from the mic using cabinet effective depth
   plus per-speaker depth offset. The first speaker must be the nearest.
2. Calculate delays relative to that first speaker using 343 m/s sound speed.
3. Add the microphone's frequency curve and proximity estimate to the shared
   magnitude terms. Smooth by a one-bin Gaussian on the FFT grid.
4. Reconstruct the minimum-phase base response via the real cepstrum.
5. Sum individual speaker contributions, incorporating distance gain,
   simplified mic polar weighting, secondary-speaker attenuation, estimated
   off-axis filtering and tilt, and propagation phase. The primary speaker uses
   the cap-edge reference instead of additional off-axis filtering.
6. If enabled, multiply each source contribution by its enclosure transfer.
7. Transform to the time domain, truncate, and apply a 256-sample cosine-squared
   end taper.
8. Add low-pass-filtered, delayed early reflections if configured; taper their
   tail as well.
9. Apply the optional cabinet midrange peaking biquad.
10. Convolve with the coloration WAV if active, truncate/taper the wet tail,
    and linearly blend dry and wet samples.
11. Peak-normalize the individual microphone result to -3 dBFS.

### Mixing

With `--align-mics`, cross-correlate each later mic against the first within a
1 ms search window. Delay earlier arrivals without wraparound; reject a peak
at the search boundary. This operates at whole-sample precision and does not
eliminate frequency-dependent phase differences.

Average the individual results equally, then peak-normalize again to -3 dBFS.
This is not a calibrated acoustic SPL or electrical sensitivity simulation.
Mic sensitivity differences have no retained absolute-level meaning.

## Coloration system

| System | Storage | Operation | Phase |
| --- | --- | --- | --- |
| `coloration_ir` | embedded base64 WAV, hash, and mix percent | time-domain convolution with linear dry/wet blend | retains WAV phase/timing plus simulated phase |

## Recipe contract and compatibility

The adjacent `name.wav.json` is self-contained for rendering, with keys:

- `version`: currently `1`; unknown versions are rejected.
- `description`: identifies a simulated, not measured, IR.
- `generator`: Python/library versions and script SHA-256.
- `speaker`, `cabinet`, `mics`, `eq`: actual loaded profiles, not just filenames.
- `settings`: effective resonance, boost, sample rate, length, and FFT size;
  optionally mic positions, alignment, and enclosure coupling.
- Optional `coloration_ir`.

`render` uses the embedded values, not today's profile defaults or compatibility
mapping. It warns if `generator_info()` differs, but does not automatically
change the saved metadata or upgrade the recipe.

Preserve legacy absence behavior when extending this format:

| Missing fields | Historical rendering behavior |
| --- | --- |
| Fizz shelf triplet | no fizz shelf |
| `secondary_speaker_attenuation_db` | zero extra attenuation |
| Per-speaker depth/tilt arrays | zeros |
| `settings.mic_positions_m` | cabinet mic position for every mic |
| `settings.align_mics` | false |
| `settings.enclosure_coupling` | false, even if the embedded cabinet has a model |
| `include_second_depth_mode` | seven rather than eight cavity modes |
| Reflection, midrange EQ, or coloration objects | corresponding effect off |

Adding a profile field is an audible change to new generations, not an
instruction to rewrite existing recipes or WAVs.

## Output safety and limitations

Without overwrite, output creation uses exclusive file opens. Existing WAVs or
recipes cause failure. With overwrite, symlinks and non-regular destinations
are rejected, and replacement files are first written and read back in a
temporary sibling directory. WAV validation checks rate, shape, subtype,
finite samples, and quantization error <= `2 / 2**23`.

The writer replaces the WAV then the recipe. If recipe replacement fails it
attempts to restore the prior WAV; failed recovery preserves backup files and
reports their location. This is not a filesystem transaction across two files,
nor a guarantee against process termination or concurrent writers. Do not have
multiple processes target the same pair.

The batch script checks all planned output paths before creating the directory,
then executes Python sequentially and stops at the first failure. Earlier
successful pairs remain; there is no batch-wide rollback or resume command.
The dry run validates planning and collisions, not the full acoustic
configuration of every profile.
