"""Run each selected model against each selected SDLC case and compare the results."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from typing import Any
from uuid import uuid4

from evals.cases import EvalGateway, load_case
from evals.checks import orchestration_checks, service_checks
from orchestrator.audit import read_entries, verify
from orchestrator.metrics import run_metrics
from orchestrator.runtime import build_engine
from orchestrator.scenarios import REPO_ROOT, Scenario, build_baseline
from orchestrator.types import RunStatus

SCENARIOS = ("greenfield", "brownfield", "ambiguous")


@dataclass(frozen=True)
class Model:
    """Identify the provider and API model used by one candidate.

    Attributes:
        provider: Runtime provider name.
        id: Exact model ID. Replay has no model ID.
    """

    provider: str
    id: str | None = None

    @property
    def label(self) -> str:
        """Return the provider and model identifier used in reports.

        Returns:
            A provider-qualified model ID or the replay label.
        """
        return f"{self.provider}:{self.id}" if self.id else self.provider


def parse_model(value: str) -> Model:
    """Parse the explicit model syntax accepted by the evaluation CLI.

    Args:
        value: A provider-qualified model ID, or ``replay``.

    Returns:
        The selected model.

    Raises:
        argparse.ArgumentTypeError: The selection is missing its provider or model ID.
    """
    if value == "replay":
        return Model(value)
    provider, _, model_id = value.partition(":")
    if provider not in {"anthropic", "openai"} or not model_id.strip():
        raise argparse.ArgumentTypeError("use replay, anthropic:MODEL_ID, or openai:MODEL_ID")
    return Model(provider, model_id.strip())


def run_case(model: Model, scenario: Scenario, run_id: str, root: Path) -> dict[str, Any]:
    """Run one scenario in a fresh workspace and score its evidence.

    Args:
        model: Candidate providing the model-backed stage responses.
        scenario: Scenario to run, including its baseline and stakeholder inputs.
        run_id: Unique directory and state identifier within this matrix.
        root: Matrix output directory.

    Returns:
        JSON-ready case results with check outcomes, metrics, and any errors.
    """
    run_dir = root / run_id
    result: dict[str, Any] = {
        "run_id": run_id, "scenario": scenario.id, "model": model.label,
        "engine_status": "error", "passed": False, "checks": {}, "metrics": {},
    }
    state = None
    handler = signal.getsignal(signal.SIGINT)
    try:
        engine, state = build_engine(
            scenario, root=root, provider=model.provider, model=model.id,
            gateway=EvalGateway(label="eval", answers=scenario.human_inputs),
            inject_faults=model.provider == "replay",
        )
        engine.create_run(run_id, scenario.id, scenario.requirement,
                          baseline=build_baseline(scenario.baseline))
        state.update_run(run_id, config={**state.get_run(run_id).config, "provider": model.provider,
                                        "model": model.id, "approval": "auto"})
        try:
            status = asyncio.run(engine.run(run_id))
        finally:
            signal.signal(signal.SIGINT, handler)
        result["engine_status"] = str(status)
        audit_path = run_dir / "audit.jsonl"
        entries = read_entries(audit_path)
        stages = state.stages(run_id)
        result["metrics"] = run_metrics(entries)
        result["stage_statuses"] = {name: str(stage.status) for name, stage in stages.items()}
        result["stage_errors"] = {
            name: stage.error for name, stage in stages.items() if stage.error
        }
        result["interrupted"] = any(
            e["event"] == "safe_stop" and e["data"].get("reason") == "SIGINT received"
            for e in entries
        )
        checks: dict[str, bool | None] = dict(orchestration_checks(scenario.id, stages, entries))
        audit = verify(audit_path)
        checks["audit chain verifies"] = bool(audit.entries) and audit.ok
        if status == RunStatus.SUCCEEDED:
            contract_passed, detail = service_checks(scenario.id, run_dir)
            checks["independent API contract"] = contract_passed
            result["contract"] = {"summary": detail, "log": f"{run_id}/contract.txt"}
        else:
            checks["independent API contract"] = None
        result["checks"] = checks
        result["passed"] = status == RunStatus.SUCCEEDED and all(checks.values())
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if state is not None:
            state.close()
    return result


def write_reports(root: Path, results: list[dict[str, Any]], planned: int) -> None:
    """Update both comparison reports with all cases completed so far.

    Args:
        root: Matrix output directory.
        results: Case results recorded in execution order.
        planned: Number of cases in the full matrix.
    """
    payload = {"planned_cases": planned, "completed_cases": len(results), "cases": results}
    (root / "results.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Orchestrator evaluation", "", f"Completed {len(results)}/{planned} cases.", "",
        "| Model | Passed | Retries | Rollbacks | Fallbacks | Mean MTTR (s) | Mean latency (s) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for model in dict.fromkeys(case["model"] for case in results):
        cases = [case for case in results if case["model"] == model]
        metrics = [case["metrics"] for case in cases]
        retries = sum(row.get("retries", 0) for row in metrics)
        rollbacks = sum(row.get("rollbacks", 0) for row in metrics)
        fallbacks = sum(row.get("fallbacks", 0) for row in metrics)
        mttr = _mean_seconds(metrics, "mttr_seconds")
        latency = _mean_seconds(metrics, "e2e_latency_seconds")
        passed = sum(case["passed"] for case in cases)
        lines.append(f"| {model} | {passed}/{len(cases)} | {retries} | {rollbacks} | {fallbacks} | "
                     f"{mttr} | {latency} |")
    lines += ["", "## Cases", ""]
    for case in results:
        label = "PASS" if case["passed"] else "FAIL"
        lines.append(f"- **{label}** {case['model']} / {case['scenario']} / `{case['run_id']}` "
                     f"(engine: {case['engine_status']})")
        for check, passed in case["checks"].items():
            if passed is not True:
                detail = "not run" if passed is None else "failed"
                lines.append(f"  - {check} ({detail})")
        if "error" in case:
            lines.append("  - Runner error recorded in results.json.")
        if "contract" in case:
            lines.append(f"  - [API contract log]({case['contract']['log']})")
    (root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _mean_seconds(metrics: list[dict[str, Any]], key: str) -> str:
    """Format the mean of the available timing observations.

    Args:
        metrics: Per-case engine metrics.
        key: Name of the timing metric to average.

    Returns:
        The mean to two decimal places, or a dash when no value was recorded.
    """
    values = [row[key] for row in metrics if row.get(key) is not None]
    return f"{mean(values):.2f}" if values else "—"


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    """Register the scenario, repetition, and output options on a CLI parser.

    Args:
        parser: Parser to extend with the shared evaluation options.
    """
    parser.add_argument("--scenario", action="append", choices=SCENARIOS,
                        help="Repeat to select a subset. Defaults to all three cases.")
    parser.add_argument("--repeat", type=positive_repeat, default=1,
                        help="Runs per model/scenario pair.")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / ".runs" / "evals",
                        help="Parent directory for this evaluation's reports and workspaces.")


def positive_repeat(value: str) -> int:
    """Validate the requested number of trials per model and scenario.

    Args:
        value: Command-line value supplied to ``--repeat``.

    Returns:
        The positive number of trials.

    Raises:
        argparse.ArgumentTypeError: The number is less than one.
    """
    repeat = int(value)
    if repeat < 1:
        raise argparse.ArgumentTypeError("--repeat must be at least 1")
    return repeat


def run_matrix(
    models: list[Model], *, scenarios: list[str] | None, repeat: int, output_dir: Path,
) -> int:
    """Run the selected cases and write results after each case finishes.

    Args:
        models: Model candidates to evaluate.
        scenarios: Scenario names, with ``None`` selecting all defaults.
        repeat: Number of trials per model and scenario.
        output_dir: Parent directory for the new matrix run.

    Returns:
        The CLI status for success, a failed case, or interruption.
    """
    models = list(dict.fromkeys(models))
    cases = [load_case(name) for name in dict.fromkeys(scenarios or SCENARIOS)]
    planned = len(models) * len(cases) * repeat
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    root = output_dir.resolve() / f"eval-{stamp}-{uuid4().hex[:8]}"
    root.mkdir(parents=True)
    print(f"Reports: {root}", flush=True)
    results: list[dict[str, Any]] = []
    # Interleave models so all get the same case before the matrix moves to the next one.
    for trial in range(1, repeat + 1):
        for case in cases:
            for index, model in enumerate(models, start=1):
                run_id = f"m{index}-{case.id}-r{trial}"
                print(f"[{len(results) + 1}/{planned}] {model.label} / {case.id} / run {trial}",
                      flush=True)
                result = run_case(model, case, run_id, root)
                results.append(result)
                write_reports(root, results, planned)
                label = "PASS" if result["passed"] else "FAIL"
                print(f"  {label} (engine: {result['engine_status']})", flush=True)
                if result.get("interrupted"):
                    return 130
    print(f"Summary: {root / 'summary.md'}")
    return 0 if all(case["passed"] for case in results) else 1


def main(argv: list[str] | None = None) -> int:
    """Run the direct evaluation CLI using explicit model IDs.

    Args:
        argv: Arguments excluding the program name. Defaults to the current command line.

    Returns:
        The evaluation matrix's exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="append", type=parse_model, metavar="PROVIDER[:MODEL_ID]",
                        help="Repeat for multiple models. Defaults to replay.")
    add_run_arguments(parser)
    args = parser.parse_args(argv)
    return run_matrix(args.model or [Model("replay")], scenarios=args.scenario,
                      repeat=args.repeat, output_dir=args.output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
