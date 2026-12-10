"""Read-only dashboard: runs, stage graph, reliability metrics, audit trail.

    uvicorn dashboard.app:app --port 8001

There is deliberately no write path (no approve or run buttons). Approvals stay in the CLI, where
the approver's identity is explicit. That makes the dashboard safe to host publicly with data from
finished runs.
"""

from __future__ import annotations

import html
import json

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from orchestrator.audit import read_entries, verify
from orchestrator.graph import Graph, Stage
from orchestrator.metrics import aggregate, run_metrics
from orchestrator.runtime import runs_root
from orchestrator.state import StateStore

app = FastAPI(title="Orchestrator dashboard", docs_url=None, redoc_url=None)

STYLE = """
body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:1100px;color:#222;padding:0 1rem}
table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.9rem}
td,th{border-bottom:1px solid #ddd;padding:.35rem .5rem;text-align:left;vertical-align:top}
th{background:#f6f6f6} code,pre{font-size:.8rem} pre{background:#f6f6f6;padding:1rem;overflow:auto}
.ok{color:#1b5e20}.bad{color:#b71c1c}.wait{color:#e65100}.muted{color:#777}
.kpis{display:flex;gap:1rem;flex-wrap:wrap}.kpi{border:1px solid #ddd;padding:.6rem 1rem;
border-radius:6px}.kpi b{display:block;font-size:1.3rem}
"""


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
        f"<style>{STYLE}</style><script type='module'>import mermaid from "
        "'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';"
        "mermaid.initialize({startOnLoad:true});</script></head><body>"
        f"<p><a href='/'>All runs</a></p>{body}</body></html>"
    )


def _kpis(metrics: dict, keys: list[str]) -> str:
    return "<div class='kpis'>" + "".join(
        f"<div class='kpi'><b>{html.escape(str(metrics.get(k)))}</b>"
        f"<span class='muted'>{k}</span></div>" for k in keys) + "</div>"


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    state = StateStore(runs_root() / "orchestrator.db")
    agg = aggregate(runs_root())
    rows = "".join(
        f"<tr><td><a href='/runs/{html.escape(r.run_id)}'>{html.escape(r.run_id)}</a></td>"
        f"<td>{html.escape(r.scenario)}</td><td>{r.status}</td>"
        f"<td>{html.escape(r.created_at[:19])}</td></tr>"
        for r in state.list_runs())
    body = ("<h1>Orchestrator runs</h1>"
            + _kpis(agg, ["runs", "run_success_rate", "total_retries", "total_rollbacks",
                          "total_fallbacks", "mean_mttr_seconds", "mean_active_latency_seconds"])
            + f"<table><tr><th>Run</th><th>Scenario</th><th>Status</th><th>Started</th></tr>"
              f"{rows}</table>")
    return _page("Runs", body)


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_detail(run_id: str) -> HTMLResponse:
    state = StateStore(runs_root() / "orchestrator.db")
    try:
        run = state.get_run(run_id)
    except KeyError as exc:
        raise HTTPException(404, "unknown run") from exc
    audit_path = runs_root() / run_id / "audit.jsonl"
    entries = read_entries(audit_path)
    chain = verify(audit_path)
    metrics = run_metrics(entries)
    stages = state.stages(run_id)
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
        + f"<h2>Workflow</h2><pre class='mermaid'>{graph.to_mermaid(state.statuses(run_id))}</pre>"
        + "<h2>Stages</h2><table><tr><th>Stage</th><th>Status</th><th>Attempts</th>"
          f"<th>Reworks</th><th>Commit</th><th>Error</th></tr>{stage_rows}</table>"
        + (f"<h2>Release report</h2><pre>{html.escape(report)}</pre>" if report else "")
        + f"<h2>Audit trail <small class='{'ok' if chain.ok else 'bad'}'>"
          f"chain {'valid' if chain.ok else 'BROKEN'} ({chain.entries} entries)</small></h2>"
        + "<table><tr><th>#</th><th>Time</th><th>Actor</th><th>Event</th><th>Stage</th>"
          f"<th>Data</th></tr>{audit_rows}</table>"
    )
    return _page(run_id, body)
