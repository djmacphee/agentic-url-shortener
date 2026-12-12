"""Deterministic checks that run against the workspace (no AI model involved).

Subprocesses get a scrubbed environment: anything that looks like a credential is removed, so code
written by an agent cannot read the operator's API keys while its tests run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from orchestrator.procflags import NO_WINDOW

_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a deterministic check.

    Attributes:
        passed: Whether the check succeeded.
        summary: One-line description of the outcome.
        output: Detail such as compiler errors or test output.
    """
    passed: bool
    summary: str
    output: str = ""


def scrubbed_env(workspace: Path) -> dict[str, str]:
    """Build a subprocess environment without credentials.

    Drops every variable whose name contains KEY, TOKEN, SECRET, PASSWORD or CREDENTIAL, then
    points `PYTHONPATH` at the workspace and `DATABASE_URL` at in-memory SQLite.

    Args:
        workspace: Workspace directory to put on `PYTHONPATH`.

    Returns:
        The environment mapping.
    """
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    env["PYTHONPATH"] = str(workspace)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["DATABASE_URL"] = "sqlite://"
    return env


def compile_python(files: dict[str, str]) -> CheckResult:
    """Compile Python sources in memory to catch syntax errors.

    Args:
        files: Mapping of path to source. Non-`.py` paths are ignored.

    Returns:
        A passing result, or a failing one listing each error as `path:line: message`.
    """
    errors = []
    for path, source in files.items():
        if not path.endswith(".py"):
            continue
        try:
            compile(source, path, "exec")
        except SyntaxError as exc:
            errors.append(f"{path}:{exc.lineno}: {exc.msg}")
    if errors:
        return CheckResult(False, f"{len(errors)} file(s) failed to compile", "\n".join(errors))
    return CheckResult(True, "all Python files compile")


def run_pytest(workspace: Path, ini_file: Path, timeout_s: float = 240) -> CheckResult:
    """Run pytest on the workspace's `tests` directory in a subprocess.

    The subprocess uses a scrubbed environment and an isolated pytest configuration. A minimal
    `ini_file` is written if it does not exist.

    Args:
        workspace: Workspace directory containing `tests/`.
        ini_file: Pytest configuration file to use, kept outside the workspace.
        timeout_s: Seconds before the run is abandoned.

    Returns:
        The result, with the last 6000 characters of output. Fails if there is no `tests/`
        directory or the run times out.
    """
    if not (workspace / "tests").is_dir():
        return CheckResult(False, "no tests/ directory in workspace")
    ini_file.parent.mkdir(parents=True, exist_ok=True)
    if not ini_file.exists():
        ini_file.write_text("[pytest]\n", encoding="utf-8")
    cmd = [
        sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider",
        "-c", str(ini_file), "--rootdir", str(workspace), "--confcutdir", str(workspace),
        "-W", "ignore::DeprecationWarning",
    ]
    try:
        proc = subprocess.run(
            cmd, cwd=workspace, env=scrubbed_env(workspace), capture_output=True, text=True,
            encoding="utf-8", timeout=timeout_s, creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return CheckResult(False, f"test run exceeded {timeout_s}s timeout")
    output = (proc.stdout + proc.stderr)[-6000:]
    summary = next(
        (ln.strip("= ").strip() for ln in reversed(output.splitlines())
         if re.search(r"\d+ (passed|failed|error)", ln)),
        f"pytest exited with {proc.returncode}",
    )
    return CheckResult(proc.returncode == 0, summary, output)
