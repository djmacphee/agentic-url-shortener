"""SDLC agent roles.

Each agent turns a StageContext (the requirement, upstream outputs, decision lineage, retry
feedback, and the relevant files) into a prompt, then gets back a schema-validated result.
Agents only *propose*. The engine applies changes, runs gates and enforces policy. That is the
autonomy boundary.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from agents.llm.provider import LLMProvider, LLMRequest
from agents.schemas import (
    CodeChangeSet,
    DesignDoc,
    ReleaseReport,
    RequirementSpec,
    TestChangeSet,
)
from orchestrator.codebase import blast_radius
from orchestrator.types import FileChange, StageResult

if TYPE_CHECKING:
    from orchestrator.engine import Handler, StageContext

COMMON_RULES = """You are one agent in a governed software delivery pipeline for a Python/FastAPI
URL shortener (SQLAlchemy 2, Pydantic 2, pytest). Humans approve high-impact steps.
Rules:
- Output must match the requested schema exactly.
- Never include secrets, credentials or tokens. Never disable TLS verification.
- Only use these third-party packages: fastapi, starlette, pydantic, sqlalchemy, uvicorn, httpx,
  pytest. Use the standard library otherwise.
- Record every non-obvious choice in `decisions` as one sentence each."""


def _section(title: str, body: Any) -> str:
    if not body:
        return ""
    text = body if isinstance(body, str) else json.dumps(body, indent=2, default=str)
    return f"\n## {title}\n{text}\n"


def _feedback(ctx: StageContext) -> str:
    if not ctx.feedback:
        return ""
    return _section(
        "Feedback from the previous attempt (fix these problems)", ctx.feedback[:6000]
    )


def _lineage(ctx: StageContext) -> str:
    decisions = [f"- [{e['stage']}] {e['data']['decision']}" for e in ctx.lineage][-40:]
    return _section("Decisions made so far", "\n".join(decisions))


def _files(ctx: StageContext, prefixes: tuple[str, ...]) -> str:
    files = ctx.workspace.read_files(prefixes)
    if not files:
        return _section("Existing files", "(none: greenfield)")
    return "".join(f"\n### {p}\n```\n{c}\n```\n" for p, c in files.items())


class Agent:
    name: str
    schema: type[BaseModel]
    system: str

    def __init__(self, provider: LLMProvider) -> None:
        self.provider = provider

    def prompt(self, ctx: StageContext) -> str:
        raise NotImplementedError

    def to_result(self, ctx: StageContext, out: BaseModel) -> StageResult:
        data = out.model_dump(mode="json")
        changes = [FileChange(**c) for c in data.pop("changes", [])]
        if changes:
            data["files"] = [c.path for c in changes]
        return StageResult(output=data, changes=changes, rationale=data.get("summary", ""),
                           decisions=data.get("decisions", []))

    def __call__(self, ctx: StageContext) -> StageResult:
        req = LLMRequest(agent=self.name, stage_id=ctx.stage.id, scenario=ctx.scenario,
                         invocation=ctx.invocation, system=f"{COMMON_RULES}\n\n{self.system}",
                         prompt=self.prompt(ctx))
        return self.to_result(ctx, self.provider.complete(req, self.schema))


class RequirementsAgent(Agent):
    name, schema = "requirements_agent", RequirementSpec
    system = """Role: requirements analyst. Normalise the request into a clear engineering problem.
Write testable acceptance criteria (Given/When/Then, ids AC1..). List every ambiguity. Mark one
`blocking` only if a reasonable default would risk building the wrong thing. Give each a default
assumption."""

    def prompt(self, ctx: StageContext) -> str:
        return (_section("Requirement", ctx.requirement) + _feedback(ctx)
                + "\nProduce the requirement specification.")


class DesignAgent(Agent):
    name, schema = "design_agent", DesignDoc
    system = """Role: software architect. Produce a design that satisfies every acceptance
criterion. For existing code, name the impacted modules exactly as they appear in the codebase
index (dotted module names). List API and schema changes explicitly. Break the work into tasks
owned by implement/tests/docs. Identify risks with mitigations, and the alternatives you
rejected."""

    def prompt(self, ctx: StageContext) -> str:
        index = ctx.upstream.get("codebase_index", {})
        return (
            _section("Requirement", ctx.requirement)
            + _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Human clarifications", ctx.upstream.get("clarify", {}).get("answers"))
            + _section("Codebase index", {k: index.get(k) for k in ("modules", "routes", "models")})
            + _lineage(ctx) + _feedback(ctx) + "\nProduce the design."
        )

    def to_result(self, ctx: StageContext, out: BaseModel) -> StageResult:
        result = super().to_result(ctx, out)
        index = ctx.upstream.get("codebase_index", {})
        # The blast radius is computed from the real import graph, not by the model.
        result.output["blast_radius"] = blast_radius(index, result.output["impacted_modules"])
        return result


class ImplementAgent(Agent):
    name, schema = "implement_agent", CodeChangeSet
    system = """Role: senior engineer. Implement the design in production-quality code under
shortener/. Return the FULL new content of every file you change. Keep the existing style:
type hints, small functions, docstrings for modules. Tests are written by another agent."""

    def prompt(self, ctx: StageContext) -> str:
        return (
            _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Design", ctx.upstream.get("design"))
            + _lineage(ctx) + _feedback(ctx)
            + "\n## Current source\n" + _files(ctx, ("shortener/",))
            + "\nReturn the change set."
        )


class TestAgent(Agent):
    name, schema = "test_agent", TestChangeSet
    system = """Role: test engineer. Write pytest unit and integration tests under tests/ that
verify every acceptance criterion. Use fastapi.testclient.TestClient against
shortener.app.create_app(Settings(database_url="sqlite://")). Report the criteria ids you cover in
`covers`. Return the FULL content of every test file you change."""

    def prompt(self, ctx: StageContext) -> str:
        return (
            _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Design", ctx.upstream.get("design"))
            + _feedback(ctx)
            + "\n## Current tests\n" + _files(ctx, ("tests/",))
            + "\nReturn the test change set."
        )


class DocsAgent(Agent):
    name, schema = "docs_agent", CodeChangeSet
    system = """Role: technical writer. Document the change for operators and API consumers:
endpoints, configuration, behaviour changes, and operational notes. Write under docs/ or
README.md."""

    def prompt(self, ctx: StageContext) -> str:
        return (
            _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Design", ctx.upstream.get("design"))
            + "\n## Current docs\n" + _files(ctx, ("docs/", "README.md"))
            + _feedback(ctx) + "\nReturn the documentation change set."
        )


class ReleaseAgent(Agent):
    name, schema = "release_agent", ReleaseReport
    system = """Role: release manager. Judge release readiness from the evidence: test results,
security findings, the diff size, and the design's risks. Recommend ship / ship_with_caution /
do_not_ship and justify it. Give a concrete rollback plan."""

    def prompt(self, ctx: StageContext) -> str:
        return (
            _section("Requirement", ctx.requirement)
            + _section("Design risks", ctx.upstream.get("design", {}).get("risks"))
            + _section("Verification", {k: ctx.upstream.get("verify", {}).get(k)
                                        for k in ("passed", "summary")})
            + _section("Security scan", ctx.upstream.get("security_scan"))
            + _lineage(ctx) + "\nProduce the release-readiness report."
        )

    def to_result(self, ctx: StageContext, out: BaseModel) -> StageResult:
        result = super().to_result(ctx, out)
        result.output["markdown"] = render_release_markdown(ctx, result.output)
        return result


def render_release_markdown(ctx: StageContext, report: dict[str, Any]) -> str:
    """Facts come from stage outputs (deterministic). The narrative comes from the agent."""
    up = ctx.upstream
    scan = up.get("security_scan", {})
    stat = scan.get("diffstat", {})
    req = up.get("requirements", {})
    lines = [
        f"# Release readiness: {ctx.scenario} (run {ctx.run_id})",
        "",
        f"**Recommendation:** `{report['recommendation']}`",
        "",
        report["summary"],
        "",
        "## Evidence",
        f"- Tests: {up.get('verify', {}).get('summary', 'n/a')}",
        f"- Security scan: {scan.get('summary', 'n/a')}",
        f"- Diff vs base: {stat.get('files', 0)} files, +{stat.get('insertions', 0)}"
        f"/-{stat.get('deletions', 0)}",
        f"- Acceptance criteria: {', '.join(c['id'] for c in req.get('acceptance_criteria', []))}",
        f"- Covered by tests: {', '.join(up.get('tests', {}).get('covers', []))}",
        "",
        "## Highlights", *[f"- {h}" for h in report["highlights"]],
        "", "## Risks", *[f"- {r}" for r in report["risks"]],
        "", "## Rollback plan", report["rollback_plan"],
    ]
    if report.get("follow_ups"):
        lines += ["", "## Follow-ups", *[f"- {f}" for f in report["follow_ups"]]]
    return "\n".join(lines) + "\n"


def make_agent_handlers(provider: LLMProvider) -> dict[str, Handler]:
    agents: list[Agent] = [
        RequirementsAgent(provider), DesignAgent(provider), ImplementAgent(provider),
        TestAgent(provider), DocsAgent(provider), ReleaseAgent(provider),
    ]
    handlers: dict[str, Handler] = {}
    for agent in agents:
        handlers[agent.name] = agent
    return handlers
