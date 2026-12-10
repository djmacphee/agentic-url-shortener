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
    id: str = Field(..., description="Short stable id, e.g. A1")
    question: str
    options: list[str] = []
    default_assumption: str
    blocking: bool = Field(..., description="True if design cannot proceed without an answer")


class AcceptanceCriterion(BaseModel):
    id: str = Field(..., description="Stable id, e.g. AC1")
    criterion: str = Field(..., description="Given/When/Then statement")


class RequirementSpec(BaseModel):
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
    id: str
    title: str
    owner_stage: Literal["implement", "tests", "docs"]
    depends_on: list[str] = []


class Risk(BaseModel):
    risk: str
    likelihood: Literal["low", "medium", "high"]
    impact: Literal["low", "medium", "high"]
    mitigation: str


class DesignDoc(BaseModel):
    summary: str
    approach: str
    components: list[str]
    api_changes: list[str] = []
    schema_changes: list[str] = []
    migration_notes: str = ""
    impacted_modules: list[str] = Field(default=[], description="Dotted module names")
    tasks: list[Task]
    risks: list[Risk]
    test_strategy: str
    alternatives_considered: list[str] = []
    decisions: list[str] = []


class CodeChangeSet(BaseModel):
    summary: str
    rationale: str
    changes: list[FileChange] = Field(..., description="Full file contents for each changed file")
    decisions: list[str] = []


class TestChangeSet(CodeChangeSet):
    covers: list[str] = Field(..., description="Acceptance-criterion ids these tests verify")


class ReleaseReport(BaseModel):
    summary: str
    recommendation: Literal["ship", "ship_with_caution", "do_not_ship"]
    highlights: list[str]
    risks: list[str]
    rollback_plan: str
    follow_ups: list[str] = []
