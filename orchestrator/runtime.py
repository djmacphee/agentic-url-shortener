"""Builds a fully wired Engine. Shared by the CLI, the tests and the dashboard."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
from orchestrator.project import Project, load_project
from orchestrator.scenarios import RECORDED_DIR, REPO_ROOT, Scenario
from orchestrator.state import StateStore

if TYPE_CHECKING:
    from orchestrator.builtins import DeployerFactory


def runs_root() -> Path:
    """Return the directory that holds run state.

    Returns:
        The path in `ORCH_RUNS_DIR` if set, otherwise `.runs` in the repository root.
    """
    return Path(os.environ.get("ORCH_RUNS_DIR", REPO_ROOT / ".runs"))


def new_run_id(scenario: str) -> str:
    """Create a run identifier from a scenario name and the current UTC time.

    Args:
        scenario: Scenario id.

    Returns:
        An id of the form `<scenario>-<YYYYMMDD-HHMMSS>`.
    """
    return f"{scenario}-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"


def make_provider(
    name: str, fallback: str | None = None, record: bool = False, *, model: str | None = None,
) -> LLMProvider:
    """Build an LLM provider, optionally recording and with a fallback.

    Args:
        name: `replay`, `anthropic` or `openai`.
        fallback: Provider to use when the primary fails. Ignored if it equals `name`.
        record: Wrap the provider so its responses are recorded under the recorded directory.
        model: Model override for the live providers.

    Returns:
        The configured provider.

    Raises:
        ValueError: `name` is not a known provider.
    """
    provider: LLMProvider
    if name == "replay":
        provider = ReplayProvider(RECORDED_DIR)
    elif name == "anthropic":
        from agents.llm.anthropic_provider import AnthropicProvider

        provider = AnthropicProvider(model=model)
    elif name == "claude-cli":
        from agents.llm.claude_cli_provider import ClaudeCliProvider

        provider = ClaudeCliProvider(model=model)
    elif name == "openai":
        from agents.llm.openai_provider import OpenAIProvider

        provider = OpenAIProvider(model=model)
    else:
        raise ValueError(f"unknown provider {name!r}")
    if record:
        provider = RecordingProvider(provider, RECORDED_DIR)
    if fallback and fallback != name:
        provider = FallbackProvider(provider, make_provider(fallback))
    return provider


def make_gateway(mode: str, scenario: Scenario, approver: str) -> HumanGateway:
    """Build the human approval gateway for an approval mode.

    Args:
        mode: `auto` (scripted answers from the scenario), `interactive` or `deferred`.
        scenario: Scenario supplying the scripted human inputs.
        approver: Name recorded as the approver in interactive mode.

    Returns:
        The gateway.

    Raises:
        ValueError: `mode` is not a known approval mode.
    """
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
    model: str | None = None,
    fallback_provider: str | None = None,
    record: bool = False,
    approval: str = "auto",
    approver: str = "operator",
    root: Path | None = None,
    options: dict[str, Any] | None = None,
    backoff_scale: float = 1.0,
    gateway: HumanGateway | None = None,
    inject_faults: bool = True,
    project: Project | None = None,
    deployer_factory: DeployerFactory | None = None,
) -> tuple[Engine, StateStore]:
    """Build a fully wired engine for a scenario.

    Opens the state database under the runs root and wires the built-in and agent handlers,
    the policy engine and the approval gateway. No run is started.

    Args:
        scenario: Scenario to run.
        provider: Name of the LLM provider.
        model: Model override for live providers.
        fallback_provider: Provider to fall back to on failure.
        record: Record provider responses for later replay.
        approval: Approval mode, see `make_gateway`.
        approver: Approver name for interactive approvals.
        root: Runs root. Defaults to `runs_root()`.
        options: Engine options such as `open_pr`.
        backoff_scale: Multiplier on retry backoff delays.
        gateway: Gateway to use instead of one made from `approval`.
        inject_faults: Apply the scenario's injected faults to the provider.
        project: Target project. Defaults to the one the scenario names.
        deployer_factory: Builds the deployer for the deploy stages. Defaults to a local one.

    Returns:
        The engine and its state store.
    """
    root = root or runs_root()
    state = StateStore(root / "orchestrator.db")
    llm = make_provider(provider, fallback_provider, record, model=model)
    if inject_faults and scenario.faults:
        llm = FaultInjectingProvider(llm, scenario.faults)
    project = project or load_project(scenario.project)
    policy = PolicyEngine(project.policy_config())
    handlers = {**make_builtin_handlers(policy, project, deployer_factory),
                **make_agent_handlers(llm, project)}
    engine = Engine(
        graph=build_sdlc_graph(project),
        handlers=handlers,
        conditions=CONDITIONS,
        state=state,
        gateway=gateway or make_gateway(approval, scenario, approver),
        policy=policy,
        config=EngineConfig(runs_root=root, scripted_events=scenario.events,
                            options=options or {}, backoff_scale=backoff_scale,
                            project=project.model_dump(mode="json")),
    )
    return engine, state
