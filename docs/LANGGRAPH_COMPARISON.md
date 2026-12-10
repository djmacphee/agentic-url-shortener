# LangGraph vs this orchestrator: a one-page explainer

Interview prep: what LangGraph is, how each requirement in the brief maps to it and to this
codebase, and how to answer "why didn't you just use LangGraph?"

## LangGraph in 60 seconds

LangGraph is an open-source Python (and JS) library from the LangChain team for building
**stateful agent workflows as graphs**:

```python
from langgraph.graph import StateGraph, START, END

graph = StateGraph(MyState)            # MyState: a TypedDict / Pydantic model shared by all nodes
graph.add_node("design", design_fn)    # a node is a function: state -> partial state update
graph.add_node("implement", impl_fn)
graph.add_edge(START, "design")
graph.add_conditional_edges("verify", lambda s: "implement" if s["failed"] else END)
app = graph.compile(checkpointer=SqliteSaver(...))   # persists state after every step
app.invoke(inputs, config={"configurable": {"thread_id": "run-1"}})
```

The key ideas, with the closest equivalent here:

| LangGraph concept | Meaning | Closest thing here |
|---|---|---|
| Node | A function that reads state and returns updates | `Handler` (agent or built-in) |
| Edge / conditional edge | Fixed or computed next step | `Stage.deps`, `Stage.condition`, `rework_target` |
| State + reducers | A shared object; reducers merge parallel updates | `StageContext.upstream` (each stage's output stored separately, so nothing needs merging) |
| Checkpointer | Persists state per step; resume or time-travel | `StateStore` (SQLite) |
| `thread_id` | Identifies one run's checkpoints | `run_id` |
| `interrupt()` | Pause for human input; resume with a value | `kind="human"` stages + `orch approve/clarify` + `resume` |
| `Send` / fan-out | Run nodes in parallel | Ready-set scheduling with `asyncio.gather` |
| `RetryPolicy` per node | Retry on exceptions | `Stage.retry` + error taxonomy + fallback handler |
| LangSmith | Hosted tracing and evaluation | Hash-chained audit log + metrics + dashboard |

## Requirement-by-requirement mapping

| Brief requirement | With LangGraph you would… | Here it is… |
|---|---|---|
| Dependency graph | `add_edge` / `add_conditional_edges` | `orchestrator/pipeline.py` (`Graph` validates cycles and unknown deps) |
| Entry/exit gates | add gate nodes or conditional edges by hand | `Stage.entry_gates/exit_gates` → `orchestrator/gates.py` |
| Sequential + parallel + synchronisation | fan-out + reducers; join by edges | `Graph.ready()` + `asyncio.gather`; joins are implicit in dependencies |
| Cross-stage context | the shared state object | `upstream` outputs + decision `lineage` + `feedback` |
| Decision lineage | write it yourself into state | `decision` audit events with `derived_from` output hashes |
| Human approval | `interrupt()` | human stages; decisions keyed by input hash (an approval doesn't survive a re-plan) |
| Bounded retries | `RetryPolicy` | `RetryPolicy` + transient/gate/permanent classification |
| Fallback | a conditional edge to a fallback node | `Stage.fallback` handler, and `FallbackProvider` across model vendors |
| Rollback | checkpoints restore *graph state* only | git snapshot per stage; `reset --hard`; workspace rebuild |
| Safe stop | cancel the invocation yourself | kill-switch file, SIGINT, failure budget (circuit breaker) |
| Policy guardrails | write it yourself | `orchestrator/policy.py` (pre-apply: blocked changes never touch disk) |
| Audit-grade trail | LangSmith traces (observability, not tamper-evident) | hash-chained JSONL + `orch audit --verify` |
| Reliability metrics | write it yourself | `orchestrator/metrics.py` (success rate, retries, rollbacks, MTTR, latency) |
| Dynamic re-planning | re-invoke from a checkpoint by hand | input-hash invalidation, lazy downstream re-check, reuse of unchanged work |

## How to answer "why not LangGraph?"

> "LangGraph would have given me the graph runtime, checkpointing and `interrupt()`. But most of
> what this brief grades isn't there: gates as a concept, policy guardrails, rollback of real
> side effects, a tamper-evident audit trail, MTTR and rollback metrics, and approvals bound to
> the exact version reviewed. I'd have built all of that around LangGraph anyway. With a 2–3 day
> budget I preferred about 650 lines of engine I can explain line by line over a framework whose
> edge cases I'd be defending. The interfaces are narrow (stage, gate, handler, state store,
> provider), so moving onto LangGraph or, for real durability, Temporal is a contained change.
> That's written up as ADR 0001."

**Likely follow-ups**

- *"What would you lose by staying custom in production?"* Durable timers, distributed workers,
  exactly-once activities, workflow versioning, years of battle-testing. For production I'd go
  to Temporal.
- *"Is your checkpointing correct?"* State is written after every transition. Workspace changes
  are applied and gated under a lock, and rolled back on failure, so the workspace is always at a
  committed snapshot. Tests cover stop and resume, pause and resume, and crash recovery
  (stages left RUNNING are reset to PENDING on resume).
- *"How does re-planning differ from LangGraph replay?"* LangGraph replays from a checkpoint you
  choose. Here the engine *detects* which work is stale by input hash, and re-runs only that.
