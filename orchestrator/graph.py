"""Stage definitions and the dependency graph.

Stages refer to handlers, gates and conditions *by name*. That keeps the graph serialisable: it is
persisted with each run and written to the audit log, so a reviewer can see exactly which workflow
ran.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Literal

from orchestrator.types import StageStatus


@dataclass(frozen=True)
class RetryPolicy:
    """Retry limits and exponential backoff settings for one stage.

    Attributes:
        max_attempts: Maximum number of handler attempts before the stage gives up.
        backoff_base_s: Delay in seconds after the first failed attempt.
        backoff_max_s: Upper bound in seconds on any single delay.
    """

    max_attempts: int = 3
    backoff_base_s: float = 0.5
    backoff_max_s: float = 8.0

    def delay(self, attempt: int) -> float:
        """Return the exponential backoff delay to wait before attempt N+1.

        Args:
            attempt: The 1-based number of the attempt that just failed.

        Returns:
            The delay in seconds, capped at backoff_max_s.
        """
        return min(self.backoff_max_s, self.backoff_base_s * (2 ** (attempt - 1)))


@dataclass(frozen=True)
class Stage:
    """Immutable definition of one workflow stage.

    Handlers, gates and conditions are referenced by name so the stage stays serialisable.

    Attributes:
        id: Unique stage identifier.
        handler: Name of the handler that does the work.
        deps: Ids of the stages that must be satisfied first.
        description: Human-readable description of the stage.
        kind: Stage category: agent, check, human or release.
        entry_gates: Names of gates checked before the stage starts.
        exit_gates: Names of gates checked on the result before it is accepted.
        retry: Retry and backoff policy for the handler.
        timeout_s: Timeout in seconds for one handler attempt.
        fallback: Alternate handler tried once after retries are exhausted.
        mutates_workspace: True if the stage's result changes files in the workspace.
        allowed_paths: Change-control scope for a mutating stage.
        condition: Name of a predicate. If it is false the stage is skipped.
        rework_target: Upstream stage to send work back to when an exit gate fails.
        max_rework: Maximum number of rework round trips.
        rework_fallback: Upstream stage that gets the last round trip instead of `rework_target`,
            for when the target could not fix the failure. Needs `max_rework` of at least 2.
        impact: Impact level shown to approvers.
        reads_requirement: True if the raw requirement text is part of the stage's input.
    """

    id: str
    handler: str
    deps: tuple[str, ...] = ()
    description: str = ""
    kind: Literal["agent", "check", "human", "release"] = "agent"
    entry_gates: tuple[str, ...] = ()
    exit_gates: tuple[str, ...] = ()
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    timeout_s: float = 300.0
    fallback: str | None = None  # alternate handler, tried once after retries are exhausted
    mutates_workspace: bool = False
    allowed_paths: tuple[str, ...] = ()  # change-control scope for mutating stages
    condition: str | None = None  # named predicate; False -> SKIPPED
    rework_target: str | None = None  # on exit-gate failure, send work back to this stage
    max_rework: int = 0
    rework_fallback: str | None = None  # gets the last rework when the target could not fix it
    impact: Literal["low", "high"] = "low"
    reads_requirement: bool = False  # raw requirement text is part of this stage's input

    def to_dict(self) -> dict:
        """Return the stage as a plain dict, with nested dataclasses expanded.

        Returns:
            A dict suitable for JSON serialisation and for hashing.
        """
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Stage:
        """Rebuild a stage from the dict produced by to_dict.

        Args:
            data: The serialised stage. Lists are converted back to tuples.

        Returns:
            The reconstructed stage.
        """
        fields = dict(data)
        fields["retry"] = RetryPolicy(**fields.get("retry", {}))
        for key in ("deps", "entry_gates", "exit_gates", "allowed_paths"):
            fields[key] = tuple(fields.get(key, ()))
        return cls(**fields)


class GraphError(ValueError):
    """Raised when a graph is malformed.

    Raised for duplicate stage ids, dependencies on unknown stages, a rework target that is
    not upstream, and dependency cycles.
    """


class Graph:
    """A validated directed acyclic graph of stages.

    Args:
        stages: The stages in declaration order. Declaration order breaks ties in the
            topological order.

    Attributes:
        stages: Stages by id.
        order: Stage ids in deterministic topological order.

    Raises:
        GraphError: A stage id is duplicated, a dependency or rework target is invalid,
            or the dependencies contain a cycle.
    """

    def __init__(self, stages: Iterable[Stage]) -> None:
        self.stages: dict[str, Stage] = {}
        for s in stages:
            if s.id in self.stages:
                raise GraphError(f"duplicate stage id {s.id!r}")
            self.stages[s.id] = s
        self._validate()
        self.order: list[str] = self._topological_order()

    def _validate(self) -> None:
        """Check that every dependency exists and every rework target is upstream.

        Raises:
            GraphError: A stage depends on an unknown stage, its rework target or fallback is not
                an upstream stage, or its rework fallback could never be used.
        """
        for s in self.stages.values():
            for d in s.deps:
                if d not in self.stages:
                    raise GraphError(f"stage {s.id!r} depends on unknown stage {d!r}")
            for target in (s.rework_target, s.rework_fallback):
                if target is not None and target not in self.upstream(s.id):
                    raise GraphError(f"{s.id!r} can only rework an upstream stage")
            if s.rework_fallback is not None and (s.rework_target is None or s.max_rework < 2):
                raise GraphError(f"{s.id!r} needs a rework target and max_rework >= 2 "
                                 "to use a rework fallback")

    def _topological_order(self) -> list[str]:
        """Return the stage ids in dependency order using Kahn's algorithm.

        Returns:
            Stage ids with every stage after its dependencies. Ties follow declaration order.

        Raises:
            GraphError: The dependencies contain a cycle.
        """
        indegree = {sid: len(s.deps) for sid, s in self.stages.items()}
        # Kahn's algorithm. Ties are broken by declaration order so the result is deterministic.
        queue = [sid for sid in self.stages if indegree[sid] == 0]
        order: list[str] = []
        while queue:
            sid = queue.pop(0)
            order.append(sid)
            for child in self.dependents(sid):
                indegree[child] -= 1
                if indegree[child] == 0:
                    queue.append(child)
        if len(order) != len(self.stages):
            raise GraphError("dependency cycle detected")
        return order

    def dependents(self, stage_id: str) -> list[str]:
        """Return the stages that depend directly on a stage.

        Args:
            stage_id: The stage whose direct children are wanted.

        Returns:
            Ids of the stages that list stage_id in their deps, in declaration order.
        """
        return [s.id for s in self.stages.values() if stage_id in s.deps]

    def upstream(self, stage_id: str) -> set[str]:
        """Return every stage that a stage depends on, directly or transitively.

        Args:
            stage_id: The stage whose ancestors are wanted. An unknown id has none.

        Returns:
            The set of ancestor stage ids, excluding stage_id itself.
        """
        seen: set[str] = set()
        stack = list(self.stages[stage_id].deps) if stage_id in self.stages else []
        while stack:
            sid = stack.pop()
            if sid not in seen:
                seen.add(sid)
                stack.extend(self.stages[sid].deps)
        return seen

    def downstream(self, stage_id: str) -> set[str]:
        """Return every stage that depends on a stage, directly or transitively.

        Args:
            stage_id: The stage whose descendants are wanted.

        Returns:
            The set of descendant stage ids, excluding stage_id itself.
        """
        seen: set[str] = set()
        stack = self.dependents(stage_id)
        while stack:
            sid = stack.pop()
            if sid not in seen:
                seen.add(sid)
                stack.extend(self.dependents(sid))
        return seen

    def ready(self, statuses: Mapping[str, StageStatus]) -> list[str]:
        """Return the pending stages whose upstream ancestors are all satisfied.

        Checking every transitive ancestor (not only direct dependencies) prevents downstream
        stages from starting on stale outputs while an invalidated ancestor is re-running
        during a lazy replan.

        Args:
            statuses: Current status by stage id. A missing stage counts as pending.

        Returns:
            Ready stage ids in topological order.
        """
        return [
            sid
            for sid in self.order
            if statuses.get(sid, StageStatus.PENDING) == StageStatus.PENDING
            and all(
                statuses.get(u, StageStatus.PENDING).satisfied for u in self.upstream(sid)
            )
        ]

    def parallel_groups(self) -> list[list[str]]:
        """Group the stages by depth so that each group can run concurrently.

        Used for documentation and diagrams.

        Returns:
            Lists of stage ids, shallowest group first.
        """
        depth: dict[str, int] = {}
        for sid in self.order:
            deps = self.stages[sid].deps
            depth[sid] = 0 if not deps else 1 + max(depth[d] for d in deps)
        groups: dict[int, list[str]] = {}
        for sid, d in depth.items():
            groups.setdefault(d, []).append(sid)
        return [groups[k] for k in sorted(groups)]

    def to_mermaid(self, statuses: Mapping[str, StageStatus] | None = None) -> str:
        """Render the graph as a Mermaid flowchart.

        Human stages are drawn as hexagons and rework edges as dotted arrows.

        Args:
            statuses: Optional status by stage id. Stages with a coloured status are filled.

        Returns:
            The Mermaid source text.
        """
        lines = ["flowchart TD"]
        for sid in self.order:
            s = self.stages[sid]
            label = f"{sid}<br/><small>{s.kind}</small>"
            shape = f"{{{{{label}}}}}" if s.kind == "human" else f"[{label}]"
            lines.append(f"    {sid}{shape}")
        for sid in self.order:
            for d in self.stages[sid].deps:
                lines.append(f"    {d} --> {sid}")
            s = self.stages[sid]
            if s.rework_target:
                lines.append(f"    {sid} -. rework .-> {s.rework_target}")
            if s.rework_fallback:
                lines.append(f"    {sid} -. last rework .-> {s.rework_fallback}")
        if statuses:
            colours = {
                StageStatus.SUCCEEDED: "#c8e6c9", StageStatus.FAILED: "#ffcdd2",
                StageStatus.SKIPPED: "#eeeeee", StageStatus.AWAITING_APPROVAL: "#fff9c4",
                StageStatus.AWAITING_INPUT: "#fff9c4", StageStatus.RUNNING: "#bbdefb",
            }
            for sid, st in statuses.items():
                if st in colours:
                    lines.append(f"    style {sid} fill:{colours[st]}")
        return "\n".join(lines)
