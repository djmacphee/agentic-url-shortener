"""Builds a fully wired Engine. Shared by the CLI, the tests and the dashboard."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.llm.provider import LLMProvider
from agents.llm.replay import (
    FallbackProvider,
    FaultInjectingProvider,
    RecordingProvider,
    ReplayProvider,
)
from agents.roles import make_agent_handlers
from orchestrator.approvals import (
    DeferredGateway,
    HumanGateway,
    InteractiveGateway,
    ScriptedGateway,
)
from orchestrator.builtins import make_builtin_handlers
from orchestrator.engine import Engine, EngineConfig
from orchestrator.pipeline import CONDITIONS, build_sdlc_graph
from orchestrator.policy import PolicyEngine
from orchestrator.scenarios import RECORDED_DIR, REPO_ROOT, Scenario
from orchestrator.state import StateStore


def runs_root() -> Path:
    return Path(os.environ.get("ORCH_RUNS_DIR", REPO_ROOT / ".runs"))


def new_run_id(scenario: str) -> str:
    return f"{scenario}-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"


def make_provider(name: str, fallback: str | None = None, record: bool = False) -> LLMProvider:
    provider: LLMProvider
    if name == "replay":
        provider = ReplayProvider(RECORDED_DIR)
    elif name == "anthropic":
        from agents.llm.anthropic_provider import AnthropicProvider

        provider = AnthropicProvider()
    elif name == "openai":
        from agents.llm.openai_provider import OpenAIProvider

        provider = OpenAIProvider()
    else:
        raise ValueError(f"unknown provider {name!r}")
    if record:
        provider = RecordingProvider(provider, RECORDED_DIR)
    if fallback and fallback != name:
        provider = FallbackProvider(provider, make_provider(fallback))
    return provider


def make_gateway(mode: str, scenario: Scenario, approver: str) -> HumanGateway:
    if mode == "auto":
        return ScriptedGateway(answers=scenario.human_inputs)
    if mode == "interactive":
        return InteractiveGateway(approver)
    if mode == "deferred":
        return DeferredGateway()
    raise ValueError(f"unknown approval mode {mode!r}")


def build_engine(
    scenario: Scenario,
    *,
    provider: str = "replay",
    fallback_provider: str | None = None,
    record: bool = False,
    approval: str = "auto",
    approver: str = "operator",
    root: Path | None = None,
    options: dict[str, Any] | None = None,
    backoff_scale: float = 1.0,
    gateway: HumanGateway | None = None,
    inject_faults: bool = True,
) -> tuple[Engine, StateStore]:
    root = root or runs_root()
    state = StateStore(root / "orchestrator.db")
    llm = make_provider(provider, fallback_provider, record)
    if inject_faults and scenario.faults:
        llm = FaultInjectingProvider(llm, scenario.faults)
    policy = PolicyEngine()
    handlers = {**make_builtin_handlers(policy), **make_agent_handlers(llm)}
    engine = Engine(
        graph=build_sdlc_graph(),
        handlers=handlers,
        conditions=CONDITIONS,
        state=state,
        gateway=gateway or make_gateway(approval, scenario, approver),
        policy=policy,
        config=EngineConfig(runs_root=root, scripted_events=scenario.events,
                            options=options or {}, backoff_scale=backoff_scale),
    )
    return engine, state
