"""The provider interface every agent talks to.

`complete()` takes a system prompt, a user prompt and a Pydantic schema, and returns a validated
instance of that schema. Errors are mapped onto the orchestrator's taxonomy:
  TransientError  -> rate limits, timeouts, 5xx         (engine retries with backoff)
  GateFailure     -> output failed schema validation    (engine retries with feedback)
  PermanentError  -> auth, bad request, refusal, missing fixture (engine goes to fallback)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from orchestrator.types import GateFailure

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class LLMRequest:
    agent: str
    stage_id: str
    scenario: str
    invocation: int
    system: str
    prompt: str


class LLMProvider(Protocol):
    name: str

    def complete(self, request: LLMRequest, schema: type[T]) -> T: ...


def parse_json_output(text: str, schema: type[T]) -> T:
    """Validate raw model text (JSON, optionally fenced) against the schema."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        cleaned = cleaned.rsplit("```", 1)[0]
    try:
        return schema.model_validate(json.loads(cleaned))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise GateFailure("schema_valid", f"output did not match {schema.__name__}: {exc}") from exc
