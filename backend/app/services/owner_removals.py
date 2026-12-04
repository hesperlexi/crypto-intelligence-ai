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


# ---- owner restore, 4 Dec 2026 ------------------------------------------------------------------------------------
SUI = "SUI/USDT"
SUI_ENTRY, SUI_TP2 = 0.6456, 0.6347                  # from the Telegram post (owner): short, 15M, held 1 h, TP2 hit
SUI_BOT_MOVE = 1.40                                   # the bots' blended price move (owner): 0.75 x TP1 + 0.25 x TP2
SUI_FROM, SUI_TO = 1796363100000, 1796370300000      # bar opens 4 Dec 05:45Z .. 07:45Z (lost window 06:00Z-09:55Z)


def sui_levels() -> dict[str, float]:
    """TP1 / stop solved from the post: TP2 move m2 = 1.688 %, bots' 1.40 % = 0.75 m1 + 0.25 m2 -> m1 = 1R; TP3 = 2R
    (never reached; the lowest TP3 the target rules allow)."""
    m2 = (SUI_ENTRY - SUI_TP2) / SUI_ENTRY * 100
    m1 = (SUI_BOT_MOVE - 0.25 * m2) / 0.75
    r = SUI_ENTRY * m1 / 100
    return {"entry": SUI_ENTRY, "stop": round(SUI_ENTRY + r, 6), "tp1": round(SUI_ENTRY - r, 6), "tp2": SUI_TP2,
            "tp3": round(SUI_ENTRY - 2 * r, 6)}


def restore_sui_4dec(rt: Any) -> dict[str, Any]:
    """Owner, 4 Dec 2026: the 15M SUI short (posted on Telegram 12:42 Dubai) was lost when GitHub evicted the newest
    engine-state copies and the engine restarted on an older one. It is put back from the post: the publication candle
    is the 15m bar in the lost window whose close is nearest the posted entry and from which the engine's own follow-up
    (normal rules, stored candles) reaches TP2 and closes in profit within 2 h. Levels the post did not show (stop, TP1,
    TP3) are solved from the post and the bots' figure (`sui_levels`) and marked estimated. Then the 15M signal bot and
    both challenges get the closed trade, sized by their own rules at today's balances. Everything carries
    `restored`. Nothing is written when no candle reproduces the post."""
    from ..db import dumps, loads, new_id
    from . import tracking
    from ..engine.futures import signal_leverage
    db = rt.db
    lv = sui_levels()
    if db.one("SELECT id FROM signals WHERE symbol = ? AND timeframe = '15m' AND side = -1 AND created_at BETWEEN ? AND ? "
              "AND status != 'INFO'", (SUI, SUI_FROM, SUI_TO + 3_600_000)):
        return {"skipped": "a SUI 15m short already exists in the window"}
    bars = db.query("SELECT ts, close FROM market_data WHERE symbol = ? AND timeframe = '15m' AND ts BETWEEN ? AND ? "
                    "ORDER BY ABS(close - ?)", (SUI, SUI_FROM, SUI_TO, SUI_ENTRY))
    tried = []
    for b in bars[:8]:
        if abs(float(b["close"]) - SUI_ENTRY) / SUI_ENTRY > 0.004:
            break
        created = int(b["ts"]) + 15 * 60_000 + 60_000
        sid = new_id()
        lev = signal_leverage(lv["entry"], lv["stop"], symbol=SUI, grade="A", timeframe="15m")
        payload = {"grade": "A", "horizon_bars": tracking.horizon_for("15m"), "leverage": lev,
                   "manage": tracking.manage_params(db), "live_price": SUI_ENTRY,
                   "restored": {"source": "Telegram post 4 Dec 2026 12:42 Dubai (owner)",
                                "why": "lost when the engine restarted on an older saved copy",
                                "estimated": ["stop", "tp1", "tp3", "created_at"]}}
        db.execute("DELETE FROM signals WHERE symbol = ? AND timeframe = '15m' AND bar_ts = ? AND status = 'INFO'", (SUI, int(b["ts"])))
        db.execute("INSERT INTO signals (id, created_at, symbol, timeframe, bar_ts, signal, decision, price, side, entry, stop, "
                   "tp1, tp2, tp3, rr, status, payload, fill_status, filled_at, peak_r, peak_pct, managed, app_version, "
                   "engine_version) VALUES (?, ?, ?, '15m', ?, 'SELL', 'SELL', ?, -1, ?, ?, ?, ?, ?, ?, 'OPEN', ?, 'FILLED', ?, "
                   "0, 0, 0, 'restored', 'restored') ON CONFLICT (symbol, timeframe, bar_ts) DO NOTHING",
                   (sid, created, SUI, int(b["ts"]), SUI_ENTRY, lv["entry"], lv["stop"], lv["tp1"], lv["tp2"], lv["tp3"],
                    round(0.5 + 0.25 * (SUI_ENTRY - SUI_TP2) / (lv["stop"] - SUI_ENTRY) + 0.5, 2), dumps(payload), created))
        if not db.one("SELECT id FROM signals WHERE id = ?", (sid,)):
            continue
        tracking.update_signal_outcomes(rt, ids=[sid])
        row = db.one("SELECT * FROM signals WHERE id = ?", (sid,))
        net = tracking.net_pct(row) if row and row.get("closed_at") else None
        ok = (row and row["status"] in ("TP2", "TP3") and row.get("closed_at") and net is not None and net > 0
              and int(row["closed_at"]) - created <= 2 * 3_600_000 and int(row["closed_at"]) <= 1796373720000)      # posted 12:42 Dubai = 08:42Z
        tried.append({"bar": int(b["ts"]), "status": row and row["status"], "closed": row and row.get("closed_at"),
                      "net": net})
        if not ok:
            db.execute("DELETE FROM signals WHERE id = ?", (sid,))
            continue
        out = {"signal": sid, "created_at": created, "closed_at": int(row["closed_at"]), "status": row["status"],
               "net_pct": round(float(net), 4), "gross_pct": float(row["return_pct"]), "tried": tried,
               "bots": [], "challenges": []}
        _restore_books(rt, row, lev, out)
        return out
    return {"skipped": "no candle reproduces the post", "tried": tried}


def _restore_books(rt: Any, row: dict[str, Any], lev: float | None, out: dict[str, Any]) -> None:
    from ..db import dumps, loads
    from . import tracking
    from .hesper import Hesper, LastStand
    db = rt.db
    entry, stop = float(row["entry"]), float(row["stop"])
    d = abs(stop - entry)
    net = float(tracking.net_pct(row))
    opened, closed = int(row["created_at"]), int(row["closed_at"])
    tag = {"restored": True, "signal_id": row["id"], "source": "Telegram post 4 Dec 2026 (owner)"}
    for b in db.query("SELECT id, config, state FROM bots"):
        cfg, state = loads(b["config"], {}), loads(b["state"], {})
        if cfg.get("mode") != "decision" or cfg.get("timeframe") != "15m" or cfg.get("demo_only") or cfg.get("test_only") \
                or "A" not in str(cfg.get("grades", "A")) or cfg.get("tp1_r"):
            continue
        eq_row = db.one("SELECT equity FROM bot_equity WHERE bot_id = ? AND ts <= ? ORDER BY ts DESC LIMIT 1", (cfg["id"], opened))
        eq = float(eq_row["equity"]) if eq_row else float(state.get("cash", 0.0))
        qty = eq * float(cfg.get("risk_per_trade_pct", 1.0)) / 100 / d
        notional = qty * entry
        blev = float(min(float(cfg.get("leverage") or 20), lev or 20))
        pnl = notional * net / 100
        tid = f"restored-{row['id'][:12]}"
        db.execute("INSERT INTO bot_trades (id, bot_id, symbol, side, opened_at, closed_at, entry, exit, qty, pnl, fees, "
                   "return_pct, r_multiple, exit_reason, correct, info) VALUES (?, ?, ?, -1, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                   "'restored (Telegram post)', 1, ?) ON CONFLICT (id) DO NOTHING",
                   (tid, cfg["id"], SUI, opened, closed, entry, entry * (1 - float(row["return_pct"]) / 100), qty, pnl,
                    notional * float(row.get("cost_pct") or 0.15) / 100, net, pnl / (qty * d),
                    dumps({**tag, "market": "futures", "leverage": blev, "margin": notional / blev, "tp_hit": 2,
                           "roe_pct": pnl / (notional / blev) * 100, "grade": "A"})))
        state["cash"] = float(state.get("cash", 0.0)) + pnl
        db.execute("UPDATE bot_equity SET equity = equity + ? WHERE bot_id = ? AND ts >= ?", (pnl, cfg["id"], closed))
        db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), b["id"]))
        out["bots"].append({"bot": cfg["id"], "pnl": round(pnl, 2)})
    for cls in (Hesper, LastStand):
        st = dict(db.get_setting(cls.STATE_KEY, None) or {})
        if not st or st.get("idle") or int(st.get("run_started_at") or st.get("started_at") or 0) > opened:
            continue
        run = int(st.get("run") or 0)
        before = db.one(f"SELECT balance_after FROM {cls.TRADES} WHERE run = ? AND closed_at <= ? ORDER BY closed_at DESC LIMIT 1",
                        (run, opened))
        bal = float(before["balance_after"]) if before else float(st.get("cash", 0.0))
        clev = float(cls._leverage(cls.__new__(cls), entry, stop, {"symbol": SUI, "payload": {"grade": "A"}}, "15m") or 10)
        qty = bal * float(cls.RISK_PCT or 10) / 100 / d
        notional = qty * entry
        margin = notional / clev
        if margin > bal * 0.95:                 # margin <= free cash (approximate: the balance before the trade)
            margin = bal * 0.95
            notional = margin * clev
            qty = notional / entry
        pnl = notional * net / 100
        tid = f"restored-{cls.BOT_ID}-{row['id'][:10]}"
        db.execute(f"INSERT INTO {cls.TRADES} (id, run, signal_id, symbol, timeframe, side, leverage, opened_at, closed_at, "
                   "entry, exit, qty, margin, pnl, fees, funding, roi_pct, exit_reason, tp_hit, balance_before, balance_after, "
                   "info) VALUES (?, ?, ?, ?, '15m', -1, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 'restored (Telegram post)', 2, ?, ?, ?) "
                   "ON CONFLICT (id) DO NOTHING",
                   (tid, run, row["id"], SUI, clev, opened, closed, entry, entry * (1 - float(row["return_pct"]) / 100), qty,
                    margin, pnl, pnl / margin * 100, bal, bal + pnl,
                    dumps({**tag, "grade": "A", "stop0": stop, "targets": [row["tp1"], row["tp2"], row["tp3"]]})))
        db.execute(f"UPDATE {cls.TRADES} SET balance_before = balance_before + ?, balance_after = balance_after + ? "
                   "WHERE run = ? AND closed_at > ? AND id != ?", (pnl, pnl, run, closed, tid))
        r = db.one(f"SELECT trades, wins FROM {cls.RUNS} WHERE run = ?", (run,))
        if r:
            db.execute(f"UPDATE {cls.RUNS} SET trades = ?, wins = ? WHERE run = ?",
                       (int(r["trades"] or 0) + 1, int(r["wins"] or 0) + 1, run))
        st["cash"] = float(st.get("cash", 0.0)) + pnl
        st["trades"] = int(st.get("trades", 0)) + 1
        st["wins"] = int(st.get("wins", 0)) + 1
        st["taken"] = list(st.get("taken") or []) + [row["id"]]
        db.set_setting(cls.STATE_KEY, st)
        out["challenges"].append({"who": cls.BOT_ID, "run": run, "pnl": round(pnl, 2)})


def fix_sui_4dec(rt: Any) -> dict[str, Any]:
    """The first restore estimated TP3 at 2R (the nearest the rules allow); the stored candles reached it, so the row
    closed at TP3 - better than what really happened. The post and the bots say TP2, then the rest closed at TP1
    (+1.40 % before fees, held ~1 h). The restored row, bot trade and challenge trades are set to that outcome: TP3 moved
    to 3R (still an estimate, not reached), gross 1.40 %, closed 1 h after publication, exit 'trail'; P&L scaled to the
    new net result, later balances shifted by the difference."""
    from ..db import dumps, loads
    from . import tracking
    from .hesper import Hesper, LastStand
    db = rt.db
    row = db.one("SELECT * FROM signals WHERE symbol = ? AND timeframe = '15m' AND app_version = 'restored' "
                 "ORDER BY created_at DESC LIMIT 1", (SUI,))
    if not row:
        return {"skipped": "no restored row"}
    if row["status"] == "TP2" and abs(float(row["return_pct"] or 0) - SUI_BOT_MOVE) < 1e-6:
        return {"skipped": "already fixed"}
    old_net = float(tracking.net_pct(row))
    entry, stop = float(row["entry"]), float(row["stop"])
    tp3 = round(entry - 3 * (stop - entry), 6)
    closed = int(row["created_at"]) + 3_600_000
    cost = float(row.get("cost_pct") if row.get("cost_pct") is not None else 0.15)
    fund = float(row.get("funding_pct") or 0.0)
    new_net = SUI_BOT_MOVE - cost - fund
    exit_px = entry * (1 - SUI_BOT_MOVE / 100)
    p = loads(row["payload"], {})
    p.setdefault("restored", {})["estimated"] = ["stop", "tp1", "tp3", "created_at", "closed_at"]
    p["restored"]["outcome"] = "TP2 hit, rest closed at TP1 (Telegram post + bots)"
    db.execute("UPDATE signals SET status = 'TP2', tp3 = ?, tp1_hit = 1, tp2_hit = 1, tp3_hit = 0, stop_hit = 1, "
               "closed_at = ?, return_pct = ?, return_net_pct = ?, exit_reason = 'trail', payload = ? WHERE id = ?",
               (tp3, closed, SUI_BOT_MOVE, new_net, dumps(p), row["id"]))
    k = new_net / old_net if old_net else 1.0
    out: dict[str, Any] = {"signal": row["id"], "old_net": round(old_net, 4), "new_net": round(new_net, 4), "books": []}
    for t in db.query("SELECT * FROM bot_trades WHERE id = ?", (f"restored-{row['id'][:12]}",)):
        diff = float(t["pnl"]) * (k - 1)
        db.execute("UPDATE bot_trades SET pnl = pnl + ?, exit = ?, closed_at = ?, return_pct = ?, r_multiple = r_multiple * ?, "
                   "exit_reason = 'restored (Telegram post)' WHERE id = ?",
                   (diff, exit_px, closed, new_net, k, t["id"]))
        info = loads(t["info"], {})
        info["roe_pct"] = float(info.get("roe_pct") or 0) * k
        db.execute("UPDATE bot_trades SET info = ? WHERE id = ?", (dumps(info), t["id"]))
        b = db.one("SELECT id, state FROM bots WHERE id = ?", (t["bot_id"],))
        if b:
            st = loads(b["state"], {})
            st["cash"] = float(st.get("cash", 0.0)) + diff
            db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(st), b["id"]))
        db.execute("UPDATE bot_equity SET equity = equity + ? WHERE bot_id = ? AND ts >= ?", (diff, t["bot_id"], int(t["closed_at"])))
        out["books"].append({"bot": t["bot_id"], "diff": round(diff, 2)})
    for cls in (Hesper, LastStand):
        tid = f"restored-{cls.BOT_ID}-{row['id'][:10]}"
        t = db.one(f"SELECT * FROM {cls.TRADES} WHERE id = ?", (tid,))
        if not t:
            continue
        diff = float(t["pnl"]) * (k - 1)
        db.execute(f"UPDATE {cls.TRADES} SET pnl = pnl + ?, exit = ?, closed_at = ?, roi_pct = roi_pct * ?, "
                   "balance_after = balance_after + ? WHERE id = ?", (diff, exit_px, closed, k, diff, tid))
        db.execute(f"UPDATE {cls.TRADES} SET balance_before = balance_before + ?, balance_after = balance_after + ? "
                   "WHERE run = ? AND closed_at > ? AND id != ?", (diff, diff, t["run"], int(t["opened_at"]), tid))
        st = dict(db.get_setting(cls.STATE_KEY, None) or {})
        if st and int(st.get("run") or 0) == int(t["run"]):
            st["cash"] = float(st.get("cash", 0.0)) + diff
            db.set_setting(cls.STATE_KEY, st)
        out["books"].append({"who": cls.BOT_ID, "diff": round(diff, 2)})
    return out


def fix_sui_4dec_challenges(rt: Any) -> dict[str, Any]:
    """Second pass of `fix_sui_4dec` for the challenges only (live, the first pass fixed the record and the bot but left
    the challenge trades on the TP3 estimate). Idempotent: a trade already on the fixed closing time is left alone."""
    from ..db import loads
    from . import tracking
    from .hesper import Hesper, LastStand
    db = rt.db
    row = db.one("SELECT * FROM signals WHERE symbol = ? AND timeframe = '15m' AND app_version = 'restored' "
                 "ORDER BY created_at DESC LIMIT 1", (SUI,))
    if not row or row["status"] != "TP2":
        return {"skipped": "record row not fixed yet"}
    new_net = float(tracking.net_pct(row))
    closed = int(row["closed_at"])
    exit_px = float(row["entry"]) * (1 - SUI_BOT_MOVE / 100)
    out: dict[str, Any] = {"books": [], "missing": []}
    for cls in (Hesper, LastStand):
        t = db.one(f"SELECT * FROM {cls.TRADES} WHERE signal_id = ? AND exit_reason LIKE 'restored%'", (row["id"],))
        if not t:
            out["missing"].append(cls.BOT_ID)
            continue
        if int(t["closed_at"]) == closed:
            out["books"].append({"who": cls.BOT_ID, "already": True})
            continue
        notional = float(t["qty"]) * float(t["entry"])
        new_pnl = notional * new_net / 100
        diff = new_pnl - float(t["pnl"])
        db.execute(f"UPDATE {cls.TRADES} SET pnl = ?, exit = ?, closed_at = ?, roi_pct = ?, balance_after = balance_after + ? "
                   "WHERE id = ?", (new_pnl, exit_px, closed, new_pnl / float(t["margin"]) * 100, diff, t["id"]))
        db.execute(f"UPDATE {cls.TRADES} SET balance_before = balance_before + ?, balance_after = balance_after + ? "
                   "WHERE run = ? AND closed_at > ? AND id != ?", (diff, diff, t["run"], int(t["opened_at"]), t["id"]))
        st = dict(db.get_setting(cls.STATE_KEY, None) or {})
        if st and int(st.get("run") or 0) == int(t["run"]):
            st["cash"] = float(st.get("cash", 0.0)) + diff
            db.set_setting(cls.STATE_KEY, st)
        out["books"].append({"who": cls.BOT_ID, "diff": round(diff, 2)})
    return out
