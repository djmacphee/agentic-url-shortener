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
    kind TEXT NOT NULL,            -- approval | policy_approval | input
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
    """Return the current UTC time as an ISO 8601 string.

    Returns:
        The timestamp, such as "2026-01-01T12:00:00+00:00".
    """
    return datetime.now(UTC).isoformat()


@dataclass
class StageRecord:
    """The persisted state of one stage of one run, as stored in the stages table.

    Attributes:
        stage_id: Stage identifier.
        status: Current lifecycle status.
        attempts: Total handler attempts made, across invocations.
        invocations: Number of times a handler has been invoked for the stage.
        rework_count: Number of rework round trips used so far.
        input_hash: Hash of the stage's inputs when it last ran. None if it has not run.
        output: The stage's output dict, if any.
        output_hash: Hash of the output and changes, used to detect upstream changes.
        changes: File changes the stage produced, for mutating stages.
        commit_sha: Workspace commit that holds the changes, if committed.
        feedback: Feedback from a failed gate or rework, passed to the next attempt.
        error: The last error message, if any.
        started_at: ISO timestamp of the latest start, if any.
        finished_at: ISO timestamp of the latest finish, if any.
    """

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
    """The persisted state of one run, as stored in the runs table.

    Attributes:
        run_id: Run identifier.
        scenario: Id of the scenario the run executes.
        requirement: The requirement text, including any amendments.
        status: Current run status.
        workspace: Path of the run's workspace directory.
        base_sha: Commit the workspace started from, once known.
        config: Free-form run configuration, such as branch, provider and approval mode.
        created_at: ISO timestamp of creation.
        updated_at: ISO timestamp of the last update.
    """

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
    """SQLite-backed store for runs, stages, human decisions and run events.

    Every write is a single immediate transaction, and access is serialised by a re-entrant
    lock, so the store can be shared between threads.

    Args:
        db_path: Path of the database file. Parent directories and the schema are created
            if missing, and the database is switched to WAL mode.
    """

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        self._conn.executescript(SCHEMA)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Run a block inside one write transaction while holding the store lock.

        Commits when the block finishes and rolls back if it raises.

        Yields:
            The database connection to execute statements on.

        Raises:
            BaseException: Whatever the block raised, re-raised after the rollback.
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def __enter__(self) -> StateStore:
        """Return this store when entering a context manager.

        Returns:
            This ``StateStore`` instance.
        """
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Close the database connection on exiting a context manager.

        Args:
            exc_type: Exception class, if the block raised. Unused.
            exc: Exception instance, if the block raised. Unused.
            traceback: Traceback, if the block raised. Unused.
        """
        self.close()

    # --- runs -------------------------------------------------------------------------------
    def create_run(
        self, run_id: str, scenario: str, requirement: str, workspace: str,
        config: dict[str, Any], stage_ids: list[str],
    ) -> None:
        """Insert a new run with the status RUNNING and one PENDING row per stage.

        Writes to the database in a single transaction.

        Args:
            run_id: Unique run identifier.
            scenario: Id of the scenario being run.
            requirement: The requirement text.
            workspace: Path of the run's workspace directory.
            config: Run configuration, stored as JSON.
            stage_ids: Ids of the stages to create.
        """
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
        """Load a run.

        Args:
            run_id: The run identifier.

        Returns:
            The run record.

        Raises:
            KeyError: No run has that id.
        """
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
        """List every run, newest first.

        Returns:
            The run records ordered by creation time, descending.
        """
        with self._lock:
            ids = [r[0] for r in self._conn.execute(
                "SELECT run_id FROM runs ORDER BY created_at DESC")]
        return [self.get_run(i) for i in ids]

    def update_run(self, run_id: str, **fields: Any) -> None:
        """Update columns of a run and refresh its updated_at timestamp.

        Writes to the database in a single transaction. Column names are not validated, so
        callers must pass only keys of the runs table.

        Args:
            run_id: The run identifier.
            **fields: Column values to set. A config dict is stored as JSON.
        """
        if "config" in fields:
            fields["config"] = json.dumps(fields["config"])
        fields["updated_at"] = _now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._tx() as c:
            c.execute(f"UPDATE runs SET {cols} WHERE run_id=?", (*fields.values(), run_id))  # noqa: S608

    # --- stages -----------------------------------------------------------------------------
    def stage(self, run_id: str, stage_id: str) -> StageRecord:
        """Load one stage of a run.

        Args:
            run_id: The run identifier.
            stage_id: The stage identifier.

        Returns:
            The stage record.

        Raises:
            KeyError: The run has no such stage.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM stages WHERE run_id=? AND stage_id=?", (run_id, stage_id)
            ).fetchone()
        if row is None:
            raise KeyError(f"unknown stage {stage_id}")
        return self._row_to_stage(row)

    def stages(self, run_id: str) -> dict[str, StageRecord]:
        """Load every stage of a run.

        Args:
            run_id: The run identifier.

        Returns:
            Stage records by stage id.
        """
        with self._lock:
            rows = self._conn.execute("SELECT * FROM stages WHERE run_id=?", (run_id,)).fetchall()
        return {r["stage_id"]: self._row_to_stage(r) for r in rows}

    def statuses(self, run_id: str) -> dict[str, StageStatus]:
        """Load the status of every stage of a run.

        Args:
            run_id: The run identifier.

        Returns:
            Stage statuses by stage id.
        """
        return {sid: rec.status for sid, rec in self.stages(run_id).items()}

    def update_stage(self, run_id: str, stage_id: str, **fields: Any) -> None:
        """Update columns of a stage.

        Writes to the database in a single transaction. Column names are not validated, so
        callers must pass only keys of the stages table.

        Args:
            run_id: The run identifier.
            stage_id: The stage identifier.
            **fields: Column values to set. An output dict and a list of file changes are
                stored as JSON.
        """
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
        """Convert a stages table row to a stage record.

        Args:
            row: A row from the stages table.

        Returns:
            The record, with JSON columns decoded.
        """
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
        """Store a human decision against a stage's input hash.

        Writes to the database in a single transaction. Earlier decisions are kept, and the
        newest one wins when read back.

        Args:
            run_id: The run identifier.
            stage_id: The stage the decision is for.
            input_hash: Input hash of the stage version the decision applies to.
            kind: The decision kind: approval, policy_approval or input.
            payload: The decision body, such as {"approved": bool} or {"answers": {...}}.
            actor: Who decided.
            reason: Optional justification.
        """
        with self._tx() as c:
            c.execute(
                "INSERT INTO human_decisions (run_id, stage_id, input_hash, kind, payload, actor,"
                " reason, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, stage_id, input_hash, kind, json.dumps(payload), actor, reason, _now()),
            )

    def latest_decision(
        self, run_id: str, stage_id: str, input_hash: str, kind: str
    ) -> dict[str, Any] | None:
        """Find the newest decision recorded for a stage version.

        Args:
            run_id: The run identifier.
            stage_id: The stage identifier.
            input_hash: Input hash of the stage version. Decisions for other versions are
                ignored.
            kind: The decision kind to look for.

        Returns:
            A dict with payload, actor, reason and created_at, or None if there is none.
        """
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

    def clarifications(self, run_id: str) -> list[dict[str, str]]:
        """Return every clarification a human gave during a run, oldest first.

        Covers all versions of the clarify stage, so answers survive a replan that re-runs or
        skips it. Question ids are reassigned on each requirements pass, so each answer is
        paired with its question text. The id stands in when no text was stored.

        Args:
            run_id: The run identifier.

        Returns:
            One dict per distinct answer with question, answer and answered_by.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload, actor FROM human_decisions WHERE run_id=? AND kind='input'"
                " ORDER BY id", (run_id,),
            ).fetchall()
        found: list[dict[str, str]] = []
        for row in rows:
            payload = json.loads(row["payload"])
            questions = payload.get("questions", {})
            for qid, answer in payload["answers"].items():
                item = {"question": questions.get(qid, qid), "answer": answer,
                        "answered_by": row["actor"]}
                if item not in found:
                    found.append(item)
        return found

    # --- run events (requirement amendments) ------------------------------------------------
    def add_event(self, run_id: str, kind: str, payload: dict[str, Any], actor: str) -> None:
        """Queue an event for the run, to be applied by the engine on its next loop.

        Writes to the database in a single transaction.

        Args:
            run_id: The run identifier.
            kind: The event kind, such as "amend_requirement".
            payload: The event body.
            actor: Who raised the event.
        """
        with self._tx() as c:
            c.execute(
                "INSERT INTO run_events (run_id, kind, payload, actor, created_at)"
                " VALUES (?,?,?,?,?)", (run_id, kind, json.dumps(payload), actor, _now()),
            )

    def pending_events(self, run_id: str) -> list[dict[str, Any]]:
        """List the events of a run that have not been applied yet.

        Args:
            run_id: The run identifier.

        Returns:
            Dicts with id, kind, payload and actor, oldest first.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM run_events WHERE run_id=? AND applied=0 ORDER BY id", (run_id,)
            ).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "payload": json.loads(r["payload"]),
                 "actor": r["actor"]} for r in rows]

    def mark_event_applied(self, event_id: int) -> None:
        """Mark an event as applied so that it is not returned again.

        Writes to the database in a single transaction.

        Args:
            event_id: The row id of the event.
        """
        with self._tx() as c:
            c.execute("UPDATE run_events SET applied=1 WHERE id=?", (event_id,))
