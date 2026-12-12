"""Engine behaviour on small synthetic graphs with scripted handlers (fast, no AI model)."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestrator.approvals import DeferredGateway, ScriptedGateway
from orchestrator.audit import read_entries, verify
from orchestrator.engine import Engine, EngineConfig, StageContext
from orchestrator.graph import Graph, RetryPolicy, Stage
from orchestrator.policy import PolicyEngine
from orchestrator.project import load_project
from orchestrator.state import StateStore
from orchestrator.types import (
    FileChange,
    PermanentError,
    RunStatus,
    StageResult,
    StageStatus,
    TransientError,
)


def _policy() -> PolicyEngine:
    """Return the policy engine with the URL shortener project's rules."""
    return PolicyEngine(load_project("shortener").policy_config())


class Script:
    """Handlers whose behaviour per invocation is scripted.

    Each step is "ok", "transient", "permanent", or a callable(ctx) -> StageResult.
    """

    def __init__(self, plan: dict[str, list]) -> None:
        self.plan = plan
        self.calls: dict[str, list[StageContext]] = defaultdict(list)

    def handler(self, name: str):
        """Return the scripted handler registered under the given name."""
        def run(ctx: StageContext) -> StageResult:
            """Record the call, then act out the next scripted step for this handler."""
            self.calls[name].append(ctx)
            steps = self.plan.get(name, ["ok"])
            step = steps[min(len(self.calls[name]), len(steps)) - 1]
            if step == "transient":
                raise TransientError("boom")
            if step == "permanent":
                raise PermanentError("nope")
            if callable(step):
                return step(ctx)
            return StageResult(output={"summary": f"{name} ok", "n": len(self.calls[name])})
        return run


def make_engine(tmp_path: Path, stages: list[Stage], script: Script, gateway=None,
                **cfg) -> tuple[Engine, StateStore]:
    """Build an engine for the stages and script, with run r1 created, plus its state store."""
    graph = Graph(stages)
    names = {s.handler for s in stages if s.kind != "human"} | {s.fallback for s in stages
                                                                 if s.fallback}
    state = StateStore(tmp_path / "orchestrator.db")
    engine = Engine(graph, {n: script.handler(n) for n in names}, {}, state,
                    gateway or ScriptedGateway(), _policy(),
                    EngineConfig(runs_root=tmp_path, backoff_scale=0, **cfg))
    engine.create_run("r1", "test", "do the thing", baseline={"README.md": "x\n"})
    return engine, state


def run(engine: Engine) -> RunStatus:
    """Run the engine's run r1 to completion and return its final status."""
    return asyncio.run(engine.run("r1"))


def events(tmp_path: Path) -> list[str]:
    """Return the audit event names of run r1 in order."""
    return [e["event"] for e in read_entries(tmp_path / "r1" / "audit.jsonl")]


def test_parallel_fanout_and_join(tmp_path: Path) -> None:
    """Independent stages fan out in parallel and join before their dependant."""
    script = Script({})
    engine, state = make_engine(tmp_path, [
        Stage("a", "a"), Stage("b", "b"), Stage("c", "c", deps=("a", "b"))], script)
    assert run(engine) == RunStatus.SUCCEEDED
    ev = events(tmp_path)
    assert ev.index("parallel_fanout") < ev.index("parallel_join")
    assert verify(tmp_path / "r1" / "audit.jsonl").ok


def test_transient_errors_retry_then_succeed(tmp_path: Path) -> None:
    """Transient errors are retried until the stage succeeds within its attempt budget."""
    script = Script({"a": ["transient", "transient", "ok"]})
    engine, state = make_engine(tmp_path, [Stage("a", "a", retry=RetryPolicy(max_attempts=3))],
                                script)
    assert run(engine) == RunStatus.SUCCEEDED
    assert state.stage("r1", "a").attempts == 3


def test_exhausted_retries_use_fallback(tmp_path: Path) -> None:
    """A stage whose retries are exhausted runs its fallback handler and the run succeeds."""
    script = Script({"a": ["transient"] * 5})
    engine, state = make_engine(
        tmp_path, [Stage("a", "a", fallback="a_fallback", retry=RetryPolicy(max_attempts=2))],
        script)
    assert run(engine) == RunStatus.SUCCEEDED
    assert len(script.calls["a"]) == 2 and len(script.calls["a_fallback"]) == 1
    assert "fallback_used" in events(tmp_path)


def test_permanent_error_without_fallback_fails_run(tmp_path: Path) -> None:
    """A permanent error without a fallback fails the run with no retry or downstream start."""
    script = Script({"a": ["permanent"]})
    engine, state = make_engine(tmp_path, [Stage("a", "a"), Stage("b", "b", deps=("a",))],
                                script)
    assert run(engine) == RunStatus.FAILED
    assert len(script.calls["a"]) == 1  # permanent errors are not retried
    assert state.stage("r1", "b").status == StageStatus.PENDING  # never started


def test_exit_gate_failure_rolls_back_and_feeds_back(tmp_path: Path) -> None:
    """A failed exit gate rolls the workspace back and passes feedback to the next attempt."""
    bad = lambda ctx: StageResult(output={}, changes=[  # noqa: E731
        FileChange(path="src/a.py", content="def broken(:\n")])
    good = lambda ctx: StageResult(output={"saw_feedback": ctx.feedback is not None},  # noqa: E731
                                   changes=[FileChange(path="src/a.py", content="x = 1\n")])
    script = Script({"impl": [bad, good]})
    engine, state = make_engine(tmp_path, [
        Stage("impl", "impl", mutates_workspace=True, allowed_paths=("src/",),
              exit_gates=("python_compiles",))], script)
    assert run(engine) == RunStatus.SUCCEEDED
    assert state.stage("r1", "impl").output["saw_feedback"] is True
    assert "rollback" in events(tmp_path)
    assert (engine.ws.root / "src" / "a.py").read_text() == "x = 1\n"


def test_policy_block_prevents_write(tmp_path: Path) -> None:
    """A policy-blocked change is never written to the workspace and fails the run."""
    leak = lambda ctx: StageResult(output={}, changes=[  # noqa: E731
        FileChange(path="src/a.py", content='password = "hunter2hunter2"\n')])
    script = Script({"impl": [leak]})
    engine, state = make_engine(tmp_path, [
        Stage("impl", "impl", mutates_workspace=True, retry=RetryPolicy(max_attempts=2))], script)
    assert run(engine) == RunStatus.FAILED
    assert not (engine.ws.root / "src" / "a.py").exists()
    assert events(tmp_path).count("policy_blocked") == 2


def test_rework_loop_sends_feedback_upstream(tmp_path: Path) -> None:
    """A failing check reworks its upstream stage with the failure summary as feedback."""
    verdicts = iter([False, True])
    check = lambda ctx: StageResult(output={"passed": next(verdicts), "summary": "1 failed"})  # noqa: E731
    impl = lambda ctx: StageResult(  # noqa: E731
        output={"feedback": ctx.feedback},
        changes=[FileChange(path="src/a.py", content=f"v = {len(ctx.feedback or '')}\n")])
    script = Script({"impl": [impl], "check": [check]})
    engine, state = make_engine(tmp_path, [
        Stage("impl", "impl", mutates_workspace=True),
        Stage("check", "check", deps=("impl",), exit_gates=("tests_pass",),
              retry=RetryPolicy(max_attempts=1), rework_target="impl", max_rework=1),
    ], script)
    assert run(engine) == RunStatus.SUCCEEDED
    assert len(script.calls["impl"]) == 2
    assert "1 failed" in state.stage("r1", "impl").output["feedback"]
    assert {"rework_requested", "rollback"} <= set(events(tmp_path))


def test_last_rework_goes_to_the_fallback(tmp_path: Path) -> None:
    """When the target cannot fix the failure, the fallback gets it, with its previous files."""
    verdicts = iter([False, False, True])
    check = lambda ctx: StageResult(output={"passed": next(verdicts), "summary": "1 failed"})  # noqa: E731

    def author(path: str) -> Callable[[StageContext], StageResult]:
        """Build a handler that writes one file and records the previous attempt it was given.

        Args:
            path: File the handler writes.

        Returns:
            The handler.
        """
        return lambda ctx: StageResult(
            output={"previous": [c.path for c in ctx.previous]},
            changes=[FileChange(path=path, content=f"v = {ctx.invocation}\n")])

    script = Script({"impl": [author("src/a.py")], "tests": [author("src/b.py")],
                     "check": [check]})
    engine, state = make_engine(tmp_path, [
        Stage("impl", "impl", mutates_workspace=True),
        Stage("tests", "tests", mutates_workspace=True),
        Stage("check", "check", deps=("impl", "tests"), exit_gates=("tests_pass",),
              retry=RetryPolicy(max_attempts=1), rework_target="impl", max_rework=2,
              rework_fallback="tests"),
    ], script)
    assert run(engine) == RunStatus.SUCCEEDED
    assert len(script.calls["impl"]) == 2
    assert len(script.calls["tests"]) == 2
    assert state.stage("r1", "tests").output["previous"] == ["src/b.py"]


def test_rework_budget_exhaustion_fails(tmp_path: Path) -> None:
    """The run fails once a stage's rework budget is used up."""
    check = lambda ctx: StageResult(output={"passed": False, "summary": "still failing"})  # noqa: E731
    script = Script({"check": [check]})
    engine, state = make_engine(tmp_path, [
        Stage("impl", "impl"),
        Stage("check", "check", deps=("impl",), exit_gates=("tests_pass",),
              retry=RetryPolicy(max_attempts=1), rework_target="impl", max_rework=2),
    ], script)
    assert run(engine) == RunStatus.FAILED
    assert len(script.calls["impl"]) == 3
    assert "rework_exhausted" in events(tmp_path)


def test_deferred_approval_pauses_then_resumes_with_recorded_decision(tmp_path: Path) -> None:
    """A deferred approval pauses the run and a recorded decision resumes it."""
    script = Script({})
    stages = [Stage("a", "a"), Stage("gate", "approval", deps=("a",), kind="human"),
              Stage("b", "b", deps=("gate",))]
    engine, state = make_engine(tmp_path, stages, script, gateway=DeferredGateway())
    assert run(engine) == RunStatus.PAUSED
    rec = state.stage("r1", "gate")
    assert rec.status == StageStatus.AWAITING_APPROVAL
    state.record_decision("r1", "gate", rec.input_hash, "approval", {"approved": True},
                          "human:alice", "lgtm")
    assert run(engine) == RunStatus.SUCCEEDED
    granted = [e for e in read_entries(tmp_path / "r1" / "audit.jsonl")
               if e["event"] == "approval_granted"]
    assert granted[0]["actor"] == "human:alice"


def test_rejection_fails_run_and_blocks_downstream(tmp_path: Path) -> None:
    """A rejected approval fails the run and downstream stages never run."""
    script = Script({})
    stages = [Stage("gate", "approval", kind="human"), Stage("b", "b", deps=("gate",))]
    engine, state = make_engine(tmp_path, stages, script,
                                gateway=ScriptedGateway(reject_stages=frozenset({"gate"})))
    assert run(engine) == RunStatus.FAILED
    assert "b" not in script.calls


def test_safe_stop_and_resume(tmp_path: Path) -> None:
    """A STOP file halts the run safely and resuming does not redo completed stages."""
    def stop_after(ctx: StageContext) -> StageResult:
        """Request a safe stop by writing the STOP file, then succeed."""
        (ctx.run_dir / "STOP").write_text("operator")
        return StageResult(output={"summary": "a"})

    script = Script({"a": [stop_after]})
    engine, state = make_engine(tmp_path, [Stage("a", "a"), Stage("b", "b", deps=("a",))],
                                script)
    assert run(engine) == RunStatus.STOPPED
    assert state.stage("r1", "b").status == StageStatus.PENDING
    engine.kill.clear()
    assert run(engine) == RunStatus.SUCCEEDED
    assert len(script.calls["a"]) == 1  # completed work is not redone on resume


def test_failure_budget_trips_circuit_breaker(tmp_path: Path) -> None:
    """Exceeding the failure budget stops the run even with retries left."""
    script = Script({"a": ["transient"] * 10})
    engine, state = make_engine(tmp_path, [Stage("a", "a", retry=RetryPolicy(max_attempts=10))],
                                script, max_failures=3)
    assert run(engine) == RunStatus.STOPPED
    assert len(script.calls["a"]) == 3


def test_amendment_replans_only_affected_stages(tmp_path: Path) -> None:
    """A requirement amendment re-runs only the stages it affects and their dependants."""
    script = Script({})
    stages = [Stage("req", "req", reads_requirement=True), Stage("index", "index"),
              Stage("design", "design", deps=("req", "index"))]
    engine, state = make_engine(tmp_path, stages, script)
    assert run(engine) == RunStatus.SUCCEEDED
    state.add_event("r1", "amend_requirement", {"text": "also X"}, "human:bob")
    assert run(engine) == RunStatus.SUCCEEDED
    assert len(script.calls["req"]) == 2
    assert len(script.calls["index"]) == 1  # unaffected stage reused
    assert len(script.calls["design"]) == 2  # downstream of a changed output re-ran
    assert "AMENDMENT (human:bob): also X" in state.get_run("r1").requirement


def test_condition_false_skips_stage(tmp_path: Path) -> None:
    """A stage whose condition is false is skipped and its dependants still run."""
    script = Script({})
    graph = [Stage("a", "a"), Stage("opt", "opt", deps=("a",), condition="never"),
             Stage("b", "b", deps=("opt",))]
    engine, state = make_engine(tmp_path, graph, script)
    engine.conditions["never"] = lambda ctx: (False, "not needed")
    assert run(engine) == RunStatus.SUCCEEDED
    assert state.stage("r1", "opt").status == StageStatus.SKIPPED
    assert "opt" not in script.calls


@pytest.mark.parametrize("missing", ["nope"])
def test_engine_refuses_unregistered_handlers(tmp_path: Path, missing: str) -> None:
    """The engine refuses to start when a stage names a handler that is not registered."""
    with pytest.raises(ValueError, match="no handler"):
        Engine(Graph([Stage("a", missing)]), {}, {}, StateStore(tmp_path / "s.db"),
               ScriptedGateway(), _policy(), EngineConfig(runs_root=tmp_path))


def test_lazy_replan_waits_for_invalidated_ancestor_before_running_downstream(
    tmp_path: Path,
) -> None:
    """Downstream stages do not run on stale outputs while an ancestor is being replanned."""
    script = Script({})
    stages = [
        Stage("req", "req", reads_requirement=True),
        Stage("design", "design", deps=("req",)),
        Stage("docs", "docs", deps=("design",)),
    ]
    events_cfg = [{"after_stage": "design", "text": "add counter", "actor": "reviewer"}]
    engine, state = make_engine(tmp_path, stages, script, scripted_events=events_cfg)
    assert run(engine) == RunStatus.SUCCEEDED
    assert len(script.calls["req"]) == 2
    assert len(script.calls["design"]) == 2
    assert len(script.calls["docs"]) == 1  # never ran speculatively against design v1
    assert state.stage("r1", "docs").output is not None


def test_policy_escalation_defers_before_disk_and_preserves_lineage(tmp_path: Path) -> None:
    """A deferred policy escalation never writes before approval and keeps decisions on resume."""
    impl = lambda ctx: StageResult(  # noqa: E731
        output={"summary": "update config"},
        changes=[FileChange(path="shortener/config.py", content="TIMEOUT = 5\n")],
        rationale="Add timeout setting",
        decisions=["Default timeout to 5 seconds"],
    )
    script = Script({"impl": [impl]})
    stages = [Stage("impl", "impl", mutates_workspace=True, allowed_paths=("shortener/",))]
    engine, state = make_engine(tmp_path, stages, script, gateway=DeferredGateway())
    assert run(engine) == RunStatus.PAUSED
    rec = state.stage("r1", "impl")
    assert rec.status == StageStatus.AWAITING_APPROVAL
    assert rec.commit_sha is None
    assert not (engine.ws.root / "shortener" / "config.py").exists()

    state.record_decision("r1", "impl", rec.input_hash or "", "policy_approval",
                          {"approved": True}, "human:alice", "reviewed")
    assert run(engine) == RunStatus.SUCCEEDED
    assert (engine.ws.root / "shortener" / "config.py").read_text() == "TIMEOUT = 5\n"
    entries = read_entries(tmp_path / "r1" / "audit.jsonl")
    decisions = [e["data"]["decision"] for e in entries if e["event"] == "decision"]
    assert "Default timeout to 5 seconds" in decisions
    succeeded = [e for e in entries if e["event"] == "stage_succeeded" and e["stage"] == "impl"]
    assert succeeded[0]["data"]["rationale"] == "Add timeout setting"


def test_policy_escalation_rejection_preserves_parallel_sibling_commit(tmp_path: Path) -> None:
    """Rejecting one stage's policy escalation never discards a parallel sibling's commit."""
    impl = lambda ctx: StageResult(  # noqa: E731
        output={"summary": "cfg"},
        changes=[FileChange(path="shortener/config.py", content="X = 1\n")],
    )
    tests = lambda ctx: StageResult(  # noqa: E731
        output={"summary": "tests"},
        changes=[FileChange(path="tests/test_ok.py", content="def test_ok(): assert True\n")],
    )
    script = Script({"impl": [impl], "tests": [tests]})
    stages = [
        Stage("impl", "impl", mutates_workspace=True, allowed_paths=("shortener/",)),
        Stage("tests", "tests", mutates_workspace=True, allowed_paths=("tests/",)),
    ]
    gw = ScriptedGateway(reject_stages=frozenset({"impl"}))
    engine, state = make_engine(tmp_path, stages, script, gateway=gw)
    assert run(engine) == RunStatus.FAILED
    assert state.stage("r1", "impl").status == StageStatus.FAILED
    assert state.stage("r1", "tests").status == StageStatus.SUCCEEDED
    assert not (engine.ws.root / "shortener" / "config.py").exists()
    assert (engine.ws.root / "tests" / "test_ok.py").exists()


def test_design_exit_gate_retries_invalid_task_plan(tmp_path: Path) -> None:
    """A cyclic task decomposition fails valid_task_plan and retries with feedback."""
    bad = lambda ctx: StageResult(output={"tasks": [  # noqa: E731
        {"id": "T1", "title": "a", "owner_stage": "implement", "depends_on": ["T2"]},
        {"id": "T2", "title": "b", "owner_stage": "tests", "depends_on": ["T1"]},
        {"id": "T3", "title": "c", "owner_stage": "docs", "depends_on": []},
    ]})
    good = lambda ctx: StageResult(output={  # noqa: E731
        "saw_feedback": ctx.feedback is not None,
        "tasks": [
            {"id": "T1", "title": "a", "owner_stage": "implement", "depends_on": []},
            {"id": "T2", "title": "b", "owner_stage": "tests", "depends_on": ["T1"]},
            {"id": "T3", "title": "c", "owner_stage": "docs", "depends_on": []},
        ],
    })
    script = Script({"design": [bad, good]})
    engine, state = make_engine(
        tmp_path, [Stage("design", "design", exit_gates=("valid_task_plan",))], script
    )
    assert run(engine) == RunStatus.SUCCEEDED
    assert state.stage("r1", "design").output["saw_feedback"] is True

def test_clarification_answers_survive_a_replan_that_skips_clarify(tmp_path: Path) -> None:
    """After an amendment, every agent still sees the answers given before it."""
    from orchestrator.pipeline import has_blocking_ambiguities

    def asks(ctx: StageContext) -> StageResult:
        """Return requirements with one blocking question."""
        return StageResult(output={"ambiguities": [
            {"id": "A1", "question": "Existing links too?", "blocking": True}]})

    def settled(ctx: StageContext) -> StageResult:
        """Return requirements with nothing left to ask."""
        return StageResult(output={"ambiguities": []})

    script = Script({"req": [asks, settled]})
    stages = [Stage("requirements", "req", reads_requirement=True),
              Stage("clarify", "clarification", deps=("requirements",), kind="human",
                    condition="ask"),
              Stage("design", "design", deps=("requirements", "clarify")),
              Stage("build", "build", deps=("design",))]
    engine, state = make_engine(tmp_path, stages, script,
                                gateway=ScriptedGateway(answers={"A1": "New links only"}))
    engine.conditions["ask"] = has_blocking_ambiguities
    assert run(engine) == RunStatus.SUCCEEDED
    assert script.calls["req"][0].clarifications == []

    state.add_event("r1", "amend_requirement", {"text": "also X"}, "human:bob")
    assert run(engine) == RunStatus.SUCCEEDED
    assert state.stage("r1", "clarify").status == StageStatus.SKIPPED
    for stage in ("req", "design", "build"):
        (kept,) = script.calls[stage][-1].clarifications
        assert (kept["question"], kept["answer"]) == ("Existing links too?", "New links only")


def test_every_agent_prompt_includes_stakeholder_decisions(tmp_path: Path) -> None:
    """Each agent role renders the stakeholder's answers into its prompt."""
    from agents.roles import make_agent_handlers

    script = Script({})
    engine, _ = make_engine(tmp_path, [Stage("a", "a")], script)
    assert run(engine) == RunStatus.SUCCEEDED
    ctx = script.calls["a"][0]
    ctx.clarifications = [{"question": "Scope?", "answer": "New links only",
                           "answered_by": "human:bob"}]
    for agent in make_agent_handlers(None, load_project()).values():
        assert "New links only" in agent.prompt(ctx), agent.name
