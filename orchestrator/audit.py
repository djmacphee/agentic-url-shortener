"""Append-only, hash-chained audit log (JSON Lines).

Each entry stores the SHA-256 of the previous entry, so any edit, deletion or reordering breaks the
chain, and `verify()` detects it. That makes the log tamper-evident (not tamper-proof). Production
would also ship entries to write-once storage. Entries carry the actor (agent, human or system),
the stage and attempt, and the decision lineage: what a decision was based on.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orchestrator.types import canonical_json, sha256_of

GENESIS = "0" * 64


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of verifying an audit log's hash chain.

    Attributes:
        ok: True when the whole chain is intact.
        entries: Number of entries read.
        first_bad_seq: Sequence number of the first broken entry, or None when intact.
        reason: Why the chain is broken, empty when intact.
    """
    ok: bool
    entries: int
    first_bad_seq: int | None = None
    reason: str = ""


class AuditLog:
    """Writer for one run's append-only, hash-chained audit file.

    Appends are serialised with a lock, so the log may be shared between threads. On creation the
    parent directory is created and an existing file is continued from its last entry.

    Args:
        path: JSON Lines file to append to.
        run_id: Identifier recorded in every entry.

    Attributes:
        path: JSON Lines file being appended to.
        run_id: Identifier recorded in every entry.
    """
    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._seq, self._prev = self._tail()

    def _tail(self) -> tuple[int, str]:
        """Read the sequence number and hash of the last entry on disk.

        Returns:
            The last `(seq, hash)`, or `(0, GENESIS)` when the file is missing or empty.
        """
        if not self.path.exists():
            return 0, GENESIS
        last = None
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    last = json.loads(line)
        return (last["seq"], last["hash"]) if last else (0, GENESIS)

    def append(
        self, event: str, *, actor: str = "system", stage: str | None = None, **data: Any
    ) -> dict[str, Any]:
        """Append one entry to the log and return it.

        The entry is chained to the previous one by hash and written to disk before returning.

        Args:
            event: Event name, for example `stage_succeeded`.
            actor: Who caused the event: an agent, a human or `system`.
            stage: Stage the event belongs to, if any.
            **data: Event-specific details stored under `data`.

        Returns:
            The entry as written, including `seq`, `ts` and `hash`.
        """
        with self._lock:
            entry: dict[str, Any] = {
                "seq": self._seq + 1,
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run_id,
                "event": event,
                "actor": actor,
                "stage": stage,
                "data": data,
                "prev_hash": self._prev,
            }
            entry["hash"] = sha256_of(canonical_json(entry))
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(canonical_json(entry) + "\n")
            self._seq, self._prev = entry["seq"], entry["hash"]
            return entry

    def entries(self) -> list[dict[str, Any]]:
        """Read every entry from this log's file.

        Returns:
            Entries in order. Empty when the file does not exist.
        """
        return read_entries(self.path)


def read_entries(path: Path) -> list[dict[str, Any]]:
    """Read every entry from an audit file.

    Args:
        path: JSON Lines audit file.

    Returns:
        Entries in file order. Empty when the file does not exist.
    """
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def verify(path: Path) -> VerifyResult:
    """Check the hash chain of an audit file.

    Detects sequence gaps or reordering, a broken link to the previous entry, and modified
    content, reporting the first bad entry.

    Args:
        path: JSON Lines audit file.

    Returns:
        The verification result. An empty or missing file is valid.
    """
    prev = GENESIS
    entries = read_entries(path)
    for i, entry in enumerate(entries, start=1):
        claimed = entry.get("hash")
        body = {k: v for k, v in entry.items() if k != "hash"}
        if entry.get("seq") != i:
            return VerifyResult(False, len(entries), i, "sequence gap or reorder")
        if entry.get("prev_hash") != prev:
            return VerifyResult(False, len(entries), i, "prev_hash does not match")
        if sha256_of(canonical_json(body)) != claimed:
            return VerifyResult(False, len(entries), i, "entry content was modified")
        prev = claimed
    return VerifyResult(True, len(entries))
