"""Owner-requested removals of specific calls (testing mode). Owner, 25 Nov 2026: "we were fixing that coin and this
happened, so let's remove this trade - we are in testing mode - so it's ok" + "the other Anthropic entry remove it
from data": the two ANTHROPIC/USDT calls published on 25 Nov 2026 (Dubai) are taken out of the record, the bots'
books and both challenges, and the balances set back as if they had not been taken. This is an explicit owner
exception to the ground rule (losing trades are never removed); nothing is truly deleted: every removed row is copied
to a `removed_*` table with the reason first. Runs once (flag in worker.MIGRATION_FLAGS)."""
from __future__ import annotations

from typing import Any

from ..db import dumps, loads, now_ms

REASON = "owner removal 25 Nov 2026 (testing mode, Anthropic calls)"
SYMBOL = "ANTHROPIC/USDT"
FROM_MS, TO_MS = 1795550400000, 1795633200000      # 25 Nov 2026 00:00 -> 23:00 Dubai


def _keep(db: Any, table: str, src: str, row: dict[str, Any]) -> None:
    db.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, source TEXT, removed_at INTEGER, reason TEXT, row TEXT)")
    db.execute(f"INSERT INTO {table} (id, source, removed_at, reason, row) VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
               (f"{src}:{row.get('id')}", src, now_ms(), REASON, dumps(row)))


def remove_anthropic_25nov(rt: Any) -> dict[str, Any]:
    db = rt.db
    calls = db.query("SELECT * FROM signals WHERE symbol = ? AND side != 0 AND created_at >= ? AND created_at < ?",
                     (SYMBOL, FROM_MS, TO_MS))
    out: dict[str, Any] = {"calls": [], "bot_trades": [], "challenge": []}
    ids = {c["id"] for c in calls}
    for c in calls:
        _keep(db, "removed_record", "signals", c)
        db.execute("DELETE FROM signals WHERE id = ?", (c["id"],))
        out["calls"].append({"tf": c["timeframe"], "status": c["status"]})
    # bots: trades / open positions taken from these calls (same coin, side, timeframe, opened around the call)
    for row in db.query("SELECT id, config, state FROM bots"):
        cfg, state = loads(row["config"], {}), loads(row["state"], {})
        for c in calls:
            if cfg.get("timeframe") != c["timeframe"]:
                continue
            lo, hi = int(c["created_at"]) - 15 * 60_000, int(c["created_at"]) + 30 * 60_000
            for t in db.query("SELECT * FROM bot_trades WHERE bot_id = ? AND symbol = ? AND side = ? AND opened_at BETWEEN ? AND ?",
                              (cfg["id"], SYMBOL, int(c["side"]), lo, hi)):
                pnl = float(t["pnl"] or 0.0)
                _keep(db, "removed_bot_trades", cfg["id"], t)
                db.execute("DELETE FROM bot_trades WHERE id = ?", (t["id"],))
                state["cash"] = float(state.get("cash", 0.0)) - pnl
                db.execute("UPDATE bot_equity SET equity = equity - ? WHERE bot_id = ? AND ts >= ?", (pnl, cfg["id"], int(t["closed_at"])))
                out["bot_trades"].append({"bot": cfg["id"], "pnl": round(pnl, 2)})
            for p in list(state.get("positions") or []):
                if p.get("symbol") == SYMBOL and lo <= int(p.get("opened_at") or 0) <= hi:
                    share = float(p.get("qty_open") or 0.0) / float(p.get("qty") or 1.0)
                    state["cash"] = float(state.get("cash", 0.0)) + float(p.get("margin") or 0.0) * share - float(p.get("realized") or 0.0)
                    state["positions"].remove(p)
                    out["bot_trades"].append({"bot": cfg["id"], "open_position_removed": True})
        db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))
    # both challenges: trades from these calls; later trades of the same run and the balance shifted back
    from .hesper import Hesper, LastStand
    for cls in (Hesper, LastStand):
        st = dict(db.get_setting(cls.STATE_KEY, None) or {})
        try:
            trades = db.query(f"SELECT * FROM {cls.TRADES} WHERE symbol = ? AND opened_at >= ? AND opened_at < ?",
                              (SYMBOL, FROM_MS, TO_MS))
        except Exception:
            trades = []
        for t in trades:
            if t.get("signal_id") and t["signal_id"] not in ids:
                continue
            pnl, run = float(t["pnl"] or 0.0), int(t["run"])
            _keep(db, "removed_challenge_trades", cls.BOT_ID, t)
            db.execute(f"DELETE FROM {cls.TRADES} WHERE id = ?", (t["id"],))
            db.execute(f"UPDATE {cls.TRADES} SET balance_before = balance_before - ?, balance_after = balance_after - ? "
                       f"WHERE run = ? AND closed_at > ?", (pnl, pnl, run, int(t["closed_at"])))
            r = db.one(f"SELECT trades, wins FROM {cls.RUNS} WHERE run = ?", (run,))
            if r:
                db.execute(f"UPDATE {cls.RUNS} SET trades = ?, wins = ? WHERE run = ?",
                           (max(0, int(r["trades"] or 0) - 1), max(0, int(r["wins"] or 0) - (1 if pnl > 0 else 0)), run))
            if st and int(st.get("run") or 0) == run:
                st["cash"] = float(st.get("cash", 0.0)) - pnl
                st["trades"] = max(0, int(st.get("trades", 0)) - 1)
                st["wins"] = max(0, int(st.get("wins", 0)) - (1 if pnl > 0 else 0))
                if "equity" in st:
                    st["equity"] = float(st["equity"]) - pnl
                st["taken"] = [x for x in (st.get("taken") or []) if x not in ids]
            out["challenge"].append({"who": cls.BOT_ID, "run": run, "pnl": round(pnl, 2)})
        if st:
            db.set_setting(cls.STATE_KEY, st)
    return out


def remove_paxg_bot_trade_24nov(rt: Any) -> list[dict[str, Any]]:
    """Owner, 25 Nov 2026 (testing mode): the 15m bot's PAXG trade opened 24 Nov 20:29 Dubai (break-even stop, made
    with the bot's old targets before it mirrored the record) is removed; cash and later equity points set back."""
    db = rt.db
    out = []
    for t in db.query("SELECT * FROM bot_trades WHERE bot_id = 'futures-signal-ab-15m' AND symbol = 'PAXG/USDT' "
                      "AND exit_reason = 'breakeven stop' AND opened_at BETWEEN 1795537200000 AND 1795538400000"):
        pnl = float(t["pnl"] or 0.0)
        _keep(db, "removed_bot_trades", t["bot_id"], t)
        db.execute("DELETE FROM bot_trades WHERE id = ?", (t["id"],))
        row = db.one("SELECT id, state FROM bots WHERE id = ?", (t["bot_id"],))
        if row:
            st = loads(row["state"], {})
            st["cash"] = float(st.get("cash", 0.0)) - pnl
            db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(st), row["id"]))
        db.execute("UPDATE bot_equity SET equity = equity - ? WHERE bot_id = ? AND ts >= ?", (pnl, t["bot_id"], int(t["closed_at"])))
        out.append({"bot": t["bot_id"], "pnl": round(pnl, 2)})
    return out


WAIT_REASON = "owner removal 26 Nov 2026 (testing mode): calls waiting for entry and the ENA challenge trade made during the updates"
UPDATES_FROM_MS = 1795615200000                      # 25 Nov 2026 18:00 Dubai (updates night) -> the run time


def remove_waiting_and_ena_26nov(rt: Any, now: int | None = None) -> dict[str, Any]:
    """Owner, 26 Nov 2026: "remove them and let's wait for fresh signals". (1) Every record call still WAITING for its
    entry (fill_status PENDING) published since the updates began is taken out (it never filled, so no result changes),
    with the bots' / challenges' waiting orders for it (reserved cash returned). (2) The ENA/USDT trade(s) the challenges
    took in that window are taken out and the run's balance set back as if never taken (an open one: margin and fees
    returned). Copies of every row go to `removed_*` first. Runs once (flag in worker.MIGRATION_FLAGS)."""
    global REASON
    old, REASON = REASON, WAIT_REASON
    try:
        return _remove_waiting_and_ena(rt, int(now or now_ms()))
    finally:
        REASON = old


def _remove_waiting_and_ena(rt: Any, now: int) -> dict[str, Any]:
    db = rt.db
    out: dict[str, Any] = {"waiting": [], "orders": [], "ena": []}
    waiting = db.query("SELECT * FROM signals WHERE side != 0 AND fill_status = 'PENDING' AND created_at >= ? AND created_at <= ?",
                       (UPDATES_FROM_MS, now))
    ids = {c["id"] for c in waiting}
    for c in waiting:
        _keep(db, "removed_record", "signals", c)
        db.execute("DELETE FROM signals WHERE id = ?", (c["id"],))
        out["waiting"].append({"symbol": c["symbol"], "tf": c["timeframe"]})
    keys = {(c["symbol"], int(c["side"]), c["timeframe"]) for c in waiting}

    def drop_orders(state: dict[str, Any], who: str, tf: str | None) -> None:
        for o in list(state.get("pending") or []):
            info = o.get("info") or {}
            sid = info.get("signal_id")
            otf = info.get("timeframe") or tf
            mine = (sid in ids) if sid else ((o.get("symbol"), int(o.get("side") or 0), otf) in keys
                                             and int(o.get("placed_at") or 0) >= UPDATES_FROM_MS)
            if mine:
                state["cash"] = float(state.get("cash", 0.0)) + float(o.get("reserved") or 0.0)
                state["pending"].remove(o)
                out["orders"].append({"who": who, "symbol": o.get("symbol")})

    for row in db.query("SELECT id, config, state FROM bots"):
        cfg, state = loads(row["config"], {}), loads(row["state"], {})
        n = len(state.get("pending") or [])
        drop_orders(state, cfg.get("id", row["id"]), cfg.get("timeframe"))
        if len(state.get("pending") or []) != n:
            db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))

    from .hesper import Hesper, LastStand
    sym = "ENA/USDT"
    for cls in (Hesper, LastStand):
        st = dict(db.get_setting(cls.STATE_KEY, None) or {})
        if st:
            st.setdefault("pending", [])
            drop_orders(st, cls.BOT_ID, None)
            for p in list(st.get("positions") or []):            # an ENA trade still open
                if p.get("symbol") == sym and int(p.get("opened_at") or 0) >= UPDATES_FROM_MS:
                    share = float(p.get("qty_open") or 0.0) / float(p.get("qty") or 1.0)
                    st["cash"] = float(st.get("cash", 0.0)) + float(p.get("margin") or 0.0) * share - float(p.get("realized") or 0.0)
                    st["positions"].remove(p)
                    _keep(db, "removed_challenge_trades", cls.BOT_ID, {"id": p.get("id"), "open_position": p})
                    out["ena"].append({"who": cls.BOT_ID, "open": True})
        try:
            trades = db.query(f"SELECT * FROM {cls.TRADES} WHERE symbol = ? AND opened_at >= ?", (sym, UPDATES_FROM_MS))
        except Exception:
            trades = []
        for t in trades:                                          # an ENA trade already closed
            pnl, run = float(t["pnl"] or 0.0), int(t["run"])
            _keep(db, "removed_challenge_trades", cls.BOT_ID, t)
            db.execute(f"DELETE FROM {cls.TRADES} WHERE id = ?", (t["id"],))
            db.execute(f"UPDATE {cls.TRADES} SET balance_before = balance_before - ?, balance_after = balance_after - ? "
                       f"WHERE run = ? AND closed_at > ?", (pnl, pnl, run, int(t["closed_at"])))
            r = db.one(f"SELECT trades, wins FROM {cls.RUNS} WHERE run = ?", (run,))
            if r:
                db.execute(f"UPDATE {cls.RUNS} SET trades = ?, wins = ? WHERE run = ?",
                           (max(0, int(r["trades"] or 0) - 1), max(0, int(r["wins"] or 0) - (1 if pnl > 0 else 0)), run))
            if st and int(st.get("run") or 0) == run:
                st["cash"] = float(st.get("cash", 0.0)) - pnl
                st["trades"] = max(0, int(st.get("trades", 0)) - 1)
                st["wins"] = max(0, int(st.get("wins", 0)) - (1 if pnl > 0 else 0))
                if "equity" in st:
                    st["equity"] = float(st["equity"]) - pnl
            out["ena"].append({"who": cls.BOT_ID, "run": run, "pnl": round(pnl, 2)})
        if st:
            db.set_setting(cls.STATE_KEY, st)
    return out


SOL_REASON = ("owner removal 3 Dec 2026: SOL challenge entry taken while the record call was still waiting for its entry "
              "(challenge bug fixed the same day)")
SOL_SYMBOL = "SOL/USDT"
SOL_FROM_MS = 1796241600000                          # 3 Dec 2026 00:00 Dubai


def remove_unfilled_sol_3dec(rt: Any) -> dict[str, Any]:
    """Owner, 3 Dec 2026: "remove this entry right away from all the challenges - I can't close it because it's not taken
    by the system bots yet". The challenges (Hesper, Last Stand, the members' Last Stand book and every member's run)
    entered a grade-A SOL/USDT call at market while the record was still waiting for its entry. Each such entry is taken
    out and the balance set back as if never taken (open: margin and fees back; closed: its result and the later balances
    of the run). The call stays in the record (still waiting); the call id leaves `taken`, so the fixed challenges enter it
    only if the record's entry is reached. Copies go to `removed_*` first. Runs once (flag in worker.MIGRATION_FLAGS)."""
    global REASON
    old, REASON = REASON, SOL_REASON
    try:
        return _remove_unfilled_sol(rt)
    finally:
        REASON = old


def _wrong(db: Any, sid: str | None, opened_at: int, strict: bool = True) -> bool:
    """The challenge entered before the record's entry was reached (or the call never filled). strict=False: only a call
    that is still not FILLED now (the every-round check never touches a position whose call has since filled)."""
    if not sid:
        return False
    c = db.one("SELECT fill_status, filled_at FROM signals WHERE id = ?", (sid,))
    if not c:
        return False
    if c.get("fill_status") != "FILLED":
        return True
    return strict and c.get("filled_at") is not None and int(c["filled_at"]) > int(opened_at)


def heal_unfilled(rt: Any) -> dict[str, Any]:
    """Every engine round (owner, 4 Dec 2026: the SOL 3d entry was still in the challenges the next morning - the one-time
    removal's result was lost with a state copy while its done-flag survived in Firestore). Any OPEN challenge position
    (Hesper, Last Stand, the members' book and every member run) whose record call is still not FILLED is taken out as if
    never taken; since 3 Dec the challenges only enter FILLED calls, so such a position can only be a leftover. Idempotent."""
    global REASON
    old, REASON = REASON, "a challenge position whose record call never reached its entry (removed by the every-round check)"
    try:
        return _remove_unfilled_sol(rt, symbol=None, since=0, closed=False, strict=False)
    finally:
        REASON = old


def _remove_unfilled_sol(rt: Any, symbol: str | None = SOL_SYMBOL, since: int | None = None, closed: bool = True,
                         strict: bool = True) -> dict[str, Any]:
    since = SOL_FROM_MS if since is None else since
    db = rt.db
    out: dict[str, Any] = {"open": [], "closed": [], "members": []}
    from .hesper import Hesper, LastStand
    from . import mystand as MS
    ids: set[str] = set()
    book_refs: dict[str, dict[str, Any]] = {}
    for cls in (Hesper, LastStand, MS.CallBook):
        st = dict(db.get_setting(cls.STATE_KEY, None) or {})
        for p in list(st.get("positions") or []):
            sid = (p.get("info") or {}).get("signal_id")
            if (symbol and p.get("symbol") != symbol) or int(p.get("opened_at") or 0) < since \
                    or not _wrong(db, sid, int(p.get("opened_at") or 0), strict):
                continue
            ids.add(sid)
            if cls is MS.CallBook:
                book_refs[p["id"]] = dict(p)
            share = float(p.get("qty_open") or 0.0) / float(p.get("qty") or 1.0)
            st["cash"] = float(st.get("cash", 0.0)) + float(p.get("margin") or 0.0) * share - float(p.get("realized") or 0.0)
            st["positions"].remove(p)
            _keep(db, "removed_challenge_trades", cls.BOT_ID, {"id": p.get("id"), "open_position": p})
            out["open"].append({"who": cls.BOT_ID})
        try:
            trades = db.query(f"SELECT * FROM {cls.TRADES} WHERE symbol = ? AND opened_at >= ?", (symbol, since)) if closed else []
        except Exception:
            trades = []
        for t in trades:
            if not _wrong(db, t.get("signal_id"), int(t["opened_at"])):
                continue
            ids.add(t["signal_id"])
            if cls is MS.CallBook:
                book_refs[t["id"]] = dict(t)
            pnl, run = float(t["pnl"] or 0.0), int(t["run"])
            _keep(db, "removed_challenge_trades", cls.BOT_ID, t)
            db.execute(f"DELETE FROM {cls.TRADES} WHERE id = ?", (t["id"],))
            db.execute(f"UPDATE {cls.TRADES} SET balance_before = balance_before - ?, balance_after = balance_after - ? "
                       f"WHERE run = ? AND closed_at > ?", (pnl, pnl, run, int(t["closed_at"])))
            r = db.one(f"SELECT trades, wins FROM {cls.RUNS} WHERE run = ?", (run,))
            if r:
                db.execute(f"UPDATE {cls.RUNS} SET trades = ?, wins = ? WHERE run = ?",
                           (max(0, int(r["trades"] or 0) - 1), max(0, int(r["wins"] or 0) - (1 if pnl > 0 else 0)), run))
            if st and int(st.get("run") or 0) == run:
                st["cash"] = float(st.get("cash", 0.0)) - pnl
                st["trades"] = max(0, int(st.get("trades", 0)) - 1)
                st["wins"] = max(0, int(st.get("wins", 0)) - (1 if pnl > 0 else 0))
                if "equity" in st:
                    st["equity"] = float(st["equity"]) - pnl
            out["closed"].append({"who": cls.BOT_ID, "run": run, "pnl": round(pnl, 2)})
        if st and (ids or out["open"] or out["closed"]):
            st["taken"] = [x for x in (st.get("taken") or []) if x not in ids]
            db.set_setting(cls.STATE_KEY, st)
    # members' own Last Stand runs: their share of the book position
    if book_refs:
        now = now_ms()
        for uid, st in MS.all_states(db).items():
            changed = False
            for q in list(st.get("positions") or []):
                p = book_refs.get(q.get("ref"))
                if p is None or "qty_open" not in p:
                    continue
                k = float(q["k"])
                st["cash"] = float(st.get("cash") or 0.0) + k * (float(p["qty"]) * MS._coll(p) + MS._entry_fee(p))   # its `back` leaves with q
                st["positions"].remove(q)
                _keep(db, "removed_challenge_trades", f"member:{uid}", {"id": f"{uid}|{q['ref']}", "open_position": q})
                out["members"].append({"open": True})
                changed = True
            for ref in book_refs:
                for t in db.query("SELECT * FROM member_stand_trades WHERE uid = ? AND id LIKE ?", (uid, f"%|{ref}")):
                    pnl = float(t["pnl"] or 0.0)
                    _keep(db, "removed_challenge_trades", f"member:{uid}", t)
                    db.execute("DELETE FROM member_stand_trades WHERE id = ?", (t["id"],))
                    db.execute("UPDATE member_stand_trades SET balance_before = balance_before - ?, balance_after = balance_after - ? "
                               "WHERE uid = ? AND run = ? AND closed_at > ?", (pnl, pnl, uid, int(t["run"]), int(t["closed_at"])))
                    if not st.get("idle") and int(st.get("run") or 0) == int(t["run"]):
                        st["cash"] = float(st.get("cash") or 0.0) - pnl
                        st["trades"] = max(0, int(st.get("trades") or 0) - 1)
                        st["wins"] = max(0, int(st.get("wins") or 0) - (1 if pnl > 0 else 0))
                    out["members"].append({"closed": True})
                    changed = True
            if changed:
                MS.save(db, uid, st, now)
    return out
