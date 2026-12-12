"""Built-in stage handlers that involve no AI model: analysis, test runs, scans, merge."""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING, Any

from orchestrator.codebase import build_index
from orchestrator.deploy import LocalDeployer
from orchestrator.policy import PolicyEngine
from orchestrator.procflags import NO_WINDOW
from orchestrator.project import Project
from orchestrator.runners import run_pytest
from orchestrator.types import FileChange, PermanentError, StageResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from orchestrator.engine import Handler, StageContext

    DeployerFactory = Callable[[Path], LocalDeployer]


def make_builtin_handlers(policy: PolicyEngine, project: Project,
                          deployer_factory: DeployerFactory | None = None) -> dict[str, Handler]:
    """Build the stage handlers that need no AI model.

    Args:
        policy: Policy engine the security scan uses.
        project: Target project whose packages are indexed and whose deploy settings apply.
        deployer_factory: Builds the deployer for a run from the directory that holds its
            environments. Defaults to a `LocalDeployer`. Tests pass a fake.

    Returns:
        Mapping of handler name to handler: `codebase_index`, `run_tests`, `security_scan`,
        `docs_template`, `merge`, `deploy_staging` and `deploy_production`.
    """
    make_deployer = deployer_factory or (lambda root: LocalDeployer(root, project.deploy))

    def codebase_index(ctx: StageContext) -> StageResult:
        """Index the project's packages in the workspace.

        Args:
            ctx: Context of the running stage.

        Returns:
            The index plus a summary and a `greenfield` flag.
        """
        files = ctx.workspace.read_files(project.source_paths)
        index = build_index(files, project.packages)
        summary = (f"{len(index['modules'])} modules, {len(index['routes'])} routes, "
                   f"{len(index['models'])} ORM models")
        return StageResult(output={"summary": summary, "greenfield": not index["modules"],
                                   **index}, rationale=summary)

    def run_tests(ctx: StageContext) -> StageResult:
        """Run the workspace test suite in a subprocess.

        Args:
            ctx: Context of the running stage.

        Returns:
            Whether the tests passed, a summary and the tail of the output.
        """
        check = run_pytest(ctx.workspace.root, ctx.run_dir / "pytest.ini")
        return StageResult(
            output={"passed": check.passed, "summary": check.summary,
                    "output_tail": check.output[-3000:]},
            rationale=check.summary,
        )

    def security_scan(ctx: StageContext) -> StageResult:
        """Scan every file changed since the base branch with the policy engine.

        Args:
            ctx: Context of the running stage.

        Returns:
            The findings, the diff statistics and a summary.
        """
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
        """Generate fallback docs deterministically from the design.

        Used when the docs agent fails. Proposes a change notes file under `docs/changes/`.

        Args:
            ctx: Context of the running stage.

        Returns:
            A result proposing the generated markdown file.
        """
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
        """Release the agent branch, either as a local merge or as a GitHub pull request.

        With the `open_pr` option the branch is pushed and `gh pr create` is run. Otherwise it is
        merged into the base branch with a merge commit.

        Args:
            ctx: Context of the running stage.

        Returns:
            The release mode and either the pull request URL or the merge commit.

        Raises:
            PermanentError: A pull request was requested but there is no remote or no `gh`,
                or `gh pr create` fails.
        """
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
                creationflags=NO_WINDOW,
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

    def release(ctx: StageContext, env: str, *, canary: bool) -> StageResult:
        """Deploy the merged revision to one environment.

        Args:
            ctx: Context of the running stage, whose upstream holds the merge commit.
            env: Environment to deploy to.
            canary: Whether to release in canary steps.

        Returns:
            The deployment outcome. A rollback is a normal result here, which the
            `deployment_succeeded` gate turns into a failed stage.
        """
        sha = ctx.upstream["merge"]["merge_commit"]
        deployer = make_deployer(ctx.run_dir.parent / "deployments")
        outcome = deployer.deploy(env, ctx.workspace.root, sha, run_id=ctx.run_id, canary=canary)
        return StageResult(output=outcome.to_dict(), rationale=outcome.to_dict()["summary"])

    def deploy_staging(ctx: StageContext) -> StageResult:
        """Deploy the merged revision to staging and smoke-test it.

        Args:
            ctx: Context of the running stage.

        Returns:
            The deployment outcome.
        """
        return release(ctx, "staging", canary=False)

    def deploy_production(ctx: StageContext) -> StageResult:
        """Release the merged revision to production in canary steps.

        Args:
            ctx: Context of the running stage.

        Returns:
            The deployment outcome.
        """
        return release(ctx, "production", canary=True)

    return {
        "deploy_staging": deploy_staging,
        "deploy_production": deploy_production,
        "codebase_index": codebase_index,
        "run_tests": run_tests,
        "security_scan": security_scan,
        "docs_template": docs_template,
        "merge": merge,
    }
