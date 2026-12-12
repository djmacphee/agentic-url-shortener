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
    """One model call: who is asking, for which stage and attempt, and the prompts.

    Attributes:
        agent: Name of the requesting agent.
        stage_id: Stage the call belongs to.
        scenario: Scenario name; with stage_id and invocation it keys recorded fixtures.
        invocation: Attempt number for this stage, starting at 1.
        system: System prompt.
        prompt: User prompt.
    """
    agent: str
    stage_id: str
    scenario: str
    invocation: int
    system: str
    prompt: str


class LLMProvider(Protocol):
    """Interface every model provider implements.

    Attributes:
        name: Short provider name for logs and the audit trail.
    """
    name: str

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Return a schema-validated completion for the request.

        Args:
            request: The system and user prompts and call metadata.
            schema: Pydantic model the response must match.

        Returns:
            The validated instance of `schema`.
        """


def parse_json_output[M: BaseModel](text: str, schema: type[M]) -> M:
    """Validate raw model text (JSON, optionally fenced) against the schema.

    Args:
        text: Model output; a surrounding markdown code fence is stripped.
        schema: Pydantic model to validate against.

    Returns:
        The validated instance of `schema`.

    Raises:
        GateFailure: The text is not valid JSON or does not match the schema.
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        cleaned = cleaned.rsplit("```", 1)[0]
    try:
        return schema.model_validate(json.loads(cleaned))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise GateFailure("schema_valid", f"output did not match {schema.__name__}: {exc}") from exc
