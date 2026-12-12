"""Named entry and exit gates.

Entry gates decide whether a stage may *start*. Exit gates decide whether its result may be
*accepted*. A failing exit gate raises GateFailure, which the engine turns into a rollback plus a
retry with feedback (or a rework of an upstream stage).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from orchestrator.graph import Graph, GraphError, Stage
from orchestrator.runners import compile_python

if TYPE_CHECKING:
    from orchestrator.engine import StageContext
    from orchestrator.types import StageResult

GateFn = Callable[["StageContext", "StageResult | None"], tuple[bool, str]]


def requirements_clear(ctx: StageContext, _: StageResult | None) -> tuple[bool, str]:
    """Check that every blocking ambiguity in the requirements has been answered.

    Design may not start while blocking ambiguities are unanswered.

    Args:
        ctx: Context of the stage about to start.

    Returns:
        A pair of whether the gate passed and a detail message.
    """
    spec = ctx.upstream.get("requirements", {})
    blocking = [a for a in spec.get("ambiguities", []) if a.get("blocking")]
    if not blocking:
        return True, "no blocking ambiguities"
    answers = ctx.upstream.get("clarify", {}).get("answers", {})
    missing = [a["id"] for a in blocking if a["id"] not in answers]
    return (not missing), (f"unanswered: {missing}" if missing else "all ambiguities resolved")


def has_changes(_: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that the stage proposed at least one file change.

    Args:
        result: The stage result, if any.

    Returns:
        A pair of whether the gate passed and a detail message.
    """
    n = len(result.changes) if result else 0
    return n > 0, f"{n} file change(s)"


def python_compiles(ctx: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that every proposed Python file compiles.

    Args:
        ctx: Unused stage context.
        result: The stage result, if any.

    Returns:
        A pair of whether the gate passed and the compiler errors or a summary.
    """
    if result is None:
        return True, "nothing to compile"
    files = {c.path: c.content for c in result.changes if c.action == "write"}
    check = compile_python(files)
    return check.passed, check.output or check.summary


def tests_pass(_: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that the test run in the result passed.

    Args:
        result: The test stage result, if any.

    Returns:
        A pair of whether the gate passed and the summary, with the output tail on failure.
    """
    out = result.output if result else {}
    detail = out.get("summary", "")
    if not out.get("passed"):
        detail += "\n" + out.get("output_tail", "")
    return bool(out.get("passed")), detail


def no_blocking_findings(_: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that the result contains no blocking policy findings.

    Args:
        result: The scan stage result, if any.

    Returns:
        A pair of whether the gate passed and the number of blocking findings.
    """
    findings = (result.output if result else {}).get("findings", [])
    blocking = [f for f in findings if f["severity"] == "block"]
    return not blocking, f"{len(blocking)} blocking finding(s)"


def acceptance_criteria_covered(ctx: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that every acceptance criterion is mapped to at least one test.

    Args:
        ctx: Context supplying the requirements from upstream.
        result: The test stage result, whose `covers` output lists criterion ids.

    Returns:
        A pair of whether the gate passed and the uncovered criteria, if any.
    """
    spec = ctx.upstream.get("requirements", {})
    criteria = {c["id"] for c in spec.get("acceptance_criteria", [])}
    covered = set((result.output if result else {}).get("covers", []))
    missing = sorted(criteria - covered)
    return (not missing), (f"uncovered criteria: {missing}" if missing else "all criteria covered")


def deployment_succeeded(_: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that a deployment was promoted rather than rolled back.

    Args:
        result: The deploy stage result, if any.

    Returns:
        A pair of whether the gate passed and the outcome, with the reason on a rollback.
    """
    out = result.output if result else {}
    ok = out.get("outcome") == "promoted"
    return ok, out.get("summary", "no deployment result")


def validate_task_plan(tasks: list[dict[str, Any]]) -> tuple[bool, str]:
    """Validate that a design task plan covers all three owners and forms an acyclic graph.

    Args:
        tasks: Task dicts with ``id``, ``title``, ``owner_stage`` and optional ``depends_on``.

    Returns:
        A pair of whether the plan is valid and a short summary or failure reason.
    """
    if not tasks:
        return False, "task plan is empty"
    required_owners = {"implement", "tests", "docs"}
    owners = {t.get("owner_stage") for t in tasks}
    if owners != required_owners:
        missing = sorted(required_owners - owners)
        extra = sorted(o for o in owners - required_owners if o is not None)
        return False, (
            f"task owners must cover implement/tests/docs (missing={missing}, extra={extra})"
        )
    if not all(str(t.get("id", "")).strip() and str(t.get("title", "")).strip() for t in tasks):
        return False, "every task must have a non-empty id and title"
    try:
        Graph(Stage(t["id"], t["owner_stage"], tuple(t.get("depends_on", ()))) for t in tasks)
    except GraphError as exc:
        return False, f"invalid task dependency graph: {exc}"
    return True, f"{len(tasks)} valid tasks"


def valid_task_plan(_: StageContext, result: StageResult | None) -> tuple[bool, str]:
    """Check that the design stage produced a valid, acyclic task decomposition.

    Args:
        result: The design stage result, whose `tasks` output lists decomposed work items.

    Returns:
        A pair of whether the gate passed and a detail message.
    """
    tasks = (result.output if result else {}).get("tasks", [])
    return validate_task_plan(tasks)


GATES: dict[str, GateFn] = {
    "deployment_succeeded": deployment_succeeded,
    "requirements_clear": requirements_clear,
    "has_changes": has_changes,
    "python_compiles": python_compiles,
    "tests_pass": tests_pass,
    "no_blocking_findings": no_blocking_findings,
    "acceptance_criteria_covered": acceptance_criteria_covered,
    "valid_task_plan": valid_task_plan,
}
