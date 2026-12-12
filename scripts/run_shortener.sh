#!/usr/bin/env bash
# Start the URL shortener service.
#
# Usage:   scripts/run_shortener.sh [port]        (default port 8000)
# Result:  http://localhost:<port>        web page: shorten a URL
#          http://localhost:<port>/docs   API docs
#
# Activates the project's .venv (Windows or Linux/macOS layout). Short links are built from
# BASE_URL, which this script points at the chosen port unless you have already set it.
# Data is kept in ./shortener.db unless DATABASE_URL is set.
set -euo pipefail

PORT="${1:-8000}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [ -f .venv/Scripts/activate ]; then
  # shellcheck disable=SC1091
  source .venv/Scripts/activate      # Windows (Git Bash / Cygwin)
elif [ -f .venv/bin/activate ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate          # Linux / macOS
else
  echo "No .venv found. Create it first:" >&2
  echo "  python -m venv .venv && pip install -r requirements-dev.txt" >&2
  exit 1
fi

export BASE_URL="${BASE_URL:-http://localhost:${PORT}}"

echo "URL shortener: http://localhost:${PORT}  (Ctrl+C to stop)"
exec python -m uvicorn shortener.app:app --reload --port "${PORT}"
