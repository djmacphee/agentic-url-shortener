#!/usr/bin/env bash
# Start the read-only orchestrator dashboard.
#
# Usage:   scripts/run_dashboard.sh [port]        (default port 8011)
# Result:  http://localhost:<port>
#
# Activates the project's .venv (Windows or Linux/macOS layout), and if there are no
# runs yet, runs the greenfield scenario once (replay mode, no API key needed) so the
# dashboard has something to show. The dashboard also starts the URL shortener (port 8000, or
# SHORTENER_PORT) if one is not already running, and embeds it on its Shortener page. Set
# DASHBOARD_START_SHORTENER=0 to turn that off.
set -euo pipefail

PORT="${1:-8011}"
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

if [ -z "$(ls -A .runs 2>/dev/null)" ]; then
  echo "No runs found in .runs/ - running the greenfield scenario first..."
  python -m orchestrator run greenfield
fi

echo "Dashboard: http://localhost:${PORT}  (Ctrl+C to stop; starts the shortener too)"
exec python -m uvicorn dashboard.app:app --port "${PORT}"
