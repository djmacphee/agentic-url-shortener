# Orchestrator evaluation

Completed 18/18 cases. Source fingerprint `0d231270bc10c060`.

| Model | Passed | Not run | Asked first | API contract | Retries | Rollbacks | Fallbacks | Mean MTTR (s) | Mean latency (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| claude-cli:sonnet | 8/9 | 0 | 3/3 | 8/8 | 0 | 3 | 0 | 87.09 | 210.42 |
| claude-cli:opus | 9/9 | 0 | 3/3 | 9/9 | 1 | 3 | 0 | 146.49 | 445.18 |

Not run counts cases cut off by a usage limit or an interruption. They are left out of every other column. Asked first applies to the ambiguous scenario only.

## Cases

- **PASS** claude-cli:sonnet / greenfield / `m1-greenfield-r1` (engine: succeeded)
  - [API contract log](m1-greenfield-r1/contract.txt)
- **PASS** claude-cli:opus / greenfield / `m2-greenfield-r1` (engine: succeeded)
  - [API contract log](m2-greenfield-r1/contract.txt)
- **FAIL** claude-cli:sonnet / brownfield / `m1-brownfield-r1` (engine: failed)
  - workspace tests passed (failed)
  - release has a ship recommendation and rollback plan (failed)
  - release approval precedes local merge (failed)
  - independent API contract (not run)
- **PASS** claude-cli:opus / brownfield / `m2-brownfield-r1` (engine: succeeded)
  - [API contract log](m2-brownfield-r1/contract.txt)
- **PASS** claude-cli:sonnet / ambiguous / `m1-ambiguous-r1` (engine: succeeded)
  - [API contract log](m1-ambiguous-r1/contract.txt)
- **PASS** claude-cli:opus / ambiguous / `m2-ambiguous-r1` (engine: succeeded)
  - [API contract log](m2-ambiguous-r1/contract.txt)
- **PASS** claude-cli:sonnet / greenfield / `m1-greenfield-r2` (engine: succeeded)
  - [API contract log](m1-greenfield-r2/contract.txt)
- **PASS** claude-cli:opus / greenfield / `m2-greenfield-r2` (engine: succeeded)
  - [API contract log](m2-greenfield-r2/contract.txt)
- **PASS** claude-cli:sonnet / brownfield / `m1-brownfield-r2` (engine: succeeded)
  - [API contract log](m1-brownfield-r2/contract.txt)
- **PASS** claude-cli:opus / brownfield / `m2-brownfield-r2` (engine: succeeded)
  - [API contract log](m2-brownfield-r2/contract.txt)
- **PASS** claude-cli:sonnet / ambiguous / `m1-ambiguous-r2` (engine: succeeded)
  - [API contract log](m1-ambiguous-r2/contract.txt)
- **PASS** claude-cli:opus / ambiguous / `m2-ambiguous-r2` (engine: succeeded)
  - [API contract log](m2-ambiguous-r2/contract.txt)
- **PASS** claude-cli:sonnet / greenfield / `m1-greenfield-r3` (engine: succeeded)
  - [API contract log](m1-greenfield-r3/contract.txt)
- **PASS** claude-cli:opus / greenfield / `m2-greenfield-r3` (engine: succeeded)
  - [API contract log](m2-greenfield-r3/contract.txt)
- **PASS** claude-cli:sonnet / brownfield / `m1-brownfield-r3` (engine: succeeded)
  - [API contract log](m1-brownfield-r3/contract.txt)
- **PASS** claude-cli:opus / brownfield / `m2-brownfield-r3` (engine: succeeded)
  - [API contract log](m2-brownfield-r3/contract.txt)
- **PASS** claude-cli:sonnet / ambiguous / `m1-ambiguous-r3` (engine: succeeded)
  - [API contract log](m1-ambiguous-r3/contract.txt)
- **PASS** claude-cli:opus / ambiguous / `m2-ambiguous-r3` (engine: succeeded)
  - [API contract log](m2-ambiguous-r3/contract.txt)
