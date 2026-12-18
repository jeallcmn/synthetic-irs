# Independent development

## Working environment

Work from the standalone project root, not the emulator checkout:

```sh
cd ~/work/sythentic-irs
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python ir_simulator.py --help
bash -n generate-all.sh
```

There is currently no packaging metadata, installed console entry point,
formatter, type-checker configuration, test framework dependency beyond
`unittest`, or CI pipeline. Do not assume a parent repository supplies any.
Dependencies are intentionally carried over as unpinned requirements.
Installing them may select different numerical-library versions; save exact
versions with any reproducibility report. Do not treat "3.9+" source
compatibility as a tested runtime/dependency matrix.

The extraction environment was Linux, Python 3.14.9, NumPy 2.5.4, SciPy
1.18.1, SoundFile 0.14.0, libsndfile 1.2.2, and Bash 5.2.21.
These are observations, not newly imposed minimum versions.

## Tests

Full inherited suite:

```sh
python -m unittest discover -s tests -v
```

Small portability/profile/batch check:

```sh
python -m unittest discover -s tests -v \
  -k scripts_work_from_another_directory \
  -k mic-7_profile \
  -k batch_preview_and_collision_preflight \
  -k batch_overwrite_preserves_outputs_on_failure
```

Tests generate temporary audio and recipes, invoke the CLI in subprocesses,
and import the renderer directly for numerical comparisons. Batch tests
substitute `PYTHON` with a small shell wrapper to inspect commands without
rendering an entire batch. That wrapper must still run real Python for the
inline JSON configuration reader (`"$1" = "-"`).

Use a few focused cases for a DSP change: output shape/rate, a spectral or
time-domain property the change is intended to affect, and legacy-recipe
behavior if a new optional field is involved. Keep approximation tolerances
meaningful and compare the actual generated WAV, not only profile constants.

### Known baseline failures

Before any files were moved, the full suite ran 31 test methods and reported
8 failures and 9 subtest errors. The affected methods are listed below.
The extraction does not retune profiles, re-enable old effects, remove tests,
or mark them as expected failures to obtain a green result.

| Test method | Observed inherited mismatch |
| --- | --- |
| `test_10_inch_cabinet_midrange_and_geometry` | four subtests expect `midrange_eq`, absent from current 10-inch profiles |
| `test_open_cabinet_early_reflections` | five subtests expect `early_reflections`, absent from current open profiles |
| `test_batch_low_shelf_default_and_override` | generated commands no longer forward the low-shelf option; the parser also rejects the advertised low-shelf/coupling options and the Mic 57 position override is commented out |
| `test_fizz_shelf_and_legacy_recipes` | test selects the now-zero-gain `flat` profile but expects a -16 dB shelf |
| `test_legend_gb128_profile` | closed 1x12 now forces 100 Hz instead of the speaker's 86 Hz |
| `test_open_1x12` | current default EQ is `open-back`, not `treble-cut` |
| `test_profile_defaults_and_all_speakers` | closed 1x12 now uses 100 Hz rather than the earlier P12Q box estimate |
| `test_shelves_and_speaker_contributions` | observed shelf-relative response differs from the older expected response |
| `test_slant_geometry_and_closed_2x12` | current EQ low shelf is 0 dB instead of the expected +3 dB |
| `test_swamp_thang_profile` | closed 1x12 now forces 100 Hz instead of the speaker's 97 Hz |

The new portability test increases the method count by one after extraction.
Judge migration regressions by comparing affected test identities as well as
counts. These are known issues to resolve with explicit sound/UX decisions,
not evidence that moving the project requires changing acoustic defaults.
Do not promise a clean full suite until the mismatches have been resolved.

## Reproducibility and compatibility

For any comparison retain:

1. The input/output recipe, with embedded curves and coloration bytes.
2. The exact generator source: even a comment changes its SHA-256 metadata.
3. Python, NumPy, SciPy, SoundFile, and libsndfile versions.
4. WAV rate, length, and subtype; any post-processing performed afterward.

`generate` always uses current profiles. `render` uses the saved recipe and
warns if generator/library metadata differs; it does not enforce version
locking. Compare decoded samples for audio equality rather than JSON text or
WAV container bytes alone.

When adding an optional effect, keep its absence equivalent to the old behavior.
Do not change recipe version 1 incompatibly without designing a migration or
adding explicit rejection. Avoid mutating old saved recipes to reflect new
defaults; generate new outputs instead.

## Recommended change workflow

1. Read the relevant signal-chain stage in `render` and its existing tests.
2. Establish the baseline with a minimal CLI command or numerical test.
3. Keep profile tuning separate from algorithm changes.
4. Update the schema guide or CLI guide as appropriate.
5. Run related tests, shell syntax checks for batch edits, and a dry run for
   profile/mapping changes. Use the full suite for broad signal-chain changes,
   comparing against the known baseline rather than hiding failures.
6. Inspect a generated recipe and listen to level-matched results where an
   audible claim is involved. Mathematical success is not a realism guarantee.

Generated experiments belong in `output/` (ignored by Git) or a temporary
directory. Do not blanket-ignore WAVs: `profiles/coloration-irs/` contains required
source assets that must accompany the code.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Missing NumPy/SciPy/SoundFile | activate the intended venv and install `requirements.txt` there |
| libsndfile load/decode failure | confirm SoundFile's platform wheel or system libsndfile installation |
| Batch uses wrong interpreter | set `PYTHON=/absolute/path/to/.venv/bin/python` |
| Bash array errors | use modern Bash, not `sh` or macOS Bash 3.2 |
| Built-in profile not found | pass a stem without `.json`, or an explicit existing path |
| No cabinet mapping | add every discovered speaker stem to the selected complete config |
| Existing file rejection | choose a new output name/directory or deliberately use `--overwrite` |
| Output path does not exist | create the parent directory for Python CLI outputs |
| Nyquist error | raise rate or bypass/retune the active high-frequency effect |
| First-speaker error | reorder the centers and associated depth/tilt arrays consistently, or move the mic |
| Alignment search exceeded | review incompatible mic phase/delays; disable alignment to inspect the separate captures |
| Recipe version/dependency warning | retain the recorded runtime for strict reproduction; do not assume a recipe bug |
| Batch low-shelf/coupling option rejected | inherited parser limitation; use single-generation CLI overrides |
| Preserved recovery directory reported | inspect the named files before cleanup; output replacement recovery failed |

## Extraction boundary

