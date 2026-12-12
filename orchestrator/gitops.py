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

from orchestrator.procflags import NO_WINDOW
from orchestrator.types import FileChange, PermanentError

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "sdlc-orchestrator", "GIT_AUTHOR_EMAIL": "orchestrator@localhost",
    "GIT_COMMITTER_NAME": "sdlc-orchestrator", "GIT_COMMITTER_EMAIL": "orchestrator@localhost",
}


class UnsafePathError(PermanentError):
    """Raised when a path is absolute, escapes the workspace or targets `.git`."""
    pass


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    """Run a git command in `cwd` and return its stripped stdout.

    Runs `git` as a subprocess with a fixed author/committer identity, autocrlf and GPG signing
    disabled, and terminal prompts turned off. Whatever the command does to the repository
    (commit, reset, worktree changes, push) is a side effect.

    Args:
        cwd: Directory to run git in.
        *args: Git subcommand and its arguments.
        check: Raise when git exits non-zero. When false, failures are ignored.

    Returns:
        Standard output of the command with surrounding whitespace removed.

    Raises:
        PermanentError: `check` is true and git exited with a non-zero status.
    """
    env = {**os.environ, **GIT_IDENTITY, "GIT_TERMINAL_PROMPT": "0"}
    if os.name == "nt" and "GIT_CONFIG_COUNT" in env:
        # Cygwin drops empty environment values when launching native Windows Python.
        for name in tuple(env):
            if name.startswith("GIT_CONFIG_KEY_"):
                env.setdefault(name.replace("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", 1), "")
    proc = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
        creationflags=NO_WINDOW,
    )
    if check and proc.returncode != 0:
        raise PermanentError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def safe_relpath(path: str) -> PurePosixPath:
    """Validate a workspace-relative path and return it as a POSIX path.

    Rejects absolute paths, traversal, backslashes, drive letters and anything inside `.git`.

    Args:
        path: Path string proposed by an agent.

    Returns:
        The path as a `PurePosixPath`.

    Raises:
        UnsafePathError: The path is empty, absolute, contains `..`, empty segments, a backslash
            or a colon, or starts with `.git`.
    """
    if not path or "\\" in path or path.startswith("/") or ":" in path:
        raise UnsafePathError(f"unsafe path {path!r}")
    p = PurePosixPath(path)
    if any(part in ("..", "") for part in p.parts) or p.parts[0] == ".git":
        raise UnsafePathError(f"unsafe path {path!r}")
    return p


class Workspace:
    """A git-backed working directory on a dedicated agent branch.

    All file changes made by a run go through `apply` and `commit`, so every stage leaves a
    snapshot that `reset_hard` can restore. Methods run git subprocesses in `root`.

    Args:
        root: Directory of the working tree.
        branch: Agent branch the run works on.
        base_branch: Branch the agent branch is merged into on release.

    Attributes:
        root: Directory of the working tree.
        branch: Agent branch the run works on.
        base_branch: Branch the agent branch is merged into on release.
    """
    def __init__(self, root: Path, branch: str, base_branch: str = "main") -> None:
        self.root = root
        self.branch = branch
        self.base_branch = base_branch

    # --- creation ---------------------------------------------------------------------------
    @classmethod
    def create_fresh(cls, root: Path, branch: str, baseline: dict[str, str]) -> Workspace:
        """Create a new repository seeded from a baseline and switch to the agent branch.

        Initialises git in `root`, commits `baseline` on `main` (an empty commit when the baseline
        is empty), then creates `branch` from it.

        Args:
            root: Directory to create. It must not exist yet.
            branch: Name of the agent branch to create.
            baseline: Mapping of relative path to file content for the initial commit.

        Returns:
            The workspace, checked out on `branch`.
        """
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
        """Create a git worktree of an existing repository on a new agent branch.

        The checkout at `repo` is not modified. `root` is created by `git worktree add`.

        Args:
            repo: Existing repository to branch from.
            root: Directory for the new worktree.
            branch: Name of the agent branch to create.
            base_ref: Ref the branch starts from, also used as the merge target.

        Returns:
            The workspace for the worktree.
        """
        _git(repo, "worktree", "add", "-q", "-b", branch, str(root), base_ref)
        return cls(root, branch, base_branch=base_ref)

    # --- inspection -------------------------------------------------------------------------
    def head(self) -> str:
        """Return the SHA of the current HEAD commit.

        Returns:
            The full commit SHA.
        """
        return _git(self.root, "rev-parse", "HEAD")

    def base_sha(self) -> str:
        """Return the SHA of the base branch.

        Returns:
            The full commit SHA that `base_branch` points to.
        """
        return _git(self.root, "rev-parse", self.base_branch)

    def changed_files(self, since: str) -> list[str]:
        """List files that differ between a commit and HEAD.

        Args:
            since: Commit or ref to compare against.

        Returns:
            Paths relative to the root, as reported by `git diff --name-only`.
        """
        out = _git(self.root, "diff", "--name-only", since, "HEAD")
        return [line for line in out.splitlines() if line]

    def diff_stat(self, since: str) -> dict[str, int]:
        """Summarise the changes between a commit and HEAD.

        Args:
            since: Commit or ref to compare against.

        Returns:
            A dict with the keys `files`, `insertions` and `deletions`. Binary files count
            towards `files` only.
        """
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
        """Read tracked text files under the given path prefixes, for use as agent context.

        Binary files (containing a NUL byte) are skipped. Reading stops once the combined size would
        exceed `max_bytes`.

        Args:
            prefixes: Keep only files whose path starts with one of these. The default keeps all.
            max_bytes: Cap on the total size of the files read.

        Returns:
            Mapping of relative path to decoded content.
        """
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
        """Write or delete files in the working tree. Nothing is committed.

        Each path is validated before use and must resolve inside the workspace. Parent directories
        are created as needed and files are written as UTF-8 with LF line endings.

        Args:
            changes: File changes to apply, in order.

        Returns:
            The normalised relative paths that were touched.

        Raises:
            UnsafePathError: A path is unsafe or resolves outside the workspace. Earlier changes
                in the list have already been applied.
        """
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
        """Stage everything and commit it as a snapshot.

        Creates a commit only when the tree has changes, or when `allow_empty` is true.

        Args:
            message: Commit message.
            allow_empty: Commit even when nothing changed.

        Returns:
            The SHA of HEAD after the call.
        """
        _git(self.root, "add", "-A")
        args = ["commit", "-q", "-m", message]
        if allow_empty:
            args.append("--allow-empty")
        status = _git(self.root, "status", "--porcelain")
        if status or allow_empty:
            _git(self.root, *args)
        return self.head()

    def reset_hard(self, sha: str) -> None:
        """Roll the working tree back to a snapshot.

        Runs `git reset --hard` and removes untracked files and directories, discarding any
        uncommitted work.

        Args:
            sha: Commit to restore.
        """
        _git(self.root, "reset", "-q", "--hard", sha)
        _git(self.root, "clean", "-q", "-fd")

    def merge_to_base(self, message: str) -> str:
        """Merge the agent branch into the base branch with a merge commit.

        Call this only after human release approval. The base branch is checked out for the merge,
        and the agent branch is checked out again afterwards, even when the merge fails.

        Args:
            message: Merge commit message.

        Returns:
            The SHA of the merge commit.
        """
        _git(self.root, "switch", "-q", self.base_branch)
        try:
            _git(self.root, "merge", "--no-ff", "-q", "-m", message, self.branch)
            return self.head()
        finally:
            _git(self.root, "switch", "-q", self.branch)

    def has_remote(self) -> bool:
        """Report whether the repository has any git remote.

        Returns:
            True when at least one remote is configured.
        """
        return bool(_git(self.root, "remote"))

    def push_branch(self) -> None:
        """Push the agent branch to `origin` and set it as upstream."""
        _git(self.root, "push", "-q", "-u", "origin", self.branch)
