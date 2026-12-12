"""The SDLC workflow definition: stages, dependencies, gates and conditions.

    requirements ─┐                       ┌─ implement ─┐
                  ├─ clarify? ─ design ─┬─┤             ├─ verify ─┐
    codebase_index┘     schema_approval?┘ └─ tests ─────┘   ↺ rework│
                                        └─ docs ───────────────────┴─ security_scan
                                              ─ release_report ─ release_approval ─ merge

`?` marks a conditional stage (skipped when its condition is false). `↺` marks the non-linear rework
loop: a failed verify sends work back to `implement` with the failing test output as feedback.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from orchestrator.graph import Graph, RetryPolicy, Stage
from orchestrator.project import Project, load_project

if TYPE_CHECKING:
    from orchestrator.engine import StageContext


def has_blocking_ambiguities(ctx: StageContext) -> tuple[bool, str]:
    """Decide whether the requirements contain blocking ambiguities.

    Args:
        ctx: Context supplying the requirements from upstream.

    Returns:
        A pair of whether the clarify stage should run and the reason.
    """
    amb = ctx.upstream.get("requirements", {}).get("ambiguities", [])
    blocking = [a["id"] for a in amb if a.get("blocking")]
    return bool(blocking), (f"blocking ambiguities: {blocking}" if blocking
                            else "requirements are unambiguous")


def has_schema_changes(ctx: StageContext) -> tuple[bool, str]:
    """Decide whether the design contains database schema changes.

    Args:
        ctx: Context supplying the design from upstream.

    Returns:
        A pair of whether schema approval is needed and the reason.
    """
    changes = ctx.upstream.get("design", {}).get("schema_changes", [])
    return bool(changes), (f"{len(changes)} schema change(s) need DBA/owner sign-off"
                           if changes else "no schema changes")


CONDITIONS: dict[str, Callable[[StageContext], tuple[bool, str]]] = {
    "has_blocking_ambiguities": has_blocking_ambiguities,
    "has_schema_changes": has_schema_changes,
}


def build_sdlc_graph(project: Project | None = None) -> Graph:
    """Build the SDLC stage graph.

    The project only decides which source paths `implement` may change; the stages are the same.

    Args:
        project: Target project. Defaults to the default project.

    Returns:
        The graph of stages from requirements through merge.
    """
    project = project or load_project()
    llm_retry = RetryPolicy(max_attempts=3, backoff_base_s=0.5)
    return Graph([
        Stage("requirements", "requirements_agent", reads_requirement=True,
              description="Interpret intent, list ambiguities, define acceptance criteria",
              exit_gates=(), retry=llm_retry),
        Stage("codebase_index", "codebase_index", kind="check",
              description="Static analysis of the existing codebase (brownfield reasoning)"),
        Stage("clarify", "clarification", deps=("requirements",), kind="human",
              condition="has_blocking_ambiguities",
              description="Human answers blocking ambiguities"),
        Stage("design", "design_agent", deps=("requirements", "clarify", "codebase_index"),
              entry_gates=("requirements_clear",), exit_gates=("valid_task_plan",),
              retry=llm_retry,
              description="Architecture, API/schema changes, task breakdown, risks"),
        Stage("schema_approval", "approval", deps=("design",), kind="human", impact="high",
              condition="has_schema_changes",
              description="Human sign-off on database schema changes"),
        Stage("implement", "implement_agent", deps=("design", "schema_approval"),
              mutates_workspace=True, allowed_paths=(*project.source_paths, "requirements.txt"),
              exit_gates=("has_changes", "python_compiles"), retry=llm_retry,
              description="Write production code"),
        Stage("tests", "test_agent", deps=("design", "schema_approval"),
              mutates_workspace=True, allowed_paths=("tests/",),
              exit_gates=("has_changes", "python_compiles", "acceptance_criteria_covered"),
              retry=llm_retry, description="Write unit/integration tests from acceptance criteria"),
        Stage("docs", "docs_agent", deps=("design",), fallback="docs_template",
              mutates_workspace=True, allowed_paths=("docs/", "README.md"),
              exit_gates=("has_changes",), retry=llm_retry,
              description="API and operational documentation"),
        Stage("verify", "run_tests", deps=("implement", "tests"), kind="check",
              exit_gates=("tests_pass",), retry=RetryPolicy(max_attempts=1),
              rework_target="implement", max_rework=2, timeout_s=300,
              description="Run the test suite; on failure rework implementation"),
        Stage("security_scan", "security_scan", deps=("verify", "docs"), kind="check",
              exit_gates=("no_blocking_findings",), retry=RetryPolicy(max_attempts=1),
              description="Policy scan of the full diff against base"),
        Stage("release_report", "release_agent", deps=("security_scan",), retry=llm_retry,
              description="Release-readiness report: changes, risks, rollback plan"),
        Stage("release_approval", "approval", deps=("release_report",), kind="human",
              impact="high", description="Human go/no-go for release"),
        Stage("merge", "merge", deps=("release_approval",), kind="release",
              retry=RetryPolicy(max_attempts=1),
              description="Merge agent branch to base (or open a PR)"),
    ])
