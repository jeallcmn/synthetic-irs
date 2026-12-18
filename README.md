# Synthetic IRs

A standalone, data-driven guitar cabinet impulse-response simulator. This project
was extracted from the GSP1101 emulator's development tools; it does not require
the emulator, JUCE, firmware, CMake, or any files outside this directory.

## Documentation

- [This guide](#setup): setup, CLI usage, batch generation, and acoustic models.
- [Architecture](docs/ARCHITECTURE.md): code map, signal chain, recipes, and output safety.
- [Profiles and configuration](docs/PROFILES.md): JSON fields, units, defaults,
  compatibility mapping, and extension workflows.
- [Development](docs/DEVELOPMENT.md): tests, reproducibility, troubleshooting,
  migration notes, and known baseline failures.

The scripts and profiles were moved without changing their bytes or sound
settings. Some older tests and descriptive profile names no longer agree with
the tuned defaults; see the development guide before treating the test suite as
a clean baseline.

This tool combines a speaker frequency response, cabinet geometry, microphone
response and EQ into a **simulated**, not measured, cabinet impulse response.
The cabinet, off-axis, proximity, polar-pattern and phase models are estimates;
the result cannot recover the actual acoustic phase, room, microphone position,
or cabinet response from a speaker SPL chart.

The `mic-421` microphone profile approximates the supplied individual
Mic 421 U-5 frequency sweep. Its bass roll-off switch setting is not identified;
the cardioid pattern and proximity effect are simplified estimates.
The `mic-7` profile approximates the solid curve in 's published response
chart. The chart does not identify the switch setting for either curve, so this
is not a switch-specific response.

## Setup

Python 3.9 or later is required by the source syntax. The extraction was tested
on Python 3.14; older runtimes have not been independently certified here. The
batch script uses Bash associative arrays (use Bash 4.4 or newer, not `sh` or
macOS's bundled Bash 3.2). Set up an isolated Python environment:

```sh
cd ~/work/sythentic-irs
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

The dependencies are NumPy, SciPy, and SoundFile. SoundFile also needs
libsndfile, normally included in its platform wheels. No network access is
needed at runtime after installing dependencies.

Commands below assume this project's root as the working directory. Profile
and coloration lookup are relative to the script, so an absolute script path
also works from another working directory. User-supplied input and output paths
are relative to the caller's working directory. Create output parent directories
before using the Python CLI; the batch script creates its output directory.

```sh
python ir_simulator.py list speakers
python ir_simulator.py list cabinets
python ir_simulator.py list mics
python ir_simulator.py list eq
python ir_simulator.py --help
python ir_simulator.py generate --help
```

## Generate and reproduce

For a DV-77 in the estimated 4x12OS oversized closed cabinet, using a 50/50 mix of
the Mic 57 and Mic 121:

```sh
python ir_simulator.py generate \
  --speaker dv77 --cabinet 4x12os \
  --mic mic-57 --mic mic-121 --output dv77-mix.wav
```

Each microphone IR is independently peak-normalized before the equal mix; the
mix is normalized again. Use one `--mic` for a single mic, or `--mic none` for
an estimated omnidirectional capture with no mic EQ or proximity effect.
To position a selected mic independently, add `--mic-position-m mic-57 0.0527 0`
(coordinates in meters). Add `--align-mics` to time-align mixed captures by
cross-correlation within 1 ms, at whole-sample precision. This reduces timing
misalignment, but does not remove frequency-dependent phase differences.
The 4x12A and 4x12OS profiles leave experimental enclosure coupling off
by default; add `--enclosure-coupling` to enable the synthetic standing waves.
The output is mono, 48 kHz, 24-bit PCM, 4096 samples by default. `--sample-rate`
and `--length` change the format. Existing files are not overwritten unless
`--overwrite` is supplied.

Every WAV has an adjacent `.wav.json` recipe containing the actual response
points, cabinet and EQ settings, simulation parameters, and generator/dependency
versions. Re-run a recipe without relying on the
original profile files:

```sh
python ir_simulator.py render \
  --recipe dv77-mix.wav.json --output dv77-copy.wav
```

The tool warns if the generator or dependency versions differ. For strict
repeatability, retain the recipe, this version of the script, and the recorded
Python and library versions. Both `generate` and `render` accept `--overwrite`
to replace an existing WAV and its recipe. Symlinks and other non-regular output
files are rejected, and replacement occurs only after the new output is validated.

## Generate all compatible combinations

```sh
bash generate-all.sh --dry-run output
bash generate-all.sh output
bash generate-all.sh --overwrite output
bash generate-all.sh --cabinet-config /path/to/speaker-cabinets.json output
```

The batch generates each speaker with each explicitly configured cabinet and each individual microphone profile
except `none`. It also generates 50/50 Mic 57/Mic 421 and Mic 57/Mic 121 mixes.
Each individual IR is peak-normalized before mixing, and the mix is normalized
again. All microphones currently use their cabinet profile positions. The
5.27 cm Mic 57 override is commented out in the script. Mixes are time-aligned
before mixing. The batch retains the cabinet EQ and resonance defaults and
saves a recipe beside every WAV. Existing recipes retain their saved settings
when rendered, but batch `--overwrite` regenerates from the current profiles.

The batch help still advertises `--low-shelf-db` and
`--no-enclosure-coupling`, but the current argument parser rejects both.
Use individual `ir_simulator.py generate` commands for these overrides. This
inherited discrepancy is recorded rather than changing the batch's behavior
during extraction.

The dry run lists the outputs without creating files. The
script checks the entire batch for existing WAVs or recipes before starting,
then stops on any generation error. Select a different output directory to run
the whole batch again, or pass `--overwrite` to replace existing generated WAVs
and recipes. Overwrite rejects symlinks and other non-regular files. Each new
IR is generated and validated before replacing its previous output; a batch
failure can leave earlier pairs updated. Other files are left untouched.

Cabinet compatibility is read from
[profiles/speaker-cabinets.json](profiles/speaker-cabinets.json), which maps each speaker
profile ID to its compatible cabinet profile IDs. Add a mapping when adding a
speaker profile; a speaker without a mapping causes an error. Use
`--cabinet-config` to load a different mapping file. Set `PYTHON` to the Python
executable for the environment containing the dependencies if `python3` is not
appropriate.

## EQ and resonance

Current defaults include an additional 3 dB resonance boost. 4x12OS uses
105 Hz with a 3.8 dB base resonance (6.8 dB total). Closed 1x12, closed 2x12,
and 4x12A override the speaker's resonance at 100, 115, and 120 Hz
respectively. Open-back cabinets currently use the speaker's estimate.
Override with `--resonance-hz 100` and/or `--bass-boost-db 0`.

The current EQ gains are:

| Profile | Low shelf | 2 kHz high shelf | 10 kHz fizz shelf |
| --- | --- | --- | --- |
| `flat` | 0 dB | 0 dB | 0 dB |
| `open-back` | 0 dB | 0 dB | 0 dB |
| `treble-cut` | 0 dB | -3 dB | -16 dB |
| `both-shelves` | +3 dB at 500 Hz | 0 dB | -8 dB |
| `bass-boost` | +6 dB at 500 Hz | 0 dB | -8 dB |

Closed 1x12, both 4x12s, and open 4x10 select `treble-cut`; closed 2x12
selects `flat`; the remaining open cabinets select `open-back`. The 10 kHz
shelf uses an RBJ biquad magnitude response with Q 0.707 and is halfway
to its specified gain at 10 kHz. The other shelves use smooth magnitude
approximations, not the same biquad implementation.

Choose `--eq flat`, `--eq treble-cut`, or `--eq both-shelves`. Override
the respective gains with `--low-shelf-db`, `--high-shelf-db`, and
`--fizz-cut-db`; use `--eq flat` for no shelf EQ (other model coloration
remains). An active 10 kHz filter requires a sample rate above 20 kHz.

### Cabinet coloration IRs

Each cabinet uses its corresponding recorded, approximately speaker- and
Mic 57-corrected coloration IR at 50% wet by default:

| Cabinet | Coloration IR |
| --- | --- |
| Closed 1x12 | `closed-112` |
| Closed 2x12 | `closed-212` |
| 4x12A slant | `4x12a` |
| 4x12OS oversized | `4x12os` |
| Open 1x8 | `open-108` |
| Open 1x10 | `open-110` |
| Open 1x12 | `open-112` |
| Open 1x15 | `open-115` |
| Open 2x12 | `open-212` |
| Open 4x10 | `open-410` |

Each generated microphone IR is convolved with the cabinet's coloration
recording, then linearly mixed with its dry version at 50% wet. The coloration IR is normalized to unity
magnitude at 1 kHz, retains its phase and timing, and is resampled to the
requested output rate. The output remains the requested IR length; the wet
tail is tapered at the end. This is a dry/wet blend, not a dB EQ blend.

Change `"coloration_ir": {"name": "4x12a", "mix_percent": 50}` in the
cabinet JSON to use a different WAV from `profiles/coloration-irs/` or change the
default level. Alternatively, use `--coloration-ir 4x12a` (or a WAV path)
and `--coloration-ir-mix 75` on `generate`; use `--no-coloration-ir` to
disable the cabinet default. New WAVs can be added to `profiles/coloration-irs/` for
use by name. The WAV bytes, hash and mix are embedded in generated recipes,
so existing recipes without this setting remain unchanged and new recipes
do not depend on the source WAV remaining available.

The source correction is approximate and capped; mic placement, proximity,
speaker and room effects remain. This recording is not isolated cabinet
resonance, and adding it to the simulated cabinet can double-count effects.
The open 1x15 correction uses an 8-ohm speaker curve and assumes Mic 57.

Earlier open 1x10 and 4x10 experiments applied a +6 dB, Q 1 peaking EQ
at 400 Hz; the current profiles no longer enable it. When configured, this
correction is applied to each microphone IR before normalization and mixing. Custom
cabinet profiles can set `midrange_eq` with `frequency_hz`, `gain_db` and
`q`; the frequency must be below Nyquist and the gain between -60 and +60 dB.
Recipes without this field retain their original sound.

The earlier Blue and G-65 open-back IRs were created without shelf EQ;
use `--eq flat --fizz-cut-db 0` for that EQ choice. Several IRs were subsequently
modified by filtering the saved WAVs to remove the bass shelf. Generating them
with treble-only EQ and `--fizz-cut-db 0` applies the same *intended* EQ, but will not
necessarily reproduce those post-processed files sample-for-sample.
Older saved recipes without fizz-shelf fields retain their original EQ on
re-render; existing WAVs are not changed.

## Add a speaker

Digitize or otherwise obtain the speaker's frequency response as a UTF-8 CSV:

```csv
frequency_hz,db
50,80
100,92
1000,100
10000,84
```

Use the full curve when available, not only a few example points. Frequencies
must be positive and strictly increasing; levels must be finite dB values.
The curve is normalized at 1 kHz, so absolute SPL is not required. Record the
chart URL and, if known, a suitable estimated resonance:

```sh
python ir_simulator.py import-speaker \
  --csv speaker.csv --name "My speaker" \
  --resonance-hz 95 --output my-speaker.json

python ir_simulator.py generate \
  --speaker my-speaker.json --cabinet open-2x12 --mic mic-57 \
  --output my-speaker-open-2x12.wav
```

The importer does not automatically trace arbitrary chart images. If resonance
is missing from both the speaker and cabinet profile, provide `--resonance-hz`
when generating. Profiles can also be created or edited as JSON; `--speaker`,
`--cabinet`, `--mic`, and `--eq` accept either a built-in name or a JSON path.
Existing profiles in `profiles/` show the schema. A custom cabinet's first
speaker center must be the one nearest its microphone position.

The existing speaker and microphone response points are approximations, not
measured IRs.
The P12N profile uses the published 8-ohm frequency response and a 90 Hz
free-air resonance; cabinet settings can override the resonance.
The P12R profile likewise uses the 8-ohm response and an 80 Hz free-air
resonance.
The P15N-NB profile uses the 8-ohm response and a 77.9 Hz free-air resonance.
Its batch mappings use open 12-inch cabinet models as approximations; they do
not represent physically compatible 15-inch cabinets.
The H Anniversary profile approximates the supplied 8-ohm SPL
chart and uses its published 85 Hz free-air resonance as a cabinet simulation
estimate unless the cabinet specifies its own resonance.
The Swamp Thang profile approximates the manufacturer's 8-ohm SPL
chart; its published 97 Hz free-air resonance is used as a cabinet simulation
estimate unless the cabinet specifies its own resonance.
The Legend GB128 profile likewise approximates the 8-ohm SPL chart and uses
its published 86 Hz free-air resonance as an estimate; a high-frequency trough
is limited by the chart's 70 dB floor.

The `open-1x12` profile is a generic estimated open-back cabinet with one
speaker. Like `open-2x12`, its modeled open-back attenuation is currently
disabled (`open_back_corner_hz` is zero); the coloration recording still applies.
The `closed-2x12` profile is a generic horizontal sealed cabinet. The
`4x12a` profile approximates a 4x12A-style slant:
the mic is near a lower speaker, while the two upper speakers are set back and
tilted upward. Their 4 cm offsets, 12-degree tilt, spacing, and cabinet resonance
are assumptions, not measurements. Their current EQ defaults differ as listed above.
The 4x12OS mic position is 6.54 cm from the nearest cone center, one inch
farther toward the edge than its previous 4 cm position. This changes estimated
speaker distances, delays and directional contributions; the primary cone's
cap-edge EQ remains the same approximation.

## Model and tests

The renderer interpolates response points logarithmically, estimates
out-of-chart rolloff, applies cabinet resonance, open-back attenuation, cap-edge
and proximity estimates, and the chosen shelves. It derives minimum-phase
responses, sums delayed and directionally weighted speaker contributions,
truncates and tapers the IR, then normalizes to approximately -3 dBFS.
Cabinet geometry uses an effective acoustic depth rather than a physical
microphone-to-grille measurement. A generic proximity curve and simplified
polar patterns are assumptions, not mic measurements.
Optional `speaker_depth_offsets_m` and `speaker_tilt_degrees` arrays describe
each speaker in the same order as `speaker_centers_m`; positive tilt points
upward. Offsets affect source distances and delays, and tilt affects the
estimated speaker off-axis attenuation. The microphone remains aimed at the
first speaker, whose off-axis response is treated as the cap-edge reference.
The 4x12 and 2x12 profiles attenuate each secondary speaker by 12 dB, and the
open 4x10 by 18 dB, in addition to distance and directional effects. This
estimated adjustment reduces broad midrange cancellation; it does not reproduce
a measured cabinet's narrow resonances. Custom cabinets can set
`secondary_speaker_attenuation_db` from 0 to 120; recipes without it retain
their original unattenuated behavior. Existing WAVs are not changed.

### Early reflections

The renderer supports estimated early reflections; none of the current
cabinet profiles enable them. Earlier open-back experiments used three taps
based on a previous 4x12A experiment, but with shorter delays
(0.8, 1.5 and 2.85 ms) and stronger levels (-7, -7 and -9 dB). All three
are polarity-inverted and low-pass filtered at 6 kHz. This is an exploratory
coloration, not a measured reflection of those cabinets or their rooms;
it creates peaks and cancellations, and conversion to a 64-term warped
filter can alter or lose some of the effect.

Add a cabinet `early_reflections` object to set `lowpass_hz` and its
`taps`. Each tap has `delay_ms`, `gain_db` (relative to the direct signal,
from -120 to +12 dB), and `polarity` (1 or -1). Delays are rounded to whole
samples and must be at least one sample and shorter than the IR; the low-pass
cutoff must be below Nyquist. The second-order Butterworth filter applies only
to the reflections. They are added to each microphone IR before cabinet
midrange EQ, normalization, alignment and mixing. Remove the object to turn
the effect off. Recipes save the values, and older recipes without the object
retain their original sound; existing WAVs are not changed.

### Experimental 4x12 enclosure coupling

The 4x12A and 4x12OS profiles provide an optional
first-order internal acoustic model. It is off by default to avoid adding
synthetic midrange peaks on top of the capture-derived coloration:

```sh
python ir_simulator.py generate \
  --speaker h150 --cabinet 4x12a \
  --mic mic-121 --low-shelf-db 0 --enclosure-coupling \
  --output h150-4x12a-coupled.wav
```

This approximates a rectangular cavity with eight damped modes.
Each speaker excites these modes; their pressure modifies every speaker,
including the source, before the exterior signals are summed. It is a
single-interaction approximation, not a fully coupled physical simulation.
The estimated interior dimensions, speaker positions, Q of 6, and coupling
strength are assumptions, not measurements; the slanted 4x12A cabinet is
treated as rectangular. Its estimated interior dimensions are
0.73 x 0.72 x 0.285 m, giving depth modes near 602 and 1204 Hz. The estimated
4x12OS interior dimensions are 0.797 x 0.727 x 0.324 m, giving modes near 529 and
1059 Hz; these dimensions approximate the exterior dimensions minus assumed
wall and baffle thicknesses. Both modes use the same estimated Q and coupling
strength. For the /Mic 121 example above, the response near each mode is
roughly 6 dB higher than the uncoupled response, level-matched at 50 Hz. The
exact effect depends on the speaker, microphone, and geometry.
With the symmetric, equally driven speaker layout, the side-to-side modes
largely cancel in the modeled internal excitation.
The existing low-frequency cabinet resonance remains separate. These estimates
do not guarantee a match to a particular cabinet or capture.

Use `--no-enclosure-coupling` to turn the model off, or `--enclosure-coupling`
to explicitly request it. The recipe embeds its parameters and choice; older
recipes with no coupling setting remain uncoupled, retain their saved coupling
strength where applicable, and recipes without `include_second_depth_mode`
retain the original seven-mode model. Other cabinet defaults remain unchanged.
Explicitly requesting coupling without a cabinet model is an error. The exterior
secondary-speaker attenuation does not reduce their internal mode excitation.

Run the focused tests:

```sh
python -m unittest discover -s tests -v
```

See [Development](docs/DEVELOPMENT.md#known-baseline-failures) for the inherited
failure baseline and a passing focused smoke-test command.
