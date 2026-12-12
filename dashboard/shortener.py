"""Start and find the URL shortener service so the dashboard can embed it.

The dashboard starts the shortener when it starts, unless one already answers on the configured
port, and stops it again on shutdown only if the dashboard started it. Set
`DASHBOARD_START_SHORTENER=0` to turn the automatic start off; the Shortener page then embeds
whatever is running on the port, if anything.
"""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from orchestrator.deploy import stop_pid
from orchestrator.procflags import NO_WINDOW
from orchestrator.runtime import runs_root

REPO_ROOT = Path(__file__).resolve().parents[1]


def port() -> int:
    """Return the port the shortener runs on.

    Returns:
        The value of `SHORTENER_PORT`, or 8000.
    """
    return int(os.environ.get("SHORTENER_PORT") or 8000)


def autostart_enabled() -> bool:
    """Report whether the dashboard should start the shortener itself.

    Returns:
        False when `DASHBOARD_START_SHORTENER` is `0`, `false` or `no`, otherwise True.
    """
    return os.environ.get("DASHBOARD_START_SHORTENER", "1").lower() not in {"0", "false", "no"}


def is_up(shortener_port: int | None = None) -> bool:
    """Check whether a shortener answers its liveness probe.

    Args:
        shortener_port: Port to check. Defaults to the configured port.

    Returns:
        True when `GET /healthz` on the loopback interface returns a 2xx status.
    """
    url = f"http://127.0.0.1:{shortener_port or port()}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=1.0) as resp:  # noqa: S310 - fixed http loopback URL
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError):
        return False


def start_if_needed() -> subprocess.Popen[bytes] | None:
    """Start the shortener unless one already answers on its port.

    The service runs from this repository with `BASE_URL` pointing at its port, and logs to
    `shortener.log` in the runs folder. It does not wait for the service to become ready.

    Returns:
        The process the dashboard started, or None when one was already running or the
        automatic start is turned off.
    """
    if not autostart_enabled() or is_up():
        return None
    env = {**os.environ, "BASE_URL": os.environ.get("BASE_URL", f"http://localhost:{port()}")}
    log_path = runs_root() / "shortener.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        return subprocess.Popen(  # noqa: S603 - fixed argv, the orchestrator's own interpreter
            [sys.executable, "-m", "uvicorn", "shortener.app:app", "--host", "127.0.0.1",
             "--port", str(port())],
            cwd=REPO_ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW)


def stop(proc: subprocess.Popen[bytes] | None) -> None:
    """Stop a shortener process the dashboard started.

    Args:
        proc: The process returned by `start_if_needed`. None means the dashboard did not start
            one, so nothing is stopped.
    """
    if proc is not None and proc.poll() is None:
        stop_pid(proc.pid)
