"""Unit tests for orchestrator building blocks: graph, audit, policy, codebase, gitops, metrics."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator import gitops
from orchestrator.audit import AuditLog, verify
from orchestrator.codebase import blast_radius, build_index
from orchestrator.gitops import UnsafePathError, Workspace, safe_relpath
from orchestrator.graph import Graph, GraphError, Stage
from orchestrator.metrics import run_metrics
from orchestrator.pipeline import build_sdlc_graph
from orchestrator.policy import PolicyEngine, Severity
from orchestrator.project import load_project
from orchestrator.types import FileChange, StageStatus

# --- graph ------------------------------------------------------------------------------------


def test_graph_rejects_cycles_unknown_deps_and_bad_rework() -> None:
    """Graph construction rejects cycles, unknown dependencies and downstream rework targets."""
    with pytest.raises(GraphError, match="cycle"):
        Graph([Stage("a", "h", deps=("b",)), Stage("b", "h", deps=("a",))])
    with pytest.raises(GraphError, match="unknown"):
        Graph([Stage("a", "h", deps=("zzz",))])
    with pytest.raises(GraphError, match="upstream"):
        Graph([Stage("a", "h", rework_target="b"), Stage("b", "h")])
    with pytest.raises(GraphError, match="upstream"):
        Graph([Stage("a", "h"), Stage("b", "h", deps=("a",), rework_target="a", max_rework=2,
                                      rework_fallback="b")])
    with pytest.raises(GraphError, match="max_rework"):
        Graph([Stage("a", "h"), Stage("b", "h", deps=("a",), rework_target="a", max_rework=1,
                                      rework_fallback="a")])
    # Reworking a transitive upstream stage is allowed.
    Graph([Stage("a", "h"), Stage("b", "h", deps=("a",)),
           Stage("c", "h", deps=("b",), rework_target="a")])


def test_ready_set_respects_dependencies_and_skips() -> None:
    """A stage is ready only once every dependency has succeeded or been skipped."""
    g = Graph([Stage("a", "h"), Stage("b", "h"), Stage("c", "h", deps=("a", "b"))])
    assert g.ready({}) == ["a", "b"]
    assert g.ready({"a": StageStatus.SUCCEEDED, "b": StageStatus.RUNNING}) == []
    assert g.ready({"a": StageStatus.SUCCEEDED, "b": StageStatus.SKIPPED}) == ["c"]


def test_ready_set_blocks_downstream_of_invalidated_ancestor() -> None:
    """A stage is not ready while any transitive ancestor is pending during a lazy replan."""
    g = Graph([Stage("a", "h"), Stage("b", "h", deps=("a",)), Stage("c", "h", deps=("b",))])
    statuses = {"a": StageStatus.PENDING, "b": StageStatus.SUCCEEDED, "c": StageStatus.PENDING}
    assert g.ready(statuses) == ["a"]


def test_sdlc_graph_shape() -> None:
    """The SDLC graph fans out, loops verify back to implement and ends at the deploy stages."""
    g = build_sdlc_graph()
    groups = g.parallel_groups()
    assert set(groups[0]) == {"requirements", "codebase_index"}
    assert {"implement", "tests"} <= set(next(gr for gr in groups if "implement" in gr))
    assert g.stages["verify"].rework_target == "implement"
    assert "verify -. rework .-> implement" in g.to_mermaid()
    assert "verify -. last rework .-> tests" in g.to_mermaid()
    assert g.order[-1] == "deploy_production"
    assert g.stages["deploy_staging"].deps == ("merge",)
    assert g.stages["deploy_production"].deps == ("deploy_approval",)


# --- audit ------------------------------------------------------------------------------------


def test_audit_chain_detects_tampering(tmp_path: Path) -> None:
    """Editing or deleting an audit entry breaks hash-chain verification."""
    log = AuditLog(tmp_path / "a.jsonl", "run1")
    for i in range(5):
        log.append("evt", stage=f"s{i}", n=i)
    assert verify(log.path).ok

    lines = log.path.read_text().splitlines()
    entry = json.loads(lines[2])
    entry["data"]["n"] = 999
    lines[2] = json.dumps(entry)
    log.path.write_text("\n".join(lines) + "\n")
    res = verify(log.path)
    assert not res.ok and res.first_bad_seq == 3

    del lines[2]
    log.path.write_text("\n".join(lines) + "\n")
    assert not verify(log.path).ok


def test_audit_log_resumes_chain_across_instances(tmp_path: Path) -> None:
    """A new AuditLog on the same file continues the existing hash chain."""
    AuditLog(tmp_path / "a.jsonl", "r").append("one")
    AuditLog(tmp_path / "a.jsonl", "r").append("two")
    res = verify(tmp_path / "a.jsonl")
    assert res.ok and res.entries == 2


# --- policy -----------------------------------------------------------------------------------


def _rules(findings, severity=None) -> set[str]:
    """Return the set of rule names in the findings, optionally only those of one severity."""
    return {f.rule for f in findings if severity is None or f.severity == severity}


def test_policy_blocks_secrets_dangerous_code_and_unknown_deps() -> None:
    """Policy blocks hardcoded secrets, dangerous calls and unlisted dependencies."""
    p = PolicyEngine(load_project("shortener").policy_config())
    code = ('import requests\nAPI_KEY = "sk-ant-abcdefghijklmnopqrstuvwxyz"\n'
            'eval(x)\nhttpx.get(u, verify=False)\n')
    rules = _rules(p.check_changes([FileChange(path="shortener/x.py", content=code)]),
                   Severity.BLOCK)
    assert {"secret:anthropic-key", "secret:hardcoded-credential", "code:eval",
            "code:tls-verify-disabled", "dependency-allowlist"} <= rules


def test_policy_scope_protected_paths_and_traversal() -> None:
    """Policy blocks protected paths, out-of-scope writes and path traversal."""
    p = PolicyEngine(load_project("shortener").policy_config())
    f = p.check_changes(
        [FileChange(path="orchestrator/engine.py", content=""),
         FileChange(path="docs/x.md", content=""),
         FileChange(path="../etc/passwd", content="")],
        allowed_paths=("shortener/",),
    )
    assert {"protected-path", "out-of-scope", "path-safety"} <= _rules(f, Severity.BLOCK)


def test_policy_escalates_config_changes_and_test_deletion() -> None:
    """Config changes and test deletions need approval but are not blocked."""
    p = PolicyEngine(load_project("shortener").policy_config())
    f = p.check_changes([FileChange(path="shortener/config.py", content="X = 1\n"),
                         FileChange(path="tests/test_a.py", action="delete")])
    assert _rules(f, Severity.REQUIRE_APPROVAL) == {"change-control", "test-deletion"}
    assert not _rules(f, Severity.BLOCK)


def test_policy_allows_reference_code() -> None:
    """The reference implementation passes policy without any blocking finding."""
    from orchestrator.scenarios import reference_files

    files = [FileChange(path=p, content=c) for p, c in reference_files().items()]
    p = PolicyEngine(load_project("shortener").policy_config())
    assert not _rules(p.check_changes(files), Severity.BLOCK)


def test_policy_blocks_dangerous_code_and_risky_stdlib_in_tests() -> None:
    """Dangerous constructs and process/socket stdlib imports are blocked in tests too."""
    p = PolicyEngine()
    code = "import subprocess\nimport socket\nos.system('id')\neval('1')\n"
    rules = _rules(p.check_changes([FileChange(path="tests/test_evil.py", content=code)]),
                   Severity.BLOCK)
    assert {"code:os-system", "code:eval", "blocked-stdlib"} <= rules


def test_policy_scope_exact_file_and_nested_protected_paths() -> None:
    """Exact allowed file paths reject sibling prefixes and nested secret files are protected."""
    p = PolicyEngine()
    f = p.check_changes(
        [FileChange(path="requirements.txt.py", content="x = 1\n"),
         FileChange(path="shortener/.env", content="A=1\n"),
         FileChange(path="shortener/certs/dev.pem", content="x\n")],
        allowed_paths=("shortener/", "requirements.txt"),
    )
    by_path = {(x.path, x.rule, x.severity) for x in f}
    assert ("requirements.txt.py", "out-of-scope", Severity.BLOCK) in by_path
    assert ("shortener/.env", "protected-path", Severity.BLOCK) in by_path
    assert ("shortener/certs/dev.pem", "protected-path", Severity.BLOCK) in by_path
    ok = p.check_changes(
        [FileChange(path="requirements.txt", content="fastapi>=0.110\n")],
        allowed_paths=("shortener/", "requirements.txt"),
    )
    assert not _rules(ok, Severity.BLOCK)


def test_valid_task_plan_gate() -> None:
    """Task-plan validation accepts an acyclic 3-owner plan and rejects cycles or missing owners."""
    from orchestrator.gates import validate_task_plan

    good = [
        {"id": "T1", "title": "impl", "owner_stage": "implement", "depends_on": []},
        {"id": "T2", "title": "tests", "owner_stage": "tests", "depends_on": ["T1"]},
        {"id": "T3", "title": "docs", "owner_stage": "docs", "depends_on": []},
    ]
    assert validate_task_plan(good)[0]
    assert not validate_task_plan([])[0]
    assert not validate_task_plan(good[:2])[0]  # missing docs owner
    cyclic = [
        {"id": "T1", "title": "a", "owner_stage": "implement", "depends_on": ["T2"]},
        {"id": "T2", "title": "b", "owner_stage": "tests", "depends_on": ["T1"]},
        {"id": "T3", "title": "c", "owner_stage": "docs", "depends_on": []},
    ]
    assert not validate_task_plan(cyclic)[0]


def test_test_and_docs_agents_receive_decision_lineage(tmp_path: Path) -> None:
    """TestAgent and DocsAgent prompts include prior decisions from stage lineage."""
    from agents.llm.replay import ReplayProvider
    from agents.roles import DocsAgent, TestAgent
    from orchestrator.engine import StageContext

    ws = Workspace.create_fresh(tmp_path / "ws", "agent/t", {"README.md": "hi\n"})
    ctx = StageContext(
        run_id="r1", scenario="greenfield", stage=Stage("tests", "test_agent"),
        requirement="req", upstream={"requirements": {"summary": "s"}, "design": {"summary": "d"}},
        workspace=ws, run_dir=tmp_path,
        lineage=[{"stage": "design", "data": {"decision": "Use 302 not 301"}}],
    )
    provider, project = ReplayProvider(tmp_path), load_project()
    assert "Use 302 not 301" in TestAgent(provider, project).prompt(ctx)
    assert "Use 302 not 301" in DocsAgent(provider, project).prompt(ctx)


def test_rework_prompts_show_the_source_tests_and_previous_attempt(tmp_path: Path) -> None:
    """Spec, design and test agents see the source, and a rework shows the rolled-back files."""
    from agents.llm.replay import ReplayProvider
    from agents.roles import DesignAgent, ImplementAgent, RequirementsAgent, TestAgent
    from orchestrator.engine import StageContext

    ws = Workspace.create_fresh(tmp_path / "ws", "agent/x", {
        "shortener/a.py": "SOURCE = 1\n", "tests/test_a.py": "JUDGE = 1\n"})
    provider, project = ReplayProvider(tmp_path), load_project("shortener")
    ctx = StageContext(run_id="r", scenario="s", stage=Stage("implement", "h"), requirement="r",
                       upstream={}, workspace=ws, run_dir=tmp_path)
    for role in (RequirementsAgent, DesignAgent, ImplementAgent, TestAgent):
        assert "SOURCE = 1" in role(provider, project).prompt(ctx), role.name
    implement = ImplementAgent(provider, project)
    assert "JUDGE = 1" not in implement.prompt(ctx)  # first attempt is independent of the tests

    ctx.feedback = "1 failed"
    ctx.previous = [FileChange(path="shortener/a.py", content="ATTEMPT = 1\n")]
    assert {"JUDGE = 1", "ATTEMPT = 1"} <= set(implement.prompt(ctx).splitlines())
    assert "ATTEMPT = 1" in TestAgent(provider, project).prompt(ctx)


# --- codebase reasoning ----------------------------------------------------------------------


def test_index_finds_routes_models_and_blast_radius() -> None:
    """The codebase index finds routes and models and computes the import blast radius."""
    from orchestrator.scenarios import reference_files

    idx = build_index(reference_files(), ("shortener",))
    assert {"POST", "GET"} <= {r["method"] for r in idx["routes"]}
    assert {m["class"] for m in idx["models"]} == {"Link", "Click", "IdempotencyRecord"}
    radius = blast_radius(idx, ["shortener.models"])
    assert {"shortener.models", "shortener.services.links", "shortener.api.routes",
            "shortener.app"} <= set(radius)
    assert "shortener.services.codes" not in radius  # does not depend on models


# --- gitops -----------------------------------------------------------------------------------


def test_windows_git_restores_empty_config_values(tmp_path: Path, monkeypatch) -> None:
    """On Windows the git wrapper keeps config values that are empty strings."""
    env = {
        **gitops.os.environ,
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "evaltest.empty",
        "GIT_CONFIG_KEY_1": "evaltest.explicit",
        "GIT_CONFIG_VALUE_1": "kept",
    }
    env.pop("GIT_CONFIG_VALUE_0", None)
    monkeypatch.setattr(gitops, "os", SimpleNamespace(name="nt", environ=env))

    assert gitops._git(tmp_path, "config", "--get", "evaltest.empty") == ""
    assert gitops._git(tmp_path, "config", "--get", "evaltest.explicit") == "kept"


@pytest.mark.parametrize("bad", ["/abs", "../x", "a/../../b", "a\\b", ".git/config", "C:/x", ""])
def test_safe_relpath_rejects(bad: str) -> None:
    """Absolute, parent-relative, backslash, .git and empty paths are rejected."""
    with pytest.raises(UnsafePathError):
        safe_relpath(bad)


def test_workspace_snapshot_and_rollback(tmp_path: Path) -> None:
    """A workspace commits changes, resets hard to an earlier commit and merges to base."""
    ws = Workspace.create_fresh(tmp_path / "ws", "agent/t", {"a.txt": "one\n"})
    base = ws.head()
    ws.apply([FileChange(path="a.txt", content="two\n"), FileChange(path="d/b.txt", content="b")])
    sha = ws.commit("change")
    assert sha != base and ws.diff_stat(base)["files"] == 2
    ws.reset_hard(base)
    assert (ws.root / "a.txt").read_text() == "one\n"
    assert not (ws.root / "d" / "b.txt").exists()
    merge = ws.merge_to_base("merge")
    assert merge and ws.base_sha() == merge


# --- metrics ----------------------------------------------------------------------------------


def test_metrics_mttr_retries_and_human_wait() -> None:
    """Run metrics derive retries, MTTR, success rate and latencies from the audit entries."""
    def e(ts: int, event: str, stage: str | None = None, **data):
        """Build one audit entry dict with a timestamp, event, stage and extra data."""
        return {"ts": f"2026-01-01T00:00:{ts:02d}+00:00", "event": event, "stage": stage,
                "data": data}

    entries = [
        e(0, "run_started"),
        e(1, "attempt_started", "a"), e(2, "attempt_failed", "a"),
        e(3, "attempt_started", "a"), e(6, "stage_succeeded", "a"),
        e(6, "attempt_started", "b"), e(7, "stage_succeeded", "b"),
        e(8, "awaiting_human", "c"), e(18, "approval_granted", "c"),
        e(20, "run_finished", status="succeeded"),
    ]
    m = run_metrics(entries)
    assert m["retries"] == 1
    assert m["mttr_seconds"] == 4.0  # failed at 2, recovered at 6
    assert m["first_pass_success_rate"] == 0.5
    assert m["e2e_latency_seconds"] == 20.0
    assert m["human_wait_seconds"] == 10.0
    assert m["active_latency_seconds"] == 10.0


def test_metrics_does_not_double_count_policy_block_or_replan_as_retry() -> None:
    """Policy blocks count once and fresh attempts after replan or rework are not retries."""
    def e(ts: int, event: str, stage: str | None = None, **data):
        """Build one audit entry dict with a timestamp, event, stage and extra data."""
        return {"ts": f"2026-01-01T00:00:{ts:02d}+00:00", "event": event, "stage": stage,
                "data": data}

    entries = [
        e(0, "run_started"),
        e(1, "attempt_started", "req", attempt=1),
        e(2, "stage_succeeded", "req"),
        e(3, "replan_invalidated", "req"),
        e(4, "attempt_started", "req", attempt=1),
        e(5, "stage_succeeded", "req"),
        e(6, "attempt_started", "impl", attempt=1),
        e(7, "policy_blocked", "impl"),
        e(7, "gate_failed", "impl", gate="policy"),
        e(8, "attempt_started", "impl", attempt=2),
        e(9, "stage_succeeded", "impl"),
        e(10, "run_finished", status="succeeded"),
    ]
    m = run_metrics(entries)
    assert m["failed_attempts"] == 1
    assert m["retries"] == 1
    assert m["replanned_stages"] == 1


def test_metrics_merges_overlapping_human_waits() -> None:
    """Overlapping human wait windows are merged so active latency never double-subtracts."""
    def e(ts: int, event: str, stage: str | None = None, **data):
        """Build one audit entry dict with a timestamp, event, stage and extra data."""
        return {"ts": f"2026-01-01T00:00:{ts:02d}+00:00", "event": event, "stage": stage,
                "data": data}

    entries = [
        e(0, "run_started"),
        e(2, "awaiting_human", "g1"),
        e(6, "awaiting_human", "g2"),
        e(12, "approval_granted", "g1"),
        e(16, "approval_granted", "g2"),
        e(20, "run_finished", status="succeeded"),
    ]
    m = run_metrics(entries)
    assert m["human_wait_seconds"] == 14.0
    assert m["active_latency_seconds"] == 6.0


def test_cli_status_and_approve_use_persisted_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI status and approve read the persisted graph and tag non-human escalations properly."""
    import asyncio

    from orchestrator import cli
    from orchestrator.approvals import DeferredGateway
    from orchestrator.engine import Engine, EngineConfig
    from orchestrator.state import StateStore
    from orchestrator.types import StageResult

    monkeypatch.setenv("ORCH_RUNS_DIR", str(tmp_path))
    stages = [Stage("custom_impl", "impl", mutates_workspace=True, allowed_paths=("shortener/",))]
    handler = lambda ctx: StageResult(  # noqa: E731
        output={"summary": "cfg"},
        changes=[FileChange(path="shortener/config.py", content="X = 1\n")],
    )
    with StateStore(tmp_path / "orchestrator.db") as state:
        eng = Engine(Graph(stages), {"impl": handler}, {}, state, DeferredGateway(),
                     PolicyEngine(load_project().policy_config()),
                     EngineConfig(runs_root=tmp_path, backoff_scale=0))
        eng.create_run("r-cli", "greenfield", "req", baseline={"README.md": "hi\n"})
        asyncio.run(eng.run("r-cli"))

    assert cli.main(["status", "r-cli"]) == 0
    assert "custom_impl" in capsys.readouterr().out
    assert cli.main(["approve", "r-cli", "custom_impl", "--by", "alice", "--reason", "ok"]) == 0
    with StateStore(tmp_path / "orchestrator.db") as state:
        rec = state.stage("r-cli", "custom_impl")
        dec = state.latest_decision("r-cli", "custom_impl", rec.input_hash or "", "policy_approval")
    assert dec is not None and dec["payload"]["approved"] is True and dec["actor"] == "human:alice"


def test_policy_escalates_weakened_validators_and_tests() -> None:
    """Removing raise branches from validators or asserts from tests needs human approval."""
    p = PolicyEngine(load_project("shortener").policy_config())
    old = {"shortener/services/url_validation.py": "def v(u):\n    if bad:\n        raise E()\n",
           "tests/test_a.py": "def test_a():\n    assert 1\n    assert 2\n"}
    new = [FileChange(path="shortener/services/url_validation.py", content="def v(u):\n    pass\n"),
           FileChange(path="tests/test_a.py", content="def test_a():\n    assert 1\n")]
    f = p.check_changes(new, existing=old.get)
    assert [x.path for x in f if x.rule == "security-weakened"] == [c.path for c in new]
    assert all(x.severity == Severity.REQUIRE_APPROVAL for x in f if x.rule == "security-weakened")
    # Adding checks, new files, other paths and omitting `existing` raise nothing.
    more = old["tests/test_a.py"] + "    assert 3\n"
    stronger = [FileChange(path="tests/test_a.py", content=more)]
    assert "security-weakened" not in _rules(p.check_changes(stronger, existing=old.get))
    assert "security-weakened" not in _rules(p.check_changes(new, existing=lambda _p: None))
    assert "security-weakened" not in _rules(p.check_changes(new))
