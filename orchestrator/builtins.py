"""Built-in stage handlers that involve no AI model: analysis, test runs, scans, merge."""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING, Any

from orchestrator.codebase import build_index
from orchestrator.policy import PolicyEngine
from orchestrator.runners import run_pytest
from orchestrator.types import FileChange, PermanentError, StageResult

if TYPE_CHECKING:
    from orchestrator.engine import Handler, StageContext


def make_builtin_handlers(policy: PolicyEngine) -> dict[str, Handler]:
    def codebase_index(ctx: StageContext) -> StageResult:
        files = ctx.workspace.read_files(("shortener/",))
        index = build_index(files)
        summary = (f"{len(index['modules'])} modules, {len(index['routes'])} routes, "
                   f"{len(index['models'])} ORM models")
        return StageResult(output={"summary": summary, "greenfield": not index["modules"],
                                   **index}, rationale=summary)

    def run_tests(ctx: StageContext) -> StageResult:
        check = run_pytest(ctx.workspace.root, ctx.run_dir / "pytest.ini")
        return StageResult(
            output={"passed": check.passed, "summary": check.summary,
                    "output_tail": check.output[-3000:]},
            rationale=check.summary,
        )

    def security_scan(ctx: StageContext) -> StageResult:
        base = ctx.workspace.base_sha()
        changed = ctx.workspace.changed_files(base)
        findings = []
        for path in changed:
            full = ctx.workspace.root / path
            if full.exists():
                findings.extend(policy.scan_content(path, full.read_text(encoding="utf-8")))
        stat = ctx.workspace.diff_stat(base)
        out: dict[str, Any] = {"files_scanned": len(changed), "diffstat": stat,
               "findings": [f.to_dict() for f in findings],
               "summary": f"{len(changed)} changed files scanned, {len(findings)} finding(s)"}
        return StageResult(output=out, rationale=out["summary"])

    def docs_template(ctx: StageContext) -> StageResult:
        """Fallback: deterministic docs generated from the design, used if the docs agent fails."""
        design = ctx.upstream.get("design", {})
        lines = ["# Change notes (generated from design by fallback template)", "",
                 design.get("summary", ""), "", "## API changes"]
        lines += [f"- {c}" for c in design.get("api_changes", [])] or ["- none"]
        lines += ["", "## Schema changes"]
        lines += [f"- {c}" for c in design.get("schema_changes", [])] or ["- none"]
        lines += ["", "## Risks"]
        lines += [f"- {r.get('risk')} -> {r.get('mitigation')}" for r in design.get("risks", [])]
        content = "\n".join(lines) + "\n"
        return StageResult(
            output={"summary": "fallback docs from design"},
            changes=[FileChange(path=f"docs/changes/{ctx.run_id}.md", content=content)],
            rationale="docs agent unavailable; produced deterministic template docs",
        )

    def merge(ctx: StageContext) -> StageResult:
        report = ctx.upstream.get("release_report", {}).get("markdown", "")
        approval = ctx.upstream.get("release_approval", {})
        if ctx.options.get("open_pr"):
            if not ctx.workspace.has_remote():
                raise PermanentError("--open-pr requested but the workspace has no git remote")
            if shutil.which("gh") is None:
                raise PermanentError("--open-pr requested but the GitHub CLI (gh) is not installed")
            ctx.workspace.push_branch()
            body = f"{report}\n\nApproved by: {approval.get('actor')}"
            proc = subprocess.run(
                ["gh", "pr", "create", "--base", ctx.workspace.base_branch, "--head",  # noqa: S607
                 ctx.workspace.branch, "--title", f"[agent] {ctx.scenario}: {ctx.run_id}",
                 "--body", body],
                cwd=ctx.workspace.root, capture_output=True, text=True, check=False,
            )
            if proc.returncode != 0:
                raise PermanentError(f"gh pr create failed: {proc.stderr.strip()}")
            return StageResult(output={"mode": "pull_request", "url": proc.stdout.strip(),
                                       "summary": "PR opened"})
        sha = ctx.workspace.merge_to_base(
            f"Merge {ctx.workspace.branch}: {ctx.scenario}\n\nApproved-by: {approval.get('actor')}"
        )
        return StageResult(output={"mode": "local_merge", "merge_commit": sha,
                                   "into": ctx.workspace.base_branch,
                                   "summary": f"merged into {ctx.workspace.base_branch}"})

    return {
        "codebase_index": codebase_index,
        "run_tests": run_tests,
        "security_scan": security_scan,
        "docs_template": docs_template,
        "merge": merge,
    }
