"""Policy guardrails: security, compliance and change control.

The engine checks proposed changes *before* they touch disk, so a blocked change never lands in the
workspace. Findings have three severities:
  BLOCK             the attempt fails. Findings go back to the agent as feedback for its retry.
  REQUIRE_APPROVAL  the change may proceed, but only after a named human approves it.
  WARN              recorded in the audit log only.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from fnmatch import fnmatch
from pathlib import PurePosixPath

from orchestrator.gitops import UnsafePathError, safe_relpath
from orchestrator.types import FileChange


class Severity(StrEnum):
    """Severity of a policy finding, which decides how the engine reacts to it."""
    BLOCK = "block"
    REQUIRE_APPROVAL = "require_approval"
    WARN = "warn"


@dataclass(frozen=True)
class Finding:
    """One policy violation or observation about a proposed change.

    Attributes:
        rule: Identifier of the rule that fired, for example `protected-path`.
        severity: How the engine must react.
        path: Path of the file concerned, or `*` for the whole change set.
        message: Human-readable explanation.
    """
    rule: str
    severity: Severity
    path: str
    message: str

    def to_dict(self) -> dict:
        """Convert the finding to a plain dict for the audit log and reports.

        Returns:
            The finding's fields, with the severity as its string value.
        """
        return asdict(self)


SECRET_PATTERNS = {
    "aws-access-key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private-key": re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "anthropic-key": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    "github-token": re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    "hardcoded-credential": re.compile(
        r"""(?i)\b(password|passwd|secret|api_key|apikey|token)\s*=\s*["'][^"'\s]{8,}["']"""
    ),
}

DANGEROUS_CODE = {
    "eval": re.compile(r"(?<![\w.])eval\("),
    "exec": re.compile(r"(?<![\w.])exec\("),
    "shell-true": re.compile(r"shell\s*=\s*True"),
    "pickle-loads": re.compile(r"pickle\.loads?\("),
    "yaml-unsafe-load": re.compile(r"yaml\.load\((?![^)]*SafeLoader)"),
    "tls-verify-disabled": re.compile(r"verify\s*=\s*False"),
    "os-system": re.compile(r"os\.system\("),
}

# Files whose validators and assertions guard security behaviour. Weakening them needs a human.
SECURITY_PATHS = ("shortener/services/url_validation.py", "shortener/middleware/*", "tests/*")
_ASSERT_LINE = re.compile(r"^\s*(assert\b|self\.assert\w+\(|pytest\.raises\()")
_REJECT_LINE = re.compile(r"^\s*(raise\b|return\s+False\b)")


@dataclass(frozen=True)
class PolicyConfig:
    """Tunable limits and path rules for the policy engine.

    The defaults fit any target project. `Project.policy_config` adds the project-specific ones.

    Attributes:
        protected_paths: Glob patterns agents may never modify.
        approval_paths: Glob patterns whose changes need human approval.
        max_files: Number of changed files above which approval is required.
        max_changed_lines: Number of written lines above which approval is required.
        local_packages: Top-level packages that may be imported without being allowlisted.
        dependency_allowlist: Third-party packages agent code may import.
        blocked_stdlib: Standard-library modules agents may not import (process/socket/FFI).
        extra: Free-form extension settings, unused by the built-in rules.
    """
    protected_paths: tuple[str, ...] = (
        ".git/*", ".github/*", "orchestrator/*", "agents/*", "projects/*", ".env*", "*.pem",
        "*.key",
    )
    approval_paths: tuple[str, ...] = (
        "pyproject.toml", "requirements*.txt", "Dockerfile",
    )
    max_files: int = 25
    max_changed_lines: int = 1500
    local_packages: frozenset[str] = frozenset({"tests"})
    dependency_allowlist: frozenset[str] = frozenset({"pytest"})
    blocked_stdlib: frozenset[str] = frozenset({"subprocess", "ctypes", "socket", "pty"})
    extra: dict = field(default_factory=dict)


def _matches_path_pattern(path: str, pattern: str) -> bool:
    """Match a POSIX path against a glob pattern, matching bare patterns against the basename.

    Args:
        path: Normalised POSIX relative path.
        pattern: Glob pattern. Patterns without `/` match either the full path or the filename.

    Returns:
        True when the path matches the pattern.
    """
    if fnmatch(path, pattern):
        return True
    if "/" not in pattern:
        return fnmatch(PurePosixPath(path).name, pattern)
    return False


def _path_in_scope(path: str, allowed_paths: tuple[str, ...]) -> bool:
    """Report whether a path falls within the stage's allowed scope.

    Entries ending in `/` act as directory prefixes; all other entries require an exact match.

    Args:
        path: Normalised POSIX relative path.
        allowed_paths: Allowed directory prefixes or exact file paths.

    Returns:
        True when the path is permitted by at least one scope entry.
    """
    return any(path.startswith(p) if p.endswith("/") else path == p for p in allowed_paths)


class PolicyEngine:
    """Check proposed file changes against the security and change-control rules.

    Args:
        config: Rules to apply. The defaults of `PolicyConfig` are used when omitted.

    Attributes:
        config: The active rules.
    """
    def __init__(self, config: PolicyConfig | None = None) -> None:
        self.config = config or PolicyConfig()
        self._stdlib = frozenset(sys.stdlib_module_names)

    def check_changes(
        self, changes: list[FileChange], allowed_paths: tuple[str, ...] = (),
        existing: Callable[[str], str | None] | None = None,
    ) -> list[Finding]:
        """Check a proposed set of changes before any of them is written to disk.

        Applies path safety, protected and approval path rules, stage scope, test-deletion, content
        scans and overall change-size limits. Nothing is modified.

        Args:
            changes: The changes an agent proposed.
            allowed_paths: Path prefixes the stage may change. Empty means no scope restriction.
            existing: Returns the current text of a file, or None if it does not exist. When
                given, changes that weaken security checks are escalated for approval.

        Returns:
            All findings, in the order discovered. Empty when the change is clean.
        """
        findings: list[Finding] = []
        total_lines = 0
        for ch in changes:
            try:
                safe_relpath(ch.path)
            except UnsafePathError as exc:
                findings.append(Finding("path-safety", Severity.BLOCK, ch.path, str(exc)))
                continue
            if any(_matches_path_pattern(ch.path, pat) for pat in self.config.protected_paths):
                findings.append(Finding("protected-path", Severity.BLOCK, ch.path,
                                        "agents may not modify this path"))
            if allowed_paths and not _path_in_scope(ch.path, allowed_paths):
                findings.append(Finding("out-of-scope", Severity.BLOCK, ch.path,
                                        f"stage may only change {', '.join(allowed_paths)}"))
            if any(_matches_path_pattern(ch.path, pat) for pat in self.config.approval_paths):
                findings.append(Finding("change-control", Severity.REQUIRE_APPROVAL, ch.path,
                                        "deployment/config file changed"))
            if ch.action == "delete":
                if ch.path.startswith("tests/"):
                    findings.append(Finding("test-deletion", Severity.REQUIRE_APPROVAL, ch.path,
                                            "deleting tests reduces coverage"))
                continue
            total_lines += ch.content.count("\n") + 1
            findings.extend(self.scan_content(ch.path, ch.content))
            if existing is not None:
                findings.extend(self.check_weakening(ch.path, existing(ch.path), ch.content))

        if len(changes) > self.config.max_files:
            findings.append(Finding("change-size", Severity.REQUIRE_APPROVAL, "*",
                                    f"{len(changes)} files exceeds {self.config.max_files}"))
        if total_lines > self.config.max_changed_lines:
            findings.append(Finding("change-size", Severity.REQUIRE_APPROVAL, "*",
                                    f"{total_lines} lines exceeds {self.config.max_changed_lines}"))
        return findings

    def check_weakening(self, path: str, old: str | None, new: str) -> list[Finding]:
        """Escalate a rewrite that removes assertions or rejection branches from security files.

        Pattern based, like the rest of the policy: it counts assert lines in the tests and
        ``raise`` or ``return False`` lines in the validators and middleware, and compares the
        old and new text. A net removal needs a human to approve it.

        Args:
            path: Path of the file being written.
            old: Its current text, or None for a new file.
            new: The proposed text.

        Returns:
            At most one approval finding. Empty for new files, other paths and non-Python files.
        """
        if old is None or not path.endswith(".py"):
            return []
        if not any(fnmatch(path, pat) for pat in SECURITY_PATHS):
            return []
        is_test = path.startswith("tests/")
        pattern = _ASSERT_LINE if is_test else _REJECT_LINE
        before = sum(1 for ln in old.splitlines() if pattern.match(ln))
        after = sum(1 for ln in new.splitlines() if pattern.match(ln))
        if after >= before:
            return []
        what = "assertions" if is_test else "raise/return False branches"
        return [Finding("security-weakened", Severity.REQUIRE_APPROVAL, path,
                        f"{before - after} {what} removed from a security-relevant file")]

    def scan_content(self, path: str, content: str) -> list[Finding]:
        """Scan file content for credentials and, in Python files, dangerous code and imports.

        Dangerous constructs are blocking in every Python file, including tests, because tests
        are executed directly during verification.

        Args:
            path: Path of the file, used for reporting and to select Python checks.
            content: Full text of the file.

        Returns:
            The findings for this file.
        """
        findings: list[Finding] = []
        for rule, pattern in SECRET_PATTERNS.items():
            if pattern.search(content):
                findings.append(Finding(f"secret:{rule}", Severity.BLOCK, path,
                                        "possible credential in source"))
        if path.endswith(".py"):
            for rule, pattern in DANGEROUS_CODE.items():
                if pattern.search(content):
                    findings.append(Finding(f"code:{rule}", Severity.BLOCK, path,
                                            "dangerous construct"))
            findings.extend(self._check_imports(path, content))
        return findings

    def _check_imports(self, path: str, content: str) -> list[Finding]:
        """Flag disallowed stdlib modules and packages outside the dependency allowlist.

        Args:
            path: Path of the Python file, used for reporting.
            content: Source text to parse.

        Returns:
            One blocking finding per disallowed module or package. Empty if the source does not
            parse, because the compile gate reports syntax errors.
        """
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return []  # the compile gate reports syntax errors
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                roots.add(node.module.split(".")[0])
        findings = [
            Finding("blocked-stdlib", Severity.BLOCK, path,
                    f"import of disallowed stdlib module {name!r}")
            for name in sorted(roots & self.config.blocked_stdlib)
        ]
        allowed = (
            (self._stdlib - self.config.blocked_stdlib)
            | self.config.local_packages
            | self.config.dependency_allowlist
        )
        findings.extend(
            Finding("dependency-allowlist", Severity.BLOCK, path,
                    f"import of non-allowlisted package {name!r}")
            for name in sorted((roots - self.config.blocked_stdlib) - allowed)
        )
        return findings


def summarise(findings: list[Finding]) -> str:
    """Format findings as one line each, for feedback to an agent or a report.

    Args:
        findings: Findings to format.

    Returns:
        Newline-separated lines of the form `[severity] rule path: message`.
    """
    return "\n".join(f"[{f.severity}] {f.rule} {f.path}: {f.message}" for f in findings)
