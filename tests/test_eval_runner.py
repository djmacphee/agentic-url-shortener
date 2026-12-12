"""Verify eval outcome scoring, usage-limit handling and resume without calling a model."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agents.llm import claude_cli_provider
from agents.llm.claude_cli_provider import USAGE_LIMIT_PREFIX, ClaudeCliProvider
from agents.llm.provider import LLMRequest
from agents.schemas import Ambiguity
from evals import __main__ as runner
from evals.__main__ import Model
from orchestrator.procflags import NO_WINDOW
from orchestrator.types import PermanentError, TransientError

MODELS = [Model("claude-cli", "sonnet"), Model("claude-cli", "opus")]


def _case(model: Model, run_id: str, outcome: str, **extra: Any) -> dict[str, Any]:
    """Build a minimal case result."""
    return {"run_id": run_id, "scenario": "ambiguous", "model": model.label,
            "engine_status": "succeeded", "passed": outcome == "pass", "outcome": outcome,
            "checks": {}, "metrics": {}, **extra}


def test_usage_limit_stops_the_matrix_and_resume_finishes_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A usage limit ends the run unscored, and --resume runs only what is missing."""
    ran: list[str] = []
    limited = True

    def run_case(model: Model, scenario: Any, run_id: str, root: Path) -> dict[str, Any]:
        """Pass every Sonnet case, and hit the limit on Opus until it is lifted."""
        ran.append(run_id)
        (root / run_id).mkdir()
        if limited and model.id == "opus":
            return _case(model, run_id, "not_run", usage_limited=True)
        return _case(model, run_id, "pass")

    monkeypatch.setattr(runner, "run_case", run_case)
    monkeypatch.setattr(runner, "_executor", ThreadPoolExecutor)
    assert runner.run_matrix(MODELS, scenarios=["ambiguous"], repeat=2,
                             output_dir=tmp_path) == runner.EXIT_USAGE_LIMIT
    assert "m2-ambiguous-r2" not in ran  # the limited lane stops
    (root,) = tmp_path.iterdir()
    assert "| claude-cli:opus | 0/0 | 1 |" in (root / "summary.md").read_text(encoding="utf-8")

    limited = False
    assert runner.main(["--resume", str(root)]) == 0
    assert sorted(ran) == ["m1-ambiguous-r1", "m1-ambiguous-r2", "m2-ambiguous-r1",
                           "m2-ambiguous-r1-try2", "m2-ambiguous-r2"]
    data = json.loads((root / "results.json").read_text(encoding="utf-8"))
    assert data["completed_cases"] == data["planned_cases"] == 4

    monkeypatch.setattr(runner, "source_fingerprint", lambda: "changed")
    with pytest.raises(ValueError, match="source has changed"):
        runner.resume_matrix(root)


def test_models_run_at_the_same_time(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Both models are in flight together, and reports keep the planned order."""
    together = threading.Barrier(2, timeout=10)

    def run_case(model: Model, scenario: Any, run_id: str, root: Path) -> dict[str, Any]:
        """Finish only once the other model's case has started too."""
        together.wait()
        return _case(model, run_id, "pass")

    monkeypatch.setattr(runner, "run_case", run_case)
    monkeypatch.setattr(runner, "_executor", ThreadPoolExecutor)
    assert runner.run_matrix(MODELS, scenarios=["ambiguous"], repeat=2, output_dir=tmp_path) == 0
    (root,) = tmp_path.iterdir()
    data = json.loads((root / "results.json").read_text(encoding="utf-8"))
    assert [case["run_id"] for case in data["cases"]] == [
        "m1-ambiguous-r1", "m2-ambiguous-r1", "m1-ambiguous-r2", "m2-ambiguous-r2"]


@pytest.mark.e2e
def test_command_runs_a_case_in_a_worker_process(tmp_path: Path) -> None:
    """`python -m evals` completes a replay case through the real process pool."""
    done = subprocess.run([sys.executable, "-m", "evals", "--scenario", "greenfield",
                           "--output-dir", str(tmp_path)], capture_output=True, text=True,
                          cwd=runner.REPO_ROOT, timeout=120, creationflags=NO_WINDOW)
    assert done.returncode == 0, done.stdout + done.stderr


def test_summary_separates_asking_from_building(tmp_path: Path) -> None:
    """The summary reports the clarification and contract checks in their own columns."""
    case = _case(MODELS[0], "m1-ambiguous-r1", "fail")
    case["checks"] = {runner.CLARIFICATION_CHECK: True, runner.CONTRACT_CHECK: False}
    plan = {"models": [MODELS[0].label], "scenarios": ["ambiguous"], "repeat": 1,
            "fingerprint": "abc"}
    runner.write_reports(tmp_path, [case], plan)
    assert "| claude-cli:sonnet | 0/1 | 0 | 1/1 | 0/1 |" in (
        tmp_path / "summary.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("stdout", "error", "prefix"), [
    ('{"is_error": true, "result": "You\'ve hit your session limit · resets 2:40pm"}',
     PermanentError, USAGE_LIMIT_PREFIX),
    ('{"is_error": true, "result": "API Error: 529 overloaded"}', TransientError, "claude-cli: "),
    ("Please run /login", PermanentError, "claude-cli: "),
])
def test_cli_errors_are_classified(
    monkeypatch: pytest.MonkeyPatch, stdout: str, error: type[Exception], prefix: str,
) -> None:
    """CLI failures map to retryable, permanent and usage-limit errors."""
    provider = _provider(monkeypatch, stdout, 1)
    with pytest.raises(error, match=f"^{prefix}"):
        provider.complete(LLMRequest("a", "s", "x", 1, "system", "prompt"), Ambiguity)


def test_cli_structured_output_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    """The structured output is returned as an instance of the requested schema."""
    answer = {"id": "A1", "question": "Scope?", "default_assumption": "All", "blocking": True}
    provider = _provider(monkeypatch, json.dumps({"structured_output": answer}), 0)
    out = provider.complete(LLMRequest("a", "s", "x", 1, "system", "prompt"), Ambiguity)
    assert out == Ambiguity(**answer)


def _provider(monkeypatch: pytest.MonkeyPatch, stdout: str, code: int) -> ClaudeCliProvider:
    """Return a provider whose subprocess yields the given output."""
    monkeypatch.setattr(claude_cli_provider.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(claude_cli_provider.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, code, stdout, ""))
    return ClaudeCliProvider("sonnet")
