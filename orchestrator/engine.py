"""The orchestration engine.

Control flow, per loop iteration:
  1. Safe-stop check: kill switch, signal, failure budget.
  2. Apply pending requirement amendments.
  3. Replan: any finished stage whose input hash changed is invalidated and will re-run.
     Stages whose inputs are unchanged are reused.
  4. Find ready stages (dependencies satisfied) and run them concurrently (fan-out). The loop is
     the synchronisation point (fan-in).
  5. Stop when nothing is ready: SUCCEEDED, FAILED, or PAUSED (waiting on a human).

Per stage:
  condition -> entry gates -> [human checkpoint | attempt loop]
  attempt loop = handler -> policy check (pre-apply) -> apply + commit -> exit gates
                 transient error  -> backoff, retry
                 gate failure     -> rollback commit, retry with feedback, or rework upstream
                 permanent error  -> go to fallback handler
                 exhausted        -> FAILED
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from orchestrator.approvals import ApprovalRequest, HumanGateway, InputRequest
from orchestrator.audit import AuditLog
from orchestrator.gates import GATES
from orchestrator.gitops import Workspace
from orchestrator.graph import Graph, Stage
from orchestrator.policy import PolicyEngine, Severity, summarise
from orchestrator.recovery import FailureBudget, KillSwitch
from orchestrator.state import StateStore
from orchestrator.types import (
    GateFailure,
    PermanentError,
    RunStatus,
    StageResult,
    StageStatus,
    TransientError,
    sha256_of,
)


@dataclass
class StageContext:
    run_id: str
    scenario: str
    stage: Stage
    requirement: str
    upstream: dict[str, dict[str, Any]]
    workspace: Workspace
    run_dir: Path
    lineage: list[dict[str, Any]] = field(default_factory=list)
    attempt: int = 1
    invocation: int = 1
    feedback: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


Handler = Callable[[StageContext], StageResult | Awaitable[StageResult]]
Condition = Callable[[StageContext], tuple[bool, str]]


@dataclass
class EngineConfig:
    runs_root: Path
    max_parallel: int = 4
    max_failures: int = 10
    backoff_scale: float = 1.0  # tests use 0 to skip sleeping
    scripted_events: list[dict[str, Any]] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)


class Engine:
    def __init__(
        self, graph: Graph, handlers: dict[str, Handler], conditions: dict[str, Condition],
        state: StateStore, gateway: HumanGateway, policy: PolicyEngine, config: EngineConfig,
    ) -> None:
        missing = {s.handler for s in graph.stages.values() if s.kind != "human"} - set(handlers)
        missing |= {s.fallback for s in graph.stages.values() if s.fallback} - set(handlers)
        if missing:
            raise ValueError(f"no handler registered for {sorted(missing)}")
        self.graph, self.handlers, self.conditions = graph, handlers, conditions
        self.state, self.gateway, self.policy, self.config = state, gateway, policy, config
        self._ws_lock = asyncio.Lock()

    # ======================================================================================
    # Run lifecycle
    # ======================================================================================
    def create_run(
        self, run_id: str, scenario: str, requirement: str, baseline: dict[str, str] | None = None,
        target_repo: Path | None = None,
    ) -> Path:
        run_dir = self.config.runs_root / run_id
        ws_root = run_dir / "workspace"
        run_dir.mkdir(parents=True, exist_ok=False)
        branch = f"agent/{run_id}"
        if target_repo is not None:
            ws = Workspace.create_worktree(target_repo, ws_root, branch)
        else:
            ws = Workspace.create_fresh(ws_root, branch, baseline or {})
        self.state.create_run(
            run_id, scenario, requirement, str(ws_root),
            {"branch": branch, "base_branch": ws.base_branch, "fired_events": [],
             "graph": {sid: s.to_dict() for sid, s in self.graph.stages.items()}},
            list(self.graph.order),
        )
        self.state.update_run(run_id, base_sha=ws.base_sha())
        return run_dir

    async def run(self, run_id: str) -> RunStatus:
        run = self.state.get_run(run_id)
        self.run_dir = self.config.runs_root / run_id
        self.audit = AuditLog(self.run_dir / "audit.jsonl", run_id)
        self.ws = Workspace(Path(run.workspace), run.config["branch"], run.config["base_branch"])
        self.kill = KillSwitch(self.config.runs_root, self.run_dir)
        self.budget = FailureBudget(self.config.max_failures)
        self.kill.install_signal_handler()
        resumed = bool(self.audit.entries())

        # Crash or pause recovery: anything in flight or waiting is re-evaluated from scratch.
        # Human decisions are stored, so a waiting stage resolves immediately if a human acted.
        for sid, rec in self.state.stages(run_id).items():
            if rec.status == StageStatus.RUNNING or (
                rec.status.waiting_on_human and not rec.commit_sha
            ):
                self.state.update_stage(run_id, sid, status=StageStatus.PENDING)
        self.ws.reset_hard(self.ws.head())  # drop any uncommitted partial writes
        self._pending_rebuild = False
        self.resolve_escalations(run_id)
        if self._pending_rebuild:
            await self._rebuild_workspace(run_id, exclude=set(),
                                          reason="policy escalation rejected by human")

        self.audit.append(
            "run_resumed" if resumed else "run_started",
            scenario=run.scenario, requirement=run.requirement, workspace=run.workspace,
            branch=self.ws.branch, base_sha=run.base_sha,
            graph=self.graph.to_mermaid() if not resumed else None,
        )
        self.state.update_run(run_id, status=RunStatus.RUNNING)
        try:
            status = await self._loop(run_id)
        except Exception as exc:  # engine defect: fail safe, keep the evidence
            self.audit.append("engine_error", error=repr(exc))
            status = self._safe_stop(run_id, f"engine error: {exc!r}")
        self.state.update_run(run_id, status=status)
        self.audit.append("run_finished", status=str(status),
                          statuses={k: str(v) for k, v in self.state.statuses(run_id).items()})
        return status

    async def _loop(self, run_id: str) -> RunStatus:
        while True:
            if self.kill.triggered():
                return self._safe_stop(run_id, self.kill.reason)
            self._apply_events(run_id)
            await self._replan(run_id)
            statuses = self.state.statuses(run_id)
            ready = self.graph.ready(statuses)
            if not ready:
                if any(s.waiting_on_human for s in statuses.values()):
                    waiting = [k for k, v in statuses.items() if v.waiting_on_human]
                    self.audit.append("run_paused", waiting_on=waiting)
                    return RunStatus.PAUSED
                if all(s.satisfied for s in statuses.values()):
                    return RunStatus.SUCCEEDED
                return RunStatus.FAILED
            batch = ready[: self.config.max_parallel]
            if len(batch) > 1:
                self.audit.append("parallel_fanout", stages=batch)
            results = await asyncio.gather(
                *(self._execute_stage(run_id, sid) for sid in batch), return_exceptions=True
            )
            for sid, res in zip(batch, results, strict=True):
                if isinstance(res, BaseException):
                    self.audit.append("engine_error", stage=sid, error=repr(res))
                    self.state.update_stage(run_id, sid, status=StageStatus.FAILED, error=repr(res))
            if len(batch) > 1:
                self.audit.append("parallel_join", stages=batch)

    def _safe_stop(self, run_id: str, reason: str) -> RunStatus:
        for sid, rec in self.state.stages(run_id).items():
            if rec.status == StageStatus.RUNNING:
                self.state.update_stage(run_id, sid, status=StageStatus.PENDING)
        head = self.ws.head()
        self.ws.reset_hard(head)  # last committed snapshot: consistent by construction
        self.audit.append("safe_stop", reason=reason, workspace_head=head)
        return RunStatus.STOPPED

    # ======================================================================================
    # Context, hashing, replanning
    # ======================================================================================
    def _input_hash(self, run_id: str, stage: Stage, stages: dict | None = None) -> str:
        stages = stages or self.state.stages(run_id)
        payload: dict[str, Any] = {
            "stage": stage.to_dict(),
            "deps": {d: stages[d].output_hash for d in stage.deps},
        }
        if stage.reads_requirement:
            payload["requirement"] = self.state.get_run(run_id).requirement
        return sha256_of(payload)

    def _context(self, run_id: str, stage: Stage) -> StageContext:
        run = self.state.get_run(run_id)
        stages = self.state.stages(run_id)
        upstream: dict[str, dict[str, Any]] = {}
        for sid in self.graph.upstream(stage.id):
            output = stages[sid].output
            if output is not None and stages[sid].status.satisfied:
                upstream[sid] = output
        lineage = [e for e in self.audit.entries() if e["event"] == "decision"]
        return StageContext(
            run_id=run_id, scenario=run.scenario, stage=stage, requirement=run.requirement,
            upstream=upstream, workspace=self.ws, run_dir=self.run_dir, lineage=lineage,
            feedback=stages[stage.id].feedback, options=self.config.options,
        )

    async def _replan(self, run_id: str) -> None:
        stages = self.state.stages(run_id)
        invalidated: list[str] = []
        for sid in self.graph.order:
            rec = stages[sid]
            if rec.status in (StageStatus.PENDING, StageStatus.RUNNING) or rec.input_hash is None:
                continue
            current = self._input_hash(run_id, self.graph.stages[sid], stages)
            if current != rec.input_hash:
                invalidated.append(sid)
                self.state.update_stage(run_id, sid, status=StageStatus.PENDING, rework_count=0)
                self.audit.append("replan_invalidated", stage=sid, previous_status=str(rec.status),
                                  old_input_hash=rec.input_hash, new_input_hash=current)
        if not invalidated:
            return
        affected = set(invalidated).union(*(self.graph.downstream(s) for s in invalidated))
        reused = [s for s in self.graph.order if s not in affected and stages[s].status.satisfied]
        pending_recheck = [s for s in self.graph.order if s in affected and s not in invalidated
                           and stages[s].status.satisfied]
        # Downstream stages are re-checked lazily: if an upstream re-run yields an identical
        # output, its dependents keep their results.
        self.audit.append("replan", invalidated=invalidated, reused=reused,
                          pending_recheck=pending_recheck)
        if any(self.graph.stages[s].mutates_workspace and stages[s].commit_sha
               for s in invalidated):
            await self._rebuild_workspace(run_id, exclude=set(invalidated),
                                          reason="replan invalidated workspace changes")

    def _apply_events(self, run_id: str) -> None:
        for ev in self.state.pending_events(run_id):
            if ev["kind"] == "amend_requirement":
                run = self.state.get_run(run_id)
                text = ev["payload"]["text"]
                new_req = f"{run.requirement}\n\nAMENDMENT ({ev['actor']}): {text}"
                self.state.update_run(run_id, requirement=new_req)
                self.audit.append("requirement_amended", actor=ev["actor"], amendment=text,
                                  new_requirement_hash=sha256_of(new_req))
            self.state.mark_event_applied(ev["id"])

    def _fire_scripted_events(self, run_id: str, after_stage: str) -> None:
        run = self.state.get_run(run_id)
        fired = run.config.get("fired_events", [])
        for i, ev in enumerate(self.config.scripted_events):
            if ev["after_stage"] == after_stage and i not in fired:
                self.state.add_event(run_id, "amend_requirement", {"text": ev["text"]},
                                     ev.get("actor", "scenario-script"))
                fired.append(i)
                self.state.update_run(run_id, config={**run.config, "fired_events": fired})

    async def _rebuild_workspace(self, run_id: str, exclude: set[str], reason: str) -> None:
        """Rollback: reset to the run's base, then re-apply every still-valid stage's changes."""
        async with self._ws_lock:
            run = self.state.get_run(run_id)
            before = self.ws.head()
            self.ws.reset_hard(run.base_sha or before)
            stages = self.state.stages(run_id)
            reapplied = []
            for sid in self.graph.order:
                rec = stages[sid]
                if (sid in exclude or not self.graph.stages[sid].mutates_workspace
                        or not rec.changes or rec.status != StageStatus.SUCCEEDED):
                    continue
                self.ws.apply(rec.changes)
                sha = self.ws.commit(f"{sid}: re-applied after rollback ({reason})")
                self.state.update_stage(run_id, sid, commit_sha=sha)
                reapplied.append(sid)
            for sid in exclude:
                self.state.update_stage(run_id, sid, commit_sha=None)
            self.audit.append("rollback", reason=reason, from_sha=before, to_sha=self.ws.head(),
                              discarded=sorted(exclude), reapplied=reapplied)

    # ======================================================================================
    # Stage execution
    # ======================================================================================
    async def _execute_stage(self, run_id: str, sid: str) -> None:
        stage = self.graph.stages[sid]
        input_hash = self._input_hash(run_id, stage)
        ctx = self._context(run_id, stage)

        if stage.condition:
            run_it, why = self.conditions[stage.condition](ctx)
            if not run_it:
                self.state.update_stage(run_id, sid, status=StageStatus.SKIPPED,
                                        input_hash=input_hash, output={"skipped": why},
                                        output_hash=sha256_of({"skipped": why}))
                self.audit.append("stage_skipped", stage=sid, condition=stage.condition, reason=why)
                return
            self.audit.append("condition_met", stage=sid, condition=stage.condition, reason=why)

        for gate in stage.entry_gates:
            ok, detail = GATES[gate](ctx, None)
            self.audit.append("entry_gate", stage=sid, gate=gate, passed=ok, detail=detail)
            if not ok:
                self.state.update_stage(run_id, sid, status=StageStatus.FAILED,
                                        input_hash=input_hash, error=f"entry gate {gate}: {detail}")
                self.audit.append("stage_failed", stage=sid, reason=f"entry gate {gate}")
                return

        if stage.kind == "human":
            self._human_stage(run_id, stage, ctx, input_hash)
            return

        self.state.update_stage(run_id, sid, status=StageStatus.RUNNING, input_hash=input_hash,
                                started_at=_iso_now(), error=None)
        self.audit.append("stage_started", stage=sid, handler=stage.handler,
                          input_hash=input_hash, upstream=sorted(ctx.upstream))

        plan = [(stage.handler, stage.retry.max_attempts)]
        if stage.fallback:
            plan.append((stage.fallback, 1))
        feedback, last_error = ctx.feedback, ""

        for handler_name, max_attempts in plan:
            if handler_name != stage.handler:
                self.audit.append("fallback_used", stage=sid, fallback=handler_name,
                                  after_error=last_error[:500])
            for attempt in range(1, max_attempts + 1):
                if self.kill.triggered():
                    self.state.update_stage(run_id, sid, status=StageStatus.PENDING)
                    return
                rec = self.state.stage(run_id, sid)
                invocation = rec.invocations + 1
                self.state.update_stage(run_id, sid, attempts=rec.attempts + 1,
                                        invocations=invocation)
                attempt_ctx = replace(ctx, attempt=attempt, invocation=invocation,
                                      feedback=feedback)
                self.audit.append("attempt_started", stage=sid, handler=handler_name,
                                  attempt=attempt, invocation=invocation,
                                  with_feedback=feedback is not None)
                t0 = time.perf_counter()
                try:
                    result = await asyncio.wait_for(
                        self._call(handler_name, attempt_ctx), timeout=stage.timeout_s
                    )
                    escalation = await self._accept(run_id, stage, attempt_ctx, result)
                except (TransientError, TimeoutError) as exc:
                    last_error = repr(exc)
                    self.audit.append("attempt_failed", stage=sid, kind="transient",
                                      error=last_error, attempt=attempt)
                    if self._charge_failure():
                        return
                    if attempt < max_attempts:
                        await asyncio.sleep(stage.retry.delay(attempt) * self.config.backoff_scale)
                    continue
                except GateFailure as exc:
                    last_error, feedback = str(exc), exc.detail
                    self.audit.append("gate_failed", stage=sid, gate=exc.gate,
                                      detail=exc.detail[:4000], attempt=attempt)
                    if self._charge_failure():
                        return
                    if stage.rework_target:
                        if await self._rework(run_id, stage, exc.detail):
                            return
                        break
                    continue
                except PermanentError as exc:
                    last_error = str(exc)
                    self.audit.append("attempt_failed", stage=sid, kind="permanent",
                                      error=last_error, attempt=attempt)
                    if self._charge_failure():
                        return
                    break

                if escalation is not None:
                    return  # stage is waiting for a human to approve a policy escalation
                self._succeed(run_id, stage, input_hash, handler_name, result,
                              time.perf_counter() - t0)
                return

        self.state.update_stage(run_id, sid, status=StageStatus.FAILED, error=last_error[:2000],
                                finished_at=_iso_now())
        self.audit.append("stage_failed", stage=sid, error=last_error[:2000])

    async def _call(self, handler_name: str, ctx: StageContext) -> StageResult:
        handler = self.handlers[handler_name]
        if inspect.iscoroutinefunction(handler):
            return await handler(ctx)
        return await asyncio.to_thread(handler, ctx)  # type: ignore[arg-type]

    def _charge_failure(self) -> bool:
        if self.budget.record():
            self.kill.trigger(f"failure budget exhausted ({self.budget.max_failures} failures)")
            return True
        return False

    async def _accept(
        self, run_id: str, stage: Stage, ctx: StageContext, result: StageResult
    ) -> str | None:
        """Validate and land a result. Raises GateFailure. Returns a marker if it awaits a human."""
        escalations = []
        if stage.mutates_workspace:
            findings = self.policy.check_changes(result.changes, stage.allowed_paths)
            blocking = [f for f in findings if f.severity == Severity.BLOCK]
            escalations = [f for f in findings if f.severity == Severity.REQUIRE_APPROVAL]
            warnings = [f for f in findings if f.severity == Severity.WARN]
            if warnings:
                self.audit.append("policy_warning", stage=stage.id,
                                  findings=[f.to_dict() for f in warnings])
            if blocking:
                self.audit.append("policy_blocked", stage=stage.id,
                                  findings=[f.to_dict() for f in blocking])
                raise GateFailure("policy", summarise(blocking))

            async with self._ws_lock:
                pre = self.ws.head()
                self.ws.apply(result.changes)
                sha = self.ws.commit(
                    f"{stage.id}: {result.output.get('summary', 'agent change')[:72]}\n\n"
                    f"run={run_id} stage={stage.id} invocation={ctx.invocation}"
                )
                try:
                    self._run_exit_gates(stage, ctx, result)
                except GateFailure:
                    self.ws.reset_hard(pre)
                    self.audit.append("rollback", stage=stage.id, reason="exit gate failed",
                                      from_sha=sha, to_sha=pre)
                    raise
            result.output["_commit"] = sha
        else:
            self._run_exit_gates(stage, ctx, result)

        if escalations:
            self.audit.append("policy_escalated", stage=stage.id,
                              findings=[f.to_dict() for f in escalations])
            input_hash = self._input_hash(run_id, stage)
            decision = self._decide(
                run_id, stage.id, input_hash, "policy_approval",
                ApprovalRequest(run_id, stage.id, f"Policy escalation in {stage.id}",
                                summarise(escalations), "high"),
            )
            if decision is None:
                self.state.update_stage(
                    run_id, stage.id, status=StageStatus.AWAITING_APPROVAL, input_hash=input_hash,
                    output=result.output, changes=result.changes,
                    commit_sha=result.output.get("_commit"),
                )
                self.audit.append("awaiting_human", stage=stage.id, kind="policy_approval")
                return "awaiting"
            if not decision["approved"]:
                async with self._ws_lock:
                    self.ws.reset_hard(pre)
                    self.audit.append("rollback", stage=stage.id,
                                      reason="policy escalation rejected",
                                      from_sha=result.output.get("_commit"), to_sha=pre)
                raise PermanentError(f"policy escalation rejected by {decision['actor']}")
        return None

    def _run_exit_gates(self, stage: Stage, ctx: StageContext, result: StageResult) -> None:
        for gate in stage.exit_gates:
            ok, detail = GATES[gate](ctx, result)
            self.audit.append("exit_gate", stage=stage.id, gate=gate, passed=ok,
                              detail=detail[:1000])
            if not ok:
                raise GateFailure(gate, detail)

    def _succeed(
        self, run_id: str, stage: Stage, input_hash: str, handler_name: str,
        result: StageResult, seconds: float,
    ) -> None:
        output = {k: v for k, v in result.output.items() if k != "_commit"}
        output_hash = sha256_of({"output": output,
                                 "changes": [c.model_dump() for c in result.changes]})
        self.state.update_stage(
            run_id, stage.id, status=StageStatus.SUCCEEDED, input_hash=input_hash,
            output=result.output, output_hash=output_hash,
            changes=result.changes if stage.mutates_workspace else None,
            commit_sha=result.output.get("_commit"), feedback=None, error=None,
            finished_at=_iso_now(),
        )
        derived_from = {d: self.state.stage(run_id, d).output_hash for d in stage.deps}
        for decision in result.decisions:
            self.audit.append("decision", actor=f"agent:{handler_name}", stage=stage.id,
                              decision=decision, derived_from=derived_from)
        self.audit.append(
            "stage_succeeded", actor=f"agent:{handler_name}" if stage.kind == "agent" else "system",
            stage=stage.id, output_hash=output_hash, commit=result.output.get("_commit"),
            files=[c.path for c in result.changes], rationale=result.rationale[:2000],
            seconds=round(seconds, 3),
        )
        self._fire_scripted_events(run_id, stage.id)

    async def _rework(self, run_id: str, stage: Stage, detail: str) -> bool:
        """Send work back upstream (non-linear flow). False if the rework budget is spent."""
        rec = self.state.stage(run_id, stage.id)
        target = stage.rework_target
        assert target is not None
        if rec.rework_count >= stage.max_rework:
            self.audit.append("rework_exhausted", stage=stage.id, target=target,
                              max_rework=stage.max_rework)
            return False
        self.audit.append("rework_requested", stage=stage.id, target=target,
                          rework=rec.rework_count + 1, feedback=detail[:4000])
        self.state.update_stage(run_id, target, status=StageStatus.PENDING, feedback=detail[:8000])
        self.state.update_stage(run_id, stage.id, status=StageStatus.PENDING,
                                rework_count=rec.rework_count + 1)
        await self._rebuild_workspace(run_id, exclude={target},
                                      reason=f"{stage.id} failed; reworking {target}")
        return True

    # ======================================================================================
    # Human checkpoints
    # ======================================================================================
    def _decide(
        self, run_id: str, stage_id: str, input_hash: str, kind: str, req: ApprovalRequest
    ) -> dict[str, Any] | None:
        stored = self.state.latest_decision(run_id, stage_id, input_hash, kind)
        if stored is None:
            d = self.gateway.approve(req)
            if d is None:
                return None
            self.state.record_decision(run_id, stage_id, input_hash, kind,
                                       {"approved": d.approved}, d.actor, d.reason)
            stored = {"payload": {"approved": d.approved}, "actor": d.actor, "reason": d.reason}
        approved = bool(stored["payload"]["approved"])
        self.audit.append("approval_granted" if approved else "approval_rejected",
                          actor=stored["actor"], stage=stage_id, kind=kind,
                          reason=stored.get("reason"), input_hash=input_hash)
        return {"approved": approved, "actor": stored["actor"], "reason": stored.get("reason")}

    def _human_stage(self, run_id: str, stage: Stage, ctx: StageContext, input_hash: str) -> None:
        if stage.handler == "clarification":
            self._clarification(run_id, stage, ctx, input_hash)
            return
        req = ApprovalRequest(run_id, stage.id, stage.description or stage.id,
                              _approval_summary(stage, ctx), stage.impact)
        decision = self._decide(run_id, stage.id, input_hash, "approval", req)
        if decision is None:
            self.state.update_stage(run_id, stage.id, status=StageStatus.AWAITING_APPROVAL,
                                    input_hash=input_hash)
            self.audit.append("awaiting_human", stage=stage.id, kind="approval",
                              summary=req.summary[:2000])
            return
        if decision["approved"]:
            result = StageResult(output=decision, rationale=decision.get("reason") or "")
            self._succeed(run_id, stage, input_hash, "human", result, 0.0)
        else:
            self.state.update_stage(run_id, stage.id, status=StageStatus.FAILED,
                                    input_hash=input_hash,
                                    error=f"rejected by {decision['actor']}: {decision['reason']}")
            self.audit.append("stage_failed", stage=stage.id, reason="human rejected",
                              actor=decision["actor"])

    def _clarification(self, run_id: str, stage: Stage, ctx: StageContext, input_hash: str) -> None:
        ambiguities = ctx.upstream.get("requirements", {}).get("ambiguities", [])
        questions = [a for a in ambiguities if a.get("blocking")]
        stored = self.state.latest_decision(run_id, stage.id, input_hash, "input")
        if stored is not None:
            answers, actor = stored["payload"]["answers"], stored["actor"]
        else:
            got = self.gateway.answer(InputRequest(run_id, stage.id, questions))
            if got is None:
                self.state.update_stage(run_id, stage.id, status=StageStatus.AWAITING_INPUT,
                                        input_hash=input_hash)
                self.audit.append("awaiting_human", stage=stage.id, kind="input",
                                  questions=questions)
                return
            answers, actor = got.answers, got.actor
            self.state.record_decision(run_id, stage.id, input_hash, "input",
                                       {"answers": answers}, actor)
        assumptions = {a["id"]: a.get("default_assumption", "")
                       for a in ambiguities if not a.get("blocking")}
        self.audit.append("input_received", actor=actor, stage=stage.id, answers=answers,
                          assumed=assumptions)
        result = StageResult(output={"answers": answers, "assumptions": assumptions,
                                     "answered_by": actor},
                             decisions=[f"{k}: {v}" for k, v in answers.items()])
        self._succeed(run_id, stage, input_hash, "human", result, 0.0)

    # ======================================================================================
    # Resolving a paused policy escalation (on resume, after `orch approve`)
    # ======================================================================================
    def resolve_escalations(self, run_id: str) -> None:
        """Resolve policy-escalated stages whose approval has since been recorded."""
        for sid, rec in self.state.stages(run_id).items():
            if rec.status != StageStatus.AWAITING_APPROVAL or not rec.commit_sha:
                continue
            stored = self.state.latest_decision(run_id, sid, rec.input_hash or "",
                                                "policy_approval")
            if stored is None:
                continue
            stage = self.graph.stages[sid]
            if stored["payload"]["approved"]:
                self.audit.append("approval_granted", actor=stored["actor"], stage=sid,
                                  kind="policy_approval", reason=stored.get("reason"))
                result = StageResult(output=rec.output or {}, changes=rec.changes or [])
                self._succeed(run_id, stage, rec.input_hash or "", stage.handler, result, 0.0)
            else:
                self.audit.append("approval_rejected", actor=stored["actor"], stage=sid,
                                  kind="policy_approval", reason=stored.get("reason"))
                if rec.commit_sha:
                    # Undo the escalated commit, then keep every other stage's valid work.
                    self.state.update_stage(run_id, sid, commit_sha=None, changes=None)
                self.state.update_stage(run_id, sid, status=StageStatus.FAILED,
                                        error="policy escalation rejected")
                self._pending_rebuild = True


def _approval_summary(stage: Stage, ctx: StageContext) -> str:
    if "release_report" in ctx.upstream:
        return ctx.upstream["release_report"].get("markdown", "")[:6000]
    design = ctx.upstream.get("design", {})
    if design.get("schema_changes"):
        lines = ["Proposed schema changes:"]
        lines += [f"  - {c}" for c in design["schema_changes"]]
        lines += ["Migration notes: " + design.get("migration_notes", "n/a")]
        return "\n".join(lines)
    return stage.description


def _iso_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()
