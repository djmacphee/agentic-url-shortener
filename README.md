# Agentic SDLC Orchestrator + URL Shortener

An agentic engineering system that turns a requirement into a reviewable, merged change. Agents
do the multi-step work; humans keep oversight, approvals and final quality control. The worked
example is a production-style **URL shortener**, built from scratch (greenfield), extended and
bug-fixed (brownfield), and hardened from a one-line vague request (ambiguous).

```
requirements ∥ codebase_index → clarify? → design → schema_approval? → implement ∥ tests ∥ docs
→ verify (↺ rework) → security_scan → release_report → release_approval → merge
→ deploy_staging? → deploy_approval? → deploy_production?   (opt-in: --deploy)
```

**Highlights**
- Explicit dependency graph with entry and exit gates, parallel fan-out and join, and
  conditional human checkpoints.
- Agents only *propose*. The engine checks policy (secrets, dangerous code, scope, dependencies,
  change control) **before** anything touches disk.
- Bounded retries, fallback handlers, git-snapshot rollback, a non-linear rework loop, a kill
  switch and a failure-budget circuit breaker.
- Replanning when the requirement changes: only stale work re-runs, unchanged work is reused,
  and approvals must be given again.
- A hash-chained, verifiable audit trail with decision lineage, plus reliability metrics
  (success rate, retries, rollbacks, MTTR, latency).
- Provider-agnostic agents: deterministic **replay** by default (no API key needed), Claude or
  OpenAI live.

## Quick start (local)

Requires **Python 3.15+** and **git**.

```bash
python3 -m venv .venv
if [[ -f .venv/Scripts/activate ]]; then
    source .venv/Scripts/activate  # Cygwin or Git Bash with Windows Python
else
    source .venv/bin/activate     # Linux or macOS
fi
python -m pip install -r requirements-dev.txt
```

Run the tests (unit, integration and the three end-to-end scenarios):

```bash
python -m pytest
```

Run a scenario end to end (replay mode, scripted approvals that are labelled as such in the audit
log):

```bash
python -m orchestrator run greenfield
```

Deploy what was merged (staging, then a human approval, then a production canary with automatic
rollback). The services run as local processes under the runs folder:

```bash
python -m orchestrator run greenfield --deploy
```

Run with **real human checkpoints** (the run pauses at each gate; approve, then resume):

```bash
python -m orchestrator run brownfield --approval deferred
run_id=YOUR_RUN_ID  # Use the run ID printed above.
python -m orchestrator approve "$run_id" schema_approval --by "your-name" --reason "additive column"
python -m orchestrator resume "$run_id"
```

Inspect what happened:

```bash
run_id=YOUR_RUN_ID
python -m orchestrator status "$run_id"
python -m orchestrator audit "$run_id" --verify
python -m orchestrator report
python -m uvicorn dashboard.app:app --port 8011     # http://localhost:8011 (opens on the Shortener; runs are at /runs)
```

Run the URL shortener itself:

```bash
python -m uvicorn shortener.app:app --reload        # http://localhost:8000/docs
```

> Do not `pip install -e .` this repo. Agent workspaces import `shortener` from their own
> checkout, and an installed copy could shadow it during test runs.

## CLI reference

| Command | Purpose |
|---|---|
| `run <scenario> [--provider replay\|anthropic\|openai] [--approval auto\|interactive\|deferred] [--record] [--target-repo PATH] [--open-pr]` | Start a run |
| `status <run>` | Stage table and metrics |
| `approve <run> <stage> --by NAME [--reason ..] [--reject]` | Record a human decision |
| `clarify <run> --by NAME --answer A1=...` | Answer blocking ambiguities |
| `amend <run> "text" --by NAME` | Amend the requirement (replans on resume) |
| `stop <run>` / `resume <run>` | Safe stop at the next safe point / continue |
| `audit <run> [--verify]` | Show or verify the hash-chained audit trail |
| `report [<run>]` | Reliability metrics (one run, or across runs) |
| `graph [--run-id X]` | Mermaid diagram of the workflow (coloured by status) |

Scenarios: `greenfield`, `brownfield`, `ambiguous` (see [docs/SCENARIOS.md](docs/SCENARIOS.md)).

### Live models

```bash
python -m pip install -r requirements-llm.txt
ant auth login        # or set ANTHROPIC_API_KEY
python -m orchestrator run ambiguous --provider anthropic --fallback-provider replay --approval interactive
```

The default model is `claude-opus-5-5` (override with `ORCH_ANTHROPIC_MODEL`). Add `--record`
to save live responses as replay fixtures.

### Building something other than the shortener

What the agents build is set by a project file in `projects/`; `projects/shortener.yaml` is the
default. To target another Python project, add a file such as `projects/todo.yaml`:

```yaml
name: todo
description: a FastAPI to-do service (Pydantic 2, pytest)   # used in every agent prompt
packages: [todo]                        # the only source folders agents may change
allowed_packages: [fastapi, starlette, pydantic, httpx, pytest]   # what agents may import
approval_paths: [todo/settings.py]      # extra files that need a person's approval
test_instructions: Use fastapi.testclient.TestClient against todo.app.app.
```

Then write a scenario with `project: todo` and run it with a live provider (replay only has
responses for the three built-in scenarios):

```bash
python -m orchestrator run path/to/todo-scenario.yaml --provider anthropic --approval interactive
```

Projects must be Python, with top-level packages and pytest tests in `tests/`. Install the allowed
packages in this environment first, because the tests run in it. A project can add rules but
cannot remove the built-in ones, and a run keeps the project settings it started with.

### Scenario file reference

A scenario is a YAML file in `scenarios/` (or any path). `run greenfield` loads
`scenarios/greenfield.yaml`; `run path/to/file.yaml` loads that file. Unknown keys are an error.

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Short identifier; also names the folder of recorded responses in `scenarios/recorded/` |
| `title` | yes | Human-readable title |
| `kind` | yes | Category of work, for example `greenfield`, `brownfield`, `ambiguous` |
| `requirement` | yes | The text given to the requirements stage |
| `baseline` | no | Starting code: `empty` (default), `reference` (the shortener in this repo) or `reference+<seed>` (the shortener with a seeded defect from `SEEDS` in `orchestrator/scenarios.py`) |
| `project` | no | Project name (`projects/<name>.yaml`) or path; defaults to the shortener |
| `human_inputs` | no | Scripted answers to clarifying questions, keyed by question id (`A1: "..."`). Used by unattended runs; the audit log labels them as scripted |
| `events` | no | Scripted stakeholder events: a list of `{after_stage, text, actor}`. Each amends the requirement after the named stage and triggers a replan |
| `faults` | no | Failures injected into the model calls: a list of `{stage, invocations, kind, message}`, where `kind` is `transient` (retried) or `permanent`, and `invocations` lists which attempts fail (1 = first) |
| `demonstrates` | no | Notes on what the scenario shows. Documentation only |

`stage` in `faults` and `after_stage` in `events` are stage ids from the pipeline in
`orchestrator/pipeline.py`: `requirements`, `codebase_index`, `clarify`, `design`,
`schema_approval`, `implement`, `tests`, `docs`, `verify`, `security_scan`, `release_report`,
`release_approval`, `merge`, and with `--deploy` `deploy_staging`, `deploy_approval`,
`deploy_production`. The pipeline itself is defined in code, not in the scenario file.

A minimal scenario:

```yaml
id: mything
title: Add rate limiting to the shortener
kind: feature
baseline: reference
requirement: |
  Limit each client to 60 link creations per minute and return 429 when exceeded.
```

Run it with `python -m orchestrator run scenarios/mything.yaml --provider anthropic`. Replay mode
needs recorded responses in `scenarios/recorded/<id>/<stage>/`; create them with `--record`.

### Model evaluation

Run `python -m evals` for the replay baseline or `bash evals/compare-models.sh` to compare the latest
Sonnet and Sol available to your API keys. The [evaluation guide](evals/README.md) covers single-model
runs, pinned versions, and the independent API checks used for all three scenarios.

## Repository layout

```
orchestrator/   engine.py (control loop) · graph.py · pipeline.py (SDLC graph) · state.py ·
                gates.py · policy.py · recovery.py · audit.py · metrics.py · gitops.py ·
                project.py · codebase.py · builtins.py · approvals.py · runtime.py · cli.py
projects/       what the agents build: packages, allowed dependencies, prompt text
agents/         roles.py (agent prompts) · schemas.py (I/O contracts) · llm/ (provider adapters)
shortener/      FastAPI service: api/ · services/ · middleware/ · models.py · schemas.py
dashboard/      read-only run viewer
scenarios/      *.yaml scenario definitions · recorded/ replay fixtures
scripts/        build_fixtures.py · export_openapi.py
tests/          shortener/ · orchestrator/ · e2e/
docs/           ARCHITECTURE · SCENARIOS · ENGINEERING_SUMMARY · RISKS · adr/ · LANGGRAPH_COMPARISON
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md): components, orchestration model, control flow, key decisions
- [Scenarios](docs/SCENARIOS.md): greenfield, brownfield and ambiguous (decomposition, orchestration, validation)
- [Engineering summary](docs/ENGINEERING_SUMMARY.md): plan, artifacts, traceability, testing, trade-offs, assumptions, limitations
- [Live model evaluation report](docs/EVALUATION_REPORT.md): Sonnet and Opus results, what they prove and what they do not
- [Risk register](docs/RISKS.md) · [ADR 0001: why a custom engine](docs/adr/0001-orchestration-engine.md) · [LangGraph comparison](docs/LANGGRAPH_COMPARISON.md)
- [Brief (paraphrased)](docs/BRIEF.md) · [OpenAPI contract](docs/openapi.json)
- [Coding standard](docs/CODING_STANDARD.md): documentation, typing, errors, tests; `make lint` enforces the docstring rules and `make docs` builds the API reference

## Optional hosted demo (Render)

`render.yaml` deploys **only the URL shortener** (with Render Postgres). The orchestrator, and
anything that calls a model with an API key, stays local by design. Render's free tier sleeps
when idle, so the first request after a pause is slow.

## Testing approach

149 tests, 90% line coverage, run in CI on Python 3.15 together with ruff, docstring checks,
mypy and a check that fixtures have not drifted from the reference code. An independent multi-model
evaluation harness (`python -m evals`) also runs all three scenarios against live models and
verifies generated services with an external HTTP contract suite. Details, limitations and
trade-offs are in the [engineering summary](docs/ENGINEERING_SUMMARY.md#validation-approach).
