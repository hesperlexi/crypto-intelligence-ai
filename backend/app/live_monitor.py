"""Read-only live monitor for the weekly check-up (owner, 2 Dec 2026).

The research tools work on `research_verdict.frozen_copy`, which removes everything from the forward holdout
(26 Nov 2026) on, so they no longer see new results. This report shows the LIVE record the way the Results page does,
for monitoring only: it is NOT a research input and must never be used to choose or tune a rule (that would spend the
holdout). Promotions still need `research_verdict` + `read_holdout_once`.

Per timeframe since the record start and over the last 7 days: published calls (open, closed, won, avg / total net R,
long / short), calls each filter held back (rejected_signals, followed with the record's rules), and each bot's closed
trades (count, won, P/L, avg R). Counts and R only - no coin + side, no levels.
python -m app.live_monitor --out x.json"""
from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from .db import Database
from . import research_guard15 as G

DAY = 86_400_000
MONITORING_NOTE = "Monitoring only: live results as on the Results page. Not for choosing or tuning rules (holdout)."


def _copy(db_url: str) -> str:
    """A private read-only snapshot of the engine state (nothing is stripped, nothing is written to the source)."""
    path = db_url.replace("sqlite:///", "")
    tmp = Path(tempfile.mkdtemp(prefix="live-monitor-")) / "copy.db"
    src = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    dst = sqlite3.connect(str(tmp))
    src.backup(dst)
    src.close()
    dst.close()
    return f"sqlite:///{tmp}"


def _closed_r(rows: list[dict]) -> list[float]:
    from .services import tracking
    closed = set(tracking.CLOSED_STATUSES)
    return [x for x in (G._r(r) for r in rows if r.get("status") in closed and r.get("fill_status") != "NOT_FILLED")
            if x is not None]


def _side(r: dict) -> str:
    s = r.get("side")
    try:
        return "long" if int(s) > 0 else "short"
    except (TypeError, ValueError):
        return "long" if str(s).upper() in ("LONG", "BUY") else "short"


def window(db: Database, since: int, clause: str = "1=1", args: tuple = ()) -> dict[str, Any]:
    from .services import tracking
    closed = set(tracking.CLOSED_STATUSES)
    pub_all = db.query(f"SELECT * FROM signals WHERE side != 0 AND created_at >= ? AND {clause}", (since, *args))
    rej_all = db.query("SELECT * FROM rejected_signals WHERE created_at >= ?", (since,))
    out: dict[str, Any] = {}
    for tf in sorted({r["timeframe"] for r in pub_all + rej_all}):
        pub = [r for r in pub_all if r["timeframe"] == tf]
        rej = [r for r in rej_all if r["timeframe"] == tf]
        by = {}
        for flag in sorted({r.get("reject_flag") or "?" for r in rej}):
            rows = [r for r in rej if (r.get("reject_flag") or "?") == flag]
            by[flag] = {"held_back": len(rows), **G._stats(_closed_r(rows))}
        out[tf] = {"published": {"calls": len(pub), "open": sum(r.get("status") not in closed for r in pub),
                                 "long": sum(_side(r) == "long" for r in pub), "short": sum(_side(r) == "short" for r in pub),
                                 **G._stats(_closed_r(pub))},
                   "held_back_by_filter": by}
    total = _closed_r(pub_all)
    return {"by_tf": out, "all_published": {"calls": len(pub_all), **G._stats(total)}}


def bots(db: Database, since: int) -> dict[str, Any]:
    out = {}
    for t in db.query("SELECT bot_id, pnl, r_multiple, return_pct FROM bot_trades WHERE closed_at >= ?", (since,)):
        b = out.setdefault(t["bot_id"], {"trades": 0, "won": 0, "pnl": 0.0, "_r": []})
        b["trades"] += 1
        b["won"] += float(t["pnl"] or 0) > 0
        b["pnl"] += float(t["pnl"] or 0)
        if t.get("r_multiple") is not None:
            b["_r"].append(float(t["r_multiple"]))
    for b in out.values():
        rs = b.pop("_r")
        b["pnl"] = round(b["pnl"], 2)
        b["avg_r"] = round(sum(rs) / len(rs), 3) if rs else None
    return dict(sorted(out.items()))


def run(db: Database, now: int | None = None) -> dict[str, Any]:
    from . import views
    from .services.runtime import Runtime

    class _P:
        name = "binance"
    rt = Runtime(db, _P())
    now = now or int(time.time() * 1000)
    clause, args = views.record_clause(rt)
    start = views.record_since(rt)
    week = now - 7 * DAY
    return {"ok": True, "note": MONITORING_NOTE, "at": now, "record_since": start,
            "since_record_start": window(db, start, clause, args),
            "last_7_days": window(db, max(week, start), clause, args),
            "bots_since_record_start": bots(db, start), "bots_last_7_days": bots(db, max(week, start)),
            "filter_off_revoked_15m": db.get_setting("filter_off_revoked|15m", None)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="sqlite:///./data/crypto_ai.db")
    ap.add_argument("--out", default="-")
    a = ap.parse_args()
    out = run(Database(_copy(a.db)))
    s = json.dumps(out, indent=1, default=str)
    print(s) if a.out == "-" else open(a.out, "w").write(s)


if __name__ == "__main__":
    main()
