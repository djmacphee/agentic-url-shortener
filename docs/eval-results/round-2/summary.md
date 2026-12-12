# Orchestrator evaluation

Completed 18/18 cases. Source fingerprint `27acc09258154d12`.

| Model | Passed | Not run | Asked first | API contract | Retries | Rollbacks | Fallbacks | Mean MTTR (s) | Mean latency (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| claude-cli:sonnet | 9/9 | 0 | 3/3 | 9/9 | 3 | 5 | 0 | 76.87 | 220.91 |
| claude-cli:opus | 9/9 | 0 | 3/3 | 9/9 | 2 | 2 | 0 | 119.16 | 469.80 |

Not run counts cases cut off by a usage limit or an interruption. They are left out of every other column. Asked first applies to the ambiguous scenario only.

## Cases

- **PASS** claude-cli:sonnet / greenfield / `m1-greenfield-r1` (engine: succeeded)
  - [API contract log](m1-greenfield-r1/contract.txt)
- **PASS** claude-cli:opus / greenfield / `m2-greenfield-r1` (engine: succeeded)
  - [API contract log](m2-greenfield-r1/contract.txt)
- **PASS** claude-cli:sonnet / brownfield / `m1-brownfield-r1` (engine: succeeded)
  - [API contract log](m1-brownfield-r1/contract.txt)
- **PASS** claude-cli:opus / brownfield / `m2-brownfield-r1-try2` (engine: succeeded)
  - [API contract log](m2-brownfield-r1-try2/contract.txt)
- **PASS** claude-cli:sonnet / ambiguous / `m1-ambiguous-r1-try2` (engine: succeeded)
  - [API contract log](m1-ambiguous-r1-try2/contract.txt)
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
- **PASS** claude-cli:opus / brownfield / `m2-brownfield-r3-try2` (engine: succeeded)
  - [API contract log](m2-brownfield-r3-try2/contract.txt)
- **PASS** claude-cli:sonnet / ambiguous / `m1-ambiguous-r3` (engine: succeeded)
  - [API contract log](m1-ambiguous-r3/contract.txt)
- **PASS** claude-cli:opus / ambiguous / `m2-ambiguous-r3` (engine: succeeded)
  - [API contract log](m2-ambiguous-r3/contract.txt)
