# Risk register and failure scenarios

## Orchestration risks

| # | Failure scenario | Likelihood | Impact | Guardrail / mitigation | Validated by |
|---|---|---|---|---|---|
| R1 | Agent writes insecure code (secrets, `eval`, `verify=False`, `shell=True`, `subprocess`) | Medium | High | Policy BLOCK *before* apply (in tests as well as source); findings fed back; full-diff `security_scan` before release | `test_policy_*`, ambiguous scenario |
| R2 | Agent edits outside its remit (orchestrator, CI, other stages' files, nested `.env`/keys) | Medium | High | Exact/prefix `allowed_paths` per stage + path/basename protected paths | `test_policy_scope_*` |
| R3 | Path traversal or writing into `.git` | Low | High | `safe_relpath` + resolved-path containment check | `test_safe_relpath_rejects` |
| R4 | Agent adds an unvetted dependency (supply chain) | Medium | High | Import allowlist (stdlib + approved packages); dependency files need approval | `test_policy_blocks_*` |
| R5 | Hallucinated or invalid structured output | High | Medium | Pydantic schema validation → `GateFailure` → retry with errors | provider tests, `parse_json_output` |
| R6 | Code compiles but is wrong | High | High | Tests written from acceptance criteria; criteria-coverage gate; `verify` + rework loop; human release approval | brownfield scenario |
| R7 | Tests weakened or deleted to make a build pass | Medium | High | Test deletion escalates to a human; criteria-coverage gate; the release report lists covered criteria | `test_policy_escalates_*` |
| R8 | Retry storm / runaway cost | Medium | Medium | Bounded retries per stage, bounded rework, run-level failure budget → safe stop | `test_failure_budget_trips_circuit_breaker` |
| R9 | Provider outage or refusal | Medium | Medium | Transient errors back off and retry; permanent errors go to the fallback handler or `FallbackProvider` | greenfield scenario, `test_exhausted_retries_use_fallback` |
| R10 | Half-applied change after a crash or stop | Low | High | Apply, gates and rollback happen under a lock; a failing gate resets to the pre-stage SHA; resume resets to HEAD and re-queues RUNNING stages | `test_safe_stop_and_resume` |
| R11 | Approval applied to work that later changed | Medium | High | Decisions keyed by input hash; a re-plan requires re-approval | ambiguous scenario |
| R12 | Automated approval mistaken for a human sign-off | Low | High | Scripted approvals are labelled `auto:…` in the audit log; `deferred` and `interactive` modes record `human:<name>` | `test_deferred_approval_*` |
| R13 | Audit log tampered with | Low | High | Hash chain + `orch audit --verify`; production: WORM storage | `test_audit_chain_detects_tampering` |
| R14 | Code written by an agent reads operator secrets or runs commands while its tests execute | Low | High | Scrubbed test environment (no `*KEY*/*TOKEN*/*SECRET*`), plus policy blocks dangerous constructs and `subprocess`/`socket`/`ctypes`/`pty` in `tests/` too; production needs container/microVM sandboxing | `runners.scrubbed_env`, `test_policy_blocks_dangerous_code_and_risky_stdlib_in_tests` |
| R15 | Stale upstream context after a requirement change | Medium | Medium | Input-hash replanning with transitive-ancestor readiness guard; invalidated changes rolled back and re-applied | `test_amendment_replans_only_affected_stages`, `test_lazy_replan_waits_for_invalidated_ancestor_before_running_downstream` |
| R17 | A bad release reaches users after merge | Medium | High | Opt-in staging deploy, human production approval, canary steps with error-rate and p95 limits, soak check, automatic rollback to the previous live version | `test_failing_canary_*`, `test_version_that_fails_after_promotion_*` |
| R18 | An agent weakens an existing security check (loosens a validator, drops a test assertion) to make a faulty test or criterion pass | Medium | High | Rewrites of the URL validator, the middleware or the tests that remove `assert` lines or `raise` / `return False` branches escalate to a human (`security-weakened`). Pattern based; prompts also forbid it. Seen in live evaluation round 1 (Opus) | `test_policy_escalates_weakened_validators_and_tests`; independent eval check that URLs with credentials are still refused |
| R16 | Prompt injection via repository content fed to agents | Medium | Medium | Agents cannot execute anything; every change passes policy, gates and human release approval. Not fully mitigated (see limitations) | — |

## Target-system (URL shortener) risks

| Risk | Mitigation in code | Residual |
|---|---|---|
| Open redirect / phishing / self-redirect loops | Scheme allowlist, no credentials in URLs, non-global and multicast IPs rejected (`0.0.0.0`, CGNAT, private, loopback, link-local), own `base_url` host blocked, optional domain denylist | Hostnames that *resolve* to private IPs are not checked (no DNS lookup by design) |
| Code enumeration | Random non-reserved base62 codes (62⁷ ≈ 3.5×10¹²) | — |
| Duplicate links on client retry | `Idempotency-Key` with request-hash conflict detection and concurrent `IntegrityError` replay | Keys never expire (prototype) |
| Lost click increments | SQL-side atomic `UPDATE … SET n = n + 1`; headers truncated to 512 chars for Postgres safety | — |
| Abuse / spam creation / memory exhaustion | Token-bucket rate limit per client IP with idle/LRU bucket eviction (`max_buckets`) | Per-instance memory; behind a proxy it needs trusted `X-Forwarded-For` handling |
| Cached redirects hide analytics | 302 + `Cache-Control: no-store` | Costs a little latency compared with 301 |
| Schema drift in hosted environments | `create_all` at startup | No migrations yet (Alembic is a follow-up) |
