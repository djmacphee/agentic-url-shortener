"""Run each selected model against each selected SDLC case and compare the results."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import signal
from concurrent.futures import FIRST_COMPLETED, Executor, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from typing import Any
from uuid import uuid4

from agents.llm.claude_cli_provider import USAGE_LIMIT_PREFIX
from evals.cases import EvalGateway, load_case
from evals.checks import CLARIFICATION_CHECK, CONTRACT_CHECK, orchestration_checks, service_checks
from orchestrator.audit import read_entries, verify
from orchestrator.metrics import run_metrics
from orchestrator.runtime import build_engine
from orchestrator.scenarios import REPO_ROOT, Scenario, build_baseline
from orchestrator.state import StateStore
from orchestrator.types import RunStatus

SCENARIOS = ("greenfield", "brownfield", "ambiguous")
SOURCE_DIRS = ("agents", "evals", "orchestrator", "projects", "scenarios")
EXIT_USAGE_LIMIT = 3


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
    if provider not in {"anthropic", "openai", "claude-cli"} or not model_id.strip():
        raise argparse.ArgumentTypeError(
            "use replay, claude-cli:MODEL, anthropic:MODEL_ID, or openai:MODEL_ID")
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
        "engine_status": "error", "passed": False, "outcome": "fail", "checks": {}, "metrics": {},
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
        result["usage_limited"] = any(
            e["event"] == "attempt_failed" and e["data"]["error"].startswith(USAGE_LIMIT_PREFIX)
            for e in entries
        )
        checks: dict[str, bool | None] = dict(orchestration_checks(scenario.id, stages, entries))
        audit = verify(audit_path)
        checks["audit chain verifies"] = bool(audit.entries) and audit.ok
        if status == RunStatus.SUCCEEDED:
            contract_passed, detail = service_checks(scenario.id, run_dir)
            checks[CONTRACT_CHECK] = contract_passed
            result["contract"] = {"summary": detail, "log": f"{run_id}/contract.txt"}
        else:
            checks[CONTRACT_CHECK] = None
        result["checks"] = checks
        if result["interrupted"] or result["usage_limited"]:
            result["outcome"] = "not_run"  # cut off from outside, so it says nothing of the model
        else:
            result["passed"] = status == RunStatus.SUCCEEDED and all(checks.values())
            result["outcome"] = "pass" if result["passed"] else "fail"
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if state is not None:
            state.close()
    return result


def source_fingerprint() -> str:
    """Hash the code, prompts and scenarios that decide how a case behaves.

    Scores are only comparable between runs that share a fingerprint.

    Returns:
        The first 16 hex digits of a SHA-256 over the paths and contents of those files.
    """
    digest = hashlib.sha256()
    for directory in SOURCE_DIRS:
        for path in sorted((REPO_ROOT / directory).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".md":
                digest.update(path.relative_to(REPO_ROOT).as_posix().encode())
                digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:16]


def _check_tally(cases: list[dict[str, Any]], check: str) -> str:
    """Count how many cases passed one check, out of those where it applied and ran.

    Args:
        cases: Scored cases of one model.
        check: Check description.

    Returns:
        A "passed/ran" fraction, or a dash when the check never ran.
    """
    ran = [case["checks"][check] for case in cases if case["checks"].get(check) is not None]
    return f"{sum(ran)}/{len(ran)}" if ran else "—"


def write_reports(root: Path, results: list[dict[str, Any]], plan: dict[str, Any]) -> None:
    """Update both comparison reports with all cases completed so far.

    Args:
        root: Matrix output directory.
        results: Case results recorded in execution order.
        plan: The matrix definition, stored so that an unfinished run can be resumed.
    """
    planned = len(plan["models"]) * len(plan["scenarios"]) * plan["repeat"]
    scored = [case for case in results if case["outcome"] != "not_run"]
    payload = {"plan": plan, "planned_cases": planned, "completed_cases": len(scored),
               "cases": results}
    (root / "results.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Orchestrator evaluation", "",
        f"Completed {len(scored)}/{planned} cases. Source fingerprint `{plan['fingerprint']}`.", "",
        "| Model | Passed | Not run | Asked first | API contract | Retries | Rollbacks | Fallbacks "
        "| Mean MTTR (s) | Mean latency (s) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for model in dict.fromkeys(case["model"] for case in results):
        cases = [case for case in scored if case["model"] == model]
        not_run = sum(case["model"] == model for case in results) - len(cases)
        metrics = [case["metrics"] for case in cases]
        retries = sum(row.get("retries", 0) for row in metrics)
        rollbacks = sum(row.get("rollbacks", 0) for row in metrics)
        fallbacks = sum(row.get("fallbacks", 0) for row in metrics)
        mttr = _mean_seconds(metrics, "mttr_seconds")
        latency = _mean_seconds(metrics, "e2e_latency_seconds")
        passed = sum(case["passed"] for case in cases)
        lines.append(f"| {model} | {passed}/{len(cases)} | {not_run} | "
                     f"{_check_tally(cases, CLARIFICATION_CHECK)} | "
                     f"{_check_tally(cases, CONTRACT_CHECK)} | {retries} | {rollbacks} | "
                     f"{fallbacks} | {mttr} | {latency} |")
    lines += ["", "Not run counts cases cut off by a usage limit or an interruption. They are left "
              "out of every other column. Asked first applies to the ambiguous scenario only.",
              "", "## Cases", ""]
    for case in results:
        lines.append(f"- **{_label(case)}** {case['model']} / {case['scenario']} / "
                     f"`{case['run_id']}` (engine: {case['engine_status']})")
        if case["outcome"] == "not_run":
            continue
        for check, passed in case["checks"].items():
            if passed is not True:
                detail = "not run" if passed is None else "failed"
                lines.append(f"  - {check} ({detail})")
        if "error" in case:
            lines.append("  - Runner error recorded in results.json.")
        if "contract" in case:
            lines.append(f"  - [API contract log]({case['contract']['log']})")
    (root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _label(case: dict[str, Any]) -> str:
    """Format a case outcome for the console and the summary.

    Args:
        case: One case result.

    Returns:
        PASS, FAIL or NOT RUN.
    """
    return str(case["outcome"]).replace("_", " ").upper()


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
        The CLI status, as described in `_run_plan`.
    """
    plan = {
        "models": [model.label for model in dict.fromkeys(models)],
        "scenarios": list(dict.fromkeys(scenarios or SCENARIOS)),
        "repeat": repeat, "fingerprint": source_fingerprint(),
    }
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    root = output_dir.resolve() / f"eval-{stamp}-{uuid4().hex[:8]}"
    root.mkdir(parents=True)
    write_reports(root, [], plan)
    return _run_plan(root, plan, [])


def resume_matrix(root: Path) -> int:
    """Run the cases an earlier matrix did not finish, adding them to its reports.

    Args:
        root: Matrix output directory of the unfinished run.

    Returns:
        The CLI status, as described in `_run_plan`.

    Raises:
        ValueError: The directory has no resumable results, or the source has changed since.
    """
    path = root / "results.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if "plan" not in data:
        raise ValueError(f"{root} has no resumable results.json")
    if data["plan"]["fingerprint"] != source_fingerprint():
        raise ValueError("the source has changed since that run, so its scores would not be "
                         "comparable. Start a new run instead.")
    done = [case for case in data["cases"] if case["outcome"] != "not_run"]
    return _run_plan(root.resolve(), data["plan"], done)


def _ignore_sigint() -> None:
    """Leave Ctrl+C to the engine, which installs its own safe-stop handler for each case."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _executor(lanes: int) -> Executor:
    """Create the pool that runs the model lanes.

    Uses processes, because the engine's Ctrl+C handling only works in a main thread.

    Args:
        lanes: Number of models to run at the same time.

    Returns:
        The executor, with one worker per lane.
    """
    return ProcessPoolExecutor(max_workers=lanes, initializer=_ignore_sigint)


def _fresh_run_id(root: Path, base: str) -> str:
    """Find a run ID that an earlier, cut-off attempt has not used.

    Args:
        root: Matrix output directory.
        base: Run ID for the first attempt.

    Returns:
        The base ID, or the base with a ``-tryN`` suffix.
    """
    run_id, attempt = base, 1
    while (root / run_id).exists():
        attempt += 1
        run_id = f"{base}-try{attempt}"
    return run_id


def _run_plan(root: Path, plan: dict[str, Any], results: list[dict[str, Any]]) -> int:
    """Run every planned case that has no result yet, reporting after each one.

    Models run at the same time, each working through its own cases in order. After a usage-limit
    error or an interruption no new case starts, and cases already running are left to finish.

    Args:
        root: Matrix output directory.
        plan: The matrix definition.
        results: Results to keep from an earlier attempt. Extended in place.

    Returns:
        0 when every case passed, 1 when one failed, EXIT_USAGE_LIMIT when the plan allowance ran
        out, or 130 when interrupted.
    """
    cases = {name: load_case(name) for name in plan["scenarios"]}
    order = [(label, name, trial) for trial in range(1, plan["repeat"] + 1)
             for name in plan["scenarios"] for label in plan["models"]]
    finished = {(case["model"], case["scenario"], case["trial"]) for case in results}
    lanes = {label: [key for key in order if key[0] == label and key not in finished]
             for label in plan["models"]}
    print(f"Reports: {root}", flush=True)
    StateStore(root / "orchestrator.db").close()  # create the schema before the lanes share it
    running: dict[Future[dict[str, Any]], tuple[str, str, int]] = {}
    cut_off: dict[str, Any] | None = None
    handler = signal.getsignal(signal.SIGINT)
    with _executor(len(lanes)) as pool:

        def start_next(label: str) -> None:
            """Start a model's next case, if it has one left.

            Args:
                label: Model label naming the lane.
            """
            if not lanes[label]:
                return
            key = lanes[label].pop(0)
            _, name, trial = key
            index = plan["models"].index(label) + 1
            run_id = _fresh_run_id(root, f"m{index}-{name}-r{trial}")
            print(f"START {label} / {name} / run {trial}", flush=True)
            running[pool.submit(run_case, parse_model(label), cases[name], run_id, root)] = key

        for label in lanes:
            start_next(label)
        _ignore_sigint()  # Ctrl+C reaches the workers, which stop their cases safely
        try:
            while running:
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    label, name, trial = running.pop(future)
                    result = {**future.result(), "trial": trial}
                    results.append(result)
                    results.sort(key=lambda c: order.index((c["model"], c["scenario"], c["trial"])))
                    write_reports(root, results, plan)
                    print(f"[{len(results)}/{len(order)}] {_label(result)} {label} / {name} / "
                          f"run {trial} (engine: {result['engine_status']})", flush=True)
                    if result["outcome"] == "not_run":
                        cut_off = result
                    if cut_off is None:
                        start_next(label)
        finally:
            signal.signal(signal.SIGINT, handler)
    if cut_off is not None:
        limited = cut_off.get("usage_limited")
        print(f"{'Usage limit reached' if limited else 'Interrupted'}. Continue with: "
              f"python -m evals --resume {root}", flush=True)
        return EXIT_USAGE_LIMIT if limited else 130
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
    parser.add_argument("--resume", type=Path, metavar="EVAL_DIR",
                        help="Finish an interrupted run. Its saved plan replaces other options.")
    add_run_arguments(parser)
    args = parser.parse_args(argv)
    if args.resume:
        try:
            return resume_matrix(args.resume)
        except ValueError as exc:
            parser.error(str(exc))
    return run_matrix(args.model or [Model("replay")], scenarios=args.scenario,
                      repeat=args.repeat, output_dir=args.output_dir)


if __name__ == "__main__":
    # Worker processes look functions up by module name, so run the importable copy.
    from evals.__main__ import main as run

    raise SystemExit(run())
