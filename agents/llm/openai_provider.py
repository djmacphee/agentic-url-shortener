"""OpenAI adapter: a thin second implementation of the same interface.

It shows the provider boundary is real: agents, prompts and schemas do not change when the vendor
does. Uses JSON mode plus local Pydantic validation. Model: ORCH_OPENAI_MODEL.
"""

from __future__ import annotations

import json
import os

from agents.llm.provider import LLMRequest, T, parse_json_output
from orchestrator.types import PermanentError, TransientError


class OpenAIProvider:
    """OpenAI provider using JSON mode and local Pydantic validation.

    Each `complete` call makes a network request to the OpenAI API. Requires the optional
    `openai` package and credentials in the environment.

    Args:
        model: Model id. Defaults to ORCH_OPENAI_MODEL, which must be set if this is omitted.

    Attributes:
        name: Provider name, "openai".
        client: The configured OpenAI SDK client.
        model: The model id in use.

    Raises:
        PermanentError: No model was given and ORCH_OPENAI_MODEL is unset.
    """
    name = "openai"

    def __init__(self, model: str | None = None) -> None:
        import openai  # optional dependency: pip install openai

        self._openai = openai
        self.client = openai.OpenAI(max_retries=2, timeout=600.0)
        self.model = model or os.environ.get("ORCH_OPENAI_MODEL", "")
        if not self.model:
            raise PermanentError("set ORCH_OPENAI_MODEL to use the OpenAI provider")

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Request a JSON completion and validate it against the schema.

        The schema is embedded in the system prompt as JSON Schema.

        Args:
            request: The system and user prompts.
            schema: Pydantic model the response must match.

        Returns:
            The validated instance of `schema`.

        Raises:
            TransientError: Rate limit, timeout, connection error or a 5xx response.
            PermanentError: Any other API error status.
        """
        o = self._openai
        system = (f"{request.system}\n\nRespond with a single JSON object matching this JSON "
                  f"Schema:\n{json.dumps(schema.model_json_schema())}")
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": request.prompt}],
            )
        except (o.RateLimitError, o.APITimeoutError, o.APIConnectionError,
                o.InternalServerError) as exc:
            raise TransientError(f"openai: {exc}") from exc
        except o.APIStatusError as exc:
            raise PermanentError(f"openai {exc.status_code}: {exc}") from exc
        return parse_json_output(resp.choices[0].message.content or "", schema)
