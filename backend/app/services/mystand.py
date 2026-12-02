"""Members' own Last Stand (owner decisions, 2 Dec 2026). Virtual money only - nothing here ever reaches an exchange.

Each active member may run ONE personal Last Stand at a time (Last Stand rules only): up to `SLOTS` fresh public grade-A
calls at once, one per coin, each sized so its stop costs `RISK_PCT` of the run's balance, leverage up to 50x with the
liquidation 1.15x the stop distance beyond the entry, exits 50 / 25 / 25 at TP1-3, a `PAUSE_MS` rest after `PAUSE_AFTER`
losses in a row. A run ends when the member stops it or when nothing is open and the balance is below `MIN_BALANCE`.
At most `STARTS_PER_DAY` starts per UTC day.

How it stays cheap (never one engine copy of `LastStand` per member):
* ONE reference book (`CallBook`, a `LastStand` with unlimited slots and a fixed sizing balance) takes every fresh
  grade-A call exactly like Last Stand does and follows it with the engine's own exit rules.
* A member's run is a small ledger. When the book opens a position while the member's run is live (free slot, coin not
  held, not resting, the portfolio limits allow it), the member takes a SHARE `k` of it, sized from the member's own
  balance by the Last Stand formula. Every later cash flow of the book's position (target legs, stop, funding,
  liquidation, fees) is the member's times `k` - the same prices, the same fees, the same result in %.
* Differences from the admin's Last Stand, on purpose: a pullback call is joined when its limit FILLS (no waiting
  order in the member's run); a position the book opened before the member's start is never joined.

State: SQLite only (`member_stand`, `member_stand_runs`, `member_stand_trades`, book `standbook_*`). One private view per
member with a run (`views/stand_u_<uid>`, written only when it changed) and a username-only board inside
`views/leaderboard`. Never read by the record, bots, the admin's challenges, Telegram, training or safety.
"""
from __future__ import annotations

import os
from typing import Any

from ..db import dumps, loads, now_ms
from ..engine import futures as F
from . import hesper as H
from . import membership

ENABLED = os.environ.get("MEMBER_STAND", "1") != "0"
UNIT_EQUITY = 1_000_000.0        # the book sizes every position for this balance; members hold a share of it
BOOK_CASH = 1e12                 # the book never runs out of cash
SLOTS = 5
RISK_PCT = 15.0
PAUSE_AFTER = 2
PAUSE_MS = 4 * 3_600_000
MIN_START, MAX_START = 5.0, 100_000.0
STARTS_PER_DAY = 3
MIN_BALANCE = H.MIN_BALANCE
DAY = 86_400_000
VIEW_TRADES = 30
VIEW_RUNS = 20
BOARD_TOP = 50
JOBS = ("stand_start", "stand_stop", "stand_close")
WARNING = "Virtual money. Last Stand is all-or-nothing by design: most runs end in liquidation. Not a trading plan."


class CallBook(H.LastStand):
    """The reference book: every fresh grade-A call, Last Stand leverage and exits, sized for a fixed balance."""
    BOT_ID, NAME, TITLE = "standbook", "Stand book", "Members' Last Stand book"
    STATE_KEY, FLAG, SINCE = "standbook_state", "standbook_v1", "standbook_since"
    RUNS, TRADES = "standbook_runs", "standbook_trades"
    AUTO_START, AUTO_RESTART = True, False
    SLOTS = 10 ** 6
    RISK_PCT = RISK_PCT
    BOOK_CHECK = False           # the portfolio limits are checked per member (their own open trades)

    def start(self, now: int) -> dict[str, Any] | None:
        state = self.load()
        if state is not None:
            return state
        state = H._fresh_state(1, now, UNIT_EQUITY)
        state["cash"] = BOOK_CASH
        self.db.set_setting(self.SINCE, now)
        self._insert_run(state)
        self.db.set_setting(self.FLAG, True)
        self.save(state)
        return state

    def equity(self, state: dict[str, Any]) -> float:
        return UNIT_EQUITY

    def _milestone(self, state: dict[str, Any], now: int) -> dict[str, Any] | None:
        return None

    def _check_end(self, state: dict[str, Any], now: int) -> dict[str, Any] | None:
        return None

    def _close_trade(self, bot_id: str, state: dict[str, Any], pos: dict[str, Any], now: int, reason: str,
                     correct: bool | None = None) -> dict[str, Any]:
        t = super()._close_trade(bot_id, state, pos, now, reason, correct)
        state["pause_until"], state["loss_streak"] = 0, 0          # the book never rests; members rest on their own
        return t


# ---- the money of one book position ---------------------------------------------------------------------------------

def _coll(p: dict[str, Any]) -> float:
    return float(p.get("coll") or float(p["entry"]) / float(p.get("lev") or 1.0))


def _entry_fee(p: dict[str, Any]) -> float:
    return float(p["qty"]) * float(p["entry"]) * float(p.get("fee_rate") or F.FUTURES_FEE_RATE)


def cash_back(p: dict[str, Any]) -> float:
    """Cash an OPEN book position has paid back so far (target legs, minus funding); liquidation pays nothing."""
    return (float(p["qty"]) - float(p["qty_open"])) * _coll(p) + float(p["realized"]) + _entry_fee(p)


def cash_back_closed(t: dict[str, Any]) -> float:
    """The same for a closed book trade (row of standbook_trades): margin + result + the entry fee already paid."""
    qty, entry = float(t["qty"]), float(t["entry"])
    return float(t["margin"]) + float(t["pnl"]) + qty * entry * F.FUTURES_FEE_RATE


def value_open(p: dict[str, Any], px: float) -> float:
    """What the open part is worth at `px` (isolated margin: never below zero)."""
    qo = float(p["qty_open"])
    return max(0.0, qo * _coll(p) + float(p["side"]) * qo * (float(px) - float(p["entry"])))


# ---- member ledger --------------------------------------------------------------------------------------------------

def load(db: Any, uid: str) -> dict[str, Any] | None:
    r = db.one("SELECT state FROM member_stand WHERE uid = ?", (uid,))
    st = loads(r["state"], None) if r else None
    return st if isinstance(st, dict) else None


def save(db: Any, uid: str, st: dict[str, Any], now: int) -> None:
    db.execute("INSERT INTO member_stand (uid, state, updated_at) VALUES (?, ?, ?) "
               "ON CONFLICT (uid) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at",
               (uid, dumps(st), int(now)))


def all_states(db: Any) -> dict[str, dict[str, Any]]:
    out = {}
    for r in db.query("SELECT uid, state FROM member_stand"):
        st = loads(r["state"], None)
        if isinstance(st, dict):
            out[r["uid"]] = st
    return out


def running(st: dict[str, Any] | None) -> bool:
    return bool(st) and not st.get("idle")


def free_cash(st: dict[str, Any]) -> float:
    return float(st.get("cash") or 0.0) + sum(float(q.get("back") or 0.0) for q in st.get("positions") or [])


def starts_today(st: dict[str, Any] | None, now: int) -> int:
    return sum(1 for t in (st or {}).get("starts") or [] if int(t) // DAY == now // DAY)


def start_run(db: Any, uid: str, amount: float, now: int | None = None) -> dict[str, Any]:
    now = now_ms() if now is None else now
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        raise ValueError("enter a starting amount in USDT") from None
    if not (MIN_START <= amount <= MAX_START):
        raise ValueError(f"the starting amount must be between {MIN_START:,.0f} and {MAX_START:,.0f} USDT")
    st = load(db, uid)
    if running(st):
        raise ValueError(f"run #{st['run']} is still running; stop it first (one run at a time)")
    if starts_today(st, now) >= STARTS_PER_DAY:
        raise ValueError(f"at most {STARTS_PER_DAY} starts a day; the next one is possible after midnight UTC")
    run = int((st or {}).get("run") or 0) + 1
    new = {"run": run, "started_at": int(now), "start_balance": amount, "cash": amount, "positions": [], "peak": amount,
           "trades": 0, "wins": 0, "loss_streak": 0, "pause_until": 0, "liquidations": 0,
           "starts": [t for t in (st or {}).get("starts") or [] if now - int(t) < 3 * DAY] + [int(now)]}
    db.execute("INSERT INTO member_stand_runs (uid, run, started_at, result, start_balance, peak, trades, wins) "
               "VALUES (?, ?, ?, 'RUNNING', ?, ?, 0, 0) ON CONFLICT (uid, run) DO NOTHING", (uid, run, int(now), amount, amount))
    save(db, uid, new, now)
    return {"run": run, "start_balance": amount}


def _finish(db: Any, uid: str, st: dict[str, Any], now: int, result: str, reason: str) -> dict[str, Any]:
    cash = free_cash(st)
    db.execute("UPDATE member_stand_runs SET ended_at = ?, result = ?, reason = ?, end_balance = ?, peak = ?, trades = ?, "
               "wins = ? WHERE uid = ? AND run = ? AND result = 'RUNNING'",
               (int(now), result, reason, cash, max(float(st.get("peak") or 0), cash), int(st.get("trades") or 0),
                int(st.get("wins") or 0), uid, int(st["run"])))
    idle = {"idle": True, "run": int(st["run"]), "starts": list(st.get("starts") or []), "ended_at": int(now),
            "last": {"result": result, "reason": reason, "end_balance": cash, "start_balance": float(st["start_balance"])}}
    save(db, uid, idle, now)
    return idle


def _book_trade(db: Any, uid: str, st: dict[str, Any], q: dict[str, Any], now: int, pnl: float, exit_px: float, reason: str,
                tp_hit: int) -> dict[str, Any]:
    """One closed trade of the member's run: the row, the counters, the rest after losses."""
    margin = float(q["margin"])
    bal = free_cash(st)
    row = {"id": f"{uid}|{st['run']}|{q['ref']}", "uid": uid, "run": int(st["run"]), "symbol": q["symbol"],
           "timeframe": q.get("timeframe") or "", "side": int(q["side"]), "leverage": float(q["lev"]),
           "opened_at": int(q["opened_at"]), "closed_at": int(now), "entry": float(q["entry"]), "exit": float(exit_px),
           "margin": margin, "pnl": float(pnl), "roi_pct": pnl / margin * 100 if margin else None, "exit_reason": reason,
           "tp_hit": int(tp_hit), "balance_before": float(q.get("balance_before") or bal - pnl), "balance_after": bal}
    db.execute(f"INSERT INTO member_stand_trades ({', '.join(row)}) VALUES ({', '.join('?' * len(row))}) "
               "ON CONFLICT (id) DO NOTHING", list(row.values()))
    st["trades"] = int(st.get("trades") or 0) + 1
    st["wins"] = int(st.get("wins") or 0) + (1 if pnl > 0 else 0)
    st["peak"] = max(float(st.get("peak") or 0), bal)
    st["last_end_reason"] = "liquidated" if reason == "liquidated" else None
    if reason == "liquidated":
        st["liquidations"] = int(st.get("liquidations") or 0) + 1
    if pnl > 0:
        st["loss_streak"] = 0
    else:
        st["loss_streak"] = int(st.get("loss_streak") or 0) + 1
        if st["loss_streak"] >= PAUSE_AFTER:
            st["pause_until"], st["loss_streak"] = int(now) + PAUSE_MS, 0
    db.execute("UPDATE member_stand_runs SET trades = ?, wins = ?, peak = ? WHERE uid = ? AND run = ? AND result = 'RUNNING'",
               (st["trades"], st["wins"], st["peak"], uid, int(st["run"])))
    return row


def _join(rt: Any, st: dict[str, Any], p: dict[str, Any], held: list[dict[str, Any]], prices: dict[str, float],
          now: int) -> dict[str, Any] | None:
    """Take a share of a position the book just opened, sized from the member's own balance (Last Stand formula)."""
    if int(st.get("pause_until") or 0) > now or len(st["positions"]) >= SLOTS:
        return None
    if any(q["symbol"] == p["symbol"] for q in st["positions"]):
        return None
    free = free_cash(st)
    if free < MIN_BALANCE:
        return None
    from . import portfolio_risk as PR
    if not PR.book_check(rt, {"positions": held, "pending": []}, p["symbol"], int(p["side"])).get("allowed", False):
        return None
    entry, lev, fee = float(p["entry"]), float(p.get("lev") or 1.0), float(p.get("fee_rate") or F.FUTURES_FEE_RATE)
    eq = equity(st, {x["id"]: x for x in held}, prices)
    # the book sized this position for UNIT_EQUITY by the Last Stand formula (the stop costs RISK_PCT of the balance), so
    # the member's risk-sized quantity is simply the same share of their own balance; never more margin than the free cash
    qty_risk = float(p["qty"]) * eq / UNIT_EQUITY
    qty_cash = free * H.ALL_IN / (entry * (1 / lev + fee))
    qty = min(qty_risk, qty_cash)
    if qty <= 0 or qty * entry / lev < MIN_BALANCE * 0.5:
        return None
    k = qty / float(p["qty"])
    info = p.get("info") or {}
    q = {"ref": p["id"], "k": k, "symbol": p["symbol"], "side": int(p["side"]), "timeframe": info.get("timeframe") or "",
         "entry": entry, "lev": lev, "qty": qty, "margin": qty * entry / lev, "opened_at": int(now), "back": 0.0,
         "balance_before": eq, "grade": info.get("grade")}
    st["cash"] = float(st["cash"]) - k * (float(p["qty"]) * _coll(p) + _entry_fee(p))
    st["positions"].append(q)
    return q


def equity(st: dict[str, Any], book: dict[str, dict[str, Any]], prices: dict[str, float]) -> float:
    eq = free_cash(st)
    for q in st.get("positions") or []:
        p = book.get(q["ref"])
        if p:
            eq += float(q["k"]) * value_open(p, prices.get(p["symbol"]) or p["entry"])
    return eq


def close_now(rt: Any, uid: str, ref: str | None, now: int | None = None, stop: bool = False) -> dict[str, Any]:
    """The member's "Close trade" (one) / "Stop run" (everything, then the run ends as STOPPED): at the engine's price,
    with the bots' market slippage and fee. The book's own position is untouched."""
    now = now_ms() if now is None else now
    db = rt.db
    st = load(db, uid)
    if not running(st):
        raise ValueError("no run in progress")
    book = CallBook(rt)
    bstate = book.load() or {}
    pos = {p["id"]: p for p in bstate.get("positions") or []}
    todo = [q for q in st["positions"] if ref is None or q["ref"] == ref]
    if ref is not None and not todo:
        raise ValueError("that trade is no longer open")
    total = 0.0
    for q in todo:
        p = pos.get(q["ref"])
        if p is None:
            continue                      # the book closed it this very cycle: the next sync books the real result
        k = float(q["k"])
        px = float(book._price(p["symbol"]) or p["entry"])
        fill = px * (1 - int(p["side"]) * book.adverse)
        qo = float(p["qty_open"])
        fee = qo * fill * float(p.get("fee_rate") or F.FUTURES_FEE_RATE)
        got = max(0.0, qo * _coll(p) + int(p["side"]) * qo * (fill - float(p["entry"])) - fee)
        pnl = k * (float(p["realized"]) + got - qo * _coll(p))
        st["cash"] = float(st["cash"]) + k * (cash_back(p) + got)
        st["positions"] = [x for x in st["positions"] if x["ref"] != q["ref"]]
        exit_px = (float(p["exit_value"]) + qo * fill) / float(p["qty"]) if float(p["qty"]) else fill
        _book_trade(db, uid, st, q, now, pnl, exit_px, "closed by you", int(p.get("tp_hit") or 0))
        total += pnl
    out = {"closed": len(todo), "pnl": round(total, 4), "balance": round(free_cash(st), 2)}
    if stop and not st["positions"]:
        last = _finish(db, uid, st, now, "STOPPED", "stopped")["last"]
        return {**out, "stopped_run": int(st["run"]), "final_balance": round(last["end_balance"], 2),
                "multiple": round(last["end_balance"] / last["start_balance"], 3)}
    save(db, uid, st, now)
    if stop:
        out["note"] = "a trade is being closed by the engine right now; press Stop run again in a few minutes"
    return out


def sync(rt: Any, bstate: dict[str, Any], now: int, active: set[str] | None = None) -> dict[str, Any]:
    """After the book's cycle: settle every member's share against it and join the positions it just opened.
    `active`: uids of active members (None = everyone); an expired member's run keeps running but takes nothing new."""
    db = rt.db
    pos = {p["id"]: p for p in bstate.get("positions") or []}
    seen = set(db.get_setting("standbook_seen", None) or [])
    fresh = [p for p in bstate.get("positions") or [] if p["id"] not in seen]
    states = {uid: st for uid, st in all_states(db).items() if running(st)}
    out: dict[str, Any] = {"runs": len(states), "changed": [], "events": []}
    if states:
        book = CallBook(rt)
        prices = {s: float(book._price(s) or 0) or None for s in {p["symbol"] for p in pos.values()}}
        prices = {s: v for s, v in prices.items() if v}
        gone = {q["ref"] for st in states.values() for q in st["positions"] if q["ref"] not in pos}
        closed = {}
        if gone:
            marks = ",".join("?" * len(gone))
            closed = {t["id"]: t for t in db.query(f"SELECT * FROM {CallBook.TRADES} WHERE id IN ({marks})", tuple(gone))}
        for uid, st in states.items():
            before = dumps(st)
            for q in list(st["positions"]):
                k = float(q["k"])
                p = pos.get(q["ref"])
                if p is not None:
                    q["back"] = k * cash_back(p)
                    continue
                t = closed.get(q["ref"])
                if t is None:
                    continue              # not in the book and not closed yet: looked at again next cycle
                st["positions"] = [x for x in st["positions"] if x["ref"] != q["ref"]]
                st["cash"] = float(st["cash"]) + k * cash_back_closed(t)
                row = _book_trade(db, uid, st, q, int(t["closed_at"]), k * float(t["pnl"]), float(t["exit"]),
                                  str(t["exit_reason"]), int(t.get("tp_hit") or 0))
                out["events"].append({"uid": uid, "type": "close", "symbol": row["symbol"], "pnl": row["pnl"],
                                      "reason": row["exit_reason"], "balance": row["balance_after"], "run": st["run"]})
            if not st["positions"] and free_cash(st) < MIN_BALANCE:
                reason = "liquidated" if st.get("last_end_reason") == "liquidated" else "busted"
                bal = free_cash(st)
                _finish(db, uid, st, now, "FAIL", reason)
                out["events"].append({"uid": uid, "type": "run_end", "reason": reason, "balance": bal, "run": st["run"]})
                out["changed"].append(uid)
                continue
            if active is None or uid in active:
                held = [pos[q["ref"]] for q in st["positions"] if q["ref"] in pos]
                for p in fresh:
                    q = _join(rt, st, p, held, prices, now)
                    if q:
                        held.append(p)
                        out["events"].append({"uid": uid, "type": "open", "symbol": p["symbol"], "side": q["side"],
                                              "price": q["entry"], "leverage": q["lev"], "run": st["run"]})
            if dumps(st) != before:
                save(db, uid, st, now)
                out["changed"].append(uid)
    db.set_setting("standbook_seen", sorted(pos))
    return out


# ---- views ----------------------------------------------------------------------------------------------------------

def _pos_view(q: dict[str, Any], p: dict[str, Any] | None) -> dict[str, Any]:
    k = float(q["k"])
    base = {"id": q["ref"], "symbol": q["symbol"], "timeframe": q.get("timeframe"), "side": q["side"], "entry": q["entry"],
            "lev": q["lev"], "qty": q["qty"], "margin": q["margin"], "opened_at": q["opened_at"], "grade": q.get("grade"),
            "balance_before": q.get("balance_before")}
    if p is None:
        return {**base, "qty_open": q["qty"], "realized": 0.0, "tp_hit": 0}
    info = p.get("info") or {}
    return {**base, "qty_open": k * float(p["qty_open"]), "stop": p.get("stop"), "stop0": p.get("stop0"),
            "targets": p.get("targets") or [], "tp_hit": int(p.get("tp_hit") or 0), "liq": p.get("liq"),
            "realized": k * float(p["realized"]), "funding": k * float(p.get("funding") or 0.0),
            "fees": k * float(p.get("fees") or 0.0), "horizon_bars": info.get("horizon_bars"),
            "run_target": info.get("run_target"), "published_at": info.get("published_at")}


def member_view(db: Any, uid: str, bstate: dict[str, Any] | None, now: int) -> dict[str, Any]:
    st = load(db, uid) or {}
    pos = {p["id"]: p for p in (bstate or {}).get("positions") or []}
    cur = None
    if running(st):
        cur = {"run": st["run"], "started_at": st["started_at"], "start": st["start_balance"], "cash": round(free_cash(st), 6),
               "goal": H.goal_of(st["start_balance"]), "peak": st.get("peak"), "trades": st.get("trades", 0),
               "wins": st.get("wins", 0), "pause_until": int(st.get("pause_until") or 0),
               "liquidations": st.get("liquidations", 0),
               "positions": [_pos_view(q, pos.get(q["ref"])) for q in st["positions"]]}
    runs = db.query("SELECT run, started_at, ended_at, result, reason, start_balance, end_balance, peak, trades, wins "
                    "FROM member_stand_runs WHERE uid = ? ORDER BY run DESC LIMIT ?", (uid, VIEW_RUNS))
    trades = db.query("SELECT id, run, symbol, timeframe, side, leverage, opened_at, closed_at, entry, exit, margin, pnl, "
                      "roi_pct, exit_reason, tp_hit, balance_before, balance_after FROM member_stand_trades WHERE uid = ? "
                      "ORDER BY closed_at DESC, id DESC LIMIT ?", (uid, VIEW_TRADES))
    return {"generated_at": now, "current": cur, "last": st.get("last") if st.get("idle") else None,
            "starts": [int(t) for t in st.get("starts") or []], "runs": runs, "trades": trades, "warning": WARNING,
            "rules": {"slots": SLOTS, "risk_pct": RISK_PCT, "max_leverage": CallBook.MAX_LEVERAGE, "pause_after": PAUSE_AFTER,
                      "pause_h": PAUSE_MS // 3_600_000, "min_start": MIN_START, "max_start": MAX_START,
                      "starts_per_day": STARTS_PER_DAY, "min_balance": MIN_BALANCE}}


def publish(rt: Any, sink: Any, uid: str, now: int | None = None) -> None:
    now = now_ms() if now is None else now
    sink.view(f"stand_u_{uid}", member_view(rt.db, uid, rt.db.get_setting(CallBook.STATE_KEY, None), now))


def board(db: Any, names: dict[str, str]) -> dict[str, Any]:
    """Username-only ranking for the Community leaderboard: the best balance multiple a member's run reached (balance
    after a closed trade / the run's start). Members without a username are never shown."""
    rows = []
    for r in db.query("SELECT uid, COUNT(*) AS runs, MAX(peak / start_balance) AS best, "
                      "SUM(CASE WHEN result = 'FAIL' THEN 1 ELSE 0 END) AS failed, "
                      "SUM(CASE WHEN result = 'RUNNING' THEN 1 ELSE 0 END) AS live, SUM(trades) AS trades "
                      "FROM member_stand_runs GROUP BY uid"):
        if r["uid"] in names and int(r["trades"] or 0) > 0:
            rows.append({"username": names[r["uid"]], "best_x": round(float(r["best"] or 1.0), 3), "runs": int(r["runs"]),
                         "failed": int(r["failed"] or 0), "running": bool(r["live"]), "trades": int(r["trades"] or 0)})
    rows.sort(key=lambda x: (-x["best_x"], -x["trades"], x["username"]))
    for i, x in enumerate(rows):
        x["rank"] = i + 1
    return {"rows": rows[:BOARD_TOP], "taking_part": len(rows), "note": WARNING}


def push_messages(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for e in events:
        coin = str(e.get("symbol") or "").split("/")[0]
        head = f"My Last Stand · run #{e.get('run')}"
        if e["type"] == "open":
            body = f"Opened {coin} {'LONG' if e['side'] > 0 else 'SHORT'} at {e['price']:.6g} · {e['leverage']:g}x (virtual money)"
        elif e["type"] == "close":
            body = f"{coin} closed ({e['reason']}): {e['pnl']:+.2f} USDT · balance {e['balance']:.2f} USDT"
        elif e["type"] == "run_end":
            body = f"The run has ended ({e['reason']}). Final balance {e['balance']:.2f} USDT. Start a new one when you're ready."
        else:
            continue
        out.append({"uid": e["uid"], "title": head, "body": body, "url": "/laststand",
                    "tag": f"stand-{e['uid']}-{e.get('run')}-{e['type']}-{coin}"})
    return out


# ---- engine step and jobs -------------------------------------------------------------------------------------------

def tick(rt: Any, sink: Any | None, now: int, users: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """One engine cycle: the book follows the calls, then every member's run is settled against it."""
    if not ENABLED:
        return {"enabled": False}
    book = CallBook(rt)
    book.run(now)
    bstate = book.load() or {}
    active = None if users is None else {uid for uid, u in users.items() if membership.is_active(u, now)}
    res = sync(rt, bstate, now, active)
    if sink is not None:
        for uid in res["changed"]:
            publish(rt, sink, uid, now)
        if res["events"]:
            try:
                sink.send_push(push_messages(res["events"]))
            except Exception as exc:
                if hasattr(rt, "record_error"):
                    rt.record_error("member stand push", exc)
    return {"runs": res["runs"], "changed": len(res["changed"]), "events": len(res["events"]),
            "book_open": len(bstate.get("positions") or [])}


def job(rt: Any, sink: Any | None, kind: str, uid: str | None, params: dict[str, Any], user: dict[str, Any] | None,
        known: bool, now: int | None = None) -> dict[str, Any]:
    """`stand_start` {amount} / `stand_stop` / `stand_close` {id} of the person who queued it (uid from the job's signed
    email, never from its params). `known`: a member record was found (False for the admin, who has none)."""
    now = now_ms() if now is None else now
    if not ENABLED:
        raise ValueError("Last Stand for members is switched off at the moment")
    if not uid:
        raise PermissionError("the owner of this request could not be identified")
    if known and not membership.is_active(user, now):
        raise PermissionError("an active membership is needed")
    if kind == "stand_start":
        res = start_run(rt.db, uid, params.get("amount"), now)
    elif kind == "stand_stop":
        res = close_now(rt, uid, None, now, stop=True)
    elif kind == "stand_close":
        if not params.get("id"):
            raise ValueError("choose the trade to close")
        res = close_now(rt, uid, str(params["id"]), now)
    else:
        raise ValueError("unknown request")
    if sink is not None:
        try:
            publish(rt, sink, uid, now)
        except Exception:
            pass
    return res
