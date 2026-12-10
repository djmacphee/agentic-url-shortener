"""Durable run state (SQLite, stdlib only).

The engine writes after every transition, so a run that crashes, is stopped, or pauses for a human
can resume from where it left off. Human decisions are keyed by the stage's *input hash*. An
approval given for one version of the work does not carry over to a re-planned version.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orchestrator.types import FileChange, RunStatus, StageStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    scenario TEXT NOT NULL,
    requirement TEXT NOT NULL,
    status TEXT NOT NULL,
    workspace TEXT NOT NULL,
    base_sha TEXT,
    config TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stages (
    run_id TEXT NOT NULL,
    stage_id TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    invocations INTEGER NOT NULL DEFAULT 0,
    rework_count INTEGER NOT NULL DEFAULT 0,
    input_hash TEXT,
    output TEXT,
    output_hash TEXT,
    changes TEXT,
    commit_sha TEXT,
    feedback TEXT,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, stage_id)
);
CREATE TABLE IF NOT EXISTS human_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    stage_id TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    kind TEXT NOT NULL,            -- approval | input
    payload TEXT NOT NULL,         -- {"approved": bool} or {"answers": {...}}
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,            -- amend_requirement
    payload TEXT NOT NULL,
    actor TEXT NOT NULL,
    applied INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class StageRecord:
    stage_id: str
    status: StageStatus
    attempts: int = 0
    invocations: int = 0
    rework_count: int = 0
    input_hash: str | None = None
    output: dict[str, Any] | None = None
    output_hash: str | None = None
    changes: list[FileChange] | None = None
    commit_sha: str | None = None
    feedback: str | None = None
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


@dataclass
class RunRecord:
    run_id: str
    scenario: str
    requirement: str
    status: RunStatus
    workspace: str
    base_sha: str | None
    config: dict[str, Any]
    created_at: str
    updated_at: str


class StateStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        self._conn.executescript(SCHEMA)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def close(self) -> None:
        self._conn.close()

    # --- runs -------------------------------------------------------------------------------
    def create_run(
        self, run_id: str, scenario: str, requirement: str, workspace: str,
        config: dict[str, Any], stage_ids: list[str],
    ) -> None:
        now = _now()
        with self._tx() as c:
            c.execute(
                "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, scenario, requirement, RunStatus.RUNNING, workspace, None,
                 json.dumps(config), now, now),
            )
            c.executemany(
                "INSERT INTO stages (run_id, stage_id, status) VALUES (?,?,?)",
                [(run_id, sid, StageStatus.PENDING) for sid in stage_ids],
            )

    def get_run(self, run_id: str) -> RunRecord:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown run {run_id}")
        return RunRecord(
            run_id=row["run_id"], scenario=row["scenario"], requirement=row["requirement"],
            status=RunStatus(row["status"]), workspace=row["workspace"], base_sha=row["base_sha"],
            config=json.loads(row["config"]), created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_runs(self) -> list[RunRecord]:
        with self._lock:
            ids = [r[0] for r in self._conn.execute(
                "SELECT run_id FROM runs ORDER BY created_at DESC")]
        return [self.get_run(i) for i in ids]

    def update_run(self, run_id: str, **fields: Any) -> None:
        if "config" in fields:
            fields["config"] = json.dumps(fields["config"])
        fields["updated_at"] = _now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._tx() as c:
            c.execute(f"UPDATE runs SET {cols} WHERE run_id=?", (*fields.values(), run_id))  # noqa: S608

    # --- stages -----------------------------------------------------------------------------
    def stage(self, run_id: str, stage_id: str) -> StageRecord:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM stages WHERE run_id=? AND stage_id=?", (run_id, stage_id)
            ).fetchone()
        if row is None:
            raise KeyError(f"unknown stage {stage_id}")
        return self._row_to_stage(row)

    def stages(self, run_id: str) -> dict[str, StageRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM stages WHERE run_id=?", (run_id,)).fetchall()
        return {r["stage_id"]: self._row_to_stage(r) for r in rows}

    def statuses(self, run_id: str) -> dict[str, StageStatus]:
        return {sid: rec.status for sid, rec in self.stages(run_id).items()}

    def update_stage(self, run_id: str, stage_id: str, **fields: Any) -> None:
        if "output" in fields and fields["output"] is not None:
            fields["output"] = json.dumps(fields["output"])
        if "changes" in fields and fields["changes"] is not None:
            fields["changes"] = json.dumps([c.model_dump() for c in fields["changes"]])
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._tx() as c:
            c.execute(
                f"UPDATE stages SET {cols} WHERE run_id=? AND stage_id=?",  # noqa: S608
                (*fields.values(), run_id, stage_id),
            )

    @staticmethod
    def _row_to_stage(row: sqlite3.Row) -> StageRecord:
        return StageRecord(
            stage_id=row["stage_id"], status=StageStatus(row["status"]),
            attempts=row["attempts"], invocations=row["invocations"],
            rework_count=row["rework_count"], input_hash=row["input_hash"],
            output=json.loads(row["output"]) if row["output"] else None,
            output_hash=row["output_hash"],
            changes=(
                [FileChange(**c) for c in json.loads(row["changes"])] if row["changes"] else None
            ),
            commit_sha=row["commit_sha"], feedback=row["feedback"], error=row["error"],
            started_at=row["started_at"], finished_at=row["finished_at"],
        )

    # --- human decisions --------------------------------------------------------------------
    def record_decision(
        self, run_id: str, stage_id: str, input_hash: str, kind: str,
        payload: dict[str, Any], actor: str, reason: str | None = None,
    ) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO human_decisions (run_id, stage_id, input_hash, kind, payload, actor,"
                " reason, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, stage_id, input_hash, kind, json.dumps(payload), actor, reason, _now()),
            )

    def latest_decision(
        self, run_id: str, stage_id: str, input_hash: str, kind: str
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM human_decisions WHERE run_id=? AND stage_id=? AND input_hash=?"
                " AND kind=? ORDER BY id DESC LIMIT 1",
                (run_id, stage_id, input_hash, kind),
            ).fetchone()
        if row is None:
            return None
        return {"payload": json.loads(row["payload"]), "actor": row["actor"],
                "reason": row["reason"], "created_at": row["created_at"]}

    def latest_answers(self, run_id: str, stage_id: str) -> dict[str, Any] | None:
        """Most recent clarification answers for a stage, regardless of input hash."""
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM human_decisions WHERE run_id=? AND stage_id=? AND kind='input'"
                " ORDER BY id DESC LIMIT 1", (run_id, stage_id),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    # --- run events (requirement amendments) ------------------------------------------------
    def add_event(self, run_id: str, kind: str, payload: dict[str, Any], actor: str) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO run_events (run_id, kind, payload, actor, created_at)"
                " VALUES (?,?,?,?,?)", (run_id, kind, json.dumps(payload), actor, _now()),
            )

    def pending_events(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM run_events WHERE run_id=? AND applied=0 ORDER BY id", (run_id,)
            ).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "payload": json.loads(r["payload"]),
                 "actor": r["actor"]} for r in rows]

    def mark_event_applied(self, event_id: int) -> None:
        with self._tx() as c:
            c.execute("UPDATE run_events SET applied=1 WHERE id=?", (event_id,))
