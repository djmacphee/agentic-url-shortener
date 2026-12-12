"""Claude adapter that shells out to the Claude Code CLI (`claude -p`).

Needs no API key: the CLI uses whatever login it already has (a Claude subscription or an API
profile). Structured output comes from `--json-schema`, and the reply is validated locally with
Pydantic. Tools, session persistence and settings files are switched off, and the call runs in an
empty scratch directory, so the model sees only the request prompts and never this repo's
CLAUDE.md or files. Model: ORCH_CLAUDE_CLI_MODEL (default `sonnet`); aliases such as `sonnet` and
`opus` and full model IDs both work.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import NoReturn

from agents.llm.provider import LLMRequest, T, parse_json_output
from orchestrator.procflags import NO_WINDOW
from orchestrator.types import GateFailure, PermanentError, TransientError

DEFAULT_MODEL = "sonnet"
USAGE_LIMIT_PREFIX = "claude-cli usage limit: "
_LIMIT_HINTS = ("session limit", "usage limit", "weekly limit", "hit your limit")
_TRANSIENT_HINTS = ("rate limit", "overloaded", "timeout", "timed out", "529", "503", "502", "500")


class ClaudeCliProvider:
    """Claude provider that runs one `claude -p` subprocess per completion.

    Args:
        model: Model alias or ID. Defaults to ORCH_CLAUDE_CLI_MODEL, then DEFAULT_MODEL.
        timeout: Seconds to wait for one call. Kept below the engine's 300 s stage timeout so a
            slow subprocess is killed here and not left running behind a retry.

    Attributes:
        name: Provider name, "claude-cli".
        model: The model alias or ID in use.
        timeout: Seconds to wait for one call.
        last_cost_usd: List-price cost of the most recent call, for information only.

    Raises:
        PermanentError: The `claude` command is not on PATH.
    """
    name = "claude-cli"

    def __init__(self, model: str | None = None, timeout: float = 290.0) -> None:
        exe = shutil.which("claude")
        if exe is None:
            raise PermanentError("claude-cli: the `claude` command is not on PATH")
        self.exe = exe
        self.model = model or os.environ.get("ORCH_CLAUDE_CLI_MODEL", DEFAULT_MODEL)
        self.timeout = timeout
        self.last_cost_usd: float | None = None

    def complete(self, request: LLMRequest, schema: type[T]) -> T:
        """Request a completion constrained to the schema.

        Args:
            request: The system and user prompts.
            schema: Pydantic model the response must match.

        Returns:
            The validated instance of `schema`.

        Other CLI errors, such as a missing login, are raised through `_fail` as a
        `TransientError` (rate limit, overload) or a `PermanentError`.

        Raises:
            TransientError: The call timed out or could not start.
            GateFailure: The output was truncated, missing or did not match the schema.
        """
        cmd = [
            self.exe, "-p", "--model", self.model, "--output-format", "json",
            "--tools", "", "--no-session-persistence", "--setting-sources", "",
            "--system-prompt", request.system,
            "--json-schema", json.dumps(schema.model_json_schema()),
        ]
        with tempfile.TemporaryDirectory(prefix="orch-claude-cli-") as scratch:
            try:
                done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                    cmd, input=request.prompt, capture_output=True, text=True, encoding="utf-8",
                    timeout=self.timeout, cwd=scratch, check=False, creationflags=NO_WINDOW,
                )
            except subprocess.TimeoutExpired as exc:
                raise TransientError(f"claude-cli: timed out after {self.timeout:.0f}s") from exc
            except OSError as exc:
                raise TransientError(f"claude-cli: could not start: {exc}") from exc

        try:
            payload = json.loads(done.stdout)
        except json.JSONDecodeError:
            detail = (done.stderr or done.stdout).strip()[:500]
            self._fail(f"exit {done.returncode}: {detail}")

        self.last_cost_usd = payload.get("total_cost_usd")
        if payload.get("is_error") or done.returncode != 0:
            self._fail(str(payload.get("result") or payload.get("subtype") or "error"))
        if payload.get("stop_reason") == "max_tokens":
            raise GateFailure("schema_valid", "output truncated at max_tokens; be more concise")
        structured = payload.get("structured_output")
        if structured is not None:
            return parse_json_output(json.dumps(structured), schema)
        return parse_json_output(str(payload.get("result", "")), schema)

    @staticmethod
    def _fail(detail: str) -> NoReturn:
        """Raise a CLI failure as a retryable or a permanent error.

        A spent plan allowance is permanent and its message starts with USAGE_LIMIT_PREFIX.

        Args:
            detail: Error text from the CLI.

        Raises:
            PermanentError: A spent plan allowance, or any error that is not a known transient one.
            TransientError: A rate limit, overload or timeout.
        """
        if any(hint in detail.lower() for hint in _LIMIT_HINTS):
            raise PermanentError(f"{USAGE_LIMIT_PREFIX}{detail}")
        text = f"claude-cli: {detail}"
        if any(hint in detail.lower() for hint in _TRANSIENT_HINTS):
            raise TransientError(text)
        raise PermanentError(text)
