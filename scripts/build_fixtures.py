"""Generate the replay fixtures in scenarios/recorded/ (the model responses replay mode returns).

python scripts/build_fixtures.py

How the fixtures are produced: they are *curated*, not captured from a live model. Code-bearing
responses are derived from the reference implementation in shortener/ (plus scripted edits for the
brownfield and ambiguous variants), so they cannot drift from the code in this repo. Some
responses are deliberately flawed to exercise the recovery paths: implementation attempts that
fail tests, and one that trips a policy guardrail.

To capture real responses instead, run a scenario with `--provider anthropic --record`.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.schemas import (  # noqa: E402
    CodeChangeSet,
    DesignDoc,
    ReleaseReport,
    RequirementSpec,
    TestChangeSet,
)
from orchestrator.scenarios import RECORDED_DIR, build_baseline, reference_files  # noqa: E402


def write(scenario: str, stage: str, name: str, model: Any) -> None:
    """Write one recorded model response as a JSON fixture.

    Creates directories as needed and overwrites any existing file under RECORDED_DIR.

    Args:
        scenario: Scenario directory name.
        stage: Stage directory name.
        name: File stem: an invocation number or "default".
        model: Pydantic model holding the response.
    """
    path = RECORDED_DIR / scenario / stage / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = model.model_dump(mode="json")
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def edit(source: str, old: str, new: str) -> str:
    """Replace one exact, unique occurrence of text in a source string.

    An assertion fails if `old` is not found or occurs more than once.

    Args:
        source: Text to edit.
        old: Anchor text; it must occur exactly once.
        new: Replacement text.

    Returns:
        The edited text.
    """
    assert source.count(old) == 1, f"edit anchor not unique/found: {old[:60]!r}"
    return source.replace(old, new)


def changes(files: dict[str, str]) -> list[dict[str, str]]:
    """Convert a mapping of files into the change-set entries stored in fixtures.

    Args:
        files: File contents keyed by repository path.

    Returns:
        "write" actions sorted by path.
    """
    return [{"path": p, "action": "write", "content": c} for p, c in sorted(files.items())]


REF = reference_files()
SRC = {p: c for p, c in REF.items() if p.startswith("shortener/")}
TESTS = {p: c for p, c in REF.items() if p.startswith("tests/")}


# =====================================================================================
# GREENFIELD
# =====================================================================================
def greenfield() -> None:
    """Write the fixtures for the greenfield scenario (a service built from nothing).

    Includes deliberately flawed attempts that exercise retry and guardrail recovery.
    """
    s = "greenfield"
    write(s, "requirements", "default", RequirementSpec(
        summary="HTTP service that shortens URLs, redirects, and reports click analytics.",
        problem_statement=(
            "Users need short, shareable links that redirect to long URLs. Owners need click "
            "analytics. The service must tolerate client retries and abuse, and expose health "
            "probes."),
        functional=[
            "POST /links creates a short link for an absolute http(s) URL",
            "Optional custom alias and optional expiry on creation",
            "GET /{code} redirects (302) to the target and records a click",
            "GET /links/{code}/stats returns total clicks, clicks per day, top referrers",
            "GET /links/{code} returns link metadata without counting a click",
        ],
        non_functional=[
            "Idempotent creation via Idempotency-Key header (safe client retries)",
            "Per-client rate limiting on link creation (429 + Retry-After)",
            "Unguessable short codes (random, not sequential)",
            "Reject non-web schemes and internal/private targets",
            "Liveness /healthz and readiness /readyz (checks DB)",
        ],
        acceptance_criteria=[
            {"id": "AC1", "criterion": "Given a valid URL, when POST /links, then 201 with a 7-char code and short_url"},
            {"id": "AC2", "criterion": "Given a code, when GET /{code}, then 302 to the target with Cache-Control: no-store"},
            {"id": "AC3", "criterion": "Given redirects with referrers, when GET stats, then totals, daily and top referrers are correct"},
            {"id": "AC4", "criterion": "Given the same Idempotency-Key and body, when POST twice, then the same link is returned (200)"},
            {"id": "AC5", "criterion": "Given a taken or reserved alias, when POST, then 409"},
            {"id": "AC6", "criterion": "Given javascript:, private IPs, localhost or credentials in URL, when POST, then 400"},
            {"id": "AC7", "criterion": "Given an expired link, when GET /{code}, then 410"},
            {"id": "AC8", "criterion": "Given a client over its rate limit, when POST, then 429 with Retry-After"},
        ],
        ambiguities=[
            {"id": "A1", "question": "Do we need user accounts/auth for creating links?",
             "options": ["No auth (prototype)", "API keys"], "blocking": False,
             "default_assumption": "No auth in v1; rate limiting mitigates abuse"},
            {"id": "A2", "question": "Which redirect status: 301 or 302?",
             "options": ["301", "302"], "blocking": False,
             "default_assumption": "302 so clicks are always counted (301 is cached by browsers)"},
        ],
        assumptions=["Single-region deployment", "SQLite locally, Postgres in hosted envs"],
        out_of_scope=["User accounts", "Custom domains", "Link editing"],
        risk_level="medium",
        decisions=["Use 302 not 301 so browsers do not cache redirects and analytics stay accurate",
                   "Treat abuse protection as rate limiting + target validation for v1"],
    ))
    write(s, "design", "default", DesignDoc(
        summary="FastAPI service with layered routes -> services -> SQLAlchemy models.",
        approach=("App factory with injected Settings; services hold business rules; routes map "
                  "domain errors to HTTP. Clicks stored as raw events plus an atomic counter."),
        components=["shortener.app (factory)", "shortener.api.routes", "shortener.services.links",
                    "shortener.services.analytics", "shortener.services.codes",
                    "shortener.services.url_validation", "shortener.middleware.rate_limit",
                    "shortener.models", "shortener.schemas", "shortener.config", "shortener.db"],
        api_changes=["POST /links", "GET /{code}", "GET /links/{code}", "GET /links/{code}/stats",
                     "GET /healthz", "GET /readyz"],
        api_contracts=[
            {"method": "POST", "path": "/links", "status_codes": [200, 201, 400, 409, 422, 429],
             "request_fields": ["url", "custom_alias", "expires_at", "Idempotency-Key"],
             "response_fields": ["code", "short_url", "target_url", "created_at", "expires_at"]},
            {"method": "GET", "path": "/{code}", "status_codes": [302, 404, 410]},
            {"method": "GET", "path": "/links/{code}/stats", "status_codes": [200, 404],
             "response_fields": ["code", "target_url", "total_clicks", "clicks_by_day", "top_referrers"]},
            {"method": "GET", "path": "/healthz", "status_codes": [200], "response_fields": ["status"]},
            {"method": "GET", "path": "/readyz", "status_codes": [200, 503], "response_fields": ["status"]},
        ],
        schema_changes=["CREATE TABLE links (code unique, target_url, created_at, expires_at, click_count)",
                        "CREATE TABLE clicks (link_id FK, ts, referrer, user_agent) + index (link_id, ts)",
                        "CREATE TABLE idempotency_keys (key PK, request_hash, link_code)"],
        migration_notes="Greenfield: tables created at startup. Alembic before first production deploy.",
        impacted_modules=[],
        tasks=[
            {"id": "T1", "title": "Models, DB, config", "owner_stage": "implement"},
            {"id": "T2", "title": "Code generation + URL validation", "owner_stage": "implement"},
            {"id": "T3", "title": "Link service with idempotency", "owner_stage": "implement", "depends_on": ["T1", "T2"]},
            {"id": "T4", "title": "Routes, rate limiter, health", "owner_stage": "implement", "depends_on": ["T3"]},
            {"id": "T5", "title": "Unit + API tests for AC1-AC8", "owner_stage": "tests"},
            {"id": "T6", "title": "Service README", "owner_stage": "docs"},
        ],
        risks=[
            {"risk": "In-memory rate limiter is per-instance", "likelihood": "high", "impact": "medium",
             "mitigation": "Document; move to Redis when scaling horizontally"},
            {"risk": "Lost click increments under concurrency", "likelihood": "medium", "impact": "medium",
             "mitigation": "SQL-side atomic increment (UPDATE ... SET n = n + 1)"},
            {"risk": "Open-redirect abuse / phishing", "likelihood": "medium", "impact": "high",
             "mitigation": "Scheme allowlist, private-IP and credential rejection"},
        ],
        test_strategy="Unit tests for pure components; API tests through TestClient on in-memory SQLite.",
        alternatives_considered=["Sequential IDs (rejected: enumerable)",
                                 "Hash of URL as code (rejected: collisions, no per-owner links)"],
        decisions=["Random base62 codes of length 7 with retry-on-collision",
                   "Idempotency records stored in the DB, keyed by header, with request hash"],
    ))
    write(s, "implement", "default", CodeChangeSet(
        summary="Implement shortener service per design",
        rationale="Layered FastAPI app; all ACs addressed in services and routes.",
        changes=changes(SRC),
        decisions=["Map domain exceptions to HTTP status codes in the route layer only"],
    ))
    write(s, "tests", "default", TestChangeSet(
        summary="Unit and API tests covering AC1-AC8",
        rationale="TestClient against in-memory SQLite; deterministic clock for the limiter.",
        changes=changes(TESTS),
        covers=[f"AC{i}" for i in range(1, 9)],
    ))
    write(s, "release_report", "default", ReleaseReport(
        summary="All acceptance criteria are covered by passing tests and the security scan is clean.",
        recommendation="ship_with_caution",
        highlights=["Idempotent creation", "Atomic click counting", "Target URL validation"],
        risks=["Rate limiter is per-instance", "No authentication on link creation (accepted for v1)"],
        rollback_plan="Revert the merge commit; the service is new, so no data migration to reverse.",
        follow_ups=["Alembic migrations", "Redis-backed rate limiting", "API keys for creators"],
    ))


# =====================================================================================
# BROWNFIELD
# =====================================================================================
def brownfield() -> None:
    """Write the fixtures for the brownfield scenario (a fix to an existing click counter).

    Code responses are derived from the reference implementation with scripted edits.
    """
    s = "brownfield"
    base = build_baseline("reference+click_counter_bug")
    links, models, routes, schemas = (base["shortener/services/links.py"],
                                      base["shortener/models.py"],
                                      base["shortener/api/routes.py"],
                                      base["shortener/schemas.py"])

    models2 = edit(models, "from sqlalchemy import DateTime, ForeignKey, Index, Integer, String",
                   "from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String")
    models2 = edit(models2, "    click_count: Mapped[int] = mapped_column(Integer, default=0)\n",
                   "    click_count: Mapped[int] = mapped_column(Integer, default=0)\n"
                   "    active: Mapped[bool] = mapped_column(Boolean, default=True)\n")
    schemas2 = edit(schemas, "    expires_at: datetime | None\n\n\nclass DailyClicks",
                    "    expires_at: datetime | None\n    active: bool = True\n\n\nclass DailyClicks")

    links_common = edit(links, """    session.add(Click(link_id=link.id, referrer=(referrer or None), user_agent=user_agent))
    session.commit()""", """    session.add(Click(link_id=link.id, referrer=(referrer or None), user_agent=user_agent))
    session.execute(
        update(Link).where(Link.id == link.id).values(click_count=Link.click_count + 1)
    )
    session.commit()


def deactivate(session: Session, code: str) -> Link:
    \"\"\"Soft-delete: the link stops redirecting but its analytics remain. Idempotent.\"\"\"
    link = get_link(session, code)
    if link.active:
        link.active = False
        session.commit()
    return link""")
    links_attempt1 = links_common  # forgets to stop redirects for inactive links
    links_attempt2 = edit(links_common, """    if link.is_expired():
        raise LinkExpiredError("link has expired")""", """    if not link.active:
        raise LinkExpiredError("link has been deactivated")
    if link.is_expired():
        raise LinkExpiredError("link has expired")""")

    routes2 = edit(routes, """        created_at=link.created_at,
        expires_at=link.expires_at,
    )""", """        created_at=link.created_at,
        expires_at=link.expires_at,
        active=link.active,
    )""")
    routes2 = edit(routes2, """@router.get("/links/{code}/stats\"""", """@router.delete(
    "/links/{code}", status_code=status.HTTP_204_NO_CONTENT, responses={404: {"model": ErrorOut}}
)
def deactivate_link(code: str, session: SessionDep) -> Response:
    try:
        links.deactivate(session, code)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/links/{code}/stats\"""")

    write(s, "requirements", "default", RequirementSpec(
        summary="Add owner-initiated link deactivation; fix total_clicks always reporting 0.",
        problem_statement=("Owners cannot retire links. Separately, stats.total_clicks is 0 "
                           "while clicks_by_day shows traffic: the counter is not incremented."),
        functional=["DELETE /links/{code} deactivates a link (soft delete)",
                    "Redirects to a deactivated link return 410 Gone",
                    "Stats remain available for deactivated links",
                    "total_clicks equals the number of recorded clicks"],
        non_functional=["No data loss: deactivation is reversible at the DB level",
                        "Backward compatible API: existing fields unchanged"],
        acceptance_criteria=[
            {"id": "AC1", "criterion": "Given an active link, when DELETE /links/{code}, then 204 and GET /{code} returns 410"},
            {"id": "AC2", "criterion": "Given a deactivated link, when GET /links/{code}/stats, then 200 with its history"},
            {"id": "AC3", "criterion": "Given N redirects, when GET stats, then total_clicks == N == sum(clicks_by_day)"},
            {"id": "AC4", "criterion": "Given an unknown code, when DELETE, then 404"},
            {"id": "AC5", "criterion": "Given an already deactivated link, when DELETE again, then 204 (idempotent)"},
        ],
        ambiguities=[{"id": "A1", "question": "Who may deactivate a link? There is no auth today.",
                      "options": ["Anyone (as today for creation)", "Owner token"],
                      "default_assumption": "Anyone, matching current creation model; flagged as a risk",
                      "blocking": False}],
        assumptions=["Soft delete via an `active` flag rather than row deletion"],
        out_of_scope=["Reactivation endpoint", "Authentication"],
        risk_level="medium",
        decisions=["Soft delete so analytics survive deactivation",
                   "410 Gone (not 404) so clients can tell retired from unknown"],
    ))
    write(s, "design", "default", DesignDoc(
        summary="Add `active` flag to Link; DELETE route; resolve() rejects inactive; restore counter update.",
        approach=("Root cause of the bug: record_click() no longer issues the atomic UPDATE on "
                  "links.click_count. Restore it. Feature: soft-delete flag checked in resolve()."),
        components=["shortener.models.Link", "shortener.services.links", "shortener.api.routes",
                    "shortener.schemas.LinkOut"],
        api_changes=["DELETE /links/{code} -> 204/404", "GET /{code} -> 410 when deactivated",
                     "LinkOut gains `active: bool` (additive)"],
        api_contracts=[
            {"method": "DELETE", "path": "/links/{code}", "status_codes": [204, 404]},
            {"method": "GET", "path": "/{code}", "status_codes": [302, 404, 410]},
            {"method": "GET", "path": "/links/{code}", "status_codes": [200, 404],
             "response_fields": ["code", "short_url", "target_url", "created_at", "expires_at", "active"]},
        ],
        schema_changes=["ALTER TABLE links ADD COLUMN active BOOLEAN NOT NULL DEFAULT TRUE"],
        migration_notes="Additive column with default; online-safe. Backfill not required.",
        impacted_modules=["shortener.models", "shortener.services.links", "shortener.api.routes",
                          "shortener.schemas"],
        tasks=[
            {"id": "T1", "title": "Restore atomic click_count increment", "owner_stage": "implement"},
            {"id": "T2", "title": "active column + deactivate() + resolve check", "owner_stage": "implement"},
            {"id": "T3", "title": "DELETE route + LinkOut.active", "owner_stage": "implement", "depends_on": ["T2"]},
            {"id": "T4", "title": "Regression test for total_clicks; tests for AC1-AC5", "owner_stage": "tests"},
            {"id": "T5", "title": "API docs for deactivation", "owner_stage": "docs"},
        ],
        risks=[{"risk": "Anyone can deactivate any link (no auth)", "likelihood": "medium",
                "impact": "high", "mitigation": "Accepted for prototype; owner tokens are a follow-up"},
               {"risk": "Schema migration on large links table", "likelihood": "low", "impact": "medium",
                "mitigation": "Additive nullable-safe column with default"}],
        test_strategy="API tests per AC; strengthen the stats test that let the bug ship.",
        alternatives_considered=["Hard delete (rejected: loses analytics)"],
        decisions=["Bug root cause is a dropped UPDATE in record_click, not the analytics query"],
    ))
    impl_files_1 = {"shortener/models.py": models2, "shortener/schemas.py": schemas2,
                    "shortener/services/links.py": links_attempt1, "shortener/api/routes.py": routes2}
    write(s, "implement", "1", CodeChangeSet(
        summary="Add deactivation and restore click counter",
        rationale="Adds active flag, deactivate service and DELETE route; restores UPDATE.",
        changes=changes(impl_files_1),
        decisions=["Restore SQL-side increment rather than recomputing from clicks table"],
    ))
    write(s, "implement", "2", CodeChangeSet(
        summary="Reject redirects to deactivated links (fix from failing AC1 test)",
        rationale="verify showed GET /{code} still 302 after DELETE; resolve() now checks `active`.",
        changes=changes({**impl_files_1, "shortener/services/links.py": links_attempt2}),
        decisions=["Check `active` before expiry so deactivated links are always 410"],
    ))
    tests = base["tests/shortener/test_api.py"]
    tests2 = edit(tests, """    stats = client.get(f"/links/{code}/stats").json()
    assert sum(""", """    stats = client.get(f"/links/{code}/stats").json()
    assert stats["total_clicks"] == 3  # regression: counter must match recorded clicks
    assert sum(""")
    tests2 += '''

def test_deactivate_stops_redirects_with_410(client: TestClient) -> None:  # AC1
    code = _create(client).json()["code"]
    assert client.delete(f"/links/{code}").status_code == 204
    assert client.get(f"/{code}").status_code == 410
    assert client.get(f"/links/{code}").json()["active"] is False


def test_deactivated_link_keeps_stats(client: TestClient) -> None:  # AC2
    code = _create(client).json()["code"]
    client.get(f"/{code}")
    client.delete(f"/links/{code}")
    stats = client.get(f"/links/{code}/stats")
    assert stats.status_code == 200
    assert stats.json()["total_clicks"] == 1


def test_total_clicks_matches_daily_breakdown(client: TestClient) -> None:  # AC3
    code = _create(client).json()["code"]
    for _ in range(4):
        client.get(f"/{code}")
    stats = client.get(f"/links/{code}/stats").json()
    assert stats["total_clicks"] == 4 == sum(d["clicks"] for d in stats["clicks_by_day"])


def test_deactivate_unknown_is_404(client: TestClient) -> None:  # AC4
    assert client.delete("/links/doesnotexist").status_code == 404


def test_deactivate_is_idempotent(client: TestClient) -> None:  # AC5
    code = _create(client).json()["code"]
    assert client.delete(f"/links/{code}").status_code == 204
    assert client.delete(f"/links/{code}").status_code == 204
'''
    write(s, "tests", "default", TestChangeSet(
        summary="Regression test for total_clicks and tests for deactivation (AC1-AC5)",
        rationale="Restores the assertion that was weakened when the bug shipped.",
        changes=changes({"tests/shortener/test_api.py": tests2}),
        covers=["AC1", "AC2", "AC3", "AC4", "AC5"],
        decisions=["Restore the weakened total_clicks assertion as an explicit regression test"],
    ))
    write(s, "docs", "default", CodeChangeSet(
        summary="Document deactivation endpoint and the click-count fix",
        rationale="Operators and API consumers need the new behaviour and status codes.",
        changes=changes({"docs/api/deactivation.md": """# Link deactivation

`DELETE /links/{code}` deactivates a link (soft delete).

| Status | Meaning |
|---|---|
| 204 | Link deactivated (also returned if it was already inactive) |
| 404 | Unknown code |

After deactivation, `GET /{code}` returns **410 Gone**. Analytics remain available at
`GET /links/{code}/stats`, and `GET /links/{code}` reports `"active": false`.

## Fixed: total_clicks always 0
`record_click` again increments `links.click_count` atomically (`UPDATE ... SET click_count =
click_count + 1`), so `total_clicks` matches the per-day breakdown. A regression test guards it.

## Operational notes
- Schema: `links.active BOOLEAN NOT NULL DEFAULT TRUE` (additive, online-safe).
- There is no authentication yet: anyone who knows a code can deactivate it.
"""}),
    ))
    write(s, "release_report", "default", ReleaseReport(
        summary="Deactivation shipped behind no flag; counter bug fixed with a regression test.",
        recommendation="ship_with_caution",
        highlights=["Bug root-caused to a dropped UPDATE, not the analytics query",
                    "First implementation failed AC1 in verify; reworked automatically"],
        risks=["Unauthenticated deactivation", "Requires additive schema migration in hosted envs"],
        rollback_plan=("Revert the merge commit. The `active` column can stay (default TRUE) — "
                       "no down-migration needed."),
        follow_ups=["Owner tokens for destructive operations", "Backfill click_count from clicks table"],
    ))


# =====================================================================================
# AMBIGUOUS
# =====================================================================================
def ambiguous() -> None:
    """Write the fixtures for the ambiguous scenario (a vague request needing clarification).

    Includes the human-clarified design and a mid-run security amendment.
    """
    s = "ambiguous"
    ambiguities = [
        {"id": "A1", "question": "Safer for whom: visitors who click links, or the service and its owners?",
         "options": ["Protect visitors: refuse to shorten links to known-bad domains",
                     "Protect the service: stricter rate limits / abuse controls",
                     "Both"],
         "default_assumption": "Protect visitors", "blocking": True},
        {"id": "A2", "question": "Should existing links be re-checked against new rules?",
         "options": ["New links only; existing links are out of scope for now",
                     "Re-check all existing links"],
         "default_assumption": "New links only", "blocking": True},
        {"id": "A3", "question": "Should the denylist be configurable without a deploy?",
         "options": ["Environment variable", "Admin API"],
         "default_assumption": "Environment variable (BLOCKED_DOMAINS)", "blocking": False},
    ]
    common_ac = [
        {"id": "AC1", "criterion": "Given BLOCKED_DOMAINS contains d, when POST /links with host d, then 400"},
        {"id": "AC2", "criterion": "Given a domain not on the denylist, when POST /links, then 201"},
        {"id": "AC3", "criterion": "Given an empty denylist, when POST /links, then behaviour is unchanged"},
    ]
    amended_ac = common_ac + [
        {"id": "AC4", "criterion": "Given d is blocked, when POST /links with host sub.d, then 400"},
        {"id": "AC5", "criterion": "Given refused attempts, when GET /ops/safety, then blocked_domain_attempts counts them"},
    ]
    write(s, "requirements", "1", RequirementSpec(
        summary="'Make links safer' — intent unclear; propose a denylist pending clarification.",
        problem_statement="The request does not say who is protected from what. Clarification needed.",
        functional=["Refuse to shorten URLs whose host is on a configurable denylist"],
        non_functional=["No outbound network calls during link creation (latency, SSRF)"],
        acceptance_criteria=common_ac, ambiguities=ambiguities,
        assumptions=["Existing URL validation (schemes, private IPs) remains"],
        out_of_scope=["Malware scanning of destination content"], risk_level="medium",
        decisions=["Escalate A1/A2 as blocking: a wrong guess would build the wrong feature"],
    ))
    write(s, "requirements", "2", RequirementSpec(
        summary="Domain denylist incl. subdomains, with a counter of refused attempts.",
        problem_statement=("Visitors must be protected from known-bad destinations. Security "
                           "review amended: match subdomains and count refusals for monitoring."),
        functional=["Refuse URLs whose host is, or is a subdomain of, a denylisted domain",
                    "Count refused attempts; expose via GET /ops/safety"],
        non_functional=["No outbound network calls during link creation (latency, SSRF)"],
        acceptance_criteria=amended_ac, ambiguities=ambiguities,
        assumptions=["Existing URL validation (schemes, private IPs) remains",
                     "Counter is per-process (prototype); export to metrics backend later"],
        out_of_scope=["Malware scanning of destination content", "Re-checking existing links"],
        risk_level="medium",
        decisions=["Amendment adds AC4/AC5; AC1-AC3 unchanged"],
    ))
    design_common: dict[str, Any] = dict(
        components=["shortener.config.Settings", "shortener.services.url_validation",
                    "shortener.services.links", "shortener.api.routes"],
        schema_changes=[], impacted_modules=["shortener.config", "shortener.services.url_validation",
                                             "shortener.services.links", "shortener.api.routes"],
        risks=[{"risk": "Denylist evasion via lookalike domains", "likelihood": "medium",
                "impact": "medium", "mitigation": "Out of scope; feed from threat intel later"},
               {"risk": "Config change affects every instance", "likelihood": "low",
                "impact": "medium", "mitigation": "Change-control approval on config.py"}],
        alternatives_considered=["Live reachability/reputation check (rejected: SSRF, latency)"],
    )
    write(s, "design", "1", DesignDoc(
        summary="Configurable domain denylist checked at link creation.",
        approach="Settings.blocked_domains from BLOCKED_DOMAINS env; validate_target_url rejects exact matches.",
        api_changes=["POST /links: 400 when target host is denylisted"],
        tasks=[{"id": "T1", "title": "Denylist setting + validation", "owner_stage": "implement"},
               {"id": "T2", "title": "Tests AC1-AC3", "owner_stage": "tests"},
               {"id": "T3", "title": "Docs", "owner_stage": "docs"}],
        test_strategy="API tests with Settings(blocked_domains=...).", **design_common,
    ))
    write(s, "design", "2", DesignDoc(
        summary="Denylist with subdomain matching and a refused-attempts counter.",
        approach=("Settings.blocked_domains from BLOCKED_DOMAINS; validate_target_url raises "
                  "BlockedDomainError for host == d or host.endswith('.' + d); routes count "
                  "BlockedDomainError in app state; GET /ops/safety exposes the counter."),
        api_changes=["POST /links: 400 when target host (or parent domain) is denylisted",
                     "GET /ops/safety -> {blocked_domain_attempts}"],
        api_contracts=[
            {"method": "POST", "path": "/links", "status_codes": [200, 201, 400, 409, 422, 429],
             "request_fields": ["url"]},
            {"method": "GET", "path": "/ops/safety", "status_codes": [200],
             "response_fields": ["blocked_domain_attempts"]},
        ],
        tasks=[{"id": "T1", "title": "Denylist setting + subdomain validation", "owner_stage": "implement"},
               {"id": "T2", "title": "Refusal counter + /ops/safety", "owner_stage": "implement", "depends_on": ["T1"]},
               {"id": "T3", "title": "Tests AC1-AC5", "owner_stage": "tests"},
               {"id": "T4", "title": "Docs", "owner_stage": "docs"}],
        test_strategy="API tests with Settings(blocked_domains=...); unit tests for matching.",
        decisions=["Suffix match on '.'-boundary so 'notevil.example' is not blocked by 'evil.example'"],
        **design_common,
    ))

    config2 = edit(SRC["shortener/config.py"], """    # Hosts that may never be shortened (internal targets, the service itself).""", """    # Domains (and their subdomains) visitors must never be sent to. BLOCKED_DOMAINS=a.com,b.org
    blocked_domains: frozenset[str] = field(
        default_factory=lambda: frozenset(
            d.strip().lower().rstrip(".")
            for d in os.environ.get("BLOCKED_DOMAINS", "").split(",") if d.strip()
        )
    )
    # Hosts that may never be shortened (internal targets, the service itself).""")
    val2 = edit(SRC["shortener/services/url_validation.py"], '''class UnsafeURLError(ValueError):
    """The URL is syntactically invalid or points somewhere we refuse to redirect to."""
''', '''class UnsafeURLError(ValueError):
    """The URL is syntactically invalid or points somewhere we refuse to redirect to."""


class BlockedDomainError(UnsafeURLError):
    """The target host is on (or under) a denylisted domain."""


def is_blocked_domain(host: str, blocked_domains: frozenset[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in blocked_domains)
''')
    val2 = edit(val2, """    url: str, *, max_length: int = 2048, blocked_hosts: frozenset[str] = frozenset()
) -> str:""", """    url: str,
    *,
    max_length: int = 2048,
    blocked_hosts: frozenset[str] = frozenset(),
    blocked_domains: frozenset[str] = frozenset(),
) -> str:""")
    val2 = edit(val2, """        raise UnsafeURLError("target host is not allowed")
""", """        raise UnsafeURLError("target host is not allowed")
    if is_blocked_domain(host, blocked_domains):
        raise BlockedDomainError("target domain is on the denylist")
""")
    # Attempt 1 adds a live reachability probe with TLS verification disabled -> policy BLOCK.
    val_bad = edit(val2, "import ipaddress\n", "import ipaddress\n\nimport httpx\n")
    val_bad = edit(val_bad, """        return url  # a hostname, not an IP literal""", """        # Probe the destination so dead or hostile links are refused early.
        httpx.head(url, timeout=2.0, verify=False, follow_redirects=False)
        return url  # a hostname, not an IP literal""")
    links2 = edit(SRC["shortener/services/links.py"], """        payload.url, max_length=settings.max_url_length, blocked_hosts=blocked_hosts
    )""", """        payload.url,
        max_length=settings.max_url_length,
        blocked_hosts=blocked_hosts,
        blocked_domains=settings.blocked_domains,
    )""")
    routes2 = edit(SRC["shortener/api/routes.py"],
                   "from shortener.services.url_validation import UnsafeURLError",
                   "from shortener.services.url_validation import BlockedDomainError, UnsafeURLError")
    routes2 = edit(routes2, """    try:
        link, created = links.create_link(session, payload, settings, idempotency_key)
    except UnsafeURLError as exc:""", """    try:
        link, created = links.create_link(session, payload, settings, idempotency_key)
    except BlockedDomainError as exc:
        request.app.state.safety_counters["blocked_domain_attempts"] += 1
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except UnsafeURLError as exc:""")
    routes2 = edit(routes2, """def create_link(
    payload: LinkCreate,
    response: Response,""", """def create_link(
    payload: LinkCreate,
    request: Request,
    response: Response,""")
    routes2 = edit(routes2, """@router.get("/readyz", tags=["ops"])""", """@router.get("/ops/safety", tags=["ops"])
def safety(request: Request) -> dict[str, int]:
    return dict(request.app.state.safety_counters)


@router.get("/readyz", tags=["ops"])""")
    app2 = edit(SRC["shortener/app.py"], """    app.state.limiter = TokenBucketLimiter(settings.rate_limit_per_minute)
""", """    app.state.limiter = TokenBucketLimiter(settings.rate_limit_per_minute)
    app.state.safety_counters = {"blocked_domain_attempts": 0}
""")
    good = {"shortener/config.py": config2, "shortener/services/url_validation.py": val2,
            "shortener/services/links.py": links2, "shortener/api/routes.py": routes2,
            "shortener/app.py": app2}
    write(s, "implement", "1", CodeChangeSet(
        summary="Domain denylist with subdomain matching, refusal counter, reachability probe",
        rationale="Denylist per design; added a HEAD probe to also refuse unreachable targets.",
        changes=changes({**good, "shortener/services/url_validation.py": val_bad}),
        decisions=["Probe destinations with HEAD before accepting them"],
    ))
    write(s, "implement", "2", CodeChangeSet(
        summary="Domain denylist with subdomain matching and refusal counter (probe removed)",
        rationale=("Policy blocked the reachability probe (TLS verification disabled). The probe "
                   "also contradicts the design: outbound calls at creation enable SSRF. Removed."),
        changes=changes(good),
        decisions=["No outbound requests during link creation; denylist is purely local"],
    ))
    safety_tests = '''"""Tests for the domain denylist (AC1-AC5)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortener.app import create_app
from shortener.config import Settings
from shortener.services.url_validation import BlockedDomainError, is_blocked_domain


@pytest.fixture
def guarded() -> TestClient:
    settings = Settings(database_url="sqlite://", rate_limit_per_minute=1000,
                        blocked_domains=frozenset({"evil.example"}))
    with TestClient(create_app(settings), follow_redirects=False) as c:
        yield c


def test_blocked_domain_rejected(guarded: TestClient) -> None:  # AC1
    r = guarded.post("/links", json={"url": "https://evil.example/login"})
    assert r.status_code == 400
    assert "denylist" in r.json()["detail"]


def test_other_domains_allowed(guarded: TestClient) -> None:  # AC2
    assert guarded.post("/links", json={"url": "https://good.example/"}).status_code == 201
    # suffix match is on a label boundary only
    assert guarded.post("/links", json={"url": "https://notevil.example/"}).status_code == 201


def test_empty_denylist_is_unchanged(client: TestClient) -> None:  # AC3
    assert client.post("/links", json={"url": "https://evil.example/"}).status_code == 201


def test_subdomains_blocked(guarded: TestClient) -> None:  # AC4
    assert guarded.post("/links", json={"url": "https://a.b.evil.example/x"}).status_code == 400
    assert is_blocked_domain("EVIL.example.", frozenset({"evil.example"}))
    assert BlockedDomainError.__mro__[1].__name__ == "UnsafeURLError"


def test_refusals_are_counted(guarded: TestClient) -> None:  # AC5
    assert guarded.get("/ops/safety").json() == {"blocked_domain_attempts": 0}
    guarded.post("/links", json={"url": "https://evil.example/"})
    guarded.post("/links", json={"url": "https://x.evil.example/"})
    guarded.post("/links", json={"url": "javascript:alert(1)"})  # unsafe, but not a denylist hit
    assert guarded.get("/ops/safety").json() == {"blocked_domain_attempts": 2}
'''
    write(s, "tests", "default", TestChangeSet(
        summary="Denylist tests AC1-AC5",
        rationale="Dedicated fixture with a denylist; label-boundary edge case included.",
        changes=changes({"tests/shortener/test_safety.py": safety_tests}),
        covers=["AC1", "AC2", "AC3", "AC4", "AC5"],
    ))
    write(s, "docs", "default", CodeChangeSet(
        summary="Document the domain denylist",
        rationale="Operators configure it; API consumers see new 400s.",
        changes=changes({"docs/safety.md": """# Link safety: domain denylist

Set `BLOCKED_DOMAINS` (comma-separated) to refuse links to those domains **and their subdomains**:

```
BLOCKED_DOMAINS=evil.example,phish.example
```

- `POST /links` returns `400 {"detail": "target domain is on the denylist"}` for a match.
- Matching is on a label boundary: `evil.example` blocks `a.evil.example`, not `notevil.example`.
- `GET /ops/safety` returns `{"blocked_domain_attempts": N}` (per process; resets on restart).
- No outbound requests are made during link creation (by design: SSRF and latency).
- Scope: new links only. Existing links are not re-checked.
"""}),
    ))
    write(s, "release_report", "default", ReleaseReport(
        summary="Denylist with subdomain matching and monitoring counter; clarified and amended scope.",
        recommendation="ship",
        highlights=["Ambiguity resolved by humans before design",
                    "Mid-run security amendment re-planned automatically",
                    "Unsafe reachability probe blocked by policy before it landed"],
        risks=["Counter is per-process", "Denylist is static until redeploy/env change"],
        rollback_plan="Revert the merge; with BLOCKED_DOMAINS unset behaviour is identical to before.",
        follow_ups=["Export counter to metrics backend", "Threat-intel fed denylist"],
    ))


def main() -> None:
    """Regenerate every fixture.

    Deletes the whole recorded-fixtures directory first, then rebuilds all three scenarios and
    prints the number of files written.
    """
    if RECORDED_DIR.exists():
        shutil.rmtree(RECORDED_DIR)
    greenfield()
    brownfield()
    ambiguous()
    n = len(list(RECORDED_DIR.rglob("*.json")))
    print(f"wrote {n} fixtures to {RECORDED_DIR.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
