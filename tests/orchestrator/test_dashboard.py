"""The read-only dashboard renders runs from the state store and audit log."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from orchestrator.graph import Stage
from tests.orchestrator.test_engine import Script, make_engine, run


def test_dashboard_lists_and_renders_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dashboard lists runs, renders a run's audit view and answers 404 for unknown runs."""
    monkeypatch.setenv("ORCH_RUNS_DIR", str(tmp_path))
    engine, _ = make_engine(tmp_path, [Stage("a", "a"), Stage("b", "b", deps=("a",))], Script({}))
    run(engine)
    from dashboard.app import app

    client = TestClient(app)
    index = client.get("/")
    assert index.status_code == 200 and "r1" in index.text
    detail = client.get("/runs/r1")
    assert detail.status_code == 200
    assert "chain valid" in detail.text and "flowchart TD" in detail.text
    assert client.get("/runs/missing").status_code == 404


def test_repo_status_page_reports_branches() -> None:
    """The repo status page renders the branch readiness table and the navigation menu."""
    from dashboard.app import app

    page = TestClient(app).get("/repo")
    assert page.status_code == 200
    assert "Branches and merge readiness" in page.text
    assert "/architecture/workflow" in page.text and "/docs/readme" in page.text  # menu


def test_architecture_and_docs_pages() -> None:
    """Architecture and docs pages render, redirect from the index and 404 on unknown names."""
    from dashboard.app import app

    client = TestClient(app)
    assert client.get("/architecture", follow_redirects=False).status_code in (302, 307)
    system = client.get("/architecture/system")
    assert system.status_code == 200 and "System at a glance" in system.text
    assert "```mermaid" in system.text
    assert "Workflow graph" in client.get("/architecture/workflow").text
    assert client.get("/architecture/nope").status_code == 404
    assert "ARCHITECTURE.md" in client.get("/docs").text
    assert client.get("/docs/architecture").status_code == 200
    assert client.get("/docs/nope").status_code == 404
