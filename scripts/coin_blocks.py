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
    sig_rows = {r["id"]: r for r in db.query("SELECT id, timeframe, side, status, fill_status, created_at, filled_at, closed_at, "
                                             "exit_reason FROM signals WHERE symbol = ? AND created_at >= ?", (SYM, SINCE - 86400_000))}
    def callinfo(sid):
        c = sig_rows.get(sid) or db.one("SELECT id, timeframe, side, status, fill_status, created_at, filled_at, closed_at, exit_reason "
                                        "FROM signals WHERE id = ?", (sid,)) if sid else None
        if not c:
            return None
        return {"tf": c["timeframe"], "side": c["side"], "status": c["status"], "fill": c["fill_status"],
                "created": iso(c["created_at"]), "filled": iso(c["filled_at"]) if c["filled_at"] else None,
                "closed": iso(c["closed_at"]) if c["closed_at"] else None, "exit": c["exit_reason"]}
    for k in ("hesper_state", "laststand_state", "standbook_state"):
        v = db.get_setting(k, None) or {}
        ps = []
        for o in (v.get("positions") or []) + (v.get("pending") or []):
            if not isinstance(o, dict) or o.get("symbol") != SYM:
                continue
            sid = (o.get("info") or {}).get("signal_id")
            ps.append({"id": o.get("id"), "side": o.get("side"), "opened": iso(o.get("opened_at") or o.get("placed_at") or 0),
                       "sig": sid, "call": callinfo(sid)})
        out[k] = {"run": v.get("run"), "sol": ps, "taken_has": [x for x in (v.get("taken") or []) if x in sig_rows]}
    out["flag_remove_sol"] = db.get_setting("remove_sol_3dec_v37", None)
    try:
        out["removed"] = [{"id": r["id"], "at": iso(r["removed_at"])} for r in db.query("SELECT id, removed_at FROM removed_challenge_trades ORDER BY removed_at")][-10:]
    except Exception as exc:
        out["removed"] = str(exc)[:100]
    out["calls"] = [callinfo(i) | {"id": i} for i in sig_rows]
    for uid, st in (db.get_setting("member_stand_index", None) or {}).items() if False else []:
        pass
    rs = db.get_setting("risk_state", None) or {}
    out["copy_at"] = iso(int(rs.get("at") or 0)) if rs else None
    st = db.get_setting("step_times", None)
    try:
        last = st[-1] if isinstance(st, list) else st
        out["steps_last"] = {k: v for k, v in (last or {}).items() if k in ("at", "ts", "challenge_unfilled", "hesper", "laststand", "config")} \
            if isinstance(last, dict) else str(last)[:300]
        out["has_heal_step"] = "challenge_unfilled" in json.dumps(st)
    except Exception as exc:
        out["steps_last"] = str(exc)[:200]
    out["flags"] = {k: db.get_setting(k, None) for k in ("remove_sol_3dec_v37",)}
    import traceback
    try:
        from app.runtime import Runtime  # noqa
    except Exception:
        Runtime = None
    class _RT:
        pass
    rt = _RT(); rt.db = db
    try:
        from app.services import owner_removals as R
        out["heal_try"] = R.heal_unfilled(rt)
    except Exception:
        out["heal_err"] = traceback.format_exc()[-1500:]
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
