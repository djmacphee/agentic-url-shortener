"""Command-line interface for the orchestrator.

Every command is a subcommand of `python -m orchestrator`, for example:

    python -m orchestrator run greenfield                    # replay mode, scripted approvals
    python -m orchestrator run brownfield --approval deferred
    python -m orchestrator status <run-id>
    python -m orchestrator approve <run-id> <stage> --by dave --reason "reviewed"
    python -m orchestrator resume <run-id>
    python -m orchestrator report [<run-id>]
    python -m orchestrator audit <run-id> --verify
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from orchestrator.audit import read_entries, verify
from orchestrator.graph import Graph, Stage
from orchestrator.metrics import aggregate, run_metrics
from orchestrator.pipeline import build_sdlc_graph
from orchestrator.project import Project
from orchestrator.runtime import build_engine, new_run_id, runs_root
from orchestrator.scenarios import build_baseline, list_scenarios, load_scenario
from orchestrator.state import StateStore
from orchestrator.types import StageStatus

ICONS = {
    StageStatus.SUCCEEDED: "OK  ", StageStatus.FAILED: "FAIL", StageStatus.SKIPPED: "skip",
    StageStatus.PENDING: "....", StageStatus.RUNNING: "run ",
    StageStatus.AWAITING_APPROVAL: "WAIT", StageStatus.AWAITING_INPUT: "WAIT",
}


def _state() -> StateStore:
    """Open the state store in the runs root.

    Returns:
        A store on orchestrator.db. Creates the file and directories if missing.
    """
    return StateStore(runs_root() / "orchestrator.db")


def _run_graph(run_config: dict) -> Graph:
    """Reconstruct the workflow graph persisted with a run, or fall back to the default graph.

    Args:
        run_config: The run's stored configuration dict.

    Returns:
        The reconstructed ``Graph`` instance.
    """
    raw = run_config.get("graph")
    if isinstance(raw, dict) and raw:
        return Graph(Stage.from_dict(d) for d in raw.values())
    return build_sdlc_graph()


def _print_status(state: StateStore, run_id: str) -> None:
    """Print a run's status and one line per stage, with hints for waiting stages.

    Args:
        state: The state store to read from.
        run_id: The run to describe.
    """
    run = state.get_run(run_id)
    print(f"\nRun {run_id}  [{run.status}]  scenario={run.scenario}")
    print(f"Workspace: {run.workspace}  (branch {run.config['branch']})")
    stages = state.stages(run_id)
    for sid in _run_graph(run.config).order:
        rec = stages[sid]
        extra = []
        if rec.attempts > 1:
            extra.append(f"attempts={rec.attempts}")
        if rec.rework_count:
            extra.append(f"reworks={rec.rework_count}")
        if rec.status == StageStatus.AWAITING_APPROVAL:
            extra.append(f"-> orch approve {run_id} {sid} --by <name>")
        if rec.status == StageStatus.AWAITING_INPUT:
            extra.append(f"-> orch clarify {run_id} --by <name> --answer A1=...")
        if rec.error and rec.status == StageStatus.FAILED:
            extra.append(rec.error.splitlines()[0][:100])
        print(f"  [{ICONS[rec.status]}] {sid:<17} {' '.join(extra)}")


def _print_metrics(run_id: str) -> None:
    """Print the reliability metrics computed from a run's audit log.

    Args:
        run_id: The run whose audit.jsonl is read.
    """
    m = run_metrics(read_entries(runs_root() / run_id / "audit.jsonl"))
    keys = ["status", "first_pass_success_rate", "retries", "rollbacks", "fallbacks", "reworks",
            "replanned_stages", "policy_escalations", "mttr_seconds", "e2e_latency_seconds",
            "active_latency_seconds"]
    print("\nReliability metrics: " + ", ".join(f"{k}={m[k]}" for k in keys))


def _engine_for(run_id: str, args: argparse.Namespace):
    """Build an engine for an existing run, reusing the settings it recorded.

    The project settings come from the run, not from `projects/`, so editing the file while a run
    is paused cannot change the rules that run is held to.

    Command-line options override the recorded values. The temporary state store used to
    look the run up is closed before the engine is built.

    Args:
        run_id: The run to resume.
        args: Parsed arguments. Uses provider, approval and, if present, fallback_provider
            and approver.

    Returns:
        The (engine, state) pair from build_engine.
    """
    with _state() as state:
        run = state.get_run(run_id)
    scenario = load_scenario(run.config.get("scenario_path") or run.scenario)
    project = run.config.get("project")  # missing on runs made before projects existed
    return build_engine(
        scenario, provider=args.provider or run.config.get("provider", "replay"),
        fallback_provider=getattr(args, "fallback_provider", None),
        approval=args.approval or run.config.get("approval", "auto"),
        approver=getattr(args, "approver", "operator"),
        options=run.config.get("options", {}),
        project=Project.model_validate(project) if project else None,
    )


def cmd_run(args: argparse.Namespace) -> int:
    """Start a new run of a scenario and execute it until it finishes or pauses.

    Creates the run directory and workspace (a worktree of the target repository, or a fresh
    baseline), records the run in the state store, then runs the engine. The engine commits to
    the workspace and may call the configured model provider.

    Args:
        args: Parsed arguments for the "run" command.

    Returns:
        0 if the run succeeded or paused, 1 otherwise.
    """
    scenario = load_scenario(args.scenario)
    options = {"open_pr": args.open_pr, "deploy": args.deploy}
    engine, state = build_engine(
        scenario, provider=args.provider, fallback_provider=args.fallback_provider,
        record=args.record, approval=args.approval, approver=args.approver, options=options,
    )
    run_id = args.run_id or new_run_id(scenario.id)
    target = Path(args.target_repo).resolve() if args.target_repo else None
    try:
        engine.create_run(run_id, scenario.id, scenario.requirement,
                          baseline=None if target else build_baseline(scenario.baseline),
                          target_repo=target)
        run = state.get_run(run_id)
        source = Path(args.scenario)
        state.update_run(run_id, config={**run.config, "provider": args.provider,
                                         "scenario_path": (str(source.resolve())
                                                           if source.is_file() else None),
                                         "approval": args.approval, "options": options})
        print(f"Run {run_id}: {scenario.title}\nProvider={args.provider} approvals={args.approval}")
        status = asyncio.run(engine.run(run_id))
        _print_status(state, run_id)
        _print_metrics(run_id)
        print(f"\nAudit log: {runs_root() / run_id / 'audit.jsonl'}")
        return 0 if status.value in ("succeeded", "paused") else 1
    finally:
        state.close()


def cmd_resume(args: argparse.Namespace) -> int:
    """Resume a paused or stopped run.

    Removes the run's STOP file, then runs the engine again, which recovers in-flight stages.

    Args:
        args: Parsed arguments for the "resume" command.

    Returns:
        0 if the run succeeded or paused, 1 otherwise.
    """
    engine, state = _engine_for(args.run_id, args)
    try:
        (runs_root() / args.run_id / "STOP").unlink(missing_ok=True)
        status = asyncio.run(engine.run(args.run_id))
        _print_status(state, args.run_id)
        _print_metrics(args.run_id)
        return 0 if status.value in ("succeeded", "paused") else 1
    finally:
        state.close()


def cmd_approve(args: argparse.Namespace) -> int:
    """Record a human approval or rejection for a stage that is waiting for one.

    Writes a decision to the state store, keyed by the stage's current input hash. It does not
    resume the run.

    Args:
        args: Parsed arguments for the "approve" command.

    Returns:
        0 if the decision was recorded, 2 if the stage is not awaiting approval.
    """
    with _state() as state:
        run = state.get_run(args.run_id)
        rec = state.stage(args.run_id, args.stage)
        if rec.status != StageStatus.AWAITING_APPROVAL or not rec.input_hash:
            print(f"stage {args.stage} is {rec.status}, not awaiting approval", file=sys.stderr)
            return 2
        stage_def = _run_graph(run.config).stages.get(args.stage)
        kind = "approval" if (stage_def and stage_def.kind == "human") else "policy_approval"
        state.record_decision(args.run_id, args.stage, rec.input_hash, kind,
                              {"approved": not args.reject}, f"human:{args.by}", args.reason)
    verb = "Rejected" if args.reject else "Approved"
    print(f"{verb} {args.stage} as {args.by}. Run `orch resume {args.run_id}` to continue.")
    return 0


def cmd_clarify(args: argparse.Namespace) -> int:
    """Record answers to the blocking ambiguities of the clarify stage.

    Writes the answers to the state store. It does not resume the run.

    Args:
        args: Parsed arguments for the "clarify" command. Each answer has the form ID=TEXT.

    Returns:
        0 if the answers were recorded, 2 if the stage is not awaiting input.
    """
    with _state() as state:
        rec = state.stage(args.run_id, "clarify")
        if rec.status != StageStatus.AWAITING_INPUT or not rec.input_hash:
            print(f"clarify is {rec.status}, not awaiting input", file=sys.stderr)
            return 2
        answers = dict(a.split("=", 1) for a in args.answer)
        spec = state.stage(args.run_id, "requirements").output or {}
        questions = {a["id"]: a["question"] for a in spec.get("ambiguities", [])
                     if a["id"] in answers}
        state.record_decision(args.run_id, "clarify", rec.input_hash, "input",
                              {"answers": answers, "questions": questions},
                              f"human:{args.by}")
    print(f"Recorded {len(answers)} answer(s). Run `orch resume {args.run_id}` to continue.")
    return 0


def cmd_amend(args: argparse.Namespace) -> int:
    """Queue an amendment to a run's requirement.

    Adds an event to the state store. The engine applies it, and replans, when the run next
    resumes.

    Args:
        args: Parsed arguments for the "amend" command.

    Returns:
        Always 0.
    """
    with _state() as state:
        state.add_event(args.run_id, "amend_requirement", {"text": args.text}, f"human:{args.by}")
    print(f"Amendment queued; it is applied (and the plan re-planned) when {args.run_id} resumes.")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    """Request a safe stop of a run by writing its STOP file.

    Args:
        args: Parsed arguments for the "stop" command.

    Returns:
        Always 0.
    """
    path = runs_root() / args.run_id / "STOP"
    path.write_text(args.reason or "stopped by operator", encoding="utf-8")
    print("Stop requested: the run halts at its next safe point. Resume with `orch resume`.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Print a run's status and reliability metrics.

    Args:
        args: Parsed arguments for the "status" command.

    Returns:
        Always 0.
    """
    with _state() as state:
        _print_status(state, args.run_id)
    _print_metrics(args.run_id)
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    """List all runs and the available scenarios. The parsed arguments are unused.

    Returns:
        Always 0.
    """
    with _state() as state:
        for run in state.list_runs():
            print(f"{run.run_id:<36} {run.status:<10} {run.scenario}")
    print("\nScenarios: " + ", ".join(list_scenarios()))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Print reliability metrics as JSON, for one run or aggregated over all runs.

    Args:
        args: Parsed arguments for the "report" command. Per-run detail is included in the
            aggregate only when --json is set.

    Returns:
        Always 0.
    """
    if args.run_id:
        data = run_metrics(read_entries(runs_root() / args.run_id / "audit.jsonl"))
    else:
        data = aggregate(runs_root())
        if not args.json:
            data = {k: v for k, v in data.items() if k != "per_run"}
    print(json.dumps(data, indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    """Show the tail of a run's audit log, or verify its hash chain.

    Args:
        args: Parsed arguments for the "audit" command.

    Returns:
        0 if the log was shown or the chain is valid, 3 if verification found a broken chain.
    """
    path = runs_root() / args.run_id / "audit.jsonl"
    if args.verify:
        res = verify(path)
        print(f"audit chain {'VALID' if res.ok else 'BROKEN'}: {res.entries} entries"
              + ("" if res.ok else f", first bad seq {res.first_bad_seq}: {res.reason}"))
        return 0 if res.ok else 3
    for e in read_entries(path)[-args.tail:]:
        data = json.dumps(e["data"], default=str)
        print(f"{e['seq']:>4} {e['ts'][11:23]} {e['actor']:<28} {e['event']:<20} "
              f"{e['stage'] or '':<17} {data[:110]}")
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    """Print the SDLC workflow as a Mermaid diagram.

    Args:
        args: Parsed arguments for the "graph" command. If a run id is given, stages are
            coloured by that run's statuses.

    Returns:
        Always 0.
    """
    if args.run_id:
        with _state() as state:
            run = state.get_run(args.run_id)
            statuses = state.statuses(args.run_id)
        print(_run_graph(run.config).to_mermaid(statuses))
    else:
        print(build_sdlc_graph().to_mermaid(None))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run the chosen command.

    Args:
        argv: Arguments to parse. Defaults to sys.argv.

    Returns:
        The command's exit code.
    """
    p = argparse.ArgumentParser(prog="orch", description="Agentic SDLC orchestrator")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="start a scenario run")
    r.add_argument("scenario")
    r.add_argument("--provider", default="replay",
                   choices=["replay", "claude-cli", "anthropic", "openai"])
    r.add_argument("--fallback-provider",
                   choices=["replay", "claude-cli", "anthropic", "openai"])
    r.add_argument("--record", action="store_true", help="save live responses as fixtures")
    r.add_argument("--approval", default="auto", choices=["auto", "interactive", "deferred"],
                   help="auto = scripted demo approvals (labelled in audit); deferred = pause")
    r.add_argument("--approver", default="operator")
    r.add_argument("--target-repo", help="run against a git worktree of this repository")
    r.add_argument("--open-pr", action="store_true", help="open a GitHub PR instead of merging")
    r.add_argument("--deploy", action="store_true",
                   help="after the merge, deploy to staging, then to production behind an "
                        "approval, with a canary and automatic rollback")
    r.add_argument("--run-id")
    r.set_defaults(fn=cmd_run)

    res = sub.add_parser("resume", help="resume a paused or stopped run")
    res.add_argument("run_id")
    res.add_argument("--provider")
    res.add_argument("--approval", choices=["auto", "interactive", "deferred"])
    res.add_argument("--approver", default="operator")
    res.set_defaults(fn=cmd_resume)

    a = sub.add_parser("approve", help="record a human approval (or --reject)")
    a.add_argument("run_id")
    a.add_argument("stage")
    a.add_argument("--by", required=True)
    a.add_argument("--reason", default="")
    a.add_argument("--reject", action="store_true")
    a.set_defaults(fn=cmd_approve)

    c = sub.add_parser("clarify", help="answer blocking ambiguities")
    c.add_argument("run_id")
    c.add_argument("--by", required=True)
    c.add_argument("--answer", action="append", required=True, metavar="ID=TEXT")
    c.set_defaults(fn=cmd_clarify)

    am = sub.add_parser("amend", help="amend the requirement of a run (triggers replan)")
    am.add_argument("run_id")
    am.add_argument("text")
    am.add_argument("--by", required=True)
    am.set_defaults(fn=cmd_amend)

    st = sub.add_parser("stop", help="request a safe stop")
    st.add_argument("run_id")
    st.add_argument("--reason")
    st.set_defaults(fn=cmd_stop)

    for name, fn in (("status", cmd_status),):
        sp = sub.add_parser(name)
        sp.add_argument("run_id")
        sp.set_defaults(fn=fn)

    sub.add_parser("list").set_defaults(fn=cmd_list)

    rp = sub.add_parser("report", help="reliability metrics (one run or all)")
    rp.add_argument("run_id", nargs="?")
    rp.add_argument("--json", action="store_true", help="include per-run detail")
    rp.set_defaults(fn=cmd_report)

    au = sub.add_parser("audit", help="show or verify the audit trail")
    au.add_argument("run_id")
    au.add_argument("--verify", action="store_true")
    au.add_argument("--tail", type=int, default=200)
    au.set_defaults(fn=cmd_audit)

    g = sub.add_parser("graph", help="print the workflow as a Mermaid diagram")
    g.add_argument("--run-id")
    g.set_defaults(fn=cmd_graph)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
