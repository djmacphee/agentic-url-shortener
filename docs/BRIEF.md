# Assignment brief (paraphrased)

> The original brief is an internal document and is intentionally **not** in this repository.
> This is a summary in my own words of what it asks for.

**Goal:** a working prototype that turns a requirement into a reviewable engineering outcome
using agents, with humans in control. The worked example is a URL shortener: core APIs,
analytics and reliability features, built over 2–3 days with AI assistance.

**Scope:** greenfield work, brownfield work (enhancements, refactors, bug fixes), test and
documentation improvements, and both well-defined and ambiguous requirements.

**Core capabilities expected**

1. Requirement understanding: interpret intent, surface ambiguity, normalise the problem.
2. Task decomposition: tasks with dependencies and sequencing.
3. Codebase reasoning (brownfield): impacted modules, APIs and data flows.
4. **Workflow orchestration (the key differentiator):** an orchestration layer that drives the
   whole lifecycle (requirements → design → implementation → testing → docs → release readiness).
   It must have:
   - an explicit dependency graph with entry and exit gates
   - sequential and parallel paths, with synchronisation
   - context and decision lineage carried across stages
   - human approval for high-impact actions
   - bounded retries, fallback, rollback and safe-stop
   - policy guardrails for security, compliance and change control
   - audit-grade traceability
   - reliability metrics: success rate, retry/rollback frequency, MTTR, end-to-end latency
   - dynamic re-planning when upstream outputs change
5. Engineering output: production-quality code, API/schema definitions, unit and integration
   tests, documentation.
6. Validation and risk control: risks, trade-offs, failure scenarios, guardrails.
7. Controlled autonomy: agents do the multi-step work; humans oversee, approve and own the final
   quality.
8. Final engineering summary: plan and rationale, artifacts, risks, trade-offs, validation,
   assumptions, limitations.

**Deliverables:** a runnable prototype, an architecture overview, three scenarios (greenfield,
brownfield, ambiguous), setup instructions, and the testing approach with limitations and
trade-offs.

**Where each is answered:** see the table in [ENGINEERING_SUMMARY.md](ENGINEERING_SUMMARY.md#requirement-traceability).
