"""Read-only dashboard: runs, stage graph, reliability metrics, audit trail.

    uvicorn dashboard.app:app --port 8011

There is deliberately no write path (no approve or run buttons). Approvals stay in the CLI, where
the approver's identity is explicit. That makes the dashboard safe to host publicly with data from
finished runs.

One exception to "read-only": on start-up the dashboard also starts the URL shortener (unless one
is already running) so the Shortener page can embed it. That makes the shortener's create-link
form reachable wherever the dashboard is. For a public deployment set
`DASHBOARD_START_SHORTENER=0`. See `dashboard/shortener.py`.
"""

from __future__ import annotations

import html
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from dashboard import repo, shortener
from orchestrator.audit import read_entries, verify
from orchestrator.graph import Graph, Stage
from orchestrator.metrics import aggregate, run_metrics
from orchestrator.runtime import runs_root
from orchestrator.state import StateStore


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Start the URL shortener with the dashboard and stop it again if the dashboard started it.

    Yields:
        Nothing; control returns to FastAPI while the dashboard serves requests.
    """
    proc = shortener.start_if_needed()
    yield
    shortener.stop(proc)


app = FastAPI(title="Orchestrator dashboard", docs_url=None, redoc_url=None, lifespan=lifespan)

STYLE = """
:root{--ink:#1e2433;--muted:#6b7385;--line:#e3e7f0;--bg:#f4f6fb;--card:#fff;
--brand:#4f46e5;--brand2:#0ea5e9;--ok:#16a34a;--bad:#dc2626;--wait:#d97706;--merged:#7c3aed}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:var(--ink);
background:var(--bg)}
main{max-width:1150px;margin:0 auto;padding:1.5rem 1.2rem 3rem}
a{color:var(--brand);text-decoration:none}a:hover{text-decoration:underline}
.banner{background:linear-gradient(120deg,#312e81 0%,#4f46e5 45%,#0ea5e9 100%);color:#fff;
box-shadow:0 4px 18px rgba(49,46,129,.25)}
.banner .in{max-width:1150px;margin:0 auto;padding:1.3rem 1.2rem 0}
.banner h1{margin:0;font-size:1.55rem;letter-spacing:.2px}
.banner p{margin:.2rem 0 1rem;opacity:.85;font-size:.9rem}
.nav{display:flex;gap:.3rem;flex-wrap:wrap}
.nav a{color:#fff;opacity:.8;padding:.55rem 1rem;border-radius:8px 8px 0 0;font-weight:600;
font-size:.92rem}
.nav a:hover{opacity:1;background:rgba(255,255,255,.14);text-decoration:none}
.nav a.on{opacity:1;background:var(--bg);color:var(--brand)}
.nav .item{position:relative}
.nav .sub{display:none;position:absolute;left:0;top:100%;z-index:10;min-width:230px;
background:#fff;border-radius:0 8px 8px 8px;box-shadow:0 10px 24px rgba(30,36,51,.22);
padding:.3rem;flex-direction:column}
.nav .item:hover .sub,.nav .item:focus-within .sub{display:flex}
.nav .sub a{color:var(--ink);opacity:1;border-radius:6px;padding:.45rem .7rem;font-weight:500}
.nav .sub a:hover{background:#eef0fb;color:var(--brand)}
.nav .sub a.on{background:#eef0fb;color:var(--brand);font-weight:700}
.caret{font-size:.7em;margin-left:.3rem}
.md{background:var(--card);border-radius:10px;padding:1rem 1.6rem;line-height:1.6;
box-shadow:0 1px 3px rgba(30,36,51,.08);overflow:auto}
.md table{box-shadow:none}.md pre.mermaid{border:0;text-align:center}
.md h1{border-bottom:2px solid var(--line);padding-bottom:.3rem}
.md blockquote{border-left:4px solid var(--brand2);margin:1rem 0;padding:.1rem 1rem;
background:#f0f9ff;border-radius:0 8px 8px 0}
a.card{display:block;color:inherit;text-decoration:none}
h1,h2,h3{line-height:1.25}h2{margin-top:2rem}
table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.9rem;background:var(--card);
border-radius:10px;overflow:hidden;box-shadow:0 1px 3px rgba(30,36,51,.08)}
td,th{border-bottom:1px solid var(--line);padding:.5rem .7rem;text-align:left;vertical-align:top}
th{background:#eef0fb;color:#3730a3;font-size:.8rem;text-transform:uppercase;letter-spacing:.4px}
tr:hover td{background:#f8f9ff}
code,pre{font-size:.8rem}pre{background:#fff;border:1px solid var(--line);border-radius:10px;
padding:1rem;overflow:auto}
.ok{color:var(--ok)}.bad{color:var(--bad)}.wait{color:var(--wait)}.muted{color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:.8rem;
margin:1rem 0}
.kpi{background:var(--card);border-radius:10px;padding:.8rem 1rem;border-top:4px solid var(--brand);
box-shadow:0 1px 3px rgba(30,36,51,.08)}
.kpi b{display:block;font-size:1.6rem}.kpi span{font-size:.78rem}
.kpi.k-ok{border-top-color:var(--ok)}.kpi.k-bad{border-top-color:var(--bad)}
.kpi.k-wait{border-top-color:var(--wait)}.kpi.k-merged{border-top-color:var(--merged)}
.kpi.k-info{border-top-color:var(--brand2)}
"""

def _menu() -> list[tuple[str, str, str, list[tuple[str, str, str]]]]:
    """Build the banner navigation.

    Collects the documentation list from the repository on every call.

    Returns:
        Tuples of (key, label, path, sub-items). Sub-items drop down on hover/focus and are
        (key, label, path) tuples.
    """
    arch = [(f"arch/{sl}", label, f"/architecture/{sl}") for sl, label, _ in repo.ARCH_PAGES]
    docs = [("docs/", "All documents", "/docs")] + [
        (f"docs/{d.slug}", d.title, f"/docs/{d.slug}") for d in repo.collect_docs()]
    return [("shortener", "Shortener", "/", []),
            ("runs", "Runs", "/runs", []),
            ("repo", "Repository status", "/repo", []),
            ("test-plan", "Test plan", "/test-plan", []),
            ("evaluation", "Evaluation", "/evaluation", []),
            ("arch", "Architecture", arch[0][2], arch),
            ("docs", "Documentation", "/docs", docs)]


def _markdown(md: str) -> str:
    """Wrap markdown in an article that the browser renders.

    Rendered in the browser: marked and mermaid load from a CDN, as the diagrams already did.

    Args:
        md: Markdown source. A closing script tag inside it is escaped.

    Returns:
        HTML for the article element.
    """
    raw = md.replace("</script", "<\\/script")
    return f"<article class='md'><script type='text/markdown'>{raw}</script></article>"


def _page(title: str, body: str, active: str = "runs") -> HTMLResponse:
    """Wrap a body in the shared page chrome (banner, navigation, styles, scripts).

    Args:
        title: Document title, escaped.
        body: Trusted HTML for the main area.
        active: Navigation key to highlight.

    Returns:
        The complete HTML response.
    """
    items = ""
    for key, label, path, subs in _menu():
        on = active == key or active.startswith(key + "/")
        caret = "<span class='caret'>▾</span>" if subs else ""
        sub_html = "".join(
            f"<a href='{_p}'{' class=on' if active == k else ''}>{html.escape(lbl)}</a>"
            for k, lbl, _p in subs)
        sub_html = f"<div class='sub'>{sub_html}</div>" if subs else ""
        items += (f"<div class='item'><a href='{path}'{' class=on' if on else ''}>"
                  f"{label}{caret}</a>{sub_html}</div>")
    script = (
        "import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';"
        "mermaid.initialize({startOnLoad:false,theme:'base',themeVariables:{primaryColor:"
        "'#e0e7ff',primaryBorderColor:'#4f46e5',lineColor:'#6366f1'}});"
        "const md=document.querySelectorAll('script[type=\"text/markdown\"]');"
        "if(md.length){const [{marked},{default:DOMPurify}]=await Promise.all(["
        "import('https://cdn.jsdelivr.net/npm/marked@12/lib/marked.esm.js'),"
        "import('https://cdn.jsdelivr.net/npm/dompurify@3/dist/purify.es.mjs')]);"
        "md.forEach(s=>{const a=s.parentElement;"
        "a.innerHTML=DOMPurify.sanitize(marked.parse(s.textContent));"
        "a.querySelectorAll('pre>code.language-mermaid').forEach(c=>{"
        "const p=c.parentElement;p.className='mermaid';p.textContent=c.textContent;});});}"
        "await mermaid.run({querySelector:'.mermaid'});")
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<style>{STYLE}</style><script type='module'>{script}</script></head><body>"
        "<header class='banner'><div class='in'><h1>Agentic SDLC Orchestrator</h1>"
        f"<p>Shortener, runs, reliability, merge readiness and architecture</p>"
        f"<nav class='nav'>{items}</nav>"
        f"</div></header><main>{body}</main></body></html>"
    )


def _kpis(metrics: dict, keys: list[str]) -> str:
    """Render a row of KPI tiles.

    Args:
        metrics: Metric values by name.
        keys: Names of the metrics to show, in order; missing ones show "None".

    Returns:
        HTML for the tile grid.
    """
    return "<div class='kpis'>" + "".join(
        f"<div class='kpi'><b>{html.escape(str(metrics.get(k)))}</b>"
        f"<span class='muted'>{k}</span></div>" for k in keys) + "</div>"


@app.get("/runs", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """Show the run list with aggregate reliability metrics.

    Reads the state database and run directories; changes nothing.

    Returns:
        The runs page.
    """
    with StateStore(runs_root() / "orchestrator.db") as state:
        runs = state.list_runs()
    agg = aggregate(runs_root())
    rows = "".join(
        f"<tr><td><a href='/runs/{html.escape(r.run_id)}'>{html.escape(r.run_id)}</a></td>"
        f"<td>{html.escape(r.scenario)}</td><td>{r.status}</td>"
        f"<td>{html.escape(r.created_at[:19])}</td></tr>"
        for r in runs)
    body = ("<h1>Orchestrator runs</h1>"
            + _kpis(agg, ["runs", "run_success_rate", "total_retries", "total_rollbacks",
                          "total_fallbacks", "mean_mttr_seconds", "mean_active_latency_seconds"])
            + f"<table><tr><th>Run</th><th>Scenario</th><th>Status</th><th>Started</th></tr>"
              f"{rows}</table>")
    return _page("Runs", body)


@app.get("/repo", response_class=HTMLResponse)
def repo_status() -> HTMLResponse:
    """Show what is ready to merge, branch status, documentation and architecture.

    Returns:
        The repository status page.
    """
    return _page("Repository status", repo.render(), active="repo")


@app.get("/", response_class=HTMLResponse)
@app.get("/shortener", response_class=HTMLResponse)
def shortener_page(request: Request) -> HTMLResponse:
    """Embed the URL shortener's own page, or explain why it is not available.

    This is the dashboard's home page, so it is the first thing that opens. `/shortener` shows
    the same page.

    The frame points at the shortener's port on the host name the browser used to reach the
    dashboard, so it also works when the dashboard is opened by another name than `localhost`.

    Args:
        request: The incoming request, read for the host name.

    Returns:
        The page with the embedded shortener, or a notice when it does not answer.
    """
    url = f"{request.url.scheme}://{request.url.hostname}:{shortener.port()}/"
    if shortener.is_up():
        body = (f"<p class='muted'>The URL shortener, running on port {shortener.port()}. "
                f"<a href='{html.escape(url)}' target='_blank' rel='noopener'>Open in its own "
                "tab</a>.</p>"
                f"<iframe src='{html.escape(url)}' title='URL shortener' style='width:100%;"
                "height:70vh;border:1px solid var(--line);border-radius:10px;background:#fff'>"
                "</iframe>")
    else:
        body = (f"<div class='md'><p class='bad'>The URL shortener is not answering on port "
                f"{shortener.port()}.</p><p>Reload in a few seconds if the dashboard has just "
                "started. Otherwise start it with <code>scripts/run_shortener.sh</code>, or "
                "check <code>.runs/shortener.log</code>.</p></div>")
    return _page("Shortener", body, active="shortener")


@app.get("/test-plan", response_class=HTMLResponse)
def test_plan() -> HTMLResponse:
    """Show the test plan from test-plan.md and the result of the latest evaluation run.

    Returns:
        The test plan page. When test-plan.md is missing the page says so; when no evaluation
        has run yet it says how to start one.
    """
    if repo.TEST_PLAN.exists():
        plan = _markdown(repo.TEST_PLAN.read_text(encoding="utf-8"))
    else:
        plan = "<p class='muted'>test-plan.md is missing from the repository root.</p>"
    latest = repo.latest_eval_summary(runs_root() / "evals")
    if latest:
        name, summary = latest
        result = (f"<p class='muted'>From <code>.runs/evals/{html.escape(name)}/summary.md"
                  f"</code>.</p>{_markdown(summary)}")
    else:
        result = ("<p class='muted'>No evaluation has run yet. Run <code>python -m evals</code> "
                  "and reload this page.</p>")
    body = (f"<div class='md'><p class='muted'>From <code>test-plan.md</code> in the repository "
            f"root. The latest evaluation result is at the end of the page.</p></div>{plan}"
            f"<h2>Latest evaluation run</h2>{result}")
    return _page("Test plan", body, active="test-plan")


@app.get("/evaluation", response_class=HTMLResponse)
def evaluation() -> HTMLResponse:
    """Show the live model evaluation report and the summaries saved with it.

    Returns:
        The evaluation page. Parts that are missing from the repository are reported as such.
    """
    if repo.EVALUATION_REPORT.exists():
        report = _markdown(repo.EVALUATION_REPORT.read_text(encoding="utf-8"))
    else:
        report = ("<p class='muted'>docs/EVALUATION_REPORT.md is missing from the "
                  "repository.</p>")
    saved = "".join(
        f"<h3>{html.escape(name)}</h3>{_markdown(text)}"
        for name, text in repo.saved_eval_summaries())
    body = ("<div class='md'><p class='muted'>From <code>docs/EVALUATION_REPORT.md</code>. The "
            "summaries saved with it are at the end of the page.</p></div>"
            f"{report}<h2>Saved results</h2>"
            + (saved or "<p class='muted'>No results are saved in docs/eval-results/.</p>"))
    return _page("Evaluation", body, active="evaluation")


@app.get("/architecture", response_class=HTMLResponse)
def architecture_home() -> RedirectResponse:
    """Redirect to the first architecture sub page.

    Returns:
        A redirect response.
    """
    return RedirectResponse(f"/architecture/{repo.ARCH_PAGES[0][0]}")


@app.get("/architecture/{slug}", response_class=HTMLResponse)
def architecture(slug: str) -> HTMLResponse:
    """Show one architecture sub page taken from docs/ARCHITECTURE.md.

    Args:
        slug: Identifier of the architecture page.

    Returns:
        The rendered page.

    Raises:
        HTTPException: 404 when the slug is unknown.
    """
    page = repo.architecture_page(slug)
    if page is None:
        raise HTTPException(404, "unknown architecture page")
    title, md = page
    body = (f"<style>{repo.CSS}</style><div class='repo'><h1>{html.escape(title)}</h1>"
            f"<p class='muted'>From <code>docs/ARCHITECTURE.md</code>. "
            f"<a href='/docs/architecture'>Read the full document</a></p></div>{_markdown(md)}")
    return _page(title, body, active=f"arch/{slug}")


@app.get("/docs", response_class=HTMLResponse)
def docs_index() -> HTMLResponse:
    """Show the index of repository documents.

    Returns:
        The documentation index page.
    """
    return _page("Documentation", repo.render_docs_index(), active="docs/")


@app.get("/docs/{slug}", response_class=HTMLResponse)
def doc_page(slug: str) -> HTMLResponse:
    """Show one repository document rendered from markdown.

    Args:
        slug: Identifier of the document.

    Returns:
        The rendered page.

    Raises:
        HTTPException: 404 when the slug is unknown.
    """
    found = repo.doc_markdown(slug)
    if found is None:
        raise HTTPException(404, "unknown document")
    doc, md = found
    return _page(doc.title, f"<p class='muted'><code>{html.escape(doc.path)}</code> · updated "
                 f"{html.escape(doc.updated or 'uncommitted')}</p>{_markdown(md)}",
                 active=f"docs/{slug}")


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_detail(run_id: str) -> HTMLResponse:
    """Show one run: workflow graph, stage table, release report and audit trail.

    Reads the state database and the run's audit log, and verifies the audit hash chain.

    Args:
        run_id: Identifier of the run.

    Returns:
        The run detail page.

    Raises:
        HTTPException: 404 when the run is unknown.
    """
    with StateStore(runs_root() / "orchestrator.db") as state:
        try:
            run = state.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(404, "unknown run") from exc
        stages = state.stages(run_id)
        statuses = state.statuses(run_id)
    audit_path = runs_root() / run_id / "audit.jsonl"
    entries = read_entries(audit_path)
    chain = verify(audit_path)
    metrics = run_metrics(entries)
    # The graph persisted with the run: it shows exactly the workflow that executed.
    graph = Graph(Stage.from_dict(d) for d in run.config["graph"].values())

    stage_rows = ""
    for sid in graph.order:
        rec = stages[sid]
        cls = {"succeeded": "ok", "failed": "bad", "awaiting_approval": "wait",
               "awaiting_input": "wait"}.get(rec.status.value, "muted")
        stage_rows += (f"<tr><td>{sid}</td><td class='{cls}'>{rec.status}</td>"
                       f"<td>{rec.attempts}</td><td>{rec.rework_count}</td>"
                       f"<td><code>{(rec.commit_sha or '')[:10]}</code></td>"
                       f"<td>{html.escape((rec.error or '')[:160])}</td></tr>")
    audit_rows = "".join(
        f"<tr><td>{e['seq']}</td><td>{e['ts'][11:19]}</td><td>{html.escape(e['actor'])}</td>"
        f"<td>{e['event']}</td><td>{e['stage'] or ''}</td>"
        f"<td><code>{html.escape(json.dumps(e['data'], default=str)[:220])}</code></td></tr>"
        for e in entries)
    report_stage = stages.get("release_report")
    report = ((report_stage.output if report_stage else None) or {}).get("markdown", "")
    body = (
        f"<h1>{html.escape(run_id)} <small class='muted'>{run.status}</small></h1>"
        f"<p>{html.escape(run.requirement)}</p>"
        + _kpis(metrics, ["first_pass_success_rate", "retries", "rollbacks", "fallbacks",
                          "reworks", "replanned_stages", "mttr_seconds", "active_latency_seconds"])
        + f"<h2>Workflow</h2><pre class='mermaid'>{graph.to_mermaid(statuses)}</pre>"
        + "<h2>Stages</h2><table><tr><th>Stage</th><th>Status</th><th>Attempts</th>"
          f"<th>Reworks</th><th>Commit</th><th>Error</th></tr>{stage_rows}</table>"
        + (f"<h2>Release report</h2><pre>{html.escape(report)}</pre>" if report else "")
        + f"<h2>Audit trail <small class='{'ok' if chain.ok else 'bad'}'>"
          f"chain {'valid' if chain.ok else 'BROKEN'} ({chain.entries} entries)</small></h2>"
        + "<table><tr><th>#</th><th>Time</th><th>Actor</th><th>Event</th><th>Stage</th>"
          f"<th>Data</th></tr>{audit_rows}</table>"
    )
    return _page(run_id, body)
