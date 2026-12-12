# Final engineering summary

## Plan and rationale

The brief describes two things: an **agentic orchestration system** (the main deliverable) and a
**URL shortener** (the system it builds and evolves). I treated them that way:

1. **Build the target first, by hand, to a production standard.** `shortener/` is the
   reference implementation. It defines what "good output" means, and the replay fixtures are
   generated from it, so demos cannot drift from real, tested code.
2. **Build a small, explicit orchestration engine** rather than adopting a framework
   ([ADR 0001](adr/0001-orchestration-engine.md)). Every governance mechanism is first-class
   code with tests.
3. **Make it reviewable with no API key.** The replay provider gives deterministic, free runs.
   Everything except the model text is real.
4. **Exercise every recovery path on purpose:** fault injection (transient outages), deliberately
   flawed responses (failing tests, an unsafe change), a mid-run requirement amendment, and
   human rejection paths.

Build sequence: shortener + tests → engine core (graph, state, audit) → gates, policy, approvals,
recovery, replanning, metrics → agents and providers → scenarios and fixtures → CLI, dashboard
and docs.

## Artifacts

| Artifact | Location |
|---|---|
| Orchestrator (engine, graph, state, gates, policy, recovery, audit, metrics, CLI) | `orchestrator/` |
| Agents (roles, prompts, schemas) and provider adapters | `agents/` |
| URL shortener service (FastAPI, SQLAlchemy 2, Pydantic 2) | `shortener/` |
| API contract (OpenAPI 3) | `docs/openapi.json` (`make openapi`) |
| Agent I/O contracts (Pydantic schemas) | `agents/schemas.py` |
| DB schema | `shortener/models.py` |
| Tests: shortener unit + integration, orchestrator unit, engine behaviour, e2e scenarios, dashboard, eval launcher | `tests/` (128 tests) |
| Multi-model evaluation harness + independent API contract suite | `evals/` (`python -m evals`) |
| Scenarios + replay fixtures (+ generator) | `scenarios/`, `scripts/build_fixtures.py` |
| Read-only dashboard | `dashboard/app.py` |
| CI (lint, types, tests on 3.11–3.13, fixture drift check) | `.github/workflows/ci.yml` |
| Deploy (optional) | `Dockerfile`, `render.yaml` |
| Architecture, scenarios, risks, ADR, LangGraph comparison | `docs/` |

## Requirement traceability

| Brief requirement | How it is met | Evidence |
|---|---|---|
| 1. Requirement understanding | Requirements agent → `RequirementSpec` (acceptance criteria, ambiguities with blocking flag and default, assumptions, out of scope) | ambiguous scenario |
| 2. Task decomposition | Design agent → tasks with owners and dependencies, validated at runtime by `valid_task_plan`; the graph itself sequences SDLC stages | `DesignDoc.tasks`, `gates.py`, `pipeline.py` |
| 3. Codebase reasoning | Static index (modules, routes, ORM models, imports) + blast radius computed from the import graph | brownfield scenario, `codebase.py` |
| 4. Dependency graph, entry/exit gates | `Graph`/`Stage`; `gates.py` | `test_sdlc_graph_shape` |
| 4. Sequential + parallel with synchronisation | ready-set scheduling with `asyncio.gather`; joins via dependencies | `parallel_fanout/join` events |
| 4. Cross-stage context, decision lineage | `upstream`, `lineage`, `feedback`; `decision` events with `derived_from` hashes | audit log |
| 4. Human approval for high-impact actions | clarify / schema / release gates; policy escalations; deferred mode with resume | `test_deferred_approval_*` |
| 4. Bounded retries, fallback, rollback, safe stop | `RetryPolicy`, `Stage.fallback`, git snapshots + rebuild, kill switch + failure budget | `test_engine.py` |
| 4. Policy guardrails (security, compliance, change control) | `policy.py`: BLOCK / REQUIRE_APPROVAL / WARN, checked before apply | `test_policy_*` |
| 4. Audit-grade observability | hash-chained JSONL, actor on every entry, `--verify` | `test_audit_*` |
| 4. Reliability metrics | success rate, retries, rollbacks, fallbacks, MTTR, e2e and active latency | `orch report` |
| 4. Dynamic re-planning | input-hash invalidation, lazy downstream re-check, reuse | `test_amendment_*`, ambiguous scenario |
| 5. Production-quality outputs | layered service, typed, linted, 90% coverage, OpenAPI | CI |
| 6. Validation and risk control | gates, policy, criteria coverage, test runs, security scan, [risk register](RISKS.md) | |
| 7. Controlled autonomy | agents propose, the engine applies; scoped paths; humans approve schema and release; scripted approvals labelled | ARCHITECTURE §4 |
| 8. Final summary | this document | |

## Validation approach

| Layer | What | How |
|---|---|---|
| Target unit | codes, URL validation, token bucket (injected clock) | `tests/shortener/test_units.py` |
| Target integration | every endpoint and status code, idempotency, expiry, rate limit, OpenAPI contract | `tests/shortener/test_api.py` (TestClient + in-memory SQLite) |
| Orchestrator unit | graph validation, audit tamper detection, policy rules, codebase index, git snapshot and rollback, metrics maths | `tests/orchestrator/test_components.py` |
| Engine behaviour | fan-out/join, retry, fallback, permanent errors, gate rollback with feedback, policy block (no write), rework loop and exhaustion, pause/approve/resume, rejection, safe stop/resume, circuit breaker, replan reuse, conditions | `tests/orchestrator/test_engine.py` (synthetic graphs, scripted handlers) |
| End-to-end | all three scenarios through the real pipeline; deferred pause; release rejection leaves `main` untouched | `tests/e2e/test_scenarios.py` |
| Multi-model evals | live-model comparison + independent HTTP contract tests | `evals/` (`python -m evals`) |
| Drift | fixtures regenerated in CI and diffed | `ci.yml` |

**Run-time validation inside the orchestrator** (applies to every run, live or replay):
schema validation of every agent output → `valid_task_plan` gate on design → policy check and
change-control approval of every proposed change before disk apply → compile gate →
acceptance-criteria coverage gate → the full test suite in an isolated workspace → full-diff
security scan → release report built from verifiable facts → human release approval.

## Trade-offs

| Chose | Over | Because |
|---|---|---|
| Custom engine | LangGraph / Temporal | Explainability and full control of the graded mechanisms in 2–3 days. Cost: we own correctness of scheduling and checkpointing |
| Full-file outputs from agents | unified diffs | Simpler and more robust for models; trivially applied. Cost: tokens on large files |
| Lazy downstream re-check | eager invalidation of everything downstream | Reuses work when a re-run reproduces the same output. Cost: slightly more complex reasoning |
| Re-asking humans after a re-plan | carrying approvals forward | Governance correctness: approvals bind to the exact version reviewed |
| Replay fixtures curated from the reference | captured live transcripts | Deterministic, free, and in sync with real code. Cost: replay shows orchestration, not model quality |
| SQLite + JSONL | Postgres + event bus | Zero-infrastructure local runs |
| Read-only dashboard | approve buttons in a web UI | No authentication layer to build; approver identity stays explicit in the CLI |

## Assumptions

* A single operator machine runs the orchestrator. Runs do not need distributed workers.
* Python 3.11+ and git are available locally. The target system is Python.
* Targets are Python projects with top-level packages and pytest tests. The URL shortener is the
  default; `projects/*.yaml` sets the packages, allowlist, approval paths and prompt text for others.
* "Human approval" in demos may be scripted, but is always labelled. Real use is
  `--approval deferred` or `--approval interactive`.
* No authentication is required for the shortener prototype (recorded as a risk).

## Limitations

* **Replay is not model evaluation.** Scenario runs prove the orchestration (gates, recovery,
  replanning, governance) deterministically. They do not measure live model quality. Live runs
  (`--provider anthropic`) use the same pipeline but are not part of CI (cost, nondeterminism).
* **Engine durability:** single process, single writer. A safe stop does not pre-empt an
  in-flight model call (the timeout bounds it). There are no durable timers or distributed
  execution. Production path: Temporal (ADR 0001).
* **Prompt injection** from repository content is contained (agents cannot execute anything, and
  every change is gated and human-approved) but not detected.
* **A second target is proven in replay only:** a small to-do package runs end to end in
  `test_second_project_runs_end_to_end`. No other project has been built with a live model.
* **Policy is pattern-based:** it complements real SAST and dependency scanning (Bandit/Semgrep,
  pip-audit), it does not replace them.
* **Shortener:** per-instance rate limiter (memory-bounded with idle/LRU eviction), no migrations
  (Alembic), idempotency keys never expire, no auth, no DNS-based private-address checks.
* **Metrics** are per run and across local runs; there is no time-series backend.

## What I would do next

1. SAST and dependency audit as additional gates (Semgrep, pip-audit) and container/microVM
   sandboxing for running agent-generated test suites.
2. Temporal-backed runtime; Postgres state; OpenTelemetry traces; WORM audit sink.
3. Alembic migrations generated and reviewed as part of `schema_approval`.
4. GitHub-native flow by default: `--open-pr` with CI status as an extra gate, and a PR review
   as the release approval.
5. Expand `evals/` to track live-model cost, latency and pass-rate trends over time.
