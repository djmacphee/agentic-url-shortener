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
    """A request for a human to approve or reject a stage's work.

    Attributes:
        run_id: Identifier of the run that is waiting.
        stage_id: Identifier of the stage that needs the decision.
        title: Short heading shown to the approver.
        summary: Body text describing what is being approved.
        impact: Impact label of the change, such as "low" or "high".
    """

    run_id: str
    stage_id: str
    title: str
    summary: str
    impact: str


@dataclass(frozen=True)
class InputRequest:
    """A request for a human to answer clarifying questions about the requirement.

    Attributes:
        run_id: Identifier of the run that is waiting.
        stage_id: Identifier of the clarification stage.
        questions: Question dicts with the keys id, question, options, default_assumption
            and blocking.
    """

    run_id: str
    stage_id: str
    questions: list[dict[str, Any]]  # {id, question, options, default_assumption, blocking}


@dataclass(frozen=True)
class Decision:
    """A human's (or script's) verdict on an approval request.

    Attributes:
        approved: True to approve the work, False to reject it.
        actor: Who decided, such as "human:<name>" or "auto:<label>".
        reason: Free-text justification recorded in the audit trail.
    """

    approved: bool
    actor: str
    reason: str = ""


@dataclass(frozen=True)
class Answers:
    """A human's (or script's) answers to an input request.

    Attributes:
        answers: Mapping of question id to the answer text.
        actor: Who answered, such as "human:<name>" or "auto:<label>".
    """

    answers: dict[str, str]
    actor: str


class HumanGateway(Protocol):
    """Interface through which the engine asks a human for decisions and answers.

    Both methods return None to defer, which pauses the run until a human acts out of band.
    """

    def approve(self, req: ApprovalRequest) -> Decision | None:
        """Ask for an approval decision.

        Args:
            req: The approval request to put to the human.

        Returns:
            The decision, or None to defer.
        """
        ...

    def answer(self, req: InputRequest) -> Answers | None:
        """Ask for answers to clarifying questions.

        Args:
            req: The input request listing the questions.

        Returns:
            The answers, or None to defer.
        """
        ...


class DeferredGateway:
    """Never decides inline. Runs pause until `orch approve` or `orch clarify` is used."""

    def approve(self, req: ApprovalRequest) -> Decision | None:
        """Defer every approval request.

        Args:
            req: The approval request, ignored.

        Returns:
            Always None.
        """
        return None

    def answer(self, req: InputRequest) -> Answers | None:
        """Defer every input request.

        Args:
            req: The input request, ignored.

        Returns:
            Always None.
        """
        return None


class InteractiveGateway:
    """Prompt in the terminal. Falls back to deferring when stdin is not a TTY.

    Args:
        approver: Name recorded in the actor field of every decision, as "human:<approver>".

    Attributes:
        approver: Name recorded in the actor field of every decision.
    """

    def __init__(self, approver: str) -> None:
        self.approver = approver

    def approve(self, req: ApprovalRequest) -> Decision | None:
        """Prompt on the terminal for an approval decision.

        Prints the request, then reads from stdin.

        Args:
            req: The approval request to show.

        Returns:
            The decision, or None if stdin is not a TTY or the human chose to defer.
        """
        if not sys.stdin.isatty():
            return None
        print(f"\n=== APPROVAL REQUIRED [{req.impact} impact] {req.title} ===\n{req.summary}\n")
        choice = input("Approve? [y]es / [n]o / [d]efer: ").strip().lower()
        if choice.startswith("d") or not choice:
            return None
        reason = input("Reason (recorded in audit log): ").strip()
        return Decision(choice.startswith("y"), f"human:{self.approver}", reason)

    def answer(self, req: InputRequest) -> Answers | None:
        """Prompt on the terminal for an answer to each question.

        A blank reply takes the question's default assumption, and a number selects the
        matching option.

        Args:
            req: The input request listing the questions.

        Returns:
            The answers, or None if stdin is not a TTY.
        """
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
    """Approve and answer from a script, for demos and tests.

    Every decision it makes is labelled with the actor "auto:<label>" in the audit trail, so a
    scripted approval can never be mistaken for a real human sign-off.

    Attributes:
        label: Text used in the "auto:<label>" actor name.
        answers: Scripted answers by question id. Missing ids use the default assumption.
        reject_stages: Ids of stages whose approval requests are rejected.
    """

    label: str = "demo --auto-approve"
    answers: dict[str, str] = field(default_factory=dict)
    reject_stages: frozenset[str] = frozenset()

    def approve(self, req: ApprovalRequest) -> Decision | None:
        """Approve the request unless its stage is listed in reject_stages.

        Args:
            req: The approval request.

        Returns:
            A scripted decision, never None.
        """
        approved = req.stage_id not in self.reject_stages
        return Decision(approved, f"auto:{self.label}",
                        "scripted approval" if approved else "scripted rejection")

    def answer(self, req: InputRequest) -> Answers | None:
        """Answer every question from the script, or with its default assumption.

        Args:
            req: The input request listing the questions.

        Returns:
            Scripted answers, never None.
        """
        return Answers(
            {q["id"]: self.answers.get(q["id"], q.get("default_assumption", ""))
             for q in req.questions},
            f"auto:{self.label}",
        )
