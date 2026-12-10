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

_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    summary: str
    output: str = ""


def scrubbed_env(workspace: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    env["PYTHONPATH"] = str(workspace)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["DATABASE_URL"] = "sqlite://"
    return env


def compile_python(files: dict[str, str]) -> CheckResult:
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
            encoding="utf-8", timeout=timeout_s,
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
