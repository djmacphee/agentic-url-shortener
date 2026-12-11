"""Reliability metrics, derived from the audit log (the single source of truth).

Per run:  stage attempts/retries/rollbacks/fallbacks/reworks, first-pass success rate,
          MTTR (mean time from a failed attempt to that stage's next success),
          end-to-end latency, and active latency (excluding time spent waiting on humans).
Across runs: run success rate and the aggregates above.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any

from orchestrator.audit import read_entries

HUMAN_RESPONSES = {"approval_granted", "approval_rejected", "input_received"}


def _ts(entry: dict[str, Any]) -> datetime:
    """Parse the timestamp of an audit entry.

    Args:
        entry: Audit entry with an ISO-8601 `ts` field.

    Returns:
        The timestamp.
    """
    return datetime.fromisoformat(entry["ts"])


def run_metrics(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute reliability metrics for one run from its audit entries.

    Args:
        entries: The run's audit entries in order.

    Returns:
        A dict with the status, attempt, retry, rollback and fallback counts, first-pass
        success rate, MTTR and latencies. Values that cannot be computed are None.
    """
    counts: dict[str, int] = defaultdict(int)
    stage_attempts: dict[str, int] = defaultdict(int)
    stage_first_try: dict[str, bool] = {}
    open_failures: dict[str, datetime] = {}
    repair_times: list[float] = []
    stage_durations: dict[str, float] = defaultdict(float)
    attempt_start: dict[str, datetime] = {}
    waiting_since: dict[str, datetime] = {}
    human_wait = 0.0

    for e in entries:
        ev, stage = e["event"], e.get("stage")
        if ev in {"attempt_failed", "gate_failed", "policy_blocked"}:
            counts["failed_attempts"] += 1
            if stage and stage not in open_failures:
                open_failures[stage] = _ts(e)
            if stage:
                stage_first_try.setdefault(stage, False)
        elif ev == "attempt_started" and stage:
            stage_attempts[stage] += 1
            attempt_start[stage] = _ts(e)
            if stage_attempts[stage] > 1:
                counts["retries"] += 1
        elif ev == "stage_succeeded" and stage:
            stage_first_try.setdefault(stage, True)
            if stage in open_failures:
                repair_times.append((_ts(e) - open_failures.pop(stage)).total_seconds())
            if stage in attempt_start:
                stage_durations[stage] += (_ts(e) - attempt_start.pop(stage)).total_seconds()
        elif ev in {"rollback", "fallback_used", "rework_requested", "replan_invalidated",
                    "safe_stop", "approval_granted", "approval_rejected", "policy_escalated"}:
            counts[ev] += 1
        elif ev == "awaiting_human" and stage:
            waiting_since[stage] = _ts(e)
        # Time spent waiting for a human is excluded from "active" latency.
        if ev in HUMAN_RESPONSES and stage in waiting_since:
            human_wait += (_ts(e) - waiting_since.pop(stage)).total_seconds()

    starts = [e for e in entries if e["event"] in {"run_started", "run_resumed"}]
    ends = [e for e in entries if e["event"] == "run_finished"]
    e2e = (_ts(ends[-1]) - _ts(starts[0])).total_seconds() if starts and ends else None
    ran = [s for s in stage_first_try]
    return {
        "status": ends[-1]["data"].get("status") if ends else "in_progress",
        "stages_run": len(ran),
        "first_pass_success_rate": (
            round(sum(stage_first_try[s] for s in ran) / len(ran), 3) if ran else None
        ),
        "attempts": dict(stage_attempts),
        "failed_attempts": counts["failed_attempts"],
        "retries": counts["retries"],
        "rollbacks": counts["rollback"],
        "fallbacks": counts["fallback_used"],
        "reworks": counts["rework_requested"],
        "replanned_stages": counts["replan_invalidated"],
        "policy_escalations": counts["policy_escalated"],
        "safe_stops": counts["safe_stop"],
        "mttr_seconds": round(mean(repair_times), 3) if repair_times else None,
        "unrecovered_failures": sorted(open_failures),
        "stage_active_seconds": {k: round(v, 3) for k, v in stage_durations.items()},
        "e2e_latency_seconds": round(e2e, 3) if e2e is not None else None,
        "human_wait_seconds": round(human_wait, 3),
        "active_latency_seconds": round(e2e - human_wait, 3) if e2e is not None else None,
    }


def aggregate(runs_root: Path) -> dict[str, Any]:
    """Aggregate metrics across every run under a runs directory.

    Args:
        runs_root: Directory whose subdirectories each hold an `audit.jsonl`.

    Returns:
        Run counts, success rate, totals, mean MTTR and active latency, and the per-run
        metrics under `per_run`.
    """
    per_run = {}
    for audit in sorted(runs_root.glob("*/audit.jsonl")):
        per_run[audit.parent.name] = run_metrics(read_entries(audit))
    finished = [m for m in per_run.values() if m["status"] in {"succeeded", "failed", "stopped"}]
    mttrs = [m["mttr_seconds"] for m in per_run.values() if m["mttr_seconds"] is not None]
    lat = [m["active_latency_seconds"] for m in finished if m["active_latency_seconds"] is not None]
    return {
        "runs": len(per_run),
        "finished_runs": len(finished),
        "run_success_rate": (
            round(sum(m["status"] == "succeeded" for m in finished) / len(finished), 3)
            if finished else None
        ),
        "total_retries": sum(m["retries"] for m in per_run.values()),
        "total_rollbacks": sum(m["rollbacks"] for m in per_run.values()),
        "total_fallbacks": sum(m["fallbacks"] for m in per_run.values()),
        "mean_mttr_seconds": round(mean(mttrs), 3) if mttrs else None,
        "mean_active_latency_seconds": round(mean(lat), 3) if lat else None,
        "per_run": per_run,
    }
