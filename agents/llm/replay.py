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
    """Provider that returns recorded responses instead of calling a model.

    Responses are read from `<recorded_dir>/<scenario>/<stage>/<invocation>.json`, falling back
    to `default.json` in the same directory. Only reads files.

    Args:
        recorded_dir: Root directory of the recorded fixtures.

    Attributes:
        name: Provider name, "replay".
        recorded_dir: Root directory of the recorded fixtures.
    """
    name = "replay"

    def __init__(self, recorded_dir: Path) -> None:
        self.recorded_dir = recorded_dir

    def _path(self, req: LLMRequest) -> Path:
        """Locate the fixture for a request.

        Args:
            req: The request being answered.

        Returns:
            The exact-invocation file if it exists, otherwise the stage's `default.json` path.
        """
        base = self.recorded_dir / req.scenario / req.stage_id
        exact = base / f"{req.invocation}.json"
        return exact if exact.exists() else base / "default.json"

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Return the recorded response for the request.

        Args:
            request: The request; its scenario, stage and invocation select the fixture.
            schema: Pydantic model the fixture must match.

        Returns:
            The validated instance of `schema`.

        Raises:
            PermanentError: No fixture exists for the request.
        """
        path = self._path(request)
        if not path.exists():
            raise PermanentError(
                f"no recorded response for {request.scenario}/{request.stage_id} "
                f"invocation {request.invocation} (looked in {path.parent})"
            )
        return parse_json_output(path.read_text(encoding="utf-8"), schema)


class RecordingProvider:
    """Provider wrapper that saves each live response as a replay fixture.

    Writes `<recorded_dir>/<scenario>/<stage>/<invocation>.json` after every successful call,
    creating directories as needed.

    Args:
        inner: The live provider to delegate to.
        recorded_dir: Root directory to write fixtures under.

    Attributes:
        inner: The wrapped provider.
        recorded_dir: Root directory to write fixtures under.
        name: Provider name, "recording(<inner name>)".
    """
    def __init__(self, inner: LLMProvider, recorded_dir: Path) -> None:
        self.inner = inner
        self.recorded_dir = recorded_dir
        self.name = f"recording({inner.name})"

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Delegate to the inner provider and record the response to disk.

        Args:
            request: The request to forward.
            schema: Pydantic model the response must match.

        Returns:
            The inner provider's validated response.
        """
        result = self.inner.complete(request, schema)
        out = self.recorded_dir / request.scenario / request.stage_id / f"{request.invocation}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        return result


class FaultInjectingProvider:
    """Provider wrapper that raises scripted failures to exercise recovery paths.

    A fault is a mapping such as
    `{"stage": "docs", "invocations": [1, 2, 3], "kind": "transient"|"permanent"}` with an
    optional "message". Requests that match no fault are passed to the inner provider.

    Args:
        inner: The provider to delegate to when no fault matches.
        faults: The fault scripts.

    Attributes:
        inner: The wrapped provider.
        faults: The fault scripts.
        name: Name of the inner provider.
    """

    def __init__(self, inner: LLMProvider, faults: list[dict[str, Any]]) -> None:
        self.inner = inner
        self.faults = faults
        self.name = inner.name

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Raise the scripted fault for this request, or delegate to the inner provider.

        Args:
            request: The request; its stage and invocation are matched against the faults.
            schema: Pydantic model the response must match.

        Returns:
            The inner provider's validated response.

        Raises:
            TransientError: A matching fault has kind "transient".
            PermanentError: A matching fault has any other kind.
        """
        for f in self.faults:
            if f["stage"] == request.stage_id and request.invocation in f.get("invocations", []):
                msg = f.get("message", f"injected {f['kind']} fault")
                if f["kind"] == "transient":
                    raise TransientError(msg)
                raise PermanentError(msg)
        return self.inner.complete(request, schema)


class FallbackProvider:
    """Provider wrapper that tries a primary provider, then a secondary on permanent failure.

    Args:
        primary: The provider tried first.
        secondary: The provider used when the primary raises PermanentError.

    Attributes:
        primary: The provider tried first.
        secondary: The fallback provider.
        name: Combined name, "<primary>-><secondary>".
    """

    def __init__(self, primary: LLMProvider, secondary: LLMProvider) -> None:
        self.primary, self.secondary = primary, secondary
        self.name = f"{primary.name}->{secondary.name}"

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Try the primary provider. On a permanent failure (outage, refusal), try the secondary.

        Args:
            request: The request to forward.
            schema: Pydantic model the response must match.

        Returns:
            The validated response from whichever provider answered.
        """
        try:
            return self.primary.complete(request, schema)
        except PermanentError:
            return self.secondary.complete(request, schema)


def dump_fixture(model: BaseModel | dict) -> str:
    """Serialise a model or dict as the JSON text stored in a fixture file.

    Args:
        model: A Pydantic model or an already-JSON-compatible dict.

    Returns:
        Indented JSON with a trailing newline.
    """
    data = model.model_dump(mode="json") if isinstance(model, BaseModel) else model
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
