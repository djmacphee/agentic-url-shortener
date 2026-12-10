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
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from fnmatch import fnmatch

from orchestrator.gitops import UnsafePathError, safe_relpath
from orchestrator.types import FileChange


class Severity(StrEnum):
    BLOCK = "block"
    REQUIRE_APPROVAL = "require_approval"
    WARN = "warn"


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: Severity
    path: str
    message: str

    def to_dict(self) -> dict:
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


@dataclass(frozen=True)
class PolicyConfig:
    protected_paths: tuple[str, ...] = (
        ".git/*", ".github/*", "orchestrator/*", "agents/*", ".env*", "*.pem", "*.key",
    )
    approval_paths: tuple[str, ...] = (
        "pyproject.toml", "requirements*.txt", "Dockerfile", "render.yaml", "shortener/config.py",
    )
    max_files: int = 25
    max_changed_lines: int = 1500
    local_packages: frozenset[str] = frozenset({"shortener", "tests"})
    dependency_allowlist: frozenset[str] = frozenset(
        {"fastapi", "starlette", "pydantic", "sqlalchemy", "uvicorn", "pytest", "httpx"}
    )
    extra: dict = field(default_factory=dict)


class PolicyEngine:
    def __init__(self, config: PolicyConfig | None = None) -> None:
        self.config = config or PolicyConfig()
        self._stdlib = frozenset(sys.stdlib_module_names)

    def check_changes(
        self, changes: list[FileChange], allowed_paths: tuple[str, ...] = ()
    ) -> list[Finding]:
        findings: list[Finding] = []
        total_lines = 0
        for ch in changes:
            try:
                safe_relpath(ch.path)
            except UnsafePathError as exc:
                findings.append(Finding("path-safety", Severity.BLOCK, ch.path, str(exc)))
                continue
            if any(fnmatch(ch.path, pat) for pat in self.config.protected_paths):
                findings.append(Finding("protected-path", Severity.BLOCK, ch.path,
                                        "agents may not modify this path"))
            if allowed_paths and not any(ch.path.startswith(p) for p in allowed_paths):
                findings.append(Finding("out-of-scope", Severity.BLOCK, ch.path,
                                        f"stage may only change {', '.join(allowed_paths)}"))
            if any(fnmatch(ch.path, pat) for pat in self.config.approval_paths):
                findings.append(Finding("change-control", Severity.REQUIRE_APPROVAL, ch.path,
                                        "deployment/config file changed"))
            if ch.action == "delete":
                if ch.path.startswith("tests/"):
                    findings.append(Finding("test-deletion", Severity.REQUIRE_APPROVAL, ch.path,
                                            "deleting tests reduces coverage"))
                continue
            total_lines += ch.content.count("\n") + 1
            findings.extend(self.scan_content(ch.path, ch.content))

        if len(changes) > self.config.max_files:
            findings.append(Finding("change-size", Severity.REQUIRE_APPROVAL, "*",
                                    f"{len(changes)} files exceeds {self.config.max_files}"))
        if total_lines > self.config.max_changed_lines:
            findings.append(Finding("change-size", Severity.REQUIRE_APPROVAL, "*",
                                    f"{total_lines} lines exceeds {self.config.max_changed_lines}"))
        return findings

    def scan_content(self, path: str, content: str) -> list[Finding]:
        findings: list[Finding] = []
        for rule, pattern in SECRET_PATTERNS.items():
            if pattern.search(content):
                findings.append(Finding(f"secret:{rule}", Severity.BLOCK, path,
                                        "possible credential in source"))
        if path.endswith(".py"):
            is_test = path.startswith("tests/")
            for rule, pattern in DANGEROUS_CODE.items():
                if pattern.search(content):
                    sev = Severity.WARN if is_test else Severity.BLOCK
                    findings.append(Finding(f"code:{rule}", sev, path, "dangerous construct"))
            findings.extend(self._check_imports(path, content))
        return findings

    def _check_imports(self, path: str, content: str) -> list[Finding]:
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
        allowed = self._stdlib | self.config.local_packages | self.config.dependency_allowlist
        return [
            Finding("dependency-allowlist", Severity.BLOCK, path,
                    f"import of non-allowlisted package {name!r}")
            for name in sorted(roots - allowed)
        ]


def summarise(findings: list[Finding]) -> str:
    return "\n".join(f"[{f.severity}] {f.rule} {f.path}: {f.message}" for f in findings)
