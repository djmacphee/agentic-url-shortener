"""Core value types shared across the orchestrator."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # condition evaluated false; counts as satisfied for dependents
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_INPUT = "awaiting_input"

    @property
    def satisfied(self) -> bool:
        return self in (StageStatus.SUCCEEDED, StageStatus.SKIPPED)

    @property
    def waiting_on_human(self) -> bool:
        return self in (StageStatus.AWAITING_APPROVAL, StageStatus.AWAITING_INPUT)


class RunStatus(StrEnum):
    RUNNING = "running"
    PAUSED = "paused"  # waiting on a human; resumable
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"  # safe-stop (kill switch, signal, or failure budget); resumable


class FileChange(BaseModel):
    """A proposed change to one file. Agents only *propose*. The engine validates and applies."""

    path: str = Field(..., description="POSIX path relative to the workspace root.")
    action: Literal["write", "delete"] = "write"
    content: str = ""


@dataclass
class StageResult:
    output: dict[str, Any]
    changes: list[FileChange] = field(default_factory=list)
    rationale: str = ""
    decisions: list[str] = field(default_factory=list)


class OrchestratorError(Exception):
    """Base class for errors the engine knows how to handle."""


class TransientError(OrchestratorError):
    """Worth retrying as-is (timeouts, rate limits, provider 5xx)."""


class GateFailure(OrchestratorError):
    """An entry or exit gate (or a policy check) failed. Retrying with feedback may fix it."""

    def __init__(self, gate: str, detail: str) -> None:
        super().__init__(f"{gate}: {detail}")
        self.gate = gate
        self.detail = detail


class PermanentError(OrchestratorError):
    """Retrying will not help (misconfiguration, missing fixture, refusal)."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_of(value: Any) -> str:
    data = value if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(data.encode()).hexdigest()
