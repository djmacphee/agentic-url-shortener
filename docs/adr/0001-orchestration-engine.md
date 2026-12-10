# ADR 0001: Build a small orchestration engine instead of using LangGraph

* **Status:** accepted
* **Date:** 2026-12-10
* **Deciders:** Dave (owner), with Claude as implementation assistant

## Context

The assignment's main differentiator is the orchestration layer. It needs:

- a dependency graph with entry and exit gates
- parallel paths that synchronise
- persisted state and decision lineage
- human approval checkpoints
- bounded retries, fallback, rollback and safe-stop
- policy guardrails
- an audit-grade trail
- reliability metrics
- re-planning when upstream outputs change

The work has a 2–3 day budget, and the author must defend every design choice in an interview.

The obvious off-the-shelf option for agent workflows in Python is **LangGraph** (LangChain's
graph runtime for stateful agents). The production-grade option for durable workflows in general
is **Temporal**.

## What LangGraph provides

- A `StateGraph` of **nodes** (functions) and **edges**, including conditional edges.
- A shared, typed **state** object passed between nodes.
- **Checkpointers** (in memory, SQLite, Postgres) that persist state after each step, enabling
  resume and "time travel".
- **`interrupt()`** to pause a run for human input, then resume it.
- **Fan-out** to parallel nodes with reducers that merge their results.
- **Per-node retry policies.**
- Tracing through **LangSmith** (a hosted service).

## What it does not provide (we would write these either way)

| Requirement | LangGraph | Here |
|---|---|---|
| Entry/exit gates as first-class concepts | Model them as extra nodes or conditional edges | `Stage.entry_gates/exit_gates` + `gates.py` |
| Policy guardrails (secrets, dangerous code, scope, change control) | No | `policy.py` |
| Rollback of side effects (code changes) | Checkpoints roll back *graph state*, not the filesystem | Git snapshots per stage (`gitops.py`) |
| Tamper-evident audit log | No (LangSmith traces are observability, not an audit record) | `audit.py` (hash chain + verify) |
| MTTR / rollback / fallback metrics | No | `metrics.py` |
| Replanning by invalidating changed inputs | No built-in input-hash invalidation | `_replan()` in `engine.py` |
| Approvals bound to the exact version reviewed | No | Decisions keyed by input hash |
| Failure budget / kill switch | No | `recovery.py` |

Most of the graded surface is in the right-hand column whichever runtime we choose.

## Decision

Write a small, explicit engine (~650 lines in `engine.py`, plus focused modules for graph, state,
gates, policy, recovery, audit and metrics) and keep its interfaces narrow (`Stage`, `Gate`,
`Handler`, `StateStore`, `LLMProvider`), so it could be moved onto a framework later.

## Consequences

**Positive**

- Every mechanism the reviewers will probe is in code the author can walk through line by line.
- No framework semantics to learn under time pressure, and no "what did the framework do there?"
  questions in the interview.
- Fewer dependencies: the orchestrator needs only Pydantic, PyYAML and the standard library.
- The replay provider and the fault injector make every recovery path deterministic in tests.

**Negative (accepted)**

- We own the scheduling and checkpointing code, which has had far less use in anger than
  LangGraph's or Temporal's.
- Single process and single writer. There is no distributed execution, no durable timers, and
  no exactly-once activity semantics.
- In-flight model calls are not pre-empted by safe-stop. The run stops at the next safe point.

## If this went to production

- **Temporal** (or a similar durable-execution engine) for the runtime: durable timers,
  worker pools, exactly-once activities, versioned workflows. Our `Stage` and handler concepts
  map onto Temporal activities, and our engine loop onto a workflow.
- Alternatively **LangGraph** with a Postgres checkpointer, if the organisation standardises on
  it. Our gates, policy, audit and metrics modules would sit around its nodes unchanged.
- Postgres for state; audit entries shipped to write-once (WORM) storage; OpenTelemetry traces.

This limitation is restated in [ENGINEERING_SUMMARY.md](../ENGINEERING_SUMMARY.md#limitations).
