#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -x .venv/Scripts/python.exe ]]; then
    python=.venv/Scripts/python.exe
elif [[ -x .venv/bin/python ]]; then
    python=.venv/bin/python
else
    python=python3
fi

for arg in "$@"; do
    if [[ $arg == -h || $arg == --help ]]; then
        exec "$python" -m evals.launch "$@"
    fi
done

required_keys=$("$python" -m evals.launch --required-keys "$@")
if [[ -n $required_keys ]]; then
    IFS=' ' read -r -a key_names <<< "$required_keys"
    for key_name in "${key_names[@]}"; do
        if [[ ! -t 0 ]]; then
            printf 'Export %s before running without an interactive terminal.\n' "$key_name" >&2
            exit 2
        fi
        if ! IFS= read -rs -p "$key_name: " key_value || [[ -z $key_value ]]; then
            printf '\nA value for %s is required.\n' "$key_name" >&2
            exit 2
        fi
        printf '\n' >&2
        export "$key_name=$key_value"
        unset key_value
    done
fi

exec "$python" -m evals.launch "$@"
