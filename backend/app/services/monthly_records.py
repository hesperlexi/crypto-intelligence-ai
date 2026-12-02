"""Monthly performance records + per-day buckets of the counted record (owner brief, 2 Dec 2026, stage 2).

A month = a calendar month in Dubai time (UTC+4). It holds the record calls that CLOSED in it, after fees - wins and
losses alike, by the same rules as Results (`views.record_clause`, `tracking.result_fields`).

* A finished month is FROZEN once (setting `monthly_records`, first run >= `GRACE_MS` after the month ended) and never
  recalculated: a later settings or method change cannot move it. Each frozen month carries `method` (the version of
  the calculation it was made with) and `frozen_at`.
* The running month is worked out fresh each time and marked `in_progress`.
* Open calls are never inside a month's figures (unrealised); the running month only says how many are open.

Nothing here is read by the engine's decisions, bots, safety switch or training. No Firestore documents of its own:
`views.track_record` / `views.public_record` carry the result. Public fields only (coin, timeframe, side, result):
never levels, grades, ids or anything about members."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..db import loads, now_ms
from . import tracking

METHOD = 1                     # raise when the calculation changes; frozen months keep the version they were made with
SETTING = "monthly_records"
DUBAI = timezone(timedelta(hours=4))
GRACE_MS = 6 * 3_600_000       # a month is frozen 6 h after it ended (late candles / minute following have settled)
MAX_DAYS = 370
DAY = 86_400_000

METHOD_TEXT = (
    "A month runs from the 1st 00:00 to the last day 24:00, Dubai time. It counts every record signal that CLOSED in "
    "that month, wins and losses alike; signals still open are not counted until they close. Result of a signal = its "
    "price result after fees (the round-trip cost and the funding paid or received), with half the position closed at "
    "target 1 and a quarter each at targets 2 and 3. A win = a result above zero after fees. ROI = that result x the "
    "leverage suggested on the signal card, which is the same as net profit / the margin put into the trade. Total = "
    "the sum of the results at equal size per signal. Largest drop = the deepest fall of the month's running total. "
    "A finished month is saved once and never recalculated.")


def month_key(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, DUBAI).strftime("%Y-%m")


def day_key(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, DUBAI).strftime("%Y-%m-%d")


def month_bounds(key: str) -> tuple[int, int]:
    y, m = int(key[:4]), int(key[5:7])
    a = datetime(y, m, 1, tzinfo=DUBAI)
    b = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=DUBAI)
    return int(a.timestamp() * 1000), int(b.timestamp() * 1000)


def next_month(key: str) -> str:
    return month_key(month_bounds(key)[1] + 1)


def _closed_rows(rt, start: int | None = None, end: int | None = None) -> list[dict[str, Any]]:
    """Counted record calls with a result, oldest close first, as public result rows."""
    from .. import views
    rc, rp = views.record_clause(rt)
    marks = ",".join("?" * len(tracking.CLOSED_STATUSES))
    q = f"SELECT * FROM signals WHERE status IN ({marks}) AND return_pct IS NOT NULL AND closed_at IS NOT NULL AND {rc}"
    args: list[Any] = [*tracking.CLOSED_STATUSES, *rp]
    if start is not None:
        q += " AND closed_at >= ?"
        args.append(start)
    if end is not None:
        q += " AND closed_at < ?"
        args.append(end)
    out = []
    for r in rt.db.query(q + " ORDER BY closed_at, id", tuple(args)):
        p = loads(r.get("payload"), {}) if isinstance(r.get("payload"), str) else (r.get("payload") or {})
        f = tracking.result_fields(r)
        if f.get("return_pct") is None:
            continue
        m = tracking.margin_fields(r, p)
        opened = r.get("filled_at") or r.get("created_at")
        out.append({"symbol": r["symbol"], "timeframe": r["timeframe"], "side": "LONG" if r["side"] > 0 else "SHORT",
                    "status": r["status"], "closed_at": int(r["closed_at"]), "net": float(f["return_pct"]),
                    "gross": float(f.get("gross_return_pct") if f.get("gross_return_pct") is not None else f["return_pct"]),
                    "cost": float(f.get("cost_pct") or 0.0), "funding": float(f.get("funding_pct") or 0.0),
                    "roi": float(m["roi_pct"]) if m.get("roi_pct") is not None else None, "leverage": m.get("leverage"),
                    "hours": (int(r["closed_at"]) - int(opened)) / 3_600_000 if opened else None})
    return out


def _r(v: float | None, d: int = 3) -> float | None:
    return None if v is None else round(float(v), d)


def _group(xs: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(xs)
    wins = sum(1 for x in xs if x["net"] > 0)
    tot = sum(x["net"] for x in xs)
    return {"closed": n, "wins": wins, "losses": n - wins, "win_rate": _r(wins / n, 4) if n else None,
            "total_net_pct": _r(tot), "avg_net_pct": _r(tot / n) if n else None}


def _pick(x: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": x["symbol"], "timeframe": x["timeframe"], "side": x["side"], "net_pct": _r(x["net"]),
            "roi_pct": _r(x["roi"], 2), "leverage": x["leverage"]}


def max_drawdown(values: list[float]) -> float:
    """Deepest fall of the running total (starting from 0), as a positive number."""
    peak = acc = dd = 0.0
    for v in values:
        acc += v
        peak = max(peak, acc)
        dd = max(dd, peak - acc)
    return dd


def stats(xs: list[dict[str, Any]]) -> dict[str, Any]:
    """The figures of one month from its closed calls (oldest close first)."""
    out = _group(xs)
    n = len(xs)
    rois = [x["roi"] for x in xs if x["roi"] is not None]
    hours = [x["hours"] for x in xs if x["hours"] is not None]
    day: dict[str, float] = {}
    acc = 0.0
    for x in xs:
        acc += x["net"]
        day[day_key(x["closed_at"])] = round(acc, 3)
    out.update({
        "avg_roi_pct": _r(sum(rois) / len(rois), 2) if rois else None,
        "total_roi_pct": _r(sum(rois), 2) if rois else None,
        "roi_basis": "all" if n and len(rois) == n else ("some" if rois else None),
        "best": _pick(max(xs, key=lambda x: x["net"])) if n else None,
        "worst": _pick(min(xs, key=lambda x: x["net"])) if n else None,
        "avg_hours": _r(sum(hours) / len(hours), 1) if hours else None,
        "max_drawdown_pct": _r(max_drawdown([x["net"] for x in xs])),
        "total_gross_pct": _r(sum(x["gross"] for x in xs)),
        "fees_total_pct": _r(sum(x["cost"] for x in xs)), "funding_total_pct": _r(sum(x["funding"] for x in xs)),
        "fees_avg_pct": _r(sum(x["cost"] for x in xs) / n) if n else None,
        "by_timeframe": {tf: _group([x for x in xs if x["timeframe"] == tf]) for tf in sorted({x["timeframe"] for x in xs})},
        "by_side": {s: _group([x for x in xs if x["side"] == s]) for s in ("LONG", "SHORT") if any(x["side"] == s for x in xs)},
        "daily": [{"day": d, "cum": v} for d, v in sorted(day.items())],
    })
    return out


def build_month(rt, key: str, since: int = 0) -> dict[str, Any]:
    a, b = month_bounds(key)
    start = max(a, int(since or 0))
    return {"month": key, "from": start, "to": b, "partial_start": start > a, "method": METHOD,
            **stats(_closed_rows(rt, start, b))}


def months(rt, now: int | None = None) -> list[dict[str, Any]]:
    """Every month since the record started, newest first: frozen ones as saved, the running one fresh. Freezes each
    finished month the first time it is seen after the grace period (never again)."""
    from .. import views
    now = now_ms() if now is None else now
    since = int(views.record_since(rt) or 0)
    if not since:
        first = rt.db.one("SELECT MIN(created_at) AS t FROM signals WHERE status != 'INFO'") or {}
        since = int(first.get("t") or 0)
    if not since:
        return []
    saved: dict[str, Any] = dict(rt.db.get_setting(SETTING, {}) or {})
    out, changed = [], False
    key, cur = month_key(since), month_key(now)
    while key <= cur:
        a, b = month_bounds(key)
        if key in saved:
            out.append({**saved[key], "frozen": True})
        elif b + GRACE_MS <= now:
            m = {**build_month(rt, key, since), "frozen_at": now}
            saved[key] = m
            changed = True
            out.append({**m, "frozen": True})
        else:
            m = build_month(rt, key, since)
            # the running month (or one inside its grace period): fresh every time, clearly not final
            out.append({**m, "frozen": False, "in_progress": True})
        key = next_month(key)
    if changed:
        rt.db.set_setting(SETTING, saved)
    return out[::-1]


def days(rt, limit: int = MAX_DAYS) -> list[dict[str, Any]]:
    """One compact row per Dubai day with closed calls (for the period switch on Results: any range adds up exactly from
    these, however many signals the record holds): n closed, w won, net = sum of results after fees, roi / rn = sum and
    count of ROI figures, o = how they ended, best / worst of the day."""
    by: dict[str, list[dict[str, Any]]] = {}
    for x in _closed_rows(rt):
        by.setdefault(day_key(x["closed_at"]), []).append(x)
    out = []
    for d in sorted(by)[-limit:]:
        xs = by[d]
        o: dict[str, int] = {}
        for x in xs:
            o[x["status"]] = o.get(x["status"], 0) + 1
        rois = [x["roi"] for x in xs if x["roi"] is not None]
        slim = lambda x: {"symbol": x["symbol"], "timeframe": x["timeframe"], "side": x["side"], "return_pct": _r(x["net"])}  # noqa: E731
        out.append({"d": d, "n": len(xs), "w": sum(1 for x in xs if x["net"] > 0), "net": _r(sum(x["net"] for x in xs)),
                    "roi": _r(sum(rois), 2) if rois else None, "rn": len(rois), "o": o,
                    "best": slim(max(xs, key=lambda x: x["net"])), "worst": slim(min(xs, key=lambda x: x["net"]))})
    return out


def public(ms: list[dict[str, Any]]) -> dict[str, Any]:
    return {"method": METHOD_TEXT, "method_version": METHOD, "timezone": "Dubai (UTC+4)", "months": ms}
