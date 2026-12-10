# Agentic SDLC Orchestrator + URL Shortener

An agentic engineering system that turns a requirement into a reviewable, merged change. Agents
do the multi-step work; humans keep oversight, approvals and final quality control. The worked
example is a production-style **URL shortener**, built from scratch (greenfield), extended and
bug-fixed (brownfield), and hardened from a one-line vague request (ambiguous).

```
requirements ∥ codebase_index → clarify? → design → schema_approval? → implement ∥ tests ∥ docs
→ verify (↺ rework) → security_scan → release_report → release_approval → merge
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

Requires **Python 3.11+** and **git**.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
```

Run the tests (unit, integration and the three end-to-end scenarios):

```powershell
python -m pytest
```

Run a scenario end to end (replay mode, scripted approvals that are labelled as such in the audit
log):

```powershell
python -m orchestrator run greenfield
```

Run with **real human checkpoints** (the run pauses at each gate; approve, then resume):

```powershell
python -m orchestrator run brownfield --approval deferred
python -m orchestrator approve <run-id> schema_approval --by <your-name> --reason "additive column"
python -m orchestrator resume <run-id>
```

Inspect what happened:

```powershell
python -m orchestrator status <run-id>
python -m orchestrator audit <run-id> --verify
python -m orchestrator report
python -m uvicorn dashboard.app:app --port 8011     # http://localhost:8011
```

Run the URL shortener itself:

```powershell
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

```powershell
pip install -r requirements-llm.txt
ant auth login        # or set ANTHROPIC_API_KEY
python -m orchestrator run ambiguous --provider anthropic --fallback-provider replay --approval interactive
```

The default model is `claude-opus-5-5` (override with `ORCH_ANTHROPIC_MODEL`). Add `--record`
to save live responses as replay fixtures.

## Repository layout

```
orchestrator/   engine.py (control loop) · graph.py · pipeline.py (SDLC graph) · state.py ·
                gates.py · policy.py · recovery.py · audit.py · metrics.py · gitops.py ·
                codebase.py · builtins.py · approvals.py · runtime.py · cli.py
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
- [Risk register](docs/RISKS.md) · [ADR 0001: why a custom engine](docs/adr/0001-orchestration-engine.md) · [LangGraph comparison](docs/LANGGRAPH_COMPARISON.md)
- [Brief (paraphrased)](docs/BRIEF.md) · [OpenAPI contract](docs/openapi.json)

## Optional hosted demo (Render)

`render.yaml` deploys **only the URL shortener** (with Render Postgres). The orchestrator, and
anything that calls a model with an API key, stays local by design. Render's free tier sleeps
when idle, so the first request after a pause is slow.

## Testing approach

69 tests, 83% line coverage, run in CI on Python 3.11–3.13 together with ruff, mypy and a check
that fixtures have not drifted from the reference code. Details, limitations and trade-offs are
in the [engineering summary](docs/ENGINEERING_SUMMARY.md#validation-approach).
