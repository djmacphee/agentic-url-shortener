"""Replay, recording and fault-injection providers.

ReplayProvider returns recorded responses keyed by (scenario, stage, invocation):
    scenarios/recorded/<scenario>/<stage>/<invocation>.json   exact match
    scenarios/recorded/<scenario>/<stage>/default.json         used when there is no exact match
This makes runs deterministic, free, and runnable with no API key. Everything else in a replayed
run is real: git operations, policy checks, gates, the test suite, approvals and the audit trail.

RecordingProvider wraps a live provider and saves each response in that layout.
FaultInjectingProvider wraps any provider and injects scripted failures to exercise recovery paths.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from agents.llm.provider import LLMProvider, LLMRequest, T, parse_json_output
from orchestrator.types import PermanentError, TransientError


class ReplayProvider:
    name = "replay"

    def __init__(self, recorded_dir: Path) -> None:
        self.recorded_dir = recorded_dir

    def _path(self, req: LLMRequest) -> Path:
        base = self.recorded_dir / req.scenario / req.stage_id
        exact = base / f"{req.invocation}.json"
        return exact if exact.exists() else base / "default.json"

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        path = self._path(request)
        if not path.exists():
            raise PermanentError(
                f"no recorded response for {request.scenario}/{request.stage_id} "
                f"invocation {request.invocation} (looked in {path.parent})"
            )
        return parse_json_output(path.read_text(encoding="utf-8"), schema)


class RecordingProvider:
    def __init__(self, inner: LLMProvider, recorded_dir: Path) -> None:
        self.inner = inner
        self.recorded_dir = recorded_dir
        self.name = f"recording({inner.name})"

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        result = self.inner.complete(request, schema)
        out = self.recorded_dir / request.scenario / request.stage_id / f"{request.invocation}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        return result


class FaultInjectingProvider:
    """faults: [{"stage": "docs", "invocations": [1, 2, 3], "kind": "transient"|"permanent"}]"""

    def __init__(self, inner: LLMProvider, faults: list[dict[str, Any]]) -> None:
        self.inner = inner
        self.faults = faults
        self.name = inner.name

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        for f in self.faults:
            if f["stage"] == request.stage_id and request.invocation in f.get("invocations", []):
                msg = f.get("message", f"injected {f['kind']} fault")
                if f["kind"] == "transient":
                    raise TransientError(msg)
                raise PermanentError(msg)
        return self.inner.complete(request, schema)


class FallbackProvider:
    """Try the primary provider. On a permanent failure (outage, refusal), try the secondary."""

    def __init__(self, primary: LLMProvider, secondary: LLMProvider) -> None:
        self.primary, self.secondary = primary, secondary
        self.name = f"{primary.name}->{secondary.name}"

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        try:
            return self.primary.complete(request, schema)
        except PermanentError:
            return self.secondary.complete(request, schema)


def dump_fixture(model: BaseModel | dict) -> str:
    data = model.model_dump(mode="json") if isinstance(model, BaseModel) else model
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
