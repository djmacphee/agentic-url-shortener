# Multi-model evaluation

Run the same three scenarios through the custom orchestration engine with each selected model.
The evaluator uses the existing stage graph, prompts, provider adapters, and policy gates. Each
case starts in a fresh local Git repository seeded from the scenario baseline.

## Run in Bash from the repository root

```bash
# If you already have .venv, start with activation.
python3 -m venv .venv
if [[ -f .venv/Scripts/activate ]]; then
    source .venv/Scripts/activate  # Cygwin or Git Bash with Windows Python
else
    source .venv/bin/activate     # Linux or macOS
fi
python -m pip install -r requirements-dev.txt
python -m evals
```

The default runs the three recorded replay cases without API credentials. For live runs, install
the optional SDKs and use either Bash launcher. It reads exported `ANTHROPIC_API_KEY` and
`OPENAI_API_KEY` values and prompts silently for any required key that is missing. Export the
keys before running from a non-interactive terminal.

```bash
python -m pip install -r requirements-llm.txt
bash evals/run-model.sh sonnet 5.5
bash evals/run-model.sh sol
bash evals/compare-models.sh
bash evals/compare-models.sh 'sonnet 5.5' 'sol 6.2' --scenario brownfield
```

Comparison defaults to Sonnet and Sol. A family without a version selects the newest version in
the provider's model list for your key. A family and version selects that version. The launchers
also accept exact model IDs such as `openai:gpt-6.2-sol` and `anthropic:claude-sonnet-5-5` without a
model-list request. `bash evals/run-model.sh replay` runs the recorded baseline without a key.

Use `--scenario brownfield` to start with one case, `--repeat 3` to measure run-to-run variation,
or `--output-dir .runs/benchmarks` to choose the parent output directory. You can repeat `--scenario`.
The underlying `python -m evals` command also accepts repeated `--model PROVIDER:MODEL_ID` flags.
Each selected live model supplies the responses for every model-backed stage in its runs. The
engine's built-in docs template can still take over if the docs stage fails.

## What passes

A case passes when the engine finishes successfully, the audit chain verifies, the orchestration
checks pass, and the independent API suite passes. Every case checks acceptance criteria IDs and
test mappings, task dependencies and ownership, workspace verification, release readiness, and
approval before the local merge. Scenario-specific checks cover the following outcomes.

| Case | Evidence |
| --- | --- |
| Greenfield | Redirects and analytics, idempotent creation, rate limiting, and health endpoints |
| Brownfield | Existing modules and blast radius, repaired click counts, and analytics after deactivation |
| Ambiguous | Clarification before design, replan after amendment, codebase-index reuse, denylist boundaries, refusal counts, and existing-link behavior |

The benchmark supplies a fixed HTTP interface for the API checks. The ambiguous case starts with
the original vague prompt and adds interface details during clarification and the amendment.
Approvals and stakeholder answers are scripted and identified in the audit log. Replay retains
the fixture faults and recorded outputs for recovery demonstrations. Live runs use the same rubric
with scenario fault injection disabled. Use replay as a smoke check and compare live runs with
each other. The checks measure observable evidence. Architectural quality and rationale still
benefit from reviewing the generated design, code, and release reports.

## Results

Each invocation prints its directory under `.runs/evals/` and updates these files after each case.

- `summary.md` compares pass rates and engine reliability across models.
- `results.json` records every check, stage status, error, and audit-derived metric.
- `orchestrator.db` and each case directory retain stage outputs, the audit log, and the local
  workspace. `contract.txt` contains the independent pytest results when that suite runs.

The command exits with `0` when every case passes, `1` when any case fails, and `2` for invalid
arguments. Engine latency excludes the independent API suite run after orchestration.
