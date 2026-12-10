"""Safe-stop controls: a kill switch and a failure budget (circuit breaker).

Bounded retries, fallback and rollback live in the engine's attempt loop (engine.py). This module
holds the controls that halt a whole run.
"""

from __future__ import annotations

import signal
import threading
from pathlib import Path


class KillSwitch:
    """A run stops at the next safe point when any of these holds:
      * `<runs_root>/STOP` exists (stops every run), or `<run_dir>/STOP` exists (`orch stop`), or
      * the process received SIGINT (Ctrl+C).
    "Safe point" means between stage attempts. The workspace is always left at a committed
    snapshot, never a half-applied change.
    """

    def __init__(self, runs_root: Path, run_dir: Path) -> None:
        self.paths = (runs_root / "STOP", run_dir / "STOP")
        self._flag = threading.Event()
        self.reason = ""

    def install_signal_handler(self) -> None:
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, lambda *_: self.trigger("SIGINT received"))

    def trigger(self, reason: str) -> None:
        self.reason = reason
        self._flag.set()

    def triggered(self) -> bool:
        if self._flag.is_set():
            return True
        for p in self.paths:
            if p.exists():
                self.reason = f"stop file present: {p.name} in {p.parent.name}"
                return True
        return False

    def clear(self) -> None:
        self._flag.clear()
        for p in self.paths[1:]:  # never clear the global stop file automatically
            p.unlink(missing_ok=True)


class FailureBudget:
    """Circuit breaker: too many failed attempts in one run means something is systemically wrong.
    Stop and hand the run to a human rather than keep spending."""

    def __init__(self, max_failures: int) -> None:
        self.max_failures = max_failures
        self.failures = 0

    def record(self) -> bool:
        """Record one failure. Returns True when the budget is exhausted."""
        self.failures += 1
        return self.failures >= self.max_failures
