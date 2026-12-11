#!/usr/bin/env bash
set -euo pipefail

exec "$BASH" "$(dirname "${BASH_SOURCE[0]}")/run-model.sh" --compare "$@"
