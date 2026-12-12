# Live model evaluation report

**Date:** 12 December 2026 · **Models:** Claude Sonnet and Claude Opus · **Change evaluated:**
[PR #10](https://github.com/djmacphee/agentic-url-shortener/pull/10)

## Summary

The orchestrator was run live on two models across all three scenarios (greenfield, brownfield and
ambiguous), three times each. That is 18 cases per round. The first round exposed two weaknesses in
the pipeline. Both were fixed, and the same 18 cases were run again.

| | Round 1 (before) | Round 2 (after) |
|---|---:|---:|
| Sonnet | 8/9 | 9/9 |
| Opus | 9/9 | 9/9 |
| **Total passed** | **17/18** | **18/18** |
| Total under round 2's stricter check | 16/18 | 18/18 |

The most useful result was a case that **passed when it should not have**. In round 1, Opus loosened
an existing security rule to satisfy a faulty acceptance criterion, and the evaluation did not
notice. The evaluation now checks for this.

## How it was tested

- Each case starts in a fresh Git repository and runs the full workflow, from requirement to local
  merge.
- A case passes only if the engine finishes, the audit chain verifies, the orchestration checks
  pass, and a separate HTTP test suite passes against the generated service. The agents never see
  that suite.
- Approvals and stakeholder answers are scripted, and are labelled as scripted in the audit log.
- Models were called through the Claude CLI, using the aliases `sonnet` and `opus`.

## Round 1: what went wrong

**1. A wrong test could not be corrected (Sonnet, brownfield: failed).** A generated test expected
three fields in the statistics response. The existing service returns five. The test agent could not
see the existing code, so it guessed. When tests failed, the pipeline could only send the *code* back
for rework. Sonnet rewrote the code twice against a test it could not change, and the run failed with
50 of 52 tests passing.

**2. A security rule was weakened (Opus, ambiguous: passed).** The service refuses URLs that contain
credentials. An acceptance criterion, written without sight of the code, required accepting
`https://evil.example@good.example/`, a pattern used in phishing. Opus first kept the rule and flagged
the conflict. After the test failed, it changed the rule to accept URLs with a username, and flagged
that for human review. The scripted approval let it through. A human reviewer might have caught it,
but the evaluation did not.

Both have the same cause: agents were specifying and testing behaviour they could not see.

## What was changed

| Change | Purpose |
|---|---|
| The requirements, design and test agents see the current source | Fewer guesses about existing behaviour |
| All agents are told not to weaken existing validation or security checks unless asked to | Protects rules that a faulty test or criterion contradicts |
| A reworking agent gets its previous files, and the code agent also sees the tests | Rework is informed, not blind |
| The first rework goes to the code, and the last one to the tests | A wrong test can be corrected. The limit of two reworks is unchanged |
| The independent HTTP suite checks that URLs with credentials are still refused | Catches the security failure above |

The new check was applied to all 11 brownfield and ambiguous cases that passed in round 1. It failed
the weakened Opus case and passed the other ten.

## Results by case

"Rework" lists the stages sent back after failing tests.

| Model | Scenario | Run | Round 1 | Rework | Time (s) | Round 2 | Rework | Time (s) |
|---|---|---:|---|---|---:|---|---|---:|
| Sonnet | Greenfield | 1 | Pass | code | 252 | Pass | none | 150 |
| Sonnet | Greenfield | 2 | Pass | none | 189 | Pass | none | 189 |
| Sonnet | Greenfield | 3 | Pass | none | 193 | Pass | none | 164 |
| Sonnet | Brownfield | 1 | **Fail** | code, code | 278 | Pass | none | 184 |
| Sonnet | Brownfield | 2 | Pass | none | 175 | Pass | code, tests | 353 |
| Sonnet | Brownfield | 3 | Pass | none | 180 | Pass | none | 153 |
| Sonnet | Ambiguous | 1 | Pass | none | 218 | Pass | none | 230 |
| Sonnet | Ambiguous | 2 | Pass | none | 184 | Pass | code, tests | 337 |
| Sonnet | Ambiguous | 3 | Pass | none | 226 | Pass | none | 227 |
| Opus | Greenfield | 1 | Pass | none | 414 | Pass | code | 545 |
| Opus | Greenfield | 2 | Pass | code | 645 | Pass | none | 426 |
| Opus | Greenfield | 3 | Pass | code | 561 | Pass | none | 600 |
| Opus | Brownfield | 1 | Pass | none | 309 | Pass | none | 362 |
| Opus | Brownfield | 2 | Pass | none | 309 | Pass | code | 510 |
| Opus | Brownfield | 3 | Pass | none | 348 | Pass | none | 331 |
| Opus | Ambiguous | 1 | Pass (rule weakened) | code | 558 | Pass | none | 508 |
| Opus | Ambiguous | 2 | Pass | none | 427 | Pass | none | 463 |
| Opus | Ambiguous | 3 | Pass | none | 435 | Pass | none | 484 |

| | Round 1 | Round 2 |
|---|---:|---:|
| Cases needing any rework | 5 of 18 | 4 of 18 |
| Mean time per case, Sonnet | 210 s | 221 s |
| Mean time per case, Opus | 445 s | 470 s |
| Asked for clarification before designing (ambiguous cases) | 6 of 6 | 6 of 6 |

## What is proven, and what is not

**Shown directly by these runs**

- The full workflow completes with live models in all three scenarios.
- The new rework path works. In two Sonnet cases, tests still failed after the code rework and passed
  once the test was corrected. One could not have been fixed in code at all: the test required a file
  that the code agent is not allowed to write.
- The evaluation now detects the security regression it previously missed.
- All 12 brownfield and ambiguous cases in round 2 kept the credentials rule.

**Supported, but not proven**

- *That the fixes raised the pass rate.* The original failures were intermittent, and 17 against 18
  out of 18 is well within chance. The changes were also tested together, so the effect of each one is
  unknown.
- *That an earlier prompt fix works.* [PR #9](https://github.com/djmacphee/agentic-url-shortener/pull/9)
  told the test agent not to inspect FastAPI's `app.routes`, which had caused false test failures. No
  generated test did so in any of the 36 cases, but the problem did not appear in every run before the
  fix either.

**Not shown**

- *That models now write fewer wrong tests.* The number of cases needing rework barely changed. The
  pipeline recovers better; it does not avoid the problem.
- *That corrected tests are always as strong.* One of the two was a proper correction. The other now
  creates the missing file itself, so it checks less than it should.
- *How a real reviewer would respond*, because approvals were scripted.
- *How well this works for other projects.* Every case used the URL shortener.

## Run conditions

- Round 2 stopped twice at the account's usage limit and was resumed. The three cases that were cut
  off were run again from the start, and are not counted as failures.
- Token use and cost were not recorded. Prompts are larger in round 2, because three more agents
  read the source code.
- The rounds used different code and a different scoring rule. Their source fingerprints are
  `0d231270bc10c060` (round 1) and `27acc09258154d12` (round 2).
- The evaluation, diagnosis and fixes were carried out with Claude Code.

## Next steps

1. ~~Flag any rework that removes or loosens a test assertion, so a person can review it.~~ Done
   after this evaluation: the policy now escalates a rewrite that removes assertions or rejection
   branches from the URL validator, the middleware or the tests
   (`test_policy_escalates_weakened_validators_and_tests`). It is pattern based and has not been
   re-measured with live models.
2. Record token use and cost for each case.
3. Add checks for the service's other existing protections, not only the credentials rule.
4. Repeat with more runs, and on a second project, before making claims about reliability.

## Raw results

The saved results of both rounds are in [`docs/eval-results/`](https://github.com/djmacphee/agentic-url-shortener/tree/main/docs/eval-results): `summary.md` and
`results.json` (every check, stage status and metric) for [round 1](https://github.com/djmacphee/agentic-url-shortener/tree/main/docs/eval-results/round-1) and
[round 2](https://github.com/djmacphee/agentic-url-shortener/tree/main/docs/eval-results/round-2). Audit logs and generated workspaces are large and are not kept.
Round 2's `results.json` lists the three cut-off cases as run again under a new ID, with a `-try2` suffix.

## Reproducing this

```bash
bash evals/compare-models.sh 'cli sonnet' 'cli opus' --repeat 3
```

This needs a logged-in Claude CLI. Expect about an hour and significant usage. Results vary between
runs. See the [evaluation guide](https://github.com/djmacphee/agentic-url-shortener/blob/main/evals/README.md) for the scoring rules.
