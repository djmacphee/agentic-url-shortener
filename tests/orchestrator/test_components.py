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
    # Reworking a transitive upstream stage is allowed.
    Graph([Stage("a", "h"), Stage("b", "h", deps=("a",)),
           Stage("c", "h", deps=("b",), rework_target="a")])


def test_ready_set_respects_dependencies_and_skips() -> None:
    """A stage is ready only once every dependency has succeeded or been skipped."""
    g = Graph([Stage("a", "h"), Stage("b", "h"), Stage("c", "h", deps=("a", "b"))])
    assert g.ready({}) == ["a", "b"]
    assert g.ready({"a": StageStatus.SUCCEEDED, "b": StageStatus.RUNNING}) == []
    assert g.ready({"a": StageStatus.SUCCEEDED, "b": StageStatus.SKIPPED}) == ["c"]


def test_sdlc_graph_shape() -> None:
    """The SDLC graph fans out, loops verify back to implement and ends at the deploy stages."""
    g = build_sdlc_graph()
    groups = g.parallel_groups()
    assert set(groups[0]) == {"requirements", "codebase_index"}
    assert {"implement", "tests"} <= set(next(gr for gr in groups if "implement" in gr))
    assert g.stages["verify"].rework_target == "implement"
    assert "verify -. rework .-> implement" in g.to_mermaid()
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
