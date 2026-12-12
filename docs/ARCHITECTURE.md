# Architecture

## 1. System at a glance

```mermaid
flowchart LR
    subgraph Human["Human (owner of approvals and quality)"]
        CLI["orch CLI<br/>run / approve / clarify / amend / stop / resume"]
        DASH["Dashboard (read-only)"]
    end
    subgraph Orchestrator
        ENG["Engine<br/>graph scheduler"]
        GATES["Gates"]
        POL["Policy engine"]
        REC["Recovery<br/>retry · fallback · rollback · kill switch · failure budget"]
        REPLAN["Replanner<br/>input hashes"]
        STATE[("State store<br/>SQLite")]
        AUDIT[("Audit log<br/>hash-chained JSONL")]
        MET["Metrics"]
    end
    subgraph Agents["Agents (propose only)"]
        RA[Requirements] --- DA[Design] --- IA[Implement] --- TA[Tests] --- DOC[Docs] --- REL[Release]
    end
    LLM{{"Provider interface<br/>replay · anthropic · openai"}}
    WS[("Git workspace<br/>branch agent/run-id")]
    TARGET["URL shortener<br/>(target system)"]

    CLI --> ENG
    ENG --> GATES & POL & REC & REPLAN
    ENG <--> STATE
    ENG --> AUDIT --> MET --> DASH
    ENG --> Agents --> LLM
    ENG -- "apply · commit · reset · merge" --> WS
    WS -. contains .-> TARGET
```

There are two products in this repository:

| Package | Role |
|---|---|
| `orchestrator/` | The workflow engine: graph, state, gates, policy, recovery, replanning, audit, metrics, CLI |
| `agents/` | Agent roles (prompt + schema) and the model-provider interface with its adapters |
| `shortener/` | The target system: a FastAPI URL shortener. It is also the reference implementation the replay fixtures are generated from |
| `projects/` | Target-project settings (YAML): packages, allowed dependencies, approval paths, prompt text. Loaded by `orchestrator/project.py` |
| `dashboard/` | Read-only web view of runs |
| `scenarios/` | Scenario definitions (YAML) and recorded model responses |

## 2. The workflow graph

```mermaid
flowchart TD
    requirements["requirements<br/><small>agent</small>"]
    codebase_index["codebase_index<br/><small>check</small>"]
    clarify{{"clarify?<br/><small>human</small>"}}
    design["design<br/><small>agent</small>"]
    schema_approval{{"schema_approval?<br/><small>human</small>"}}
    implement["implement<br/><small>agent</small>"]
    tests["tests<br/><small>agent</small>"]
    docs["docs<br/><small>agent → template fallback</small>"]
    verify["verify<br/><small>check: pytest</small>"]
    security_scan["security_scan<br/><small>check</small>"]
    release_report["release_report<br/><small>agent</small>"]
    release_approval{{"release_approval<br/><small>human</small>"}}
    merge["merge<br/><small>release</small>"]
    deploy_staging["deploy_staging?<br/><small>release</small>"]
    deploy_approval{{"deploy_approval?<br/><small>human</small>"}}
    deploy_production["deploy_production?<br/><small>release</small>"]
    requirements --> clarify --> design
    requirements --> design
    codebase_index --> design
    design --> schema_approval --> implement & tests
    design --> implement & tests & docs
    implement & tests --> verify
    verify & docs --> security_scan --> release_report --> release_approval --> merge
    merge --> deploy_staging --> deploy_approval --> deploy_production
    verify -. "rework" .-> implement
    verify -. "last rework" .-> tests
```

* **Parallel paths:** `requirements ∥ codebase_index` at the start, then `implement ∥ tests ∥ docs`.
  `verify` and `security_scan` are the join points: a stage runs only once all of its
  dependencies are satisfied.
* **Conditional stages** (`?`): `clarify` runs only when the requirements agent marks an ambiguity
  as *blocking*. `schema_approval` runs only when the design proposes schema changes. A skipped
  stage counts as satisfied for its dependents.
* **Non-linear flow:** when `verify` fails, the work goes back to `implement` with the failing
  test output as feedback. If the tests still fail, the last rework goes to `tests`, because a
  generated test can itself be wrong. That is bounded by `max_rework=2`. The reworked stage's
  changes are rolled back first and given back to its agent as its previous attempt.
* The graph is plain data (`Stage` dataclasses that name their handlers, gates and conditions).
  It is validated at build time (unknown dependencies, cycles, rework targets that are not
  upstream), saved with each run, and written to the audit log as a Mermaid diagram.
  `orch graph --run-id X` colours it by status.

### 2.1 Deployment (opt-in: `--deploy`)

After a local merge, `deploy_staging` runs the merged revision as a real process (`orchestrator/deploy.py`),
probes it and promotes it. A human then approves `deploy_approval`, and `deploy_production` releases in canary
steps (10 %, 50 %, 100 % of probe traffic by default, set per project under `deploy:`). Each step must stay
under the error-rate and p95 limits. The new version then takes over while the old one keeps running, and a
final soak check runs against the live version. Any failed check stops the new version and leaves the old one
live (the rollback), and the stage fails so the run is not reported as a success. Every release is appended to
`deployments/<env>/ledger.jsonl`. Probes are synthetic requests from the orchestrator, and `LocalDeployer` is
the part to replace with a real router or platform API.

## 3. Control flow

### 3.1 Engine loop (`orchestrator/engine.py`)

```
loop:
  if kill switch / SIGINT / failure budget  -> SAFE STOP (state persisted, resumable)
  apply pending requirement amendments
  replan: finished stages whose input hash changed -> PENDING (downstream re-checked lazily)
  ready = pending stages whose deps are all satisfied
  if none ready: SUCCEEDED | PAUSED (waiting on a human) | FAILED
  run ready stages concurrently (fan-out); loop again (fan-in)
```

### 3.2 One stage

```
condition false?            -> SKIPPED
entry gates fail?           -> FAILED  (e.g. design cannot start with unanswered blocking ambiguities)
human stage?                -> stored decision for this input hash?  else ask gateway  else AWAITING (pause)
attempt loop (primary handler, then fallback once):
    handler(ctx)            -> agent proposes {output, file changes, decisions}
    policy check            -> BLOCK: attempt fails, findings become feedback (nothing touches disk)
    policy escalation?      -> human approval before anything touches disk (or pause, preserving lineage)
    apply + commit          -> snapshot on branch agent/<run>
    exit gates              -> fail: reset to pre-stage SHA (rollback), retry with feedback,
                                       or rework the upstream stage
    transient error         -> exponential backoff, retry
    permanent error         -> straight to fallback
success -> SUCCEEDED, output hash stored, decisions written to the audit log with their sources
```

### 3.3 Error taxonomy

| Error | Examples | Engine response |
|---|---|---|
| `TransientError` | rate limit, timeout, 5xx, injected fault | backoff and retry (bounded) |
| `GateFailure` | schema invalid, code does not compile, tests fail, policy BLOCK, criteria uncovered | roll back the commit, retry **with feedback**, or rework upstream |
| `PermanentError` | auth failure, refusal, missing fixture, rejected escalation | skip remaining retries and go to the fallback |
| failure budget hit | more than N failed attempts in one run | safe stop: a human decides what happens next |

## 4. Governance and controlled autonomy

| Control | Where | Notes |
|---|---|---|
| **Agents only propose** | `agents/roles.py` | Agents return structured output and file changes. Only the engine writes to disk, and only after policy checks |
| **Workspace isolation** | `orchestrator/gitops.py` | Each run works on branch `agent/<run-id>` in a fresh repo or a `git worktree`. `main` moves only when `merge` runs, after release approval |
| **Change scope** | `Stage.allowed_paths` + policy | `implement` may touch only the project's packages (`shortener/` by default) and `requirements.txt`, `tests` only `tests/`, `docs` only `docs/` or the README. Orchestrator, project-settings and CI files are protected, and a project file can only add rules |
| **Fixed rules per run** | `Engine.create_run` | The project settings are saved with the run and written to the audit log. A resume uses the saved copy |
| **Security guardrails** | `orchestrator/policy.py` | Secrets, dangerous constructs (`eval`, `shell=True`, `verify=False`… — blocking in tests too), blocked risky stdlib (`subprocess`, `socket`, `ctypes`, `pty`), dependency allowlist, path traversal |
| **Change control** | policy `REQUIRE_APPROVAL` | Config, deploy or dependency files, test deletion, very large diffs, and rewrites that remove assertions or rejection branches from the URL validator, the middleware or the tests escalate to a human |
| **Human checkpoints** | `clarify`, `schema_approval`, `release_approval` | Decisions are keyed by the stage's input hash: an approval does not survive a re-plan |
| **Scrubbed execution** | `orchestrator/runners.py` | Tests run with credential-like environment variables removed |
| **Honest automation labels** | `ScriptedGateway` | Demo approvals are recorded as `auto:demo --auto-approve`, never as a person |
| **Safe stop** | `orchestrator/recovery.py` | A STOP file (per run or global), SIGINT, or the failure budget stops the run at the next safe point; the workspace is always left at a committed snapshot |

## 5. State, context and lineage

* **State store** (SQLite, `orchestrator/state.py`): runs, stage records (status, attempts,
  input and output hashes, output, file changes, commit SHA, feedback), human decisions and
  queued events. It is written after every transition, so `resume` works after a pause, a stop
  or a crash.
* **Cross-stage context:** each stage gets the outputs of *all* its upstream stages, plus the
  decision lineage so far and the feedback from its last failure.
* **Decision lineage:** every `decision` audit entry records the agent, the stage, the decision,
  and `derived_from`, the output hashes of the inputs it was based on. A reviewer can trace any
  line of code back to its commit, its stage, the design decision behind it, and the requirement
  version that decision came from.

## 6. Re-planning

The input hash of a stage = hash(its definition + its dependencies' output hashes [+ the
requirement text, for `requirements`]). On every loop, a finished stage whose input hash no
longer matches is invalidated. The results:

* An **amended requirement** (`orch amend`, or a scripted stakeholder event) invalidates only
  `requirements`. Downstream stages wait until every transitive ancestor is satisfied (so they do
  not run speculatively against stale outputs) and are re-checked lazily once the ancestor
  finishes. If a re-run produces the **same output, its dependents are reused**. `codebase_index`
  never depends on the requirement, so it is always reused.
* Invalidating a stage that changed code triggers a workspace rebuild: reset to base, then
  re-apply every still-valid stage's changes in order (logged as `rollback`).
* Human decisions are keyed by input hash, so changed work needs fresh approval.

## 7. Observability and metrics

* **Audit log** (`.runs/<run>/audit.jsonl`): append-only JSON Lines. Each entry has a sequence
  number, timestamp, actor (`agent:…`, `human:…`, `auto:…`, `system`), stage, data, `prev_hash`
  and `hash`. `orch audit <run> --verify` detects any edit, deletion or reordering.
* **Metrics** (`orchestrator/metrics.py`) are computed *from the audit log*, which is the single
  source of truth:
  - first-pass success rate
  - retries, rollbacks, fallbacks, reworks, replanned stages, policy escalations, safe stops
  - **MTTR**: mean time from a failed attempt to that stage's next success
  - end-to-end latency, and *active* latency (excluding time waiting on humans)
  - run success rate across runs
* `orch report [run]` prints the metrics as JSON. The dashboard shows them with the graph and
  the audit trail.

## 8. Model-provider layer

```python
class LLMProvider(Protocol):
    def complete(self, request: LLMRequest, schema: type[T]) -> T: ...
```

| Implementation | Purpose |
|---|---|
| `ReplayProvider` | Default. Deterministic and free; needs no API key. Recorded responses are keyed by scenario, stage and invocation |
| `AnthropicProvider` | Claude via `messages.parse(output_format=Schema)` (schema-constrained output). Default model `claude-opus-5-5` |
| `OpenAIProvider` | Thin second adapter (JSON mode plus local validation): shows the provider boundary is real |
| `RecordingProvider` | Wraps a live provider and saves responses as fixtures |
| `FaultInjectingProvider` | Injects scripted transient or permanent failures to exercise recovery |
| `FallbackProvider` | Switches provider on a permanent failure (outage or refusal) |

Every response is validated against a Pydantic schema (`agents/schemas.py`). Invalid output is a
`GateFailure`, so the agent retries with the validation errors as feedback.

## 9. Key decisions

| Decision | Why | Trade-off |
|---|---|---|
| Own small engine, not LangGraph or Temporal | Every graded mechanism is visible and explainable; no framework semantics to defend | We own scheduling and checkpointing code. See [ADR 0001](adr/0001-orchestration-engine.md) |
| Graph as data, handlers by name | Saved with each run and auditable; easy to render | Less flexible than arbitrary code-defined flows |
| Agents propose, engine applies | A single choke point for policy, scope and rollback | Agents cannot run tools freely (deliberate) |
| Git as the rollback mechanism | Snapshots are cheap and atomic; rollback is `reset --hard`; reviewers get real diffs | Workspace operations are serialised behind a lock |
| Input-hash replanning | Exact, cheap invalidation; unchanged work is reused | Semantically equivalent but textually different outputs still trigger re-runs |
| Approvals keyed by input hash | An approval applies only to the exact version of the work reviewed | Re-plans ask humans again |
| Replay as the default provider | Reviewers can run everything with no key, and CI is deterministic | Replay shows the *orchestration*, not model quality (see limitations) |
| SQLite + JSONL | No infrastructure; inspectable with standard tools | Single writer; production would use Postgres plus WORM storage |
