"""Target-project settings: validation, the rules they produce, and a run on a second project.

The second project is a tiny to-do package that shares nothing with the URL shortener. Its model
responses are written by the test and replayed, so the run uses the real pipeline.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from agents.roles import make_agent_handlers
from orchestrator import runtime
from orchestrator.audit import read_entries
from orchestrator.cli import main
from orchestrator.codebase import build_index
from orchestrator.pipeline import build_sdlc_graph
from orchestrator.policy import PolicyConfig, PolicyEngine, Severity
from orchestrator.procflags import NO_WINDOW
from orchestrator.project import Project, load_project
from orchestrator.state import StateStore
from orchestrator.types import FileChange

TODO = {
    "name": "todo",
    "description": "a small Python library that reads to-do lists from YAML",
    "packages": ["todo"],
    "allowed_packages": ["yaml", "pytest"],
    "approval_paths": ["todo/settings.py"],
    "test_instructions": "Call todo.load directly.",
}


def _blocked(project: Project, path: str, content: str) -> set[str]:
    """Return the blocking rules a project's policy raises for one implementation file."""
    allowed = build_sdlc_graph(project).stages["implement"].allowed_paths
    findings = PolicyEngine(project.policy_config()).check_changes(
        [FileChange(path=path, content=content)], allowed)
    return {f.rule for f in findings if f.severity == Severity.BLOCK}


@pytest.mark.parametrize("package", [
    "tests", "docs", "orchestrator", "agents", "projects", "json", "", "a/b", "..", "*"])
def test_unsafe_package_names_are_rejected(package: str) -> None:
    """A project cannot claim protected, reserved, standard-library or non-package paths."""
    with pytest.raises(ValidationError):
        Project.model_validate({**TODO, "packages": [package]})


@pytest.mark.parametrize("change", [{"packages": []}, {"protected_paths": []}])
def test_projects_need_a_package_and_reject_unknown_settings(change: dict) -> None:
    """A project with no package, or a setting that does not exist, fails to load."""
    with pytest.raises(ValidationError):
        Project.model_validate({**TODO, **change})


def test_project_only_adds_to_the_base_policy() -> None:
    """Project settings extend the built-in rules and never remove one."""
    base, config = PolicyConfig(), Project.model_validate(TODO).policy_config()
    assert config.protected_paths == base.protected_paths
    assert set(base.approval_paths) < set(config.approval_paths)
    assert "projects/*" in config.protected_paths  # agents cannot edit their own rules


def test_scope_and_dependencies_follow_the_project() -> None:
    """Each project's agents may touch only its packages and import only its dependencies."""
    todo, shortener = Project.model_validate(TODO), load_project("shortener")
    assert _blocked(todo, "todo/x.py", "import yaml\n") == set()
    assert _blocked(todo, "todo/x.py", "import fastapi\n") == {"dependency-allowlist"}
    assert _blocked(todo, "shortener/x.py", "") == {"out-of-scope"}
    assert _blocked(shortener, "shortener/x.py", "import fastapi\n") == set()
    assert _blocked(shortener, "shortener/x.py", "import yaml\n") == {"dependency-allowlist"}
    assert _blocked(shortener, "todo/x.py", "") == {"out-of-scope"}


def test_index_does_not_match_packages_by_prefix() -> None:
    """A package whose name merely starts with the project's package is not indexed."""
    index = build_index({"todo/a.py": "import todo_extra.b\n", "todo_extra/b.py": ""}, ("todo",))
    assert set(index["modules"]) == {"todo.a"}
    assert index["imports"] == {"todo.a": []}


def test_prompts_describe_the_project() -> None:
    """System prompts carry the project's own text, with no placeholder or shortener text left."""
    provider = runtime.make_provider("replay")
    for agent in make_agent_handlers(provider, Project.model_validate(TODO)).values():
        prompt = agent.system_prompt()  # type: ignore[attr-defined]  # handlers here are Agents
        assert TODO["description"] in prompt and "yaml, pytest" in prompt
        assert "{" not in prompt and "shortener" not in prompt.lower()
    shortener = make_agent_handlers(provider, load_project("shortener"))
    prompt = shortener["test_agent"].system_prompt()  # type: ignore[attr-defined]  # as above
    assert 'shortener.app.create_app(Settings(database_url="sqlite://"))' in prompt


def _record(root: Path, stage: str, **response) -> None:
    """Write one replay response for the to-do scenario."""
    path = root / "todo" / stage / "default.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(response), encoding="utf-8")


@pytest.mark.e2e
def test_second_project_runs_end_to_end(tmp_path: Path, monkeypatch) -> None:
    """A non-shortener project is built, tested and merged, and keeps its rules across a resume."""
    recorded = tmp_path / "recorded"
    _record(recorded, "requirements", summary="s", problem_statement="p", functional=["load"],
            non_functional=[], acceptance_criteria=[{"id": "AC1", "criterion": "loads a list"}],
            risk_level="low")
    _record(recorded, "design", summary="s", approach="a", components=["todo"], risks=[],
            test_strategy="unit", tasks=[
                {"id": "T1", "title": "load", "owner_stage": "implement"},
                {"id": "T2", "title": "test", "owner_stage": "tests", "depends_on": ["T1"]},
                {"id": "T3", "title": "docs", "owner_stage": "docs", "depends_on": ["T1"]}])
    _record(recorded, "implement", summary="s", rationale="r", changes=[
        {"path": "todo/__init__.py",
         "content": "import yaml\n\n\ndef load(text):\n    return yaml.safe_load(text)\n"}])
    _record(recorded, "tests", summary="s", rationale="r", covers=["AC1"], changes=[
        {"path": "tests/test_todo.py",
         "content": "import todo\n\n\ndef test_load():\n"
                    "    assert todo.load('- milk') == ['milk']\n"}])
    _record(recorded, "docs", summary="s", rationale="r",
            changes=[{"path": "README.md", "content": "# To-do\n"}])
    _record(recorded, "release_report", summary="s", recommendation="ship", highlights=[],
            risks=[], rollback_plan="revert the merge")
    project_file, scenario_file = tmp_path / "todo-project.yaml", tmp_path / "todo-scenario.yaml"
    project_file.write_text(yaml.safe_dump(TODO), encoding="utf-8")
    scenario_file.write_text(yaml.safe_dump({
        "id": "todo", "title": "To-do", "kind": "greenfield", "requirement": "Load to-do lists.",
        "project": str(project_file)}), encoding="utf-8")
    monkeypatch.setattr(runtime, "RECORDED_DIR", recorded)
    monkeypatch.setenv("ORCH_RUNS_DIR", str(tmp_path / "runs"))

    assert main(["run", str(scenario_file), "--approval", "deferred", "--run-id", "r"]) == 0
    project_file.write_text(yaml.safe_dump({**TODO, "packages": ["other"]}), encoding="utf-8")
    assert main(["approve", "r", "release_approval", "--by", "tester"]) == 0
    assert main(["resume", "r"]) == 0

    state = StateStore(tmp_path / "runs" / "orchestrator.db")
    assert state.get_run("r").status == "succeeded"
    assert "1 passed" in state.stage("r", "verify").output["summary"]
    started = [e for e in read_entries(tmp_path / "runs" / "r" / "audit.jsonl")
               if e["event"] in ("run_started", "run_resumed")]
    assert [e["data"]["project"]["packages"] for e in started] == [["todo"], ["todo"]]
    merged = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], check=True,
                            cwd=tmp_path / "runs" / "r" / "workspace",
                            capture_output=True, text=True,
                            creationflags=NO_WINDOW).stdout.split()
    assert "todo/__init__.py" in merged
