"""Repository view for the dashboard: what is ready to merge, branch status, docs and architecture.

Everything is derived from git (and, when the GitHub CLI is available and signed in, pull request
and CI state). Nothing is stored and nothing can be changed from here: it is a read-only report.
If `gh` is missing the page still works and says so, rather than guessing at CI status.

    python -m dashboard.repo --out repo-status.html      # standalone page for slides or sharing
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from orchestrator.procflags import NO_WINDOW

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
TEST_PLAN = ROOT / "test-plan.md"
EVALUATION_REPORT = DOCS / "EVALUATION_REPORT.md"
EVAL_RESULTS = DOCS / "eval-results"
MAIN = "main"

CSS = """
.repo h2{display:flex;align-items:center;gap:.5rem;margin:2rem 0 .8rem}
.repo h2::before{content:"";width:6px;height:1.2em;border-radius:3px;
background:linear-gradient(var(--brand),var(--brand2))}
.pill{display:inline-block;padding:.15rem .65rem;border-radius:999px;font-size:.75rem;
font-weight:700;letter-spacing:.2px}
.pill.ready{background:var(--ok);color:#fff}.pill.merged{background:var(--merged);color:#fff}
.pill.blocked{background:var(--bad);color:#fff}.pill.wait{background:var(--wait);color:#fff}
.pill.info{background:#e0f2fe;color:#075985}
.hero{display:flex;align-items:center;gap:.8rem;flex-wrap:wrap}.hero h1{margin:0}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:1rem}
.card{background:var(--card);border-radius:10px;padding:.9rem 1.1rem;border-left:5px solid #cbd5e1;
box-shadow:0 1px 3px rgba(30,36,51,.08);transition:transform .12s,box-shadow .12s}
.card:hover{transform:translateY(-2px);box-shadow:0 6px 16px rgba(30,36,51,.12)}
.card.ready{border-left-color:var(--ok)}.card.merged{border-left-color:var(--merged)}
.card.blocked{border-left-color:var(--bad)}.card.wait{border-left-color:var(--wait)}
.card.info{border-left-color:var(--brand2)}.card.doc{border-left-color:var(--brand)}
.card h3{margin:.4rem 0;font-size:1rem}.card p{margin:.3rem 0;font-size:.88rem}
.checks span{margin-right:.5rem;white-space:nowrap;font-size:.8rem;font-weight:600}
.note{background:#fffbeb;border:1px solid #fde68a;padding:.5rem .8rem;border-radius:8px;
font-size:.85rem}
.diagram{background:var(--card);border-radius:10px;padding:.8rem;margin:1rem 0;overflow:auto;
box-shadow:0 1px 3px rgba(30,36,51,.08)}
"""


# ----------------------------------------------------------------------------- data collection


def _run(args: list[str], timeout: int = 20) -> tuple[int, str]:
    """Run a command in the repo; never raise (a missing tool is a normal, reportable state).

    Args:
        args: The argv list; no shell is involved.
        timeout: Seconds before the command is abandoned.

    Returns:
        The exit code and stripped stdout. A missing executable or a timeout gives (127, "").
    """
    try:
        p = subprocess.run(args,  # noqa: S603 - fixed argv, no shell, never user input
                            cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        return p.returncode, p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def _git(*args: str) -> tuple[int, str]:
    """Run a git command in the repo.

    Args:
        *args: Arguments after `git`.

    Returns:
        The exit code and stripped stdout, as from `_run`.
    """
    return _run(["git", *args])


@dataclass
class PullRequest:
    """A GitHub pull request as reported by the `gh` CLI.

    Attributes:
        number: PR number.
        state: OPEN, MERGED or CLOSED.
        url: Web address of the PR.
        title: PR title.
        draft: True if it is a draft.
        review: Review decision, or "" if none.
        checks: (name, status) pairs where status is "pass", "fail" or "pending".
    """
    number: int
    state: str  # OPEN | MERGED | CLOSED
    url: str
    title: str
    draft: bool
    review: str
    checks: list[tuple[str, str]]  # (name, "pass" | "fail" | "pending")


@dataclass
class Branch:
    """A branch with its merge-readiness facts and verdict.

    Attributes:
        name: Branch name.
        sha: Short hash of the tip commit shown.
        subject: Subject of the tip commit.
        author: Author of the tip commit.
        date: Date of the tip commit.
        ahead: Commits on the branch not on the base.
        behind: Commits on the base not on the branch.
        conflicts: True or False from a trial merge; None if it could not be determined.
        is_current: True if checked out.
        on_remote: True if it exists on origin.
        pr: The branch's pull request, if any.
        verdict: Headline verdict set by `_judge`.
        verdict_class: Style class for the verdict.
        reasons: Reasons behind the verdict, most important first.
    """
    name: str
    sha: str
    subject: str
    author: str
    date: str
    ahead: int
    behind: int
    conflicts: bool | None
    is_current: bool
    on_remote: bool
    pr: PullRequest | None = None
    verdict: str = ""
    verdict_class: str = ""
    reasons: list[str] = field(default_factory=list)


@dataclass
class RepoStatus:
    """Snapshot of the repository for the status page.

    Attributes:
        base: Ref the branches are compared against.
        branches: Branch facts and verdicts, sorted for display.
        dirty_files: Number of uncommitted files.
        gh_note: Explanation shown when GitHub data is unavailable, else "".
        generated: Generation timestamp text.
        tests: Number of test functions found under tests/.
        commits: Number of commits reachable from HEAD.
        repo_url: Web address of the GitHub repository, or "" if origin is not on GitHub.
        open_prs: Number of open pull requests on GitHub, or None when GitHub is unavailable.
        merged_prs: Number of merged pull requests on GitHub, or None when unavailable.
    """
    base: str
    branches: list[Branch]
    dirty_files: int
    gh_note: str
    generated: str
    tests: int
    commits: int
    repo_url: str = ""
    open_prs: int | None = None
    merged_prs: int | None = None


def _repo_url() -> str:
    """Work out the GitHub web address of the repository from the `origin` remote.

    Returns:
        For example `https://github.com/owner/repo`, or "" when there is no GitHub origin.
    """
    code, remote = _git("remote", "get-url", "origin")
    m = re.match(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                 r"([^/]+/[^/]+?)(?:\.git)?/?$", remote) if code == 0 else None
    return f"https://github.com/{m.group(1)}" if m else ""


def _pull_requests() -> tuple[dict[str, PullRequest], str, dict[str, int]]:
    """Fetch recent pull requests with their CI state through the GitHub CLI.

    Calls `gh pr list` (which contacts GitHub).

    Returns:
        A mapping from head branch name to its newest PR, a note that is non-empty when
        `gh` is unavailable or not signed in, and the number of PRs per state (OPEN, MERGED,
        CLOSED) across every PR fetched, whatever branch it came from.
    """
    code, out = _run(["gh", "pr", "list", "--state", "all", "--limit", "1000", "--json",
                      "number,state,url,title,isDraft,reviewDecision,headRefName,statusCheckRollup"],
                     timeout=30)
    if code != 0:
        return ({}, "GitHub CLI unavailable or not signed in: showing git-only status "
                    "(no CI data).", {})
    prs: dict[str, PullRequest] = {}
    counts: dict[str, int] = {}
    for d in json.loads(out or "[]"):
        counts[d["state"]] = counts.get(d["state"], 0) + 1
        checks = []
        for c in d.get("statusCheckRollup") or []:
            concl = (c.get("conclusion") or c.get("state") or "").upper()
            status = "pass" if concl in {"SUCCESS", "NEUTRAL", "SKIPPED"} else (
                "pending" if c.get("status", "COMPLETED") != "COMPLETED" or concl in {"", "PENDING"}
                else "fail")
            checks.append((c.get("name") or c.get("context") or "check", status))
        # Newest PR per branch wins (the list is newest first).
        prs.setdefault(d["headRefName"], PullRequest(
            d["number"], d["state"], d["url"], d["title"], bool(d.get("isDraft")),
            d.get("reviewDecision") or "", checks))
    return prs, "", counts


def _judge(b: Branch) -> None:
    """Turn raw facts into one verdict plus the reasons, most important first.

    Sets `verdict`, `verdict_class` and `reasons` on the branch in place.

    Args:
        b: The branch to judge.
    """
    pr = b.pr
    if pr and pr.state == "MERGED":
        b.verdict, b.verdict_class = "Merged", "merged"
        b.reasons = [f"PR #{pr.number} merged"]
        return
    if b.ahead == 0:
        b.verdict, b.verdict_class = "Nothing to merge", "info"
        b.reasons = ["No commits ahead of " + MAIN]
        return
    blockers, waits = [], []
    if b.conflicts:
        blockers.append("merge conflicts with " + MAIN)
    if pr is None:
        waits.append("no pull request yet")
    else:
        if pr.state == "CLOSED":
            blockers.append("PR closed without merging")
        if pr.draft:
            waits.append("PR is a draft")
        if pr.review == "CHANGES_REQUESTED":
            blockers.append("changes requested")
        elif pr.review == "REVIEW_REQUIRED":
            waits.append("review required")
        failed = [n for n, s in pr.checks if s == "fail"]
        if failed:
            blockers.append("CI failing: " + ", ".join(failed))
        elif any(s == "pending" for _, s in pr.checks):
            waits.append("CI still running")
        elif not pr.checks:
            waits.append("no CI results")
    if b.behind:
        waits.append(f"{b.behind} commit(s) behind {MAIN}")
    if blockers:
        b.verdict, b.verdict_class, b.reasons = "Blocked", "blocked", blockers + waits
    elif waits:
        b.verdict, b.verdict_class, b.reasons = "Not yet", "wait", waits
    else:
        b.verdict, b.verdict_class = "Ready to merge", "ready"
        b.reasons = [f"{len(pr.checks) if pr else 0} checks passing, no conflicts"]


def collect() -> RepoStatus:
    """Gather branch, PR and repository facts into a RepoStatus.

    Runs several read-only git commands and, when available, the GitHub CLI.

    Returns:
        The repository snapshot.

    Raises:
        RuntimeError: The working directory is not a git repository.
    """
    code, _ = _git("rev-parse", "--git-dir")
    if code != 0:
        raise RuntimeError("not a git repository")
    # Compare against the remote main when it exists: that is what a merge would land on.
    remote_main = "origin/" + MAIN
    base = remote_main if _git("rev-parse", "--verify", "-q", remote_main)[0] == 0 else MAIN
    _, current = _git("rev-parse", "--abbrev-ref", "HEAD")
    fmt = "\x1f".join(["%(refname)", "%(objectname:short)", "%(subject)", "%(authorname)",
                       "%(committerdate:short)"])
    _, raw = _git("for-each-ref", f"--format={fmt}", "refs/heads", "refs/remotes/origin")
    refs: dict[str, dict] = {}
    for line in raw.splitlines():
        ref, sha, subject, author, date = line.split("\x1f")
        remote = ref.startswith("refs/remotes/origin/")
        name = ref.removeprefix("refs/remotes/origin/" if remote else "refs/heads/")
        if name in {"HEAD", MAIN}:
            continue
        entry = refs.setdefault(name, {"remote": False})
        # Prefer the local tip for display; fall back to the remote one.
        if not remote or "sha" not in entry:
            entry.update(sha=sha, subject=subject, author=author, date=date, ref=ref)
        entry["remote"] = entry["remote"] or remote
    prs, gh_note, pr_counts = _pull_requests()
    branches = []
    for name, e in refs.items():
        _, counts = _git("rev-list", "--left-right", "--count", f"{base}...{e['ref']}")
        behind, ahead = (int(x) for x in counts.split()) if counts else (0, 0)
        mt_code, _ = _git("merge-tree", "--write-tree", "--no-messages", base, e["ref"])
        b = Branch(name, e["sha"], e["subject"], e["author"], e["date"], ahead, behind,
                   conflicts={0: False, 1: True}.get(mt_code), is_current=name == current,
                   on_remote=e["remote"], pr=prs.get(name))
        _judge(b)
        branches.append(b)
    order = {"ready": 0, "wait": 1, "blocked": 2, "info": 3, "merged": 4}
    branches.sort(key=lambda b: (order[b.verdict_class], b.name))
    _, status = _git("status", "--porcelain")
    _, n_commits = _git("rev-list", "--count", "HEAD")
    tests = sum(len(re.findall(r"^\s*(?:async )?def test_", p.read_text(encoding="utf-8"), re.M))
                for p in (ROOT / "tests").rglob("test_*.py"))
    return RepoStatus(base, branches, len(status.splitlines()), gh_note,
                      datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"), tests,
                      int(n_commits or 0), _repo_url(),
                      pr_counts.get("OPEN", 0) if not gh_note else None,
                      pr_counts.get("MERGED", 0) if not gh_note else None)


# ----------------------------------------------------------------------------- docs


@dataclass
class Doc:
    """A markdown document in the repository.

    Attributes:
        path: Path relative to the repository root, with forward slashes.
        title: First top-level heading, or the file stem.
        summary: First paragraph, trimmed.
        lines: Line count.
        updated: Date of the last commit touching it, or "" if uncommitted.
        status: Value of a "Status:" marker in the text, else "".
    """
    path: str
    title: str
    summary: str
    lines: int
    updated: str
    status: str = ""

    @property
    def slug(self) -> str:
        """Return the URL slug for the document.

        Returns:
            The lower-case file stem with underscores replaced by hyphens.
        """
        return Path(self.path).stem.lower().replace("_", "-")


def _doc_summary(text: str) -> str:
    """Extract the first prose paragraph of a markdown document.

    Args:
        text: Markdown source; the first line (the title) is skipped.

    Returns:
        The paragraph with markdown emphasis and code marks removed, at most 260 characters.
    """
    para: list[str] = []
    in_code = False
    for line in text.splitlines()[1:]:
        if line.startswith("```"):
            in_code = not in_code
            continue
        s = line.strip()
        if in_code or s.startswith(("#", "|", "* **", "---")):
            if para:
                break
            continue
        if not s:
            if para:
                break
            continue
        para.append(s.lstrip("> ").strip())
    return re.sub(r"[*`]", "", " ".join(para))[:260]


_DOCS_CACHE: tuple[tuple[tuple[str, int], ...], list[Doc]] | None = None


def collect_docs() -> list[Doc]:
    """List the README, the test plan and every markdown file under docs/ and docs/adr/.

    Runs `git log` for each file to find its last update. Results are cached against the
    set of file paths and modification times so repeated page renders avoid re-spawning
    `git log` subprocesses while still reflecting edits immediately.

    Returns:
        The documents, with the README first.
    """
    global _DOCS_CACHE
    paths = [
        p for p in sorted(
            [*DOCS.glob("*.md"), *DOCS.glob("adr/*.md"), ROOT / "README.md", TEST_PLAN],
            key=lambda p: (p.parent != ROOT, p.parent.name != "docs", str(p)),
        )
        if p.exists()
    ]
    fingerprint = tuple((p.relative_to(ROOT).as_posix(), p.stat().st_mtime_ns) for p in paths)
    if _DOCS_CACHE is not None and _DOCS_CACHE[0] == fingerprint:
        return list(_DOCS_CACHE[1])
    docs = []
    for p in paths:
        text = p.read_text(encoding="utf-8")
        title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), p.stem)
        status = m.group(1) if (m := re.search(r"\*\*Status:\*\*\s*(\w+)", text)) else ""
        rel = p.relative_to(ROOT).as_posix()
        _, updated = _git("log", "-1", "--format=%cs", "--", rel)
        docs.append(Doc(rel, title, _doc_summary(text), len(text.splitlines()), updated, status))
    _DOCS_CACHE = (fingerprint, docs)
    return list(docs)


def latest_eval_summary(evals_dir: Path) -> tuple[str, str] | None:
    """Read the summary of the most recent evaluation run.

    Evaluation runs are directories named ``eval-<date>-<time>-<id>``, so the newest one sorts
    last. Links in the summary point at files relative to the run directory, which the
    dashboard does not serve, so they are reduced to their text.

    Args:
        evals_dir: Directory holding the evaluation runs, normally ``.runs/evals``.

    Returns:
        ``(run name, summary markdown)`` for the newest run that has a ``summary.md``, or None
        when there is none.
    """
    if not evals_dir.is_dir():
        return None
    runs = sorted(p.parent for p in evals_dir.glob("*/summary.md"))
    if not runs:
        return None
    latest = runs[-1]
    return latest.name, _strip_relative_links((latest / "summary.md").read_text(encoding="utf-8"))


def _strip_relative_links(text: str) -> str:
    """Reduce markdown links to files the dashboard does not serve to their text.

    Args:
        text: Markdown source.

    Returns:
        The text with every link that is not an http(s) URL replaced by its label.
    """
    return re.sub(r"\[([^\]]*)\]\((?!https?://)[^)]*\)", r"\1", text)


def saved_eval_summaries() -> list[tuple[str, str]]:
    """Read the evaluation summaries that are saved in the repository.

    These are the ``summary.md`` files under ``docs/eval-results/<round>/``, kept so the
    evaluation report's figures can be checked.

    Returns:
        ``(round name, summary markdown)`` pairs in round order, without links. Empty when none
        are saved.
    """
    if not EVAL_RESULTS.is_dir():
        return []
    return [(p.parent.name, _strip_relative_links(p.read_text(encoding="utf-8")))
            for p in sorted(EVAL_RESULTS.glob("*/summary.md"))]


# Sub-menu pages under Architecture: (slug, menu label, section number in ARCHITECTURE.md).
ARCH_PAGES = [("system", "System at a glance", 1), ("workflow", "Workflow graph", 2)]


def architecture_page(slug: str) -> tuple[str, str] | None:
    """Return one architecture sub page, read from docs/ARCHITECTURE.md.

    Args:
        slug: Identifier from ARCH_PAGES.

    Returns:
        (title, markdown) for the page, or None if the slug or its section is not found.
    """
    path = DOCS / "ARCHITECTURE.md"
    for sl, title, num in ARCH_PAGES:
        if sl != slug or not path.exists():
            continue
        for block in re.split(r"(?m)^(?=## )", path.read_text(encoding="utf-8")):
            if block.startswith(f"## {num}."):
                return title, block.split("\n", 1)[1].strip()
    return None


def doc_markdown(slug: str) -> tuple[Doc, str] | None:
    """Return a document and its markdown source.

    Args:
        slug: The document's slug.

    Returns:
        (Doc, markdown), or None if no document has that slug.
    """
    for d in collect_docs():
        if d.slug == slug:
            return d, (ROOT / d.path).read_text(encoding="utf-8")
    return None


# ----------------------------------------------------------------------------- rendering

_CHECK = {"pass": ("✓", "ok"), "fail": ("✗", "bad"), "pending": ("…", "wait")}


def _e(x: object) -> str:
    """Escape a value for safe inclusion in HTML.

    Args:
        x: Any value; it is converted with `str`.

    Returns:
        The escaped text.
    """
    return html.escape(str(x))


def _tile(value: object, label: str, cls: str = "", href: str = "") -> str:
    """Render one KPI tile.

    Args:
        value: The figure to show.
        label: Caption under the figure.
        cls: Colour class suffix.
        href: Where the tile links to; the tile is not a link when empty.

    Returns:
        HTML for the tile.
    """
    inner = f"<b>{_e(value)}</b><span class='muted'>{_e(label)}</span>"
    if href:
        return (f"<a class='kpi k-{cls}' href='{_e(href)}' target='_blank' rel='noopener' "
                f"style='text-decoration:none;color:inherit'>{inner}</a>")
    return f"<div class='kpi k-{cls}'>{inner}</div>"


def _status_pill(status: str) -> str:
    """Render a document status as a pill, with a leading separator.

    Args:
        status: Status text; may be empty.

    Returns:
        HTML for the pill, or "" when there is no status.
    """
    return f" · <span class='pill info'>{_e(status)}</span>" if status else ""


def _branch_card(b: Branch) -> str:
    """Render one branch as a card showing its verdict, PR, checks and reasons.

    Args:
        b: The branch to render.

    Returns:
        HTML for the card.
    """
    pr = b.pr
    pr_html = (f"<a href='{_e(pr.url)}'>PR #{pr.number}</a> · {_e(pr.state.lower())}"
               if pr else "<span class='muted'>no PR</span>")
    checks = "".join(
        f"<span class='{_CHECK[s][1]}'>{_CHECK[s][0]} {_e(n)}</span>"
        for n, s in (pr.checks if pr else []))
    conflict = {True: "<span class='bad'>conflicts</span>",
                False: "<span class='ok'>clean merge</span>",
                None: "<span class='muted'>merge unknown</span>"}[b.conflicts]
    current = "<span class='pill info'>checked out</span>" if b.is_current else ""
    return (
        f"<div class='card {b.verdict_class}'>"
        f"<span class='pill {b.verdict_class}'>{_e(b.verdict)}</span> "
        f"{current}"
        f"<h3>{_e(b.name)}</h3><p class='muted'>{_e(b.subject)}<br>"
        f"{_e(b.author)} · {_e(b.date)} · <code>{_e(b.sha)}</code></p>"
        f"<p>{pr_html} · {conflict} · <b>{b.ahead}</b> ahead / <b>{b.behind}</b> behind</p>"
        f"<p class='checks'>{checks}</p>"
        f"<p class='muted'>{_e('; '.join(b.reasons))}</p></div>")


def render(status: RepoStatus | None = None) -> str:
    """Render the repository status body.

    The caller wraps it in the shared page chrome.

    Args:
        status: A precomputed snapshot; collected now when omitted.

    Returns:
        HTML for the status view.
    """
    s = status or collect()
    docs = collect_docs()
    ready = [b for b in s.branches if b.verdict_class == "ready"]
    blocked = [b for b in s.branches if b.verdict_class == "blocked"]
    merged = [b for b in s.branches if b.verdict_class == "merged"]
    gh = s.repo_url
    # Counts come from GitHub itself so they match its Pull requests page; the branch-derived
    # figure is only a fallback when GitHub data is unavailable.
    open_prs = s.open_prs if s.open_prs is not None else sum(
        1 for b in s.branches if b.pr and b.pr.state == "OPEN")
    merged_prs = s.merged_prs if s.merged_prs is not None else len(merged)
    tiles = "".join([
        _tile(len(ready), "ready to merge", "ok"),
        _tile(len(blocked), "blocked", "bad"),
        _tile(open_prs, "open PRs", "info", f"{gh}/pulls?q=is%3Apr+is%3Aopen" if gh else ""),
        _tile(merged_prs, "merged PRs", "merged",
              f"{gh}/pulls?q=is%3Apr+is%3Amerged" if gh else ""),
        _tile(s.commits, "commits", "info", f"{gh}/commits" if gh else ""),
        _tile(s.tests, "tests", "ok"),
        _tile(len(docs), "documents", "info"),
        _tile(s.dirty_files, "uncommitted files", "wait" if s.dirty_files else "ok"),
    ])
    headline = (f"<span class='pill ready'>{len(ready)} ready to merge</span>" if ready else
                "<span class='pill info'>nothing waiting to merge</span>")
    cards = "".join(_branch_card(b) for b in s.branches) or "<p class='muted'>No branches yet.</p>"
    note = f"<p class='note'>{_e(s.gh_note)}</p>" if s.gh_note else ""
    return (
        f"<style>{CSS}</style><div class='repo'>"
        f"<div class='hero'><h1>Repository status</h1>{headline}</div>"
        f"<p class='muted'>Compared against <code>{_e(s.base)}</code> · "
        f"generated {_e(s.generated)}</p>"
        f"{note}<div class='kpis'>{tiles}</div>"
        f"<h2>Branches and merge readiness</h2><div class='cards'>{cards}</div>"
        "</div>")


def render_docs_index() -> str:
    """Render the index of repository documents as cards.

    Returns:
        HTML for the documentation index.
    """
    cards = "".join(
        f"<a class='card doc' href='/docs/{_e(d.slug)}'><h3>{_e(d.title)}</h3>"
        f"<p class='muted'><code>{_e(d.path)}</code></p><p>{_e(d.summary)}</p>"
        f"<p class='muted'>{d.lines} lines · updated {_e(d.updated or 'uncommitted')}"
        f"{_status_pill(d.status)}</p></a>"
        for d in collect_docs())
    return (f"<style>{CSS}</style><div class='repo'><h1>Documentation</h1>"
            f"<p class='muted'>Everything under <code>docs/</code> plus the README, "
            f"rendered from the repository.</p><div class='cards'>{cards}</div></div>")


def main(argv: list[str] | None = None) -> int:
    """Write the repository status page to a standalone HTML file.

    Args:
        argv: Command-line arguments; `sys.argv[1:]` when None. Supports `--out` and `--fetch`
            (run `git fetch --prune` first, which uses the network).

    Returns:
        Process exit code, 0 on success.
    """
    ap = argparse.ArgumentParser(description="Write the repository status page as one HTML file")
    ap.add_argument("--out", default="repo-status.html")
    ap.add_argument("--fetch", action="store_true", help="git fetch --prune first")
    args = ap.parse_args(argv)
    if args.fetch:
        _git("fetch", "--prune")
    from dashboard.app import _page  # lazy: app imports this module

    Path(args.out).write_text(_page("Repository status", render(), "repo").body.decode("utf-8"),
                              encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
