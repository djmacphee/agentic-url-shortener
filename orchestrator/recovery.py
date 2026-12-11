"""Safe-stop controls: a kill switch and a failure budget (circuit breaker).

Bounded retries, fallback and rollback live in the engine's attempt loop (engine.py). This module
holds the controls that halt a whole run.
"""

from __future__ import annotations

import signal
import threading
from pathlib import Path


class KillSwitch:
    """Kill switch that halts a run at the next safe point.

    A run stops when any of these holds:
      * `<runs_root>/STOP` exists (stops every run), or `<run_dir>/STOP` exists (`orch stop`), or
      * the process received SIGINT (Ctrl+C).
    "Safe point" means between stage attempts. The workspace is always left at a committed
    snapshot, never a half-applied change.

    Args:
        runs_root: Directory holding all runs. A STOP file here stops every run.
        run_dir: Directory of this run. A STOP file here stops only this run.

    Attributes:
        paths: The stop-file paths checked, global first.
        reason: Why the switch fired, empty until it does.
    """

    def __init__(self, runs_root: Path, run_dir: Path) -> None:
        self.paths = (runs_root / "STOP", run_dir / "STOP")
        self._flag = threading.Event()
        self.reason = ""

    def install_signal_handler(self) -> None:
        """Make SIGINT trigger the kill switch.

        Replaces the process-wide SIGINT handler. Does nothing when called outside the main thread.
        """
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, lambda *_: self.trigger("SIGINT received"))

    def trigger(self, reason: str) -> None:
        """Fire the kill switch.

        Args:
            reason: Why the run is being stopped.
        """
        self.reason = reason
        self._flag.set()

    def triggered(self) -> bool:
        """Report whether the run should stop.

        Checks the in-memory flag first, then the stop files. Sets `reason` when a file is found.

        Returns:
            True if the switch was triggered or a stop file exists.
        """
        if self._flag.is_set():
            return True
        for p in self.paths:
            if p.exists():
                self.reason = f"stop file present: {p.name} in {p.parent.name}"
                return True
        return False

    def clear(self) -> None:
        """Reset the switch so a stopped run can resume.

        Clears the in-memory flag and deletes this run's STOP file. The global STOP file under the
        runs root is never deleted.
        """
        self._flag.clear()
        for p in self.paths[1:]:  # never clear the global stop file automatically
            p.unlink(missing_ok=True)


class FailureBudget:
    """Circuit breaker on the number of failed attempts in a run.

    Too many failures means something is systemically wrong. Stop and hand the run to a human
    rather than keep spending.

    Args:
        max_failures: Number of failures that exhausts the budget.

    Attributes:
        max_failures: Number of failures that exhausts the budget.
        failures: Failures recorded so far.
    """

    def __init__(self, max_failures: int) -> None:
        self.max_failures = max_failures
        self.failures = 0

    def record(self) -> bool:
        """Record one failure.

        Returns:
            True when the budget is now exhausted.
        """
        self.failures += 1
        return self.failures >= self.max_failures
