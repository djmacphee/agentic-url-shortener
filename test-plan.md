# Test plan

This plan explains, in plain English, what is tested in this project, how, and what counts as a
pass. It covers both halves of the project: the **URL shortener** (the product) and the
**orchestrator** (the AI-driven delivery pipeline that builds and changes the shortener under
human control).

The dashboard shows this plan on its **Test plan** page, together with the result of the most
recent evaluation run.

## 1. What we need to be confident about

| # | Question | Answered by |
|---|----------|-------------|
| 1 | Does the URL shortener behave correctly and safely for its users? | Shortener unit and API tests (section 4) |
| 2 | Does the orchestration engine follow its rules: order, retries, rollbacks, approvals, stops? | Engine and component tests (section 5) |
| 3 | Does the whole pipeline deliver working software from a requirement, end to end? | End-to-end scenario tests (section 6) |
| 4 | Is the software the pipeline produces actually correct, judged by an independent test suite? | Evaluation suite (section 7) |
| 5 | Can a person see what happened? | Dashboard tests (section 5.3) |

## 2. Test levels at a glance

| Level | Where | Tests | Speed | Needs an AI model? |
|-------|-------|------:|-------|--------------------|
| Unit | `tests/shortener/test_units.py`, `tests/orchestrator/test_components.py` | 53 | Seconds | No |
| Integration (HTTP API) | `tests/shortener/test_api.py` | 17 | Seconds | No |
| Engine behaviour | `tests/orchestrator/test_engine.py` | 22 | Seconds | No |
| Dashboard | `tests/orchestrator/test_dashboard.py` | 10 | Seconds | No |
| Project settings | `tests/orchestrator/test_project.py` | 17 | Seconds | No |
| Deploy (staging, canary, rollback) | `tests/orchestrator/test_deploy.py` | 15 | Seconds | No |
| Eval launcher and runner | `tests/test_eval_launch.py`, `tests/test_eval_runner.py` | 13 | Seconds | No |
| End-to-end scenarios | `tests/e2e/test_scenarios.py` | 5 | Under a minute | No (replay mode) |
| Evaluation | `evals/` (`python -m evals`) | 3 scenarios, about 8 checks each | Minutes | Optional (replay or live) |

**Total in the automated suite: 152 tests** (`pytest --collect-only -q`), all run by `make test` and by CI on every pull
request, on Python 3.15.

### What "replay mode" means

The pipeline normally asks an AI model to write requirements, designs, code and tests. In replay
mode it uses responses recorded in `scenarios/recorded/` instead. Replay makes the tests fast,
free and repeatable, and lets us plant deliberate faults (bad code, a failing test, a policy
breach) to prove that recovery works. Live mode uses a real model and is run on demand through
the evaluation suite.

## 3. Test scenarios

Three business scenarios drive the end-to-end tests and the evaluation. Each one starts from a
fresh Git repository.

| Scenario | Starting point | What is asked | What it proves |
|----------|----------------|---------------|----------------|
| **Greenfield** | Empty repository | "Build a URL shortener" | The pipeline can build a working service from nothing, recovering from injected failures along the way. |
| **Brownfield** | The existing shortener with a hidden bug (clicks are not counted) | Add link deactivation and fix the production bug | The pipeline understands existing code, works out what a change affects, finds the bug and fixes it without breaking anything. |
| **Ambiguous** | The existing shortener | "Make links safer." | The pipeline asks a person what "safer" means before designing, re-plans when requirements change mid-run, and refuses an unsafe code change. |

Full narratives are in [docs/SCENARIOS.md](docs/SCENARIOS.md).

## 4. URL shortener tests

### 4.1 Unit tests: pure building blocks (23 tests)

| Area | What is checked |
|------|-----------------|
| Short codes | Codes have the requested length, use only letters and digits, do not repeat, and lengths below 4 are refused. |
| Reserved words | Codes such as `healthz` are reserved whatever their capitalisation. |
| URL safety | Normal public web addresses are accepted. Empty, non-web, private-network, internal, malformed and over-long addresses are refused. |
| Rate limiter | The per-client allowance empties, says how long to wait, and refills over time. |

### 4.2 API tests: the service as a client sees it (17 tests)

These run the real application against an in-memory database.

| Feature | Expected behaviour |
|---------|--------------------|
| Create and redirect | A new link answers 201; visiting it redirects (302) and is not cached. |
| Unknown links | Unknown codes answer 404. |
| Custom aliases | A chosen alias is used; a taken or reserved alias answers 409; a badly formed one answers 422. |
| Unsafe targets | Non-web, credentialed, local, private or blocked addresses answer 400. |
| Expiry | An expiry date in the past is refused; an expired link answers 410 Gone. |
| Safe retries | Repeating a request with the same `Idempotency-Key` returns the same link; changing the body answers 422. |
| Analytics | Statistics show total clicks, clicks per day and top referrers. Reading statistics does not count as a click. |
| Abuse protection | Too many requests answer 429 with a `Retry-After` header. |
| Health | `/healthz` and `/readyz` report the service is up and its database is reachable. |
| Contract | The published OpenAPI document lists every core endpoint. |

## 5. Orchestrator tests

### 5.1 Engine behaviour (22 tests)

These use small made-up pipelines with scripted steps, so each rule is tested on its own.

| Rule | Expected behaviour |
|------|--------------------|
| Parallel work | Independent steps run at the same time and wait for each other before the next step. |
| Temporary failures | A step that fails temporarily is retried and then succeeds. |
| Fallback | When retries run out, a backup handler takes over and the run still succeeds. |
| Permanent failures | A permanent failure with no backup stops the run; nothing downstream starts. |
| Quality gates | A failed check undoes the step's changes and retries it with feedback. |
| Rework | A failing test sends the work back to an earlier step with the reason; there is a limit on how often. |
| Policy | A change that breaks policy is never written to disk, and the run fails. |
| Human approval | A run can pause for approval and resume later with the recorded decision. A rejection stops the run. |
| Safe stop | A stop request halts the run cleanly; resuming does not repeat finished work. |
| Circuit breaker | Too many failures in total stop the run even if retries are left. |
| Changing requirements | An amended requirement re-runs only the affected steps. |
| Skipping | A step whose condition is false is skipped without blocking the rest. |
| Misconfiguration | The engine refuses to start if a step names a handler that does not exist. |

### 5.2 Component tests (30 tests)

| Component | What is checked |
|-----------|-----------------|
| Workflow graph | Cycles, unknown steps and invalid rework links are rejected; the standard delivery pipeline has the expected shape. |
| Audit log | Every event is hash-chained; editing or deleting an entry is detected; the chain continues across restarts. |
| Policy engine | Hard-coded secrets, dangerous calls, unknown dependencies, protected files and path tricks are blocked. Configuration changes, deleted tests, and rewrites that remove assertions or rejection branches from the URL validator, the middleware or the tests need a person's approval. The reference code passes. |
| Codebase index | Finds the API routes and data models in existing code and works out which modules a change affects. |
| Git workspace | Unsafe file paths are refused; changes are committed, can be rolled back and merged; Windows Git settings are handled. |
| Metrics | Retries, recovery time (MTTR), success rate and latency are calculated correctly from the audit log. |

**Project settings** (`tests/orchestrator/test_project.py`): a project file cannot claim protected
folders or weaken the built-in rules; each project's agents may touch only its own packages and
import only its own dependencies; and a small to-do project that is not the shortener is built,
tested and merged, keeping its original rules when the run is paused and resumed.

### 5.3 Dashboard tests (10 tests)

The read-only dashboard lists runs, shows a run's audit trail and diagram, shows repository and
branch status, serves the architecture and documentation pages, and shows this test plan with
the latest evaluation result. Unknown pages answer 404.

### 5.4 Evaluation launcher and runner tests (13 tests)

The scripts that start live evaluations pick the right model version, honour an exact model
choice, only ask for the API keys they need, and fail clearly when a requested model does not
exist. The runner tests cover how cases are scheduled, scored and summarised.

### 5.5 Deploy tests (15 tests)

The optional `--deploy` flow runs staging, waits for a person's approval, then promotes through
canary steps with error-rate and latency limits, and rolls back to the previous version when a
canary or the post-promotion soak check fails.

## 6. End-to-end scenario tests (5 tests)

Each test runs a full scenario through the real pipeline in replay mode, from requirement to
merged code.

| Test | Expected result |
|------|-----------------|
| Greenfield | The service is built and merged. A failing step is handled by its fallback. No clarification is needed. |
| Brownfield | The affected modules are identified, the bug fix is reworked once after a test failure, and the fix is merged. |
| Ambiguous | The pipeline asks for clarification, re-plans after an amendment, blocks an unsafe change, and merges only safe code. |
| Deferred approval | When approvals are not scripted, the run pauses at the first human decision point. |
| Release rejected | If a person rejects the release, the run fails and the main branch is untouched. |

## 7. Evaluation suite

The evaluation asks a different question from the tests above: **is the software the pipeline
produced actually right?** It runs each scenario, then judges the result with an independent API
test suite (`evals/service_contract.py`) that the pipeline never sees.

### 7.1 Pass criteria for every scenario

A scenario passes only if **all** of these hold:

1. The pipeline finishes successfully.
2. The audit log's hash chain is intact.
3. Every acceptance criterion has a unique ID and at least one test that covers it.
4. The task plan has valid dependencies and an owner for each task.
5. The tests in the generated workspace pass.
6. The release report recommends shipping and includes a rollback plan.
7. A person approved the release **before** it was merged.
8. The independent API suite passes against the generated service.

### 7.2 Extra checks per scenario

| Scenario | Extra checks | Independent API checks |
|----------|--------------|------------------------|
| Greenfield | None | Redirects and analytics are counted; retries are safe; rate limiting answers 429; health endpoints answer 200. |
| Brownfield | The design names existing modules and the blast radius covers them. | Every redirect adds exactly one click; a deactivated link answers 410 and keeps its statistics. |
| Ambiguous | Clarification happens before design; the amendment re-plans requirements and reuses the codebase index. | Blocked domains and their subdomains are refused and counted; links created before a block still work. |

### 7.3 Reliability measures reported

Each run also reports how many retries, rollbacks and fallbacks happened, mean time to recover
from a failure (MTTR), and mean run time. Results are written to `.runs/evals/<run>/summary.md`
and `results.json`; the dashboard shows the latest one.

## 8. How to run

| What | Command |
|------|---------|
| Everything in the automated suite | `make test` |
| Only the end-to-end scenarios | `pytest -m e2e` |
| Lint, types and documentation checks | `make lint` |
| Evaluation in replay mode (no API key) | `python -m evals` |
| Evaluation with a live model (Claude CLI login, no API key) | `bash evals/compare-models.sh --cli` (see [evals/README.md](evals/README.md)) |

## 9. When we run what

| Moment | What runs | Must pass to continue |
|--------|-----------|-----------------------|
| Every pull request and push to `main` (CI) | Lint, docstring checks, type checks, all 152 tests, fixture sync check | Yes: `scripts/protect_main.sh` makes them required for `main` |
| Before a release or a significant engine change | Evaluation in replay mode | Yes: all 3 scenarios must pass |
| When comparing or upgrading AI models | Evaluation with live models, repeated (`--repeat 3`) | Reviewed by a person; compare pass rate and reliability between models |

## 10. Out of scope and known limits

- **Load and performance:** no load testing; the rate limiter is checked for correctness only.
- **Production database:** tests use SQLite; PostgreSQL is supported but not exercised in CI.
- **Live AI quality:** CI uses recorded responses only. Live-model quality is measured by the
  evaluation suite on demand, and results vary between runs.
- **Browser behaviour of the dashboard:** pages are checked for content, not rendered in a
  browser.
- **Security testing:** policy rules and URL safety are tested; there is no penetration test.

See [docs/RISKS.md](docs/RISKS.md) for the risk register.
