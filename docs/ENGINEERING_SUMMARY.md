# Final engineering summary

## Plan and rationale

The brief describes two things: an **agentic orchestration system** (the main deliverable) and a
**URL shortener** (the system it builds and evolves). I treated them that way:

1. **Build the target first, to a production standard.** I built `shortener/` first, with Claude
   Code, to a coding standard I defined ([CODING_STANDARD.md](CODING_STANDARD.md)), and treated it
   as the reference implementation. It defines what "good output" means, and the replay fixtures
   are generated from it, so demos cannot drift from real, tested code. See
   [How this was built](#how-this-was-built-and-key-decisions).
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

## How this was built and key decisions

**Tools.** Claude (Claude Code, on a Pro plan) wrote the code and documentation. I used Gemini and
OpenAI to review the work, because a second and third opinion is a fast way to catch what one model
misses. I asked OpenAI (ChatGPT) to write the tests that check the rework fixes, so the checks
were not written by the model that wrote the fix. Its work was two regression tests and one API
contract check:

- rework routing: when an implementation retry still fails verification, the final retry goes to
  the test agent, with its previous files;
- agent prompts: the requirements, design, implementation and test agents see the current source,
  and on rework the implementation agent also sees the tests and its previous attempt;
- URL validation: the brownfield and ambiguous evals check that the service still rejects URLs
  with a username, alone or with a password. This caught the Opus run that weakened the rule.

It also added graph-validation assertions for invalid rework targets. The application tests inside
each evaluation workspace were written by Sonnet and Opus.

**What I did myself.** I set the coding standard and the design constraints, chose what to build
and what not to, reviewed the output, ran the evaluations, and diagnosed what they showed (the
weakened security rule and the wrong-test rework problem in the
[evaluation report](EVALUATION_REPORT.md)). I own the decisions below.

**Decisions**

| Decision | Reason |
|---|---|
| Claude as the main builder, other models as reviewers | Speed, with an independent opinion on the result |
| Evaluate with Sonnet and Opus, through the Claude CLI | An early decision; it uses a Pro plan login and needs no API key. The API-key paths (Anthropic and OpenAI, `evals/README.md`) are implemented but were not run for the reported results |
| Python 3.15 or later | The project targets it throughout (`pyproject.toml`, CI, `Dockerfile`) |
| No hosted deployment | A hosted demo is overkill for a private prototype and would need a new domain and about 30 minutes. The deploy flow (staging, approval, canary, rollback) is demonstrated locally with `--deploy`. `render.yaml` stays as a next step |
| Private repository | It is a private submission, shared with the reviewers |

**Considered and deliberately not built**

- Approve buttons in the dashboard: no authentication layer, and approver identity stays explicit
  in the CLI.
- Postgres for orchestrator state: SQLite and JSONL are enough for a single operator.
- Alembic migrations for the shortener: listed as a next step, to be reviewed through
  `schema_approval`.
- Authentication on the shortener: out of scope for the prototype and recorded as a risk.

## Assignment sections 5, 6 and 7

| Brief | Where it is answered |
|---|---|
| 5. Working prototype | [Start here](../README.md#start-here) in the README |
| 5. Architecture overview | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR 0001](adr/0001-orchestration-engine.md) |
| 5. Three scenarios | [SCENARIOS.md](SCENARIOS.md) |
| 5. Setup instructions | README "Start here" and "Quick start" |
| 5. Testing approach, limitations, trade-offs | [Validation approach](#validation-approach), [Trade-offs](#trade-offs), [Limitations](#limitations), [test-plan.md](../test-plan.md) |
| 6. Orchestration, architecture, decomposition | Requirement traceability below, [ARCHITECTURE.md](ARCHITECTURE.md) |
| 6. Output quality, validation and risk rigor | [RISKS.md](RISKS.md), [EVALUATION_REPORT.md](EVALUATION_REPORT.md), CI |
| 6. Decisions, engineering judgement | The decisions above, the ADR, and the evaluation report's own list of what is not proven |
| 7. Agents execute under autonomy boundaries | Agents only propose. `allowed_paths`, protected paths, the import allowlist and the policy checks apply before anything is written (`orchestrator/policy.py`) |
| 7. Humans own oversight, approvals and final quality | Schema and release approvals, policy escalations, and a recorded approver on every decision. Demo and eval approvals are scripted and labelled `auto:`; see [Limitations](#limitations) |

## Artifacts

| Artifact | Location |
|---|---|
| Orchestrator (engine, graph, state, gates, policy, recovery, audit, metrics, CLI) | `orchestrator/` |
| Agents (roles, prompts, schemas) and provider adapters | `agents/` |
| URL shortener service (FastAPI, SQLAlchemy 2, Pydantic 2) | `shortener/` |
| API contract (OpenAPI 3) | `docs/openapi.json` (`make openapi`) |
| Agent I/O contracts (Pydantic schemas) | `agents/schemas.py` |
| DB schema | `shortener/models.py` |
| Tests: shortener unit + integration, orchestrator unit, engine behaviour, e2e scenarios, dashboard, eval launcher | `tests/` (152 tests) |
| Multi-model evaluation harness + independent API contract suite | `evals/` (`python -m evals`) |
| Scenarios + replay fixtures (+ generator) | `scenarios/`, `scripts/build_fixtures.py` |
| Read-only dashboard | `dashboard/app.py` |
| CI (lint, types, tests on 3.15, fixture drift check) | `.github/workflows/ci.yml` |
| Local deploy flow (opt-in `--deploy`): staging, approval, canary, rollback | `orchestrator/deploy.py` |
| Container and hosting config (not deployed, see [decisions](#how-this-was-built-and-key-decisions)) | `Dockerfile`, `render.yaml` |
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
| Local `--deploy` flow only | A hosted deployment on Render | Overkill for a private prototype; it would need a new domain and about 30 minutes. `render.yaml` is kept as a next step |
| Policy that compares old and new text (pattern based) | Relying on prompts to protect existing checks | A prompt is a request, not a control: Opus loosened a security rule despite one. Cost: crude pattern matching that complements, not replaces, real SAST |

## Assumptions

* A single operator machine runs the orchestrator. Runs do not need distributed workers.
* Python 3.15+ and git are available locally. The target system is Python.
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
  pip-audit), it does not replace them. It now escalates a rewrite that removes assertions or
  `raise` / `return False` branches from the URL validator, the middleware or the tests
  (`test_policy_escalates_weakened_validators_and_tests`), but a determined or unusual weakening
  can still pass it, and the human release approval remains the last line of defence.
* **Approvals in demos and evals are scripted** (and labelled `auto:`), so those runs do not show
  how a real reviewer behaves.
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
