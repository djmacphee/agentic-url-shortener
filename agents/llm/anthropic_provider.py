"""Claude adapter (Anthropic Python SDK).

Uses `messages.parse(output_format=Schema)`, so the API constrains the output to the schema and the
SDK returns a validated instance. SDK errors are mapped onto the orchestrator's error taxonomy. The
SDK already retries transient errors (max_retries), and the engine adds bounded retries above that.

Credentials: the zero-argument client resolves ANTHROPIC_API_KEY, or a profile created with
`ant auth login`. Model: ORCH_ANTHROPIC_MODEL (default claude-opus-5-5).
"""

from __future__ import annotations

import os

from agents.llm.provider import LLMRequest, T
from orchestrator.types import GateFailure, PermanentError, TransientError

DEFAULT_MODEL = "claude-opus-5-5"


class AnthropicProvider:
    """Claude provider using the Anthropic SDK's structured-output `messages.parse`.

    Each `complete` call makes a network request to the Anthropic API. Requires the optional
    `anthropic` package and credentials in the environment.

    Args:
        model: Model id. Defaults to ORCH_ANTHROPIC_MODEL, then DEFAULT_MODEL.
        max_tokens: Output token limit per request.

    Attributes:
        name: Provider name, "anthropic".
        client: The configured Anthropic SDK client.
        model: The model id in use.
        max_tokens: Output token limit per request.
    """
    name = "anthropic"

    def __init__(self, model: str | None = None, max_tokens: int = 32000) -> None:
        import anthropic  # optional dependency: pip install anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic(max_retries=2, timeout=600.0)
        self.model = model or os.environ.get("ORCH_ANTHROPIC_MODEL", DEFAULT_MODEL)
        self.max_tokens = max_tokens

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Request a completion constrained to the schema.

        Args:
            request: The system and user prompts.
            schema: Pydantic model the response must match.

        Returns:
            The validated instance of `schema`.

        Raises:
            TransientError: Rate limit, timeout, connection error or a 5xx response.
            PermanentError: Any other API error status, or the model declined the request.
            GateFailure: The output was truncated at max_tokens or could not be parsed.
        """
        a = self._anthropic
        try:
            response = self.client.messages.parse(
                model=self.model,
                max_tokens=self.max_tokens,
                system=request.system,
                messages=[{"role": "user", "content": request.prompt}],
                output_format=schema,
            )
        except (a.RateLimitError, a.APITimeoutError, a.APIConnectionError,
                a.InternalServerError) as exc:
            raise TransientError(f"anthropic: {exc.__class__.__name__}: {exc}") from exc
        except a.APIStatusError as exc:
            if exc.status_code >= 500:
                raise TransientError(f"anthropic {exc.status_code}: {exc.message}") from exc
            raise PermanentError(f"anthropic {exc.status_code}: {exc.message}") from exc

        if response.stop_reason == "refusal":
            raise PermanentError(f"model declined the request: {response.stop_details}")
        if response.stop_reason == "max_tokens":
            raise GateFailure("schema_valid", "output truncated at max_tokens; be more concise")
        if response.parsed_output is None:
            raise GateFailure("schema_valid", "model returned no parseable output")
        return response.parsed_output
