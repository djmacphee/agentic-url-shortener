"""Git-backed workspace: isolation, per-stage snapshots, rollback, merge.

Agents never touch the user's checkout. Each run works on branch `agent/<run-id>`, in either:
  * a fresh repository seeded from a baseline (the default, so demos are self-contained), or
  * a `git worktree` of an existing repository (`--target-repo`). The user's working copy is not
    modified, and `main` only moves when a human approves the release.
Every stage that changes code commits a snapshot, so rollback is just `reset --hard` to a known SHA.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePosixPath

from orchestrator.types import FileChange, PermanentError

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "sdlc-orchestrator", "GIT_AUTHOR_EMAIL": "orchestrator@localhost",
    "GIT_COMMITTER_NAME": "sdlc-orchestrator", "GIT_COMMITTER_EMAIL": "orchestrator@localhost",
}


class UnsafePathError(PermanentError):
    pass


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    env = {**os.environ, **GIT_IDENTITY, "GIT_TERMINAL_PROMPT": "0"}
    proc = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
    )
    if check and proc.returncode != 0:
        raise PermanentError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def safe_relpath(path: str) -> PurePosixPath:
    """Reject absolute paths, traversal, backslashes and anything inside .git."""
    if not path or "\\" in path or path.startswith("/") or ":" in path:
        raise UnsafePathError(f"unsafe path {path!r}")
    p = PurePosixPath(path)
    if any(part in ("..", "") for part in p.parts) or p.parts[0] == ".git":
        raise UnsafePathError(f"unsafe path {path!r}")
    return p


class Workspace:
    def __init__(self, root: Path, branch: str, base_branch: str = "main") -> None:
        self.root = root
        self.branch = branch
        self.base_branch = base_branch

    # --- creation ---------------------------------------------------------------------------
    @classmethod
    def create_fresh(cls, root: Path, branch: str, baseline: dict[str, str]) -> Workspace:
        root.mkdir(parents=True, exist_ok=False)
        _git(root, "init", "-q", "-b", "main")
        ws = cls(root, branch)
        ws.apply([FileChange(path=p, content=c) for p, c in sorted(baseline.items())])
        ws.commit("baseline: initial state before agent run", allow_empty=True)
        _git(root, "switch", "-q", "-c", branch)
        return ws

    @classmethod
    def create_worktree(
        cls, repo: Path, root: Path, branch: str, base_ref: str = "main"
    ) -> Workspace:
        _git(repo, "worktree", "add", "-q", "-b", branch, str(root), base_ref)
        return cls(root, branch, base_branch=base_ref)

    # --- inspection -------------------------------------------------------------------------
    def head(self) -> str:
        return _git(self.root, "rev-parse", "HEAD")

    def base_sha(self) -> str:
        return _git(self.root, "rev-parse", self.base_branch)

    def changed_files(self, since: str) -> list[str]:
        out = _git(self.root, "diff", "--name-only", since, "HEAD")
        return [line for line in out.splitlines() if line]

    def diff_stat(self, since: str) -> dict[str, int]:
        out = _git(self.root, "diff", "--numstat", since, "HEAD")
        files = ins = dels = 0
        for line in out.splitlines():
            a, d, _ = line.split("\t", 2)
            files += 1
            ins += int(a) if a.isdigit() else 0
            dels += int(d) if d.isdigit() else 0
        return {"files": files, "insertions": ins, "deletions": dels}

    def read_files(
        self, prefixes: tuple[str, ...] = ("",), max_bytes: int = 200_000
    ) -> dict[str, str]:
        """Tracked text files under the given prefixes (agent context)."""
        out: dict[str, str] = {}
        total = 0
        for rel in _git(self.root, "ls-files").splitlines():
            if not any(rel.startswith(p) for p in prefixes):
                continue
            data = (self.root / rel).read_bytes()
            if b"\0" in data:
                continue
            total += len(data)
            if total > max_bytes:
                break
            out[rel] = data.decode("utf-8", errors="replace")
        return out

    # --- mutation ---------------------------------------------------------------------------
    def apply(self, changes: list[FileChange]) -> list[str]:
        touched: list[str] = []
        for ch in changes:
            rel = safe_relpath(ch.path)
            target = (self.root / Path(*rel.parts)).resolve()
            if self.root.resolve() not in target.parents:
                raise UnsafePathError(f"path escapes workspace: {ch.path!r}")
            if ch.action == "delete":
                if target.exists():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(ch.content, encoding="utf-8", newline="\n")
            touched.append(str(rel))
        return touched

    def commit(self, message: str, allow_empty: bool = False) -> str:
        _git(self.root, "add", "-A")
        args = ["commit", "-q", "-m", message]
        if allow_empty:
            args.append("--allow-empty")
        status = _git(self.root, "status", "--porcelain")
        if status or allow_empty:
            _git(self.root, *args)
        return self.head()

    def reset_hard(self, sha: str) -> None:
        _git(self.root, "reset", "-q", "--hard", sha)
        _git(self.root, "clean", "-q", "-fd")

    def merge_to_base(self, message: str) -> str:
        """Merge the agent branch into the base branch (only after human release approval)."""
        _git(self.root, "switch", "-q", self.base_branch)
        try:
            _git(self.root, "merge", "--no-ff", "-q", "-m", message, self.branch)
            return self.head()
        finally:
            _git(self.root, "switch", "-q", self.branch)

    def has_remote(self) -> bool:
        return bool(_git(self.root, "remote"))

    def push_branch(self) -> None:
        _git(self.root, "push", "-q", "-u", "origin", self.branch)
