"""Score orchestration evidence and run independent HTTP checks."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from orchestrator.graph import Graph, GraphError, Stage
from orchestrator.runners import scrubbed_env
from orchestrator.state import StageRecord

CLARIFICATION_CHECK = "stakeholder clarification precedes design"
CONTRACT_CHECK = "independent API contract"


def _valid_task_plan(tasks: list[dict[str, Any]]) -> bool:
    """Check that a design task plan has all three owners and a valid dependency graph.

    Args:
        tasks: Task dictionaries with ``id``, ``title``, ``owner_stage`` and ``depends_on``.

    Returns:
        True when the owners are exactly implement, tests and docs, every task has an ID and
        a title, and the dependencies form a valid graph.
    """
    if {task["owner_stage"] for task in tasks} != {"implement", "tests", "docs"}:
        return False
    if not all(task["id"].strip() and task["title"].strip() for task in tasks):
        return False
    try:
        Graph(Stage(task["id"], task["owner_stage"], tuple(task["depends_on"])) for task in tasks)
    except GraphError:
        return False
    return True


def orchestration_checks(
    scenario: str, stages: dict[str, StageRecord], entries: list[dict[str, Any]],
) -> dict[str, bool]:
    """Score the orchestration evidence of one run against the expected behaviour.

    Args:
        scenario: Scenario name. ``brownfield`` and ``ambiguous`` add checks of their own.
        stages: Stage records of the run, keyed by stage name.
        entries: Audit log entries of the run, in order.

    Returns:
        Check descriptions mapped to whether each one passed.
    """
    def output(stage: str) -> dict[str, Any]:
        """Return the stored output of a stage, or an empty dictionary.

        Args:
            stage: Stage name.

        Returns:
            The stage output.
        """
        return stages[stage].output or {}

    def first(event: str, stage: str) -> int | None:
        """Find the first audit entry for an event and stage.

        Args:
            event: Audit event name.
            stage: Stage name.

        Returns:
            The entry's sequence number, or None if there is no such entry.
        """
        return next(
            (e["seq"] for e in entries if e["event"] == event and e["stage"] == stage), None,
        )

    criteria = (output("requirements").get("acceptance_criteria") or [])
    ids = {criterion["id"] for criterion in criteria}
    approval = first("approval_granted", "release_approval")
    merge = first("stage_started", "merge")
    release = output("release_report")
    checks = {
        "acceptance criteria have unique IDs and test mappings": (
            bool(ids) and len(ids) == len(criteria)
            and all(c["id"].strip() and c["criterion"].strip() for c in criteria)
            and ids.issubset(output("tests").get("covers", []))
        ),
        "task plan has valid dependencies and all three owners": (
            _valid_task_plan(output("design").get("tasks", []))
        ),
        "workspace tests passed": output("verify").get("passed") is True,
        "release has a ship recommendation and rollback plan": (
            release.get("recommendation") in {"ship", "ship_with_caution"}
            and bool(release.get("rollback_plan", "").strip())
        ),
        "release approval precedes local merge": (
            approval is not None and merge is not None and approval < merge
            and output("merge").get("mode") == "local_merge"
        ),
    }
    if scenario == "brownfield":
        design = output("design")
        known = output("codebase_index").get("modules", {})
        affected = set(design.get("impacted_modules", [])) & known.keys()
        checks["design identifies existing modules and computes blast radius"] = (
            bool(affected) and affected.issubset(design.get("blast_radius", []))
        )
    if scenario == "ambiguous":
        clarified = first("input_received", "clarify")
        design_started = first("stage_started", "design")
        checks[CLARIFICATION_CHECK] = (
            clarified is not None and design_started is not None and clarified < design_started
        )
        checks["amendment replans requirements and reuses the codebase index"] = (
            any(e["event"] == "requirement_amended" for e in entries)
            and any(e["event"] == "replan" and "requirements" in e["data"]["invalidated"]
                    and "codebase_index" in e["data"]["reused"] for e in entries)
        )
    return checks


def service_checks(scenario: str, run_dir: Path) -> tuple[bool, str]:
    """Run the independent API contract tests against a run's generated workspace.

    Runs the scenario's class in ``service_contract.py`` with pytest in a subprocess, using a
    scrubbed environment, and writes the output to ``contract.txt`` in the run directory.

    Args:
        scenario: Scenario name, which selects the contract test class.
        run_dir: The run directory, holding the ``workspace`` and ``pytest.ini``.

    Returns:
        A pair of whether every contract test passed and a short summary or failure reason.
    """
    workspace = run_dir / "workspace"
    env = scrubbed_env(workspace)
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(name, None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    contract = Path(__file__).with_name("service_contract.py")
    args = [
        sys.executable, "-P", "-m", "pytest", "-q", "-rA", "--noconftest",
        "--import-mode=importlib", "-p", "no:cacheprovider", "-c", str(run_dir / "pytest.ini"),
        f"{contract}::Test{scenario.title()}",
    ]
    path = run_dir / "contract.txt"
    try:
        proc = subprocess.run(  # noqa: S603 - fixed Python/pytest command and checked-in test path
            args, cwd=workspace, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90,
        )
    except subprocess.TimeoutExpired as exc:
        path.write_bytes((exc.stdout or b"") + (exc.stderr or b""))
        return False, "timed out after 90 seconds"
    path.write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        return False, f"pytest exit {proc.returncode}"
    # A candidate may accidentally raise pytest.skip at import or during a request.
    lines = proc.stdout.strip().splitlines()
    summary = lines[-1] if lines else ""
    if "passed" not in summary or "skipped" in summary or "xfailed" in summary:
        return False, "not all contract tests ran"
    return True, summary
