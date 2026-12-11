"""Core value types shared across the orchestrator."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class StageStatus(StrEnum):
    """Lifecycle state of one stage within a run."""
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # condition evaluated false; counts as satisfied for dependents
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_INPUT = "awaiting_input"

    @property
    def satisfied(self) -> bool:
        """Report whether dependents may proceed.

        Returns:
            True for succeeded and skipped stages.
        """
        return self in (StageStatus.SUCCEEDED, StageStatus.SKIPPED)

    @property
    def waiting_on_human(self) -> bool:
        """Report whether the stage is blocked on a person.

        Returns:
            True when awaiting approval or input.
        """
        return self in (StageStatus.AWAITING_APPROVAL, StageStatus.AWAITING_INPUT)


class RunStatus(StrEnum):
    """Overall state of a run."""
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
    """What a stage handler produced.

    Attributes:
        output: Structured result passed to downstream stages.
        changes: File changes proposed for the workspace. The engine validates and applies them.
        rationale: Short explanation recorded in the audit log.
        decisions: Decisions taken, recorded for lineage.
    """
    output: dict[str, Any]
    changes: list[FileChange] = field(default_factory=list)
    rationale: str = ""
    decisions: list[str] = field(default_factory=list)


class OrchestratorError(Exception):
    """Base class for errors the engine knows how to handle. Raised via its subclasses."""


class TransientError(OrchestratorError):
    """Raised for failures worth retrying as-is, such as timeouts, rate limits and provider 5xx."""


class GateFailure(OrchestratorError):
    """Raised when an entry or exit gate, or a policy check, fails.

    Retrying with feedback may fix it.

    Args:
        gate: Name of the gate or check that failed.
        detail: Why it failed.

    Attributes:
        gate: Name of the gate or check that failed.
        detail: Why it failed.
    """

    def __init__(self, gate: str, detail: str) -> None:
        super().__init__(f"{gate}: {detail}")
        self.gate = gate
        self.detail = detail


class PermanentError(OrchestratorError):
    """Raised when retrying will not help, such as misconfiguration or a refusal."""


def canonical_json(value: Any) -> str:
    """Serialise a value to deterministic compact JSON.

    Keys are sorted and values that are not JSON-native are converted with `str`, so equal data
    always yields the same text.

    Args:
        value: Any JSON-serialisable value.

    Returns:
        The JSON text.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_of(value: Any) -> str:
    """Hash a string, or the canonical JSON of any other value, with SHA-256.

    Args:
        value: A string (hashed as UTF-8) or a JSON-serialisable value.

    Returns:
        The hex digest.
    """
    data = value if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(data.encode()).hexdigest()
