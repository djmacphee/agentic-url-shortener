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
    max_attempts: int = 3
    backoff_base_s: float = 0.5
    backoff_max_s: float = 8.0

    def delay(self, attempt: int) -> float:
        """Exponential backoff before attempt N+1 (attempt is 1-based)."""
        return min(self.backoff_max_s, self.backoff_base_s * (2 ** (attempt - 1)))


@dataclass(frozen=True)
class Stage:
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
    impact: Literal["low", "high"] = "low"
    reads_requirement: bool = False  # raw requirement text is part of this stage's input

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Stage:
        fields = dict(data)
        fields["retry"] = RetryPolicy(**fields.get("retry", {}))
        for key in ("deps", "entry_gates", "exit_gates", "allowed_paths"):
            fields[key] = tuple(fields.get(key, ()))
        return cls(**fields)


class GraphError(ValueError):
    pass


class Graph:
    def __init__(self, stages: Iterable[Stage]) -> None:
        self.stages: dict[str, Stage] = {}
        for s in stages:
            if s.id in self.stages:
                raise GraphError(f"duplicate stage id {s.id!r}")
            self.stages[s.id] = s
        self._validate()
        self.order: list[str] = self._topological_order()

    def _validate(self) -> None:
        for s in self.stages.values():
            for d in s.deps:
                if d not in self.stages:
                    raise GraphError(f"stage {s.id!r} depends on unknown stage {d!r}")
            if s.rework_target is not None and s.rework_target not in self.upstream(s.id):
                raise GraphError(f"{s.id!r} can only rework an upstream stage")

    def _topological_order(self) -> list[str]:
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
        """Direct children."""
        return [s.id for s in self.stages.values() if stage_id in s.deps]

    def upstream(self, stage_id: str) -> set[str]:
        seen: set[str] = set()
        stack = list(self.stages[stage_id].deps) if stage_id in self.stages else []
        while stack:
            sid = stack.pop()
            if sid not in seen:
                seen.add(sid)
                stack.extend(self.stages[sid].deps)
        return seen

    def downstream(self, stage_id: str) -> set[str]:
        seen: set[str] = set()
        stack = self.dependents(stage_id)
        while stack:
            sid = stack.pop()
            if sid not in seen:
                seen.add(sid)
                stack.extend(self.dependents(sid))
        return seen

    def ready(self, statuses: Mapping[str, StageStatus]) -> list[str]:
        """Pending stages whose dependencies are all satisfied, in topological order."""
        return [
            sid
            for sid in self.order
            if statuses.get(sid, StageStatus.PENDING) == StageStatus.PENDING
            and all(statuses.get(d, StageStatus.PENDING).satisfied for d in self.stages[sid].deps)
        ]

    def parallel_groups(self) -> list[list[str]]:
        """Stages grouped by depth. Each group can run concurrently (used for docs and diagrams)."""
        depth: dict[str, int] = {}
        for sid in self.order:
            deps = self.stages[sid].deps
            depth[sid] = 0 if not deps else 1 + max(depth[d] for d in deps)
        groups: dict[int, list[str]] = {}
        for sid, d in depth.items():
            groups.setdefault(d, []).append(sid)
        return [groups[k] for k in sorted(groups)]

    def to_mermaid(self, statuses: Mapping[str, StageStatus] | None = None) -> str:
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
