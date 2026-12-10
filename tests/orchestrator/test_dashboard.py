"""The read-only dashboard renders runs from the state store and audit log."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from orchestrator.graph import Stage
from tests.orchestrator.test_engine import Script, make_engine, run


def test_dashboard_lists_and_renders_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
