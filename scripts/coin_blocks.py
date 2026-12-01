"""Read-only: the story of one coin over the last days (owner, 1 Dec 2026: AAVE closed by the owner, then found running
again and closed in loss). Runs on a COPY of the engine state; prints times, statuses, exit reasons and results of every
row about the coin in every table (no entry / stop / target levels). Run from backend/."""
import json
import os
import sys
import time

sys.path.insert(0, os.getcwd())
from app.config import settings  # noqa: E402
from app.db import get_db  # noqa: E402

SYM = os.environ.get("COIN", "AAVE/USDT")
SINCE = int(os.environ.get("SINCE_MS", str(int(time.time() * 1000) - 3 * 86400_000)))
HIDE = {"entry", "stop", "tp1", "tp2", "tp3", "price", "exit", "qty", "stop0", "tp1_0", "fill_raw", "entry_zone_lo",
        "entry_zone_hi", "margin", "old", "new", "price_at_change", "payload", "info", "inputs", "features", "summary", "path", "result", "data"}
KEEP = {"id", "bot_id", "run", "signal_id", "timeframe", "side", "decision", "status", "fill_status", "created_at", "opened_at",
        "closed_at", "filled_at", "held_at", "exit_reason", "return_pct", "return_net_pct", "pnl", "r_multiple", "tp1_hit",
        "tp2_hit", "stop_hit", "reject_flag", "rule", "ts", "at", "field", "note", "leverage"}
TIME_COLS = ("created_at", "opened_at", "closed_at", "ts", "at", "updated_at", "filled_at", "held_at", "exit_at")


def iso(ms):
    try:
        return time.strftime("%m-%d %H:%M", time.gmtime(int(ms) / 1000)) + "Z"
    except Exception:
        return ms


def main():
    settings.ensure_dirs()
    db = get_db()
    out = {"coin": SYM, "since": iso(SINCE), "tables": {}}
    tables = [r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")]
    ids = set()
    for t in tables:
        cols = [r["name"] for r in db.query(f"PRAGMA table_info({t})")]
        if "symbol" not in cols or t.startswith(("archive_", "mkt_", "market_", "derivs", "funding", "flow")) or t in ("candles", "predictions", "m1_tail", "guardian_m1", "radar_opportunities", "model_versions", "analysis_results", "analyses", "forecasts", "features"):
            continue
        tc = next((c for c in TIME_COLS if c in cols), None)
        if not tc:
            continue
        try:
            extra = " AND side != 0" if "side" in cols else ""
            rows = db.query(f"SELECT * FROM {t} WHERE symbol = ? AND {tc} >= ?{extra} ORDER BY {tc}", (SYM, SINCE))
        except Exception as exc:
            out["tables"][t] = f"error {exc}"
            continue
        keep = []
        for r in rows[:80]:
            d = {}
            for c in cols:
                if c in HIDE or c in ("symbol",) or c not in KEEP:
                    continue
                v = r[c]
                d[c] = iso(v) if c in TIME_COLS and v else v
            if "payload" in cols and r["payload"]:
                try:
                    p = json.loads(r["payload"])
                    d["p"] = {k: p.get(k) for k in ("grade", "exit_reason", "admin_close", "horizon_bars", "closed_by", "reopened")
                              if k in p}
                except Exception:
                    pass
            if "info" in cols and r["info"]:
                try:
                    p = json.loads(r["info"])
                    d["i"] = {k: p.get(k) for k in ("signal_id", "timeframe", "grade", "exit_reason", "admin_close", "record_id")
                              if k in p}
                except Exception:
                    pass
            if "id" in cols:
                ids.add(r["id"])
            keep.append(d)
        if keep:
            out["tables"][t] = keep
    adj = []
    for r in db.query("SELECT signal_id, at, field, note, by FROM signal_adjustments WHERE at >= ? ORDER BY at", (SINCE,)):
        if r["signal_id"] in ids:
            adj.append({"signal_id": r["signal_id"], "at": iso(r["at"]), "field": r["field"], "note": (r["note"] or "")[:80]})
    out["adjustments"] = adj
    for k in ("laststand_state", "hesper_state"):
        v = db.get_setting(k, None) or {}
        opens = [{"sym": o.get("symbol"), "opened": iso(o.get("opened_at") or 0), "sig": o.get("signal_id")} for o in
                 (v.get("opens") or ([v.get("position")] if v.get("position") else [])) if isinstance(o, dict)]
        out[k] = {"run": v.get("run"), "opens": opens, "pause_until": v.get("pause_until"), "idle": v.get("idle")}
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
