#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf 'Usage: %s [--dry-run] [--overwrite] [--no-enclosure-coupling] [--low-shelf-db GAIN] [--cabinet-config FILE] OUTPUT_DIRECTORY\n' "${0##*/}"
}

dry_run=false
overwrite=false
no_enclosure_coupling=false
low_shelf_db=0
cabinet_config=
while [[ $# -gt 0 ]]; do
    case $1 in
        --help) usage; exit 0 ;;
        --cabinet-config)
            if [[ $# -lt 2 || -z $2 ]]; then
                printf 'A configuration file is required after --cabinet-config.\n' >&2
                exit 2
            fi
            cabinet_config=$2
            shift 2
            ;;
        --dry-run) dry_run=true; shift ;;
        --overwrite) overwrite=true; shift ;;
        --) shift; break ;;
        -*) usage >&2; exit 2 ;;
        *) break ;;
    esac
done
if [[ $# -ne 1 || -z $1 ]]; then
    usage >&2
    exit 2
fi

output_dir=$1
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python=${PYTHON:-python3}
if [[ -z $cabinet_config ]]; then
    cabinet_config=$script_dir/profiles/speaker-cabinets.json
fi
shopt -s nullglob

speakers=("$script_dir"/profiles/speakers/*.json)
mic_profiles=("$script_dir"/profiles/mics/*.json)
if (( ${#speakers[@]} == 0 || ${#mic_profiles[@]} == 0 )); then
    printf 'No speaker or microphone profiles found.\n' >&2
    exit 1
fi

speaker_ids=()
for profile in "${speakers[@]}"; do
    speaker=${profile##*/}
    speaker_ids+=("${speaker%.json}")
done
cabinet_mapping=$(
    "$python" - "$cabinet_config" "${speaker_ids[@]}" <<'PY'
import json
import re
import sys

path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as file:
        config = json.load(file)
except (OSError, json.JSONDecodeError) as error:
    raise SystemExit(f"Unable to read cabinet configuration {path}: {error}")

mapping = config.get("speaker_cabinets") if isinstance(config, dict) else None
if not isinstance(mapping, dict):
    raise SystemExit(f"{path}: expected an object named 'speaker_cabinets'")

identifier = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
for speaker in sys.argv[2:]:
    cabinets = mapping.get(speaker)
    if (not isinstance(cabinets, list) or not cabinets
            or any(not isinstance(cabinet, str) or not identifier.fullmatch(cabinet)
                   for cabinet in cabinets)
            or len(cabinets) != len(set(cabinets))):
        raise SystemExit(f"{path}: missing or invalid cabinet mapping for speaker {speaker}")
    for cabinet in cabinets:
        print(f"{speaker}\t{cabinet}")
PY
)
declare -A cabinets_by_speaker
while IFS=$'\t' read -r speaker cabinet; do
    if [[ -n ${cabinets_by_speaker[$speaker]+present} ]]; then
        cabinets_by_speaker[$speaker]+=" $cabinet"
    else
        cabinets_by_speaker[$speaker]=$cabinet
    fi
done <<< "$cabinet_mapping"

mics=()
for profile in "${mic_profiles[@]}"; do
    name=${profile##*/}
    name=${name%.json}
    [[ $name == none ]] || mics+=("$name")
done
if (( ${#mics[@]} == 0 )); then
    printf 'No microphone profiles found (excluding none).\n' >&2
    exit 1
fi
for name in mic-57 mic-421 mic-121; do
    if [[ ! -f $script_dir/profiles/mics/$name.json ]]; then
        printf 'Missing microphone profile needed for mixes: %s\n' "$name" >&2
        exit 1
    fi
done
for name in mic-57-mic-421-50-50 mic-57-mic-121-50-50; do
    if [[ -e $script_dir/profiles/mics/$name.json ]]; then
        printf 'Microphone profile name conflicts with mix: %s\n' "$name" >&2
        exit 1
    fi
    mics+=("$name")
done

outputs=()
speaker_names=()
cabinet_names=()
mic_names=()
second_mic_names=()
for profile in "${speakers[@]}"; do
    speaker=${profile##*/}
    speaker=${speaker%.json}
    if [[ -z ${cabinets_by_speaker[$speaker]+present} ]]; then
        printf 'No cabinet mapping configured for speaker %s in %s.\n' "$speaker" "$cabinet_config" >&2
        exit 1
    fi
    read -r -a cabinets <<< "${cabinets_by_speaker[$speaker]}"
    for cabinet in "${cabinets[@]}"; do
        if [[ ! -f $script_dir/profiles/cabinets/$cabinet.json ]]; then
            printf 'Missing cabinet profile: %s\n' "$cabinet" >&2
            exit 1
        fi
        for mic in "${mics[@]}"; do
            output=$output_dir/$speaker--$cabinet--$mic.wav
            for path in "$output" "$output.json"; do
                if [[ -e $path || -L $path ]]; then
                    if ! "$overwrite"; then
                        printf 'Refusing to overwrite %s or its recipe.\n' "$output" >&2
                        exit 1
                    fi
                    if [[ -L $path || ! -f $path ]]; then
                        printf 'Refusing to overwrite non-regular file: %s\n' "$path" >&2
                        exit 1
                    fi
                fi
            done
            outputs+=("$output")
            speaker_names+=("$speaker")
            cabinet_names+=("$cabinet")
            case $mic in
                mic-57-mic-421-50-50)
                    mic_names+=(mic-57)
                    second_mic_names+=(mic-421)
                    ;;
                mic-57-mic-121-50-50)
                    mic_names+=(mic-57)
                    second_mic_names+=(mic-121)
                    ;;
                *)
                    mic_names+=("$mic")
                    second_mic_names+=("")
                    ;;
            esac
        done
    done
done

if "$dry_run"; then
    printf '%s\n' "${outputs[@]}"
    printf 'Would generate %d simulated IRs and recipes.\n' "${#outputs[@]}"
    exit 0
fi

mkdir -p -- "$output_dir"
overwrite_args=()
if "$overwrite"; then
    overwrite_args=(--overwrite)
fi
coupling_args=()
if "$no_enclosure_coupling"; then
    coupling_args=(--no-enclosure-coupling)
fi
for ((i = 0; i < ${#outputs[@]}; i++)); do
    mic_args=(--mic "${mic_names[i]}")
    if [[ -n ${second_mic_names[i]} ]]; then
        mic_args+=(--mic "${second_mic_names[i]}" --align-mics)
    fi
    # if [[ ${mic_names[i]} == mic-57 ]]; then
    #     mic_args+=(--mic-position-m mic-57 0.0527 0)
    # fi
    "$python" "$script_dir/ir_simulator.py" generate \
        --speaker "${speaker_names[i]}" --cabinet "${cabinet_names[i]}" \
        "${mic_args[@]}" "${overwrite_args[@]}" "${coupling_args[@]}" \
        --output "${outputs[i]}"
done
printf 'Generated %d simulated IRs and recipes in %s\n' "${#outputs[@]}" "$output_dir"
