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
    """Render a titled markdown section for a prompt, or an empty string when the body is empty.

    Args:
        title: Heading text for the section.
        body: Section content. Strings are used as-is; other values are dumped as indented JSON.

    Returns:
        The section as markdown, or "" when `body` is falsy.
    """
    if not body:
        return ""
    text = body if isinstance(body, str) else json.dumps(body, indent=2, default=str)
    return f"\n## {title}\n{text}\n"


def _feedback(ctx: StageContext) -> str:
    """Render the previous attempt's failure feedback as a prompt section.

    Args:
        ctx: Stage context; its `feedback` text is truncated to 6000 characters.

    Returns:
        The feedback section, or "" on a first attempt.
    """
    if not ctx.feedback:
        return ""
    return _section(
        "Feedback from the previous attempt (fix these problems)", ctx.feedback[:6000]
    )


def _lineage(ctx: StageContext) -> str:
    """Render the most recent decisions made by earlier stages as a prompt section.

    Args:
        ctx: Stage context whose `lineage` holds the decision audit entries.

    Returns:
        A bulleted section of up to the last 40 decisions, or "" when there are none.
    """
    decisions = [f"- [{e['stage']}] {e['data']['decision']}" for e in ctx.lineage][-40:]
    return _section("Decisions made so far", "\n".join(decisions))


def _files(ctx: StageContext, prefixes: tuple[str, ...]) -> str:
    """Render existing workspace files under the given prefixes as fenced code blocks.

    Reads from the run workspace; nothing is written.

    Args:
        ctx: Stage context providing the workspace.
        prefixes: Path prefixes (directories or file names) to include.

    Returns:
        One fenced block per file, or a "(none: greenfield)" section when nothing matches.
    """
    files = ctx.workspace.read_files(prefixes)
    if not files:
        return _section("Existing files", "(none: greenfield)")
    return "".join(f"\n### {p}\n```\n{c}\n```\n" for p, c in files.items())


class Agent:
    """Base class for an SDLC agent: builds a prompt, calls the provider, converts the result.

    Subclasses set `name`, `schema` and `system` and implement `prompt`. An instance is a stage
    handler: the engine calls it with a StageContext and receives a StageResult. Agents only
    propose changes; the engine applies them.

    Args:
        provider: The model provider used for every completion.

    Attributes:
        name: Agent identifier, also used as the handler name and in recorded fixtures.
        schema: Pydantic model the model output is validated against.
        system: Role-specific system prompt, appended to COMMON_RULES.
        provider: The model provider used for every completion.
    """
    name: str
    schema: type[BaseModel]
    system: str

    def __init__(self, provider: LLMProvider) -> None:
        self.provider = provider

    def prompt(self, ctx: StageContext) -> str:
        """Build the user prompt for this stage.

        Args:
            ctx: Stage context with the requirement, upstream outputs, lineage and feedback.

        Returns:
            The prompt text sent to the model.

        Raises:
            NotImplementedError: Always, in the base class; subclasses must override.
        """
        raise NotImplementedError

    def to_result(self, ctx: StageContext, out: BaseModel) -> StageResult:
        """Convert a validated model output into a StageResult.

        File changes are split out of the output into `changes`, and their paths are recorded under
        `files`. The summary becomes the rationale and `decisions` are carried over.

        Args:
            ctx: Stage context (unused by the base implementation; available to overrides).
            out: The schema-validated model output.

        Returns:
            The stage result for the engine to apply and record.
        """
        data = out.model_dump(mode="json")
        changes = [FileChange(**c) for c in data.pop("changes", [])]
        if changes:
            data["files"] = [c.path for c in changes]
        return StageResult(output=data, changes=changes, rationale=data.get("summary", ""),
                           decisions=data.get("decisions", []))

    def __call__(self, ctx: StageContext) -> StageResult:
        """Run the agent for one stage attempt.

        Calls the model provider, which may make a network request to an LLM API or read a recorded
        fixture, and validates the response against the agent's schema.

        Args:
            ctx: Stage context for the current attempt.

        Returns:
            The converted stage result.
        """
        req = LLMRequest(agent=self.name, stage_id=ctx.stage.id, scenario=ctx.scenario,
                         invocation=ctx.invocation, system=f"{COMMON_RULES}\n\n{self.system}",
                         prompt=self.prompt(ctx))
        return self.to_result(ctx, self.provider.complete(req, self.schema))


class RequirementsAgent(Agent):
    """Agent that turns the raw request into a specification with acceptance criteria."""
    name, schema = "requirements_agent", RequirementSpec
    system = """Role: requirements analyst. Normalise the request into a clear engineering problem.
Write testable acceptance criteria (Given/When/Then, ids AC1..). List every ambiguity. Mark one
`blocking` only if a reasonable default would risk building the wrong thing. Give each a default
assumption."""

    def prompt(self, ctx: StageContext) -> str:
        """Build the prompt for the requirements stage.

        Args:
            ctx: Stage context; uses the requirement and any retry feedback.

        Returns:
            The prompt text.
        """
        return (_section("Requirement", ctx.requirement) + _feedback(ctx)
                + "\nProduce the requirement specification.")


class DesignAgent(Agent):
    """Agent that produces the design document and task breakdown."""
    name, schema = "design_agent", DesignDoc
    system = """Role: software architect. Produce a design that satisfies every acceptance
criterion. For existing code, name the impacted modules exactly as they appear in the codebase
index (dotted module names). List API and schema changes explicitly and populate `api_contracts`
with exact HTTP methods, paths, status codes and fields so parallel implement and test stages stay
aligned. Break the work into tasks owned by implement/tests/docs. Identify risks with mitigations,
and the alternatives you rejected."""

    def prompt(self, ctx: StageContext) -> str:
        """Build the prompt for the design stage.

        Args:
            ctx: Stage context; uses requirements, clarifications, codebase index, lineage, retries.

        Returns:
            The prompt text.
        """
        index = ctx.upstream.get("codebase_index", {})
        return (
            _section("Requirement", ctx.requirement)
            + _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Human clarifications", ctx.upstream.get("clarify", {}).get("answers"))
            + _section("Codebase index", {k: index.get(k) for k in ("modules", "routes", "models")})
            + _lineage(ctx) + _feedback(ctx) + "\nProduce the design."
        )

    def to_result(self, ctx: StageContext, out: BaseModel) -> StageResult:
        """Convert the design and add the computed blast radius.

        The blast radius comes from the real import graph in the codebase index, not from the model.

        Args:
            ctx: Stage context providing the codebase index.
            out: The validated DesignDoc.

        Returns:
            The stage result with `blast_radius` added to its output.
        """
        result = super().to_result(ctx, out)
        index = ctx.upstream.get("codebase_index", {})
        # The blast radius is computed from the real import graph, not by the model.
        result.output["blast_radius"] = blast_radius(index, result.output["impacted_modules"])
        return result


class ImplementAgent(Agent):
    """Agent that writes the production code for the design."""
    name, schema = "implement_agent", CodeChangeSet
    system = """Role: senior engineer. Implement the design in production-quality code under
shortener/. Return the FULL new content of every file you change. Keep the existing style:
type hints, small functions, docstrings for modules. Tests are written by another agent."""

    def prompt(self, ctx: StageContext) -> str:
        """Build the prompt for the implementation stage.

        Args:
            ctx: Stage context; uses the requirements, design, lineage, feedback and current source.

        Returns:
            The prompt text.
        """
        return (
            _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Design", ctx.upstream.get("design"))
            + _lineage(ctx) + _feedback(ctx)
            + "\n## Current source\n" + _files(ctx, ("shortener/",))
            + "\nReturn the change set."
        )


class TestAgent(Agent):
    """Agent that writes the tests verifying the acceptance criteria."""
    name, schema = "test_agent", TestChangeSet
    system = """Role: test engineer. Write pytest unit and integration tests under tests/ that
verify every acceptance criterion. Use fastapi.testclient.TestClient against
shortener.app.create_app(Settings(database_url="sqlite://")). Report the criteria ids you cover in
`covers`. Return the FULL content of every test file you change."""

    def prompt(self, ctx: StageContext) -> str:
        """Build the prompt for the test-writing stage.

        Args:
            ctx: Stage context; uses the requirements, design, lineage, feedback and current tests.

        Returns:
            The prompt text.
        """
        return (
            _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Design", ctx.upstream.get("design"))
            + _lineage(ctx) + _feedback(ctx)
            + "\n## Current tests\n" + _files(ctx, ("tests/",))
            + "\nReturn the test change set."
        )


class DocsAgent(Agent):
    """Agent that documents the change for operators and API consumers."""
    name, schema = "docs_agent", CodeChangeSet
    system = """Role: technical writer. Document the change for operators and API consumers:
endpoints, configuration, behaviour changes, and operational notes. Write under docs/ or
README.md."""

    def prompt(self, ctx: StageContext) -> str:
        """Build the prompt for the documentation stage.

        Args:
            ctx: Stage context; uses the requirements, design, lineage, feedback and current docs.

        Returns:
            The prompt text.
        """
        return (
            _section("Requirement specification", ctx.upstream.get("requirements"))
            + _section("Design", ctx.upstream.get("design"))
            + _lineage(ctx)
            + "\n## Current docs\n" + _files(ctx, ("docs/", "README.md"))
            + _feedback(ctx) + "\nReturn the documentation change set."
        )


class ReleaseAgent(Agent):
    """Agent that judges release readiness and proposes a rollback plan."""
    name, schema = "release_agent", ReleaseReport
    system = """Role: release manager. Judge release readiness from the evidence: test results,
security findings, the diff size, and the design's risks. Recommend ship / ship_with_caution /
do_not_ship and justify it. Give a concrete rollback plan."""

    def prompt(self, ctx: StageContext) -> str:
        """Build the prompt for the release-readiness stage.

        Args:
            ctx: Stage context; uses requirement, design risks, verification, security scan.

        Returns:
            The prompt text.
        """
        return (
            _section("Requirement", ctx.requirement)
            + _section("Design risks", ctx.upstream.get("design", {}).get("risks"))
            + _section("Verification", {k: ctx.upstream.get("verify", {}).get(k)
                                        for k in ("passed", "summary")})
            + _section("Security scan", ctx.upstream.get("security_scan"))
            + _lineage(ctx) + "\nProduce the release-readiness report."
        )

    def to_result(self, ctx: StageContext, out: BaseModel) -> StageResult:
        """Convert the report and attach the rendered release markdown.

        Args:
            ctx: Stage context providing the upstream evidence.
            out: The validated ReleaseReport.

        Returns:
            The stage result with `markdown` added to its output.
        """
        result = super().to_result(ctx, out)
        result.output["markdown"] = render_release_markdown(ctx, result.output)
        return result


def render_release_markdown(ctx: StageContext, report: dict[str, Any]) -> str:
    """Render the release-readiness report as markdown.

    Facts come from stage outputs (deterministic). The narrative comes from the agent.

    Args:
        ctx: Stage context providing the scenario, run id and upstream outputs.
        report: The agent's report output (recommendation, summary, highlights, risks, rollback).

    Returns:
        The markdown document, ending with a newline.
    """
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
    """Build the stage handlers for all SDLC agents.

    Args:
        provider: The model provider shared by every agent.

    Returns:
        A mapping from agent name to the callable handler.
    """
    agents: list[Agent] = [
        RequirementsAgent(provider), DesignAgent(provider), ImplementAgent(provider),
        TestAgent(provider), DocsAgent(provider), ReleaseAgent(provider),
    ]
    handlers: dict[str, Handler] = {}
    for agent in agents:
        handlers[agent.name] = agent
    return handlers
