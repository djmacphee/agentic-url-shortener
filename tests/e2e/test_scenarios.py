"""End-to-end: run each scenario through the real pipeline in replay mode.

Everything except the model responses is real: git, policy, gates, pytest runs inside the agent
workspace, approvals and the audit trail.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from orchestrator.audit import read_entries, verify
from orchestrator.metrics import run_metrics
from orchestrator.procflags import NO_WINDOW
from orchestrator.runtime import build_engine
from orchestrator.scenarios import build_baseline, load_scenario
from orchestrator.types import RunStatus, StageStatus

pytestmark = pytest.mark.e2e


def run_scenario(name: str, tmp_path: Path, **kw):
    """Run a scenario in replay mode and return status, state store, audit entries and workspace."""
    scenario = load_scenario(name)
    engine, state = build_engine(scenario, root=tmp_path, backoff_scale=0, **kw)
    engine.create_run("run", scenario.id, scenario.requirement,
                      baseline=build_baseline(scenario.baseline))
    status = asyncio.run(engine.run("run"))
    entries = read_entries(tmp_path / "run" / "audit.jsonl")
    return status, state, entries, tmp_path / "run" / "workspace"


def _events(entries, name):
    """Return the audit entries with the given event name."""
    return [e for e in entries if e["event"] == name]


def _main_files(ws: Path) -> set[str]:
    """Return the paths tracked on the workspace's main branch."""
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=ws,
                         capture_output=True, text=True, check=True,
                         creationflags=NO_WINDOW).stdout
    return set(out.split())


def test_greenfield(tmp_path: Path) -> None:
    """The greenfield scenario succeeds, skips clarify, uses a fallback and merges the service."""
    status, state, entries, ws = run_scenario("greenfield", tmp_path)
    assert status == RunStatus.SUCCEEDED
    assert state.stage("run", "clarify").status == StageStatus.SKIPPED
    assert _events(entries, "fallback_used")[0]["stage"] == "docs"
    assert any(e["stage"] == "design" and e["data"]["kind"] == "transient"
               for e in _events(entries, "attempt_failed"))
    assert "passed" in state.stage("run", "verify").output["summary"]
    assert {"shortener/app.py", "tests/shortener/test_api.py"} <= _main_files(ws)
    assert verify(tmp_path / "run" / "audit.jsonl").ok


def test_brownfield_rework_loop(tmp_path: Path) -> None:
    """The brownfield scenario computes blast radius, reworks once and merges the fix."""
    status, state, entries, ws = run_scenario("brownfield", tmp_path)
    assert status == RunStatus.SUCCEEDED
    design = state.stage("run", "design").output
    assert "shortener.app" in design["blast_radius"]  # computed from the import graph
    assert len(_events(entries, "rework_requested")) == 1
    assert state.stage("run", "implement").invocations == 2
    assert state.stage("run", "schema_approval").status == StageStatus.SUCCEEDED
    merged = subprocess.run(["git", "show", "main:shortener/services/links.py"], cwd=ws,
                            capture_output=True, text=True, check=True,
                            creationflags=NO_WINDOW).stdout
    assert "click_count=Link.click_count + 1" in merged and "if not link.active" in merged


def test_ambiguous_clarify_replan_policy(tmp_path: Path) -> None:
    """The ambiguous scenario clarifies, replans, blocks an unsafe change and merges safe code."""
    status, state, entries, ws = run_scenario("ambiguous", tmp_path)
    assert status == RunStatus.SUCCEEDED
    assert _events(entries, "input_received")
    assert _events(entries, "requirement_amended")
    first_replan = _events(entries, "replan")[0]["data"]
    assert first_replan["invalidated"] == ["requirements"]
    assert "codebase_index" in first_replan["reused"]
    blocked = _events(entries, "policy_blocked")[0]["data"]["findings"]
    assert blocked[0]["rule"] == "code:tls-verify-disabled"
    assert _events(entries, "policy_escalated")
    assert state.stage("run", "docs").invocations == 1  # never ran on stale pre-amendment design
    merged = subprocess.run(["git", "show", "main:shortener/services/url_validation.py"], cwd=ws,
                            capture_output=True, text=True, check=True,
                            creationflags=NO_WINDOW).stdout
    assert "verify=False" not in merged and "BlockedDomainError" in merged


def test_deferred_mode_pauses_at_first_human_gate(tmp_path: Path) -> None:
    """Deferred approval mode pauses the run at the first human gate."""
    status, state, entries, _ = run_scenario("ambiguous", tmp_path, approval="deferred")
    assert status == RunStatus.PAUSED
    assert state.stage("run", "clarify").status == StageStatus.AWAITING_INPUT
    assert run_metrics(entries)["status"] == "paused"


def test_release_rejection_never_touches_main(tmp_path: Path) -> None:
    """Rejecting the release approval fails the run and leaves main untouched."""
    from orchestrator.approvals import ScriptedGateway

    gw = ScriptedGateway(reject_stages=frozenset({"release_approval"}))
    status, state, entries, ws = run_scenario("greenfield", tmp_path, gateway=gw)
    assert status == RunStatus.FAILED
    assert _main_files(ws) == set()  # base branch untouched; agent branch kept for review
    assert state.stage("run", "merge").status == StageStatus.PENDING
