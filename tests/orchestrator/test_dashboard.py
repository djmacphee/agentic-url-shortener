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
    index = client.get("/runs")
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


def test_test_plan_page_shows_plan_and_latest_eval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The test plan page renders test-plan.md and the newest evaluation summary, links removed."""
    from dashboard.app import app

    monkeypatch.setenv("ORCH_RUNS_DIR", str(tmp_path))
    client = TestClient(app)
    empty = client.get("/test-plan")
    assert empty.status_code == 200
    assert "# Test plan" in empty.text and "No evaluation has run yet" in empty.text
    for name, verdict in (("eval-20260101-000000-a", "OLD"), ("eval-20260102-000000-b", "NEW")):
        (tmp_path / "evals" / name).mkdir(parents=True)
        (tmp_path / "evals" / name / "summary.md").write_text(
            f"# Orchestrator evaluation\n\n- {verdict} [API contract log](case/contract.txt)\n",
            encoding="utf-8")
    page = client.get("/test-plan").text
    assert "eval-20260102-000000-b" in page and "NEW API contract log" in page
    assert "OLD" not in page and "contract.txt" not in page
    assert "/test-plan" in client.get("/repo").text  # menu entry
    assert client.get("/docs/test-plan").status_code == 200


def test_evaluation_page_shows_the_report_and_saved_summaries() -> None:
    """The Evaluation menu item opens the report, then the saved summaries without links."""
    from dashboard.app import app

    client = TestClient(app)
    page = client.get("/evaluation")
    assert page.status_code == 200
    assert "Live model evaluation report" in page.text and "round-1" in page.text
    assert "round-2" in page.text and "contract.txt" not in page.text
    assert "Evaluation</a>" in client.get("/repo").text  # menu entry
    assert client.get("/docs/evaluation-report").status_code == 200


def test_evaluation_page_copes_with_missing_files(monkeypatch: pytest.MonkeyPatch,
                                                  tmp_path: Path) -> None:
    """The page still renders, and says what is missing, when the report and results are gone."""
    from dashboard import repo
    from dashboard.app import app

    monkeypatch.setattr(repo, "EVALUATION_REPORT", tmp_path / "none.md")
    monkeypatch.setattr(repo, "EVAL_RESULTS", tmp_path / "none")
    text = TestClient(app).get("/evaluation").text
    assert "EVALUATION_REPORT.md is missing" in text and "No results are saved" in text


def test_shortener_page_embeds_the_service_when_it_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Shortener page frames the service on its port, and says so when it is down."""
    from dashboard import shortener
    from dashboard.app import app

    monkeypatch.setenv("SHORTENER_PORT", "8765")
    client = TestClient(app)
    monkeypatch.setattr(shortener, "is_up", lambda *_: True)
    up = client.get("/shortener")
    assert "<iframe src='http://testserver:8765/'" in up.text
    home = client.get("/")
    assert home.status_code == 200 and "<iframe src='http://testserver:8765/'" in home.text
    menu = home.text.split("<nav class='nav'>")[1].split("</nav>")[0]
    assert menu.index("Shortener") < menu.index("Runs")  # far left
    monkeypatch.setattr(shortener, "is_up", lambda *_: False)
    assert "not answering on port 8765" in client.get("/shortener").text


def test_dashboard_starts_the_shortener_only_when_none_is_running(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Start-up launches the shortener once, leaves a running one alone, and stops only its own."""
    from dashboard import shortener

    started: list[list[str]] = []

    class FakeProc:
        """Process stand-in that records its command and reports it is still running."""
        pid = 4242

        def __init__(self, argv: list[str], **_: object) -> None:
            """Record the command line."""
            started.append(argv)

        def poll(self) -> None:
            """Report that the process has not exited."""

    stopped: list[int] = []
    monkeypatch.setattr(shortener.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(shortener, "stop_pid", stopped.append)
    monkeypatch.setenv("SHORTENER_PORT", "8765")
    monkeypatch.setattr(shortener, "is_up", lambda *_: True)
    assert shortener.start_if_needed() is None and not started
    monkeypatch.setattr(shortener, "is_up", lambda *_: False)
    monkeypatch.setenv("DASHBOARD_START_SHORTENER", "0")
    assert shortener.start_if_needed() is None and not started
    monkeypatch.delenv("DASHBOARD_START_SHORTENER")
    proc = shortener.start_if_needed()
    assert proc is not None and "shortener.app:app" in started[0] and "8765" in started[0]
    shortener.stop(None)
    assert stopped == []
    shortener.stop(proc)  # type: ignore[arg-type]
    assert stopped == [4242]


def test_dashboard_sanitizes_markdown_and_caches_doc_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Markdown views sanitize rendered HTML via DOMPurify and cache repo doc metadata."""
    from dashboard import repo
    from dashboard.app import app

    page = TestClient(app).get("/docs/architecture").text
    assert "DOMPurify.sanitize(marked.parse(" in page

    repo._DOCS_CACHE = None
    git_calls = 0
    orig_git = repo._git

    def counting_git(*args: str) -> tuple[int, str]:
        """Count calls to git while delegating to the real helper."""
        nonlocal git_calls
        git_calls += 1
        return orig_git(*args)

    monkeypatch.setattr(repo, "_git", counting_git)
    first = repo.collect_docs()
    calls_after_first = git_calls
    second = repo.collect_docs()
    assert first and len(first) == len(second)
    assert calls_after_first > 0
    assert git_calls == calls_after_first  # second call served from mtime cache


def test_repo_tiles_link_to_github_and_use_github_counts() -> None:
    """The PR tiles show GitHub's counts and link to GitHub's Pull requests page."""
    from dashboard import repo
    status = repo.RepoStatus("origin/main", [], 0, "", "now", 5, 21,
                             "https://github.com/o/r", open_prs=3, merged_prs=7)
    html = repo.render(status)
    assert "href='https://github.com/o/r/pulls?q=is%3Apr+is%3Aopen'" in html
    assert "<b>3</b><span class='muted'>open PRs" in html
    assert "<b>7</b><span class='muted'>merged PRs" in html
