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
    ok: bool
    entries: int
    first_bad_seq: int | None = None
    reason: str = ""


class AuditLog:
    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._seq, self._prev = self._tail()

    def _tail(self) -> tuple[int, str]:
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
        return read_entries(self.path)


def read_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def verify(path: Path) -> VerifyResult:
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
