"""Click analytics: totals, daily series, top referrers."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shortener.models import Click, Link
from shortener.schemas import DailyClicks, LinkStats, ReferrerCount


def link_stats(session: Session, link: Link, top_n: int = 5) -> LinkStats:
    """Build click analytics for a link.

    Clicks with no Referer are reported under "(direct)". The total comes from the link's
    counter, while the daily series and referrers are computed from the click rows.

    Args:
        session: Database session.
        link: The link to report on.
        top_n: Maximum number of referrers to return.

    Returns:
        The totals, the clicks per day (oldest first) and the top referrers.
    """
    bind = session.get_bind()
    ts_expr = (
        func.timezone("UTC", Click.ts)
        if bind is not None and bind.dialect.name == "postgresql"
        else Click.ts
    )
    day_col = func.date(ts_expr)
    daily_rows = session.execute(
        select(day_col, func.count())
        .where(Click.link_id == link.id)
        .group_by(day_col)
        .order_by(day_col)
    ).all()

    ref_col = func.coalesce(Click.referrer, "(direct)")
    ref_rows = session.execute(
        select(ref_col, func.count().label("n"))
        .where(Click.link_id == link.id)
        .group_by(ref_col)
        .order_by(func.count().desc(), ref_col)
        .limit(top_n)
    ).all()

    return LinkStats(
        code=link.code,
        target_url=link.target_url,
        total_clicks=link.click_count,
        clicks_by_day=[DailyClicks(day=_as_date(d), clicks=n) for d, n in daily_rows],
        top_referrers=[ReferrerCount(referrer=r, clicks=n) for r, n in ref_rows],
    )


def _as_date(value: object) -> date:
    """Coerce a database date value to a `date`.

    Args:
        value: A datetime, a date, or an ISO-8601 date string (SQLite returns strings).

    Returns:
        The calendar date.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))
