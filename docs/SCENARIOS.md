# Scenarios

Three scenarios run through the same SDLC graph. Each one shows decomposition, orchestration
and validation. The metrics below are from replay-mode runs on 2026-12-10
(`python -m orchestrator run <scenario>`). Timings are wall-clock on a laptop; everything except
the model responses is real (git, policy checks, gates, pytest in the agent workspace, the audit
trail).

| | Greenfield | Brownfield | Ambiguous |
|---|---|---|---|
| Baseline | empty repo | reference service + seeded bug | reference service |
| Result | succeeded | succeeded | succeeded |
| First-pass success rate | 0.83 | 0.92 | 0.92 |
| Retries / rollbacks / fallbacks | 4 / 0 / 1 | 2 / 1 / 0 | 4 / 1 / 0 |
| Reworks / replanned stages | 0 / 0 | 1 / 0 | 0 / 5 |
| Policy escalations | 1 | 0 | 1 |
| MTTR (s) | 1.2 | 3.1 | 0.6 |
| End-to-end latency (s) | 5.7 | 6.8 | 4.2 |
| Tests run in workspace | 29 passed | 34 passed (after rework) | 34 passed |

---

## 1. Greenfield: "Build a URL shortener"

**Requirement (excerpt):** short links that redirect, click analytics, production reliability
(safe retries, abuse protection, health endpoints).

### Decomposition
* **Requirements agent:** 5 functional and 5 non-functional requirements, acceptance criteria
  AC1–AC8 (Given/When/Then), two *non-blocking* ambiguities with documented defaults (no auth in
  v1; 302 rather than 301 so analytics stay accurate). So `clarify` is **skipped**.
* **Design agent:** a layered architecture (routes → services → models), 3 new tables, and tasks
  T1–T6 owned by implement, tests or docs, with dependencies. Risks with mitigations (per-instance
  rate limiter, lost click increments under concurrency, open-redirect abuse) and rejected
  alternatives (sequential IDs, hash-based codes).

### Orchestration
```
requirements ∥ codebase_index  →  design (attempt 1: injected 529 overloaded → backoff → attempt 2 OK)
→ schema_approval (condition met: 3 schema changes)  ∥ docs (3 timeouts → fallback: template docs)
→ implement ∥ tests  → verify (29 passed) → security_scan → release_report → release_approval → merge
```
* **Parallel fan-out and join:** recorded as `parallel_fanout` / `parallel_join` audit events.
* **Bounded retry:** design's transient fault was retried with exponential backoff.
* **Fallback:** the docs agent failed all 3 attempts, so the deterministic `docs_template`
  handler produced docs from the design. The run degraded gracefully instead of failing.
* **Change control:** `implement` created `shortener/config.py`, which escalated to an approval
  (`policy_escalated` → `approval_granted`).

### Validation
* Exit gates: `has_changes`, `python_compiles`, and `acceptance_criteria_covered` (every AC id
  is claimed by a test).
* `verify` runs pytest *inside the agent's workspace* in a scrubbed environment: 29 passed.
* `security_scan` re-scans the full diff against base: 0 findings.
* The merge commit on `main` records the approver.

---

## 2. Brownfield: deactivation feature + production bug

**Requirement:** owners can deactivate links (stop redirecting, keep analytics). Bug ticket:
"`total_clicks` is 0 but the daily breakdown shows clicks."

The baseline is the reference service with a **seeded defect**: a refactor dropped the atomic
`UPDATE links SET click_count = click_count + 1`, and the test that would have caught it was
weakened in the same change. That is how the bug shipped.

### Codebase reasoning
* `codebase_index` (deterministic static analysis): 11 modules, 6 routes, 3 ORM models, and the
  internal import graph.
* The design agent names the impacted modules (`shortener.models`, `services.links`,
  `api.routes`, `schemas`). The engine then computes the **blast radius from the import graph**:
  every module that transitively imports those, including `shortener.app`. That blast radius is
  computed by code, not guessed by the model.
* Root cause recorded as a decision: *the bug is a dropped UPDATE in `record_click`, not the
  analytics query*.

### Orchestration
```
… → design → schema_approval (ALTER TABLE links ADD COLUMN active …)  → implement ∥ tests ∥ docs
→ verify: 1 failed, 33 passed  ──rework──►  rollback implement's commit (keep tests and docs)
         └─ implement (attempt 2, fed the failing test output) → verify: 34 passed → … → merge
```
* **Non-linear flow:** the failing `verify` sent work back upstream (`rework_requested`). The
  engine rebuilt the workspace without implement's changes (`rollback`: discarded implement,
  re-applied tests and docs). Implement re-ran with the pytest output as feedback.
* **Schema approval** was required because the design proposed a schema change.

### Validation
* A regression test restores the weakened assertion
  (`total_clicks == sum(clicks_by_day)`), plus tests for AC1–AC5.
* The merged `links.py` contains both the restored counter update and the `active` check (the
  e2e test asserts both).

---

## 3. Ambiguous: "Make links safer."

### Decomposition and clarification
* The requirements agent marks two ambiguities as **blocking**: *safer for whom* (visitors vs
  the service) and *whether existing links should be re-checked*. One non-blocking question
  (how the denylist is configured) gets a default.
* The `requirements_clear` entry gate stops design from starting until a human answers.
  `clarify` asks; answers are recorded with the actor (`input_received`).

### Orchestration: a mid-run amendment and replan
After design finishes, a (scripted) security reviewer amends the requirement: *match subdomains,
and count refused attempts*.

```
replan #1  invalidated: [requirements]          reused: [codebase_index]   pending re-check: [clarify, design]
replan #2  invalidated: [clarify, design]       (requirements output changed)
replan #3  invalidated: [schema_approval, docs] (design output changed; docs' commit rolled back)
```
* Only stale work re-runs. `codebase_index` does not depend on the requirement, so it is reused.
* The clarification is asked again because its inputs changed (approvals and answers are tied
  to the version of the work they were given for).
* Docs had already been written against the old design, so its commit was rolled back and
  regenerated.

### Policy guardrail in action
* Implement attempt 1 added a "reachability probe" calling `httpx.head(url, verify=False)`.
  **Policy BLOCK** (`code:tls-verify-disabled`) before anything touched disk. The findings went
  back as feedback.
* Attempt 2 removed the probe and recorded the decision: *no outbound requests during link
  creation (SSRF, latency)*. That is consistent with the design's rejected alternative.
* Changing `shortener/config.py` (the new `BLOCKED_DOMAINS` setting) escalated to a
  change-control approval.

### Validation
* Tests AC1–AC5, including the label-boundary edge case (`notevil.example` is *not* blocked by
  `evil.example`) and the `/ops/safety` counter.
* The merged code contains `BlockedDomainError` and no `verify=False` (asserted in e2e tests).

---

## Running them yourself

```powershell
python -m orchestrator run greenfield                       # scripted approvals (labelled auto:…)
python -m orchestrator run brownfield --approval deferred   # pauses at each human gate
python -m orchestrator status <run-id>
python -m orchestrator approve <run-id> schema_approval --by <you> --reason "..."
python -m orchestrator resume <run-id>
python -m orchestrator audit <run-id> --verify
```

With an API key (or `ant auth login`), `--provider anthropic` runs the same graph with live
Claude agents. `--record` saves those responses as new fixtures.
