"""Human checkpoints: approvals and clarifications.

The engine always checks the state store first for a decision recorded against the stage's current
input hash (for example from `orch approve`). Only then does it ask the configured gateway. A
gateway that returns None defers: the stage waits and the run pauses until a human acts.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ApprovalRequest:
    run_id: str
    stage_id: str
    title: str
    summary: str
    impact: str


@dataclass(frozen=True)
class InputRequest:
    run_id: str
    stage_id: str
    questions: list[dict[str, Any]]  # {id, question, options, default_assumption, blocking}


@dataclass(frozen=True)
class Decision:
    approved: bool
    actor: str
    reason: str = ""


@dataclass(frozen=True)
class Answers:
    answers: dict[str, str]
    actor: str


class HumanGateway(Protocol):
    def approve(self, req: ApprovalRequest) -> Decision | None: ...
    def answer(self, req: InputRequest) -> Answers | None: ...


class DeferredGateway:
    """Never decides inline. Runs pause until `orch approve` or `orch clarify` is used."""

    def approve(self, req: ApprovalRequest) -> Decision | None:
        return None

    def answer(self, req: InputRequest) -> Answers | None:
        return None


class InteractiveGateway:
    """Prompts in the terminal. Falls back to deferring when stdin is not a TTY."""

    def __init__(self, approver: str) -> None:
        self.approver = approver

    def approve(self, req: ApprovalRequest) -> Decision | None:
        if not sys.stdin.isatty():
            return None
        print(f"\n=== APPROVAL REQUIRED [{req.impact} impact] {req.title} ===\n{req.summary}\n")
        choice = input("Approve? [y]es / [n]o / [d]efer: ").strip().lower()
        if choice.startswith("d") or not choice:
            return None
        reason = input("Reason (recorded in audit log): ").strip()
        return Decision(choice.startswith("y"), f"human:{self.approver}", reason)

    def answer(self, req: InputRequest) -> Answers | None:
        if not sys.stdin.isatty():
            return None
        print("\n=== CLARIFICATION NEEDED ===")
        answers: dict[str, str] = {}
        for q in req.questions:
            print(f"\n[{q['id']}] {q['question']}")
            for i, opt in enumerate(q.get("options", []), 1):
                print(f"   {i}. {opt}")
            raw = input(f"Answer (blank = assume '{q.get('default_assumption', '')}'): ").strip()
            opts = q.get("options", [])
            if raw.isdigit() and 1 <= int(raw) <= len(opts):
                raw = opts[int(raw) - 1]
            answers[q["id"]] = raw or q.get("default_assumption", "")
        return Answers(answers, f"human:{self.approver}")


@dataclass
class ScriptedGateway:
    """For demos and tests. Approves, and answers from a script.

    Every decision it makes is labelled with the actor "auto:<label>" in the audit trail, so a
    scripted approval can never be mistaken for a real human sign-off.
    """

    label: str = "demo --auto-approve"
    answers: dict[str, str] = field(default_factory=dict)
    reject_stages: frozenset[str] = frozenset()

    def approve(self, req: ApprovalRequest) -> Decision | None:
        approved = req.stage_id not in self.reject_stages
        return Decision(approved, f"auto:{self.label}",
                        "scripted approval" if approved else "scripted rejection")

    def answer(self, req: InputRequest) -> Answers | None:
        return Answers(
            {q["id"]: self.answers.get(q["id"], q.get("default_assumption", ""))
             for q in req.questions},
            f"auto:{self.label}",
        )
