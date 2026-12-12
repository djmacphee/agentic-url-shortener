"""Structured outputs for every agent. These schemas are the contracts between stages.

Every model response is validated against one of them. A response that does not validate never
reaches the next stage: it fails the attempt, and the validation errors go back to the agent as
feedback.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from orchestrator.types import FileChange


class Ambiguity(BaseModel):
    """An open question in the requirements, with a default the pipeline may assume.

    Attributes:
        id: Short stable id, e.g. A1.
        question: The question to put to a human.
        options: Candidate answers.
        default_assumption: What the pipeline assumes if no answer is given.
        blocking: True if plausible answers lead to different features, scope or behaviour.
    """
    id: str = Field(..., description="Short stable id, e.g. A1")
    question: str
    options: list[str] = []
    default_assumption: str
    blocking: bool = Field(..., description=(
        "True if plausible answers lead to different features, scope or user-visible behaviour"))


class AcceptanceCriterion(BaseModel):
    """A testable acceptance criterion.

    Attributes:
        id: Stable id, e.g. AC1.
        criterion: Given/When/Then statement.
    """
    id: str = Field(..., description="Stable id, e.g. AC1")
    criterion: str = Field(..., description="Given/When/Then statement")


class RequirementSpec(BaseModel):
    """Output of the requirements stage: the request normalised into an engineering problem.

    Attributes:
        summary: One-line summary.
        problem_statement: The problem being solved.
        functional: Functional requirements.
        non_functional: Non-functional requirements.
        acceptance_criteria: Testable criteria the tests must cover.
        ambiguities: Open questions, each with a default assumption.
        assumptions: Assumptions made.
        out_of_scope: Explicitly excluded work.
        risk_level: Overall risk rating.
        decisions: One-sentence record of each non-obvious choice.
    """
    summary: str
    problem_statement: str
    functional: list[str]
    non_functional: list[str]
    acceptance_criteria: list[AcceptanceCriterion]
    ambiguities: list[Ambiguity] = []
    assumptions: list[str] = []
    out_of_scope: list[str] = []
    risk_level: Literal["low", "medium", "high"]
    decisions: list[str] = []


class Task(BaseModel):
    """A unit of work in the design, owned by one downstream stage.

    Attributes:
        id: Task id.
        title: What the task is.
        owner_stage: The stage that carries it out.
        depends_on: Ids of tasks that must finish first.
    """
    id: str
    title: str
    owner_stage: Literal["implement", "tests", "docs"]
    depends_on: list[str] = []


class Risk(BaseModel):
    """A design risk with its rating and mitigation.

    Attributes:
        risk: Description of the risk.
        likelihood: How likely it is.
        impact: How severe it would be.
        mitigation: How it is reduced.
    """
    risk: str
    likelihood: Literal["low", "medium", "high"]
    impact: Literal["low", "medium", "high"]
    mitigation: str


class ApiEndpoint(BaseModel):
    """Structured HTTP endpoint contract shared by parallel implementation and test stages.

    Attributes:
        method: HTTP verb, such as GET, POST or DELETE.
        path: Route template, such as ``/links/{code}``.
        status_codes: Expected HTTP status codes, such as ``[201, 400, 409]``.
        request_fields: Notable request body or header fields, if any.
        response_fields: Notable response JSON fields, if any.
    """
    method: str
    path: str
    status_codes: list[int] = []
    request_fields: list[str] = []
    response_fields: list[str] = []


class DesignDoc(BaseModel):
    """Output of the design stage.

    Attributes:
        summary: One-line summary.
        approach: The chosen approach.
        components: Components involved.
        api_changes: Explicit API changes.
        api_contracts: Structured endpoint contracts shared by implement and tests.
        schema_changes: Explicit schema changes.
        migration_notes: Notes on migrating existing data or callers.
        impacted_modules: Dotted names of existing modules affected; used to compute blast radius.
        tasks: Work items owned by the implement, tests and docs stages.
        risks: Identified risks with mitigations.
        test_strategy: How the change will be verified.
        alternatives_considered: Alternatives that were rejected.
        decisions: One-sentence record of each non-obvious choice.
    """
    summary: str
    approach: str
    components: list[str]
    api_changes: list[str] = []
    api_contracts: list[ApiEndpoint] = []
    schema_changes: list[str] = []
    migration_notes: str = ""
    impacted_modules: list[str] = Field(default=[], description="Dotted module names")
    tasks: list[Task]
    risks: list[Risk]
    test_strategy: str
    alternatives_considered: list[str] = []
    decisions: list[str] = []


class CodeChangeSet(BaseModel):
    """Output of the implement and docs stages: full-file changes to apply.

    Attributes:
        summary: One-line summary of the change.
        rationale: Why the change is made this way.
        changes: Full file contents for each changed file.
        decisions: One-sentence record of each non-obvious choice.
    """
    summary: str
    rationale: str
    changes: list[FileChange] = Field(..., description="Full file contents for each changed file")
    decisions: list[str] = []


class TestChangeSet(CodeChangeSet):
    """Output of the test stage: a change set plus the criteria it covers.

    Attributes:
        covers: Acceptance-criterion ids these tests verify.
    """
    covers: list[str] = Field(..., description="Acceptance-criterion ids these tests verify")


class ReleaseReport(BaseModel):
    """Output of the release stage: readiness judgement with a rollback plan.

    Attributes:
        summary: One-line summary.
        recommendation: Whether to ship, ship with caution, or not ship.
        highlights: Notable positives.
        risks: Remaining risks.
        rollback_plan: Concrete steps to roll back.
        follow_ups: Suggested later work.
    """
    summary: str
    recommendation: Literal["ship", "ship_with_caution", "do_not_ship"]
    highlights: list[str]
    risks: list[str]
    rollback_plan: str
    follow_ups: list[str] = []
