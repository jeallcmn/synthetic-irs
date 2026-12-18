# Profiles and batch configuration

## Shared conventions

Profiles are UTF-8 JSON objects. The filename stem is the CLI's built-in name:
`profiles/mics/mic-7.json` becomes `--mic mic-7`. The `name` field is a human-readable
label. The `type` field must match the directory category exactly:
`speakers`, `cabinets`, `mics`, or `eq`.

Commands accept either a built-in stem or a JSON path. An existing relative
file takes precedence over built-in lookup. Use explicit paths for experiments.
Do not pass `.json` when intending a built-in name rather than a local file.

Keep IDs and filenames simple: lowercase letters, digits, and hyphens are the
existing convention. Batch cabinet IDs must match
`[A-Za-z0-9][A-Za-z0-9._-]*` and refer to built-in cabinet files.

Unknown descriptive fields are generally retained in recipes, but there is no
standalone JSON Schema validator. Most numeric validation happens at render time.

### Frequency curves

`response` is an array of at least two `[frequency_hz, db]` pairs. Frequencies
must be positive and strictly increasing; all numbers must be finite.
Response magnitudes are referenced to 1 kHz by the renderer. Absolute SPL,
microphone sensitivity, and amplifier gain are not preserved.

Use the full available curve and identify missing/chart-clipped areas. Do not
claim the interpolated points reproduce measured phase or fine resonances.

## Speakers

```json
{
  "type": "speakers",
  "id": "example-speaker",
  "name": "Example speaker (estimated)",
  "resonance_hz": 95,
  "response": [[50, -8], [100, -2], [1000, 0], [5000, 2], [10000, -10]]
}
```

`resonance_hz` is an optional positive estimate, not necessarily a measured
cabinet resonance. The optional `id` is used by cabinet-specific speaker
overrides. Keep it equal to the filename stem. The CSV importer does not
currently add `id`; add it manually if per-speaker overrides are needed.

Resonance precedence during `generate`:

1. CLI `--resonance-hz`.
2. Cabinet `resonance_by_speaker_hz[speaker.id]`.
3. Cabinet `resonance_hz`.
4. Speaker `resonance_hz`.

If none is available, rendering fails. Do not silently substitute a nominal
resonance.

### Adding a speaker

1. Obtain a response curve.
2. Supply CSV with the exact header `frequency_hz,db`:

   ```sh
   python ir_simulator.py import-speaker \
     --csv response.csv --name "Example speaker" \
     --resonance-hz 95 --output profiles/speakers/example-speaker.json
   ```

3. Add `id` if needed. Review point ordering and chart coverage.
4. Add its filename stem to the batch mapping with only suitable cabinets.
5. Generate one representative IR and review the embedded recipe.
6. Add a focused test if introducing a new interpretation or behavior.

The importer does not trace chart images and does not overwrite existing files.

## Microphones

```json
{
  "type": "mics",
  "name": "Example microphone",
  "pattern": "cardioid",
  "proximity_db": 2,
  "response": [[50, -5], [1000, 0], [5000, 1], [20000, -12]]
}
```

- `pattern`: exactly `cardioid`, `figure-eight`, or `omni`.
- `proximity_db`: finite gain applied as `gain / (1 + (f / 180)**2)`.
  This is a fixed estimate, not a measurement recalculated with mic distance.
- `response`: a curve, or `null` for no microphone frequency EQ.

The `none` profile is omni with no mic EQ or proximity gain; cabinet geometry,
cap-edge EQ, and other cabinet effects still apply.

To add a mic, save JSON under `profiles/mics/`, then test `list mics` and
`generate --mic NAME`. Batch generation discovers it automatically as an
individual mic, except for `none`; new mixed-mic combinations require changes
to `generate-all.sh`. The two existing mix IDs are reserved and must not also
be microphone profile filenames.

When a chart includes several switch settings or variants, record exactly
which curve was used. The existing Mic 7 solid curve and Mic 421 individual sweep
have unidentified switch settings; do not relabel them without new evidence.

## Cabinets

A minimal cabinet can be modeled without a coloration recording:

```json
{
  "type": "cabinets",
  "name": "Example open 1x12 (estimated)",
  "speaker_centers_m": [[0, 0]],
  "mic_position_m": [0.04, 0],
  "effective_depth_m": 0.13,
  "base_resonance_db": 1.8,
  "resonance_width_octaves": 0.45,
  "open_back_corner_hz": 0,
  "default_eq": "flat"
}
```

Required fields, in addition to `type` and `name`:

| Field | Meaning and constraints |
| --- | --- |
| `speaker_centers_m` | non-empty array of finite `[x, y]` baffle coordinates in meters |
| `mic_position_m` | finite `[x, y]` in the same coordinate system |
| `effective_depth_m` | positive acoustic depth; not a physical grille measurement |
| `base_resonance_db` | finite peak gain, combined with the CLI bass boost |
| `resonance_width_octaves` | positive width parameter of the log-frequency Gaussian |
| `open_back_corner_hz` | nonnegative; zero bypasses the estimated low-frequency loss |
| `default_eq` | EQ profile name or path used during generation |

The first speaker must be nearest to every selected mic after depth offsets.
Order all per-speaker arrays consistently. Positive y represents upward baffle
position; positive tilt points upward.

Optional controls:

| Field | Default / constraints |
| --- | --- |
| `resonance_hz` | fallback described above; positive |
| `resonance_by_speaker_hz` | map of speaker `id` to resonance override |
| `p12q_default_eq` | special EQ selection for `id == "p12q"` when `--eq` is absent |
| `secondary_speaker_attenuation_db` | 0 by absence; allowed range 0-120 dB; additional loss on speakers after the first |
| `speaker_depth_offsets_m` | zeros; one finite value per speaker, effective depth + offset must stay positive |
| `speaker_tilt_degrees` | zeros; one finite value per speaker, strictly between -90 and +90 |
| `default_enclosure_coupling` | false; boolean; generation default only |
| `coloration_ir` | absent means no default recording; see below |
| `midrange_eq`, `early_reflections`, `enclosure_coupling` | absent means effect unavailable/off |

### Optional effect objects

```json
{
  "coloration_ir": {"name": "open-212", "mix_percent": 50},
  "midrange_eq": {"frequency_hz": 400, "gain_db": 6, "q": 1},
  "early_reflections": {
    "lowpass_hz": 6000,
    "taps": [
      {"delay_ms": 0.8, "gain_db": -7, "polarity": -1},
      {"delay_ms": 1.5, "gain_db": -7, "polarity": -1},
      {"delay_ms": 2.85, "gain_db": -9, "polarity": -1}
    ]
  }
}
```

These are illustrative optional fields, not current defaults:

- Coloration `name` selects `profiles/coloration-irs/NAME.wav` or an explicit WAV path.
  CLI options can replace, bypass, or change the 0-100 percent dry/wet blend.
- Midrange EQ frequency must be positive and below Nyquist, Q positive, and
  gain between -60 and +60 dB. It is independent of the selected shelf profile.
- Reflections require a positive low-pass cutoff below Nyquist and a non-empty
  tap list. Gain is -120 to +12 dB; polarity exactly 1 or -1. Delays must be
  positive, round to at least one sample, and be shorter than the output IR.

The internal enclosure model uses this shape:

```json
{
  "enclosure_coupling": {
    "interior_dimensions_m": [0.73, 0.72, 0.285],
    "speaker_origin_m": [0.19, 0.185],
    "mode_q": 6,
    "strength_per_speaker": 0.25,
    "include_second_depth_mode": true
  }
}
```

Dimensions are positive width, height, and depth. `speaker_origin_m` offsets
the baffle centers into the cavity's width/height coordinates; all resulting
positions must lie inside it. Q is 0.5-30 and strength 0-0.25. The optional
second-depth-mode flag defaults to false. Merely providing the object does
not enable coupling: use the CLI flag or the cabinet's default boolean.

## Shelf EQ

EQ profiles require `low_shelf_hz`, `low_shelf_db`, `high_shelf_hz`,
`high_shelf_db`, plus `type: "eq"` and `name`. Frequencies must be positive;
gains finite. The approximate low/high shelf contributions are:

```text
low_gain / (1 + (f / low_hz)^2)
high_gain * (f / high_hz)^2 / (1 + (f / high_hz)^2)
```

`fizz_shelf_hz`, `fizz_shelf_db`, and `fizz_shelf_q` are an optional
all-or-none triplet. Frequency/Q must be positive; a nonzero gain requires
the shelf frequency below Nyquist. A zero gain bypasses that frequency check.
The README lists current gains; human-readable profile names can be historical.

## Batch mapping

[speaker-cabinets.json](../profiles/speaker-cabinets.json) contains:

```json
{
  "speaker_cabinets": {
    "c8r": ["open-1x8"],
    "p10q": ["open-1x10", "open-4x10"]
  }
}
```

This abbreviated example is not a complete replacement for the shipped file.
Every speaker file discovered under `profiles/speakers/` needs a non-empty
list, with no duplicate cabinets. Missing/invalid mappings or missing cabinet
files stop the batch before generation. Extra speaker keys are ignored.
The mapping describes explicit choices, not automatic size inference.

`--cabinet-config PATH` replaces the whole mapping; it is not an overlay and
cannot omit speakers to select a subset. The Python single-generation CLI
does not consult this mapping and permits explicit experimental combinations.

Batch filenames are `SPEAKER--CABINET--MIC.wav`, with `.json` appended for the
recipe. Available individual mics plus the two predefined mixes are used for
each mapped pair. Always dry-run after changing the mapping.

## Coloration assets

Convolution WAVs must be mono, finite, non-silent, non-empty, at least 8 kHz,
and no longer than 10 seconds. Their 1 kHz response must be large enough for
