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
    name = "openai"

    def __init__(self, model: str | None = None) -> None:
        import openai  # optional dependency: pip install openai

        self._openai = openai
        self.client = openai.OpenAI(max_retries=2, timeout=600.0)
        self.model = model or os.environ.get("ORCH_OPENAI_MODEL", "")
        if not self.model:
            raise PermanentError("set ORCH_OPENAI_MODEL to use the OpenAI provider")

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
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
