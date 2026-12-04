"""Auto-trade signals into members' paper (practice) futures accounts.

A member switches it on in the trading screen (Firestore auto_paper/{uid}: margin per trade, leverage, timeframes,
grades, take-profit level, max open positions, coins). Each engine run, every NEW futures trade signal that matches
is placed in their account, also while the app is closed:
  * price inside the signal's entry zone -> market order now (live price + spread/slippage, 0.05% fee);
  * otherwise -> limit order at the signal's ideal entry (margin reserved; it fills when the price gets there).
Stop-loss and take-profit come from the signal; the app's normal paper engine then handles them, also while closed.
Virtual money only: nothing is ever sent to an exchange. The engine's own log is in auto_paper_state/{uid}.

The account document layout is identical to the one the website writes (frontend/src/lib/paperFutures.ts).
"""
from __future__ import annotations

import logging
import random
import string
from typing import Any

from ..data.base import tf_ms
from ..db import now_ms
from ..engine import futures as F
from . import membership

log = logging.getLogger(__name__)
FEE = 0.0005
MAKER = 0.0002
MMR = F.MAINTENANCE_MARGIN          # v2.13: fallback only; liquidation uses the coin's tier (futures.maintenance_rate)
ADVERSE = (2 + 0.5) / 1e4
MAX_LEV = 20                         # v2.13 (owner, 3 Nov 2026): members' auto-trade never above 20x (was 50x)
# v2.14 (owner, 3 Nov 2026): 15m auto-trades (futures.POLICY_TFS) use the engine's 10-50x (futures.engine_leverage;
# the member's setting does not apply; a stop too wide for 10x -> skipped). Other timeframes: the v2.13 rules above.
MIN_LEV = F.MIN_LEVERAGE
START_BALANCE = 1_000.0              # v2.14: new practice accounts start with $1,000 virtual USDT (was 10,000)
TAKES = {"tp1": 0, "tp2": 1, "tp3": 2}
# v2.4 testing mode: each member's auto-trade holds at most 3 trades at a time and opens at most 6 new ones a day
MAX_OPEN_CAP = 10           # v2.64 (owner, 21 Nov 2026: "let's see more trades"; testing-mode 3 / 6 before)
MAX_NEW_PER_DAY = 20
DEFAULTS = {"enabled": False, "margin": 100.0, "leverage": "signal", "timeframes": ["1h", "4h"], "grades": "AB",
            # v3.1 (owner, 24 Nov 2026): 10 open trades and 10 in one direction by default (was 3 / 3)
            "take": "tp2", "max_open": 10, "coins": "all", "notify": True, "scale": True, "max_same_side": 10,
            # V3.0 practice protection (owner brief 24 Nov 2026; practice only, never the record): stop opening new
            # auto-trades after the account lost `daily_loss_pct` % today (realised, UTC day), keep the margin in use at
            # or below `max_exposure_pct` % of the account, and follow the market risk state (HIGH = half size,
            # SEVERE = nothing new). Members can change all three in the auto-trade settings.
            "daily_loss_pct": 5.0, "max_exposure_pct": 50.0, "follow_risk": True}


def _rid(n: int = 10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def liq_price(entry: float, side: int, lev: float, symbol: str | None = None) -> float:
    """v2.13: the coin's maintenance rate and the exit fee included (engine/futures.liquidation_price)."""
    return F.liquidation_price(entry, side, lev, symbol=symbol, fee=FEE)


def new_account(now: int, balance: float = START_BALANCE) -> dict[str, Any]:
    return {"id": _rid(), "starting_balance": balance, "wallet": balance, "deposited": balance, "deposits": [],
            "created_at": now, "positions": {},
            "position_mode": "oneway", "totals": {"realized": 0, "fees": 0, "funding": 0, "count": 0, "wins": 0, "liquidations": 0}}


def settings_of(raw: dict[str, Any] | None) -> dict[str, Any]:
    s = {**DEFAULTS, **{k: v for k, v in (raw or {}).items() if k in DEFAULTS}}
    try:
        s["margin"] = max(1.0, min(1_000_000.0, float(s["margin"])))
    except (TypeError, ValueError):
        s["margin"] = DEFAULTS["margin"]
    if s["leverage"] != "signal":
        try:
            s["leverage"] = int(max(1, min(MAX_LEV, float(s["leverage"]))))
        except (TypeError, ValueError):
            s["leverage"] = "signal"
    s["timeframes"] = [t for t in (s["timeframes"] or []) if t in ("15m", "1h", "4h", "12h", "1d", "3d")] or ["1h", "4h"]
    s["grades"] = "A" if str(s["grades"]).upper() == "A" else "AB"
    s["take"] = s["take"] if s["take"] in TAKES else "tp2"
    s["max_open"] = int(max(1, min(MAX_OPEN_CAP, int(s.get("max_open") or MAX_OPEN_CAP))))
    s["max_same_side"] = int(max(1, min(50, int(s.get("max_same_side") or DEFAULTS["max_same_side"]))))
    s["scale"] = bool(s.get("scale", True))
    for k, lo, hi in (("daily_loss_pct", 0.5, 100.0), ("max_exposure_pct", 5.0, 100.0)):
        try:
            s[k] = float(max(lo, min(hi, float(s[k]))))
        except (TypeError, ValueError):
            s[k] = DEFAULTS[k]
    s["follow_risk"] = bool(s.get("follow_risk", True))
    return s


def equity_of(acc: dict[str, Any]) -> float:
    """Account value from realised money only: free wallet + margin in positions + reserves of open orders."""
    return float(acc.get("wallet") or 0) + sum(float(x.get("margin") or 0) for x in (acc.get("positions") or {}).values()) \
        + sum(float(x.get("reserve") or 0) for x in (acc.get("orders") or {}).values())


def in_use(acc: dict[str, Any]) -> float:
    return sum(float(x.get("margin") or 0) for x in (acc.get("positions") or {}).values()) \
        + sum(float(x.get("reserve") or 0) for x in (acc.get("orders") or {}).values())


def protection(acc: dict[str, Any], s: dict[str, Any], guard: dict[str, Any] | None, now: int) -> tuple[str | None, float]:
    """(reason to skip or None, size factor). Same rules for every auto-trade path."""
    g = guard or {}
    if s["follow_risk"] and "risk" in g:              # the engine passes the state (None = unknown / stale -> half size)
        from . import risk_state
        pol = risk_state.practice_policy(g.get("risk"))
        if not pol["open_new"]:
            return "market risk is severe: no new auto-trades until it falls", 0.0
        size = pol["size"]
    else:
        size = 1.0
    eq = equity_of(acc)
    day = g.get("day") or {}
    if day.get("d") == now // 86_400_000 and day.get("eq"):
        start = float(day["eq"]) + (float(acc.get("deposited") or 0) - float(day.get("dep") or acc.get("deposited") or 0))
        if start > 0 and (start - eq) / start * 100 >= s["daily_loss_pct"]:
            return f"daily loss limit reached ({s['daily_loss_pct']:g}% of the account today)", 0.0
    if eq > 0 and in_use(acc) / eq * 100 >= s["max_exposure_pct"]:
        return f"exposure limit reached ({s['max_exposure_pct']:g}% of the account in use)", 0.0
    return None, size


def entry_reached(r: dict[str, Any]) -> bool:
    """v3.7 (owner, 3 Dec 2026): auto-trade only a call the record has actually ENTERED - an open record call on the same
    side with fill_status FILLED. A call still "waiting for entry" is taken on the first run after it fills."""
    call = r.get("call") or {}
    side = 1 if call.get("side") == "LONG" else -1 if call.get("side") == "SHORT" else 0
    return call.get("status") == "OPEN" and call.get("fill_status") == "FILLED" and side == int(r.get("side") or 0)


def candidates(rows_by_tf: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Valid futures trade calls from this run's futures rows."""
    out = []
    for tf, rows in rows_by_tf.items():
        for r in rows:
            p = r.get("plan") or {}
            if r.get("side") in (1, -1) and p.get("valid") and p.get("stop") and p.get("targets") and r.get("price"):
                if not entry_reached(r):
                    continue
                out.append({**r, "timeframe": tf})
    return out


def origin_of(sig: dict[str, Any]) -> dict[str, Any]:
    """Which call an auto-trade came from (shown in the position's details on the Trade page)."""
    call = sig.get("call") or {}
    return {"id": call.get("id"), "symbol": sig["symbol"], "timeframe": sig["timeframe"], "grade": sig.get("grade"),
            "side": "LONG" if int(sig["side"]) > 0 else "SHORT", "at": call.get("created_at")}


def place(acc: dict[str, Any] | None, sig: dict[str, Any], s: dict[str, Any], now: int,
          guard: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Pure function: the new account document (or None to leave it) and a result record."""
    acc = acc or new_account(now)
    sym, side, p = sig["symbol"], int(sig["side"]), sig["plan"]
    res = {"ts": now, "symbol": sym, "timeframe": sig["timeframe"], "side": "LONG" if side > 0 else "SHORT", "grade": sig.get("grade")}
    positions, orders = dict(acc.get("positions") or {}), dict(acc.get("orders") or {})
    reversed_ = None
    # the call flipped on a coin the auto-trader holds: close that auto trade at market (profit or loss), drop an
    # auto order the other way, then take the new direction. Manual trades are never touched; no hedging.
    # v2.13: only a position / order opened from a call of the SAME timeframe is reversed (a 15m flip never closes a
    # 4h trade); otherwise the new call is skipped below (one position per coin).
    tf = sig["timeframe"]
    same_tf = lambda x: ((x.get("signal") or {}).get("timeframe") == tf)  # noqa: E731
    for key, pos in list(positions.items()):
        if pos.get("symbol") == sym and pos.get("auto") and int(pos["side"]) != side and same_tf(pos):
            price_now = float(sig["price"])
            fill = price_now * (1 - pos["side"] * ADVERSE)
            fee = pos["qty"] * fill * FEE
            gross = pos["side"] * pos["qty"] * (fill - pos["entry"])
            back = max(0.0, pos["margin"] + gross) - fee
            pnl = back - pos["margin"] - (pos.get("fees") or 0)
            del positions[key]
            t = acc.get("totals") or {}
            acc = {**acc, "wallet": acc["wallet"] + back, "positions": positions,
                   "totals": {**t, "realized": (t.get("realized") or 0) + pnl, "fees": (t.get("fees") or 0) + fee,
                              "count": (t.get("count") or 0) + 1, "wins": (t.get("wins") or 0) + (1 if pnl > 0 else 0)}}
            reversed_ = {"type": "CLOSE", "reason": "signal reversed", "symbol": sym, "side": pos["side"], "qty": pos["qty"],
                         "price": fill, "entry": pos["entry"], "leverage": pos["leverage"], "margin": pos["margin"], "fee": fee,
                         "realized_pnl": pnl, "roe_pct": pnl / pos["margin"] * 100 if pos["margin"] else None,
                         "funding": pos.get("funding") or 0, "opened_at": pos.get("opened_at"), "auto": True}
    for oid, od in list(orders.items()):
        if od.get("symbol") == sym and od.get("auto") and int(od["side"]) != side and same_tf(od):
            del orders[oid]
            acc = {**acc, "wallet": acc["wallet"] + od.get("reserve", 0), "orders": orders}
    if reversed_:
        res["reversed"] = reversed_
    if any(x.get("symbol") == sym for x in list(positions.values()) + list(orders.values())):
        return (acc if reversed_ else None), {**res, "action": "skipped", "reason": "a position or order on this coin is already open"}
    same = sum(1 for x in list(positions.values()) + list(orders.values()) if int(x.get("side", 0)) == side)
    if same >= s["max_same_side"]:
        return (acc if reversed_ else None), {**res, "action": "skipped",
                                               "reason": f"already {same} {'long' if side > 0 else 'short'} trades open (same-direction limit)"}
    if len(positions) + len(orders) >= s["max_open"]:
        return (acc if reversed_ else None), {**res, "action": "skipped", "reason": f"the limit of {s['max_open']} open trades is reached"}
    why, size = protection(acc, s, guard, now)
    if why:
        return (acc if reversed_ else None), {**res, "action": "skipped", "reason": why}
    stop = float(p["stop"])
    targets = p["targets"]
    take = float(targets[min(TAKES[s["take"]], len(targets) - 1)]["price"])
    price, ideal = float(sig["price"]), float(p.get("entry") or sig["price"])
    zone = p.get("entry_zone") or [ideal, ideal]
    lo, hi = min(zone), max(zone)
    market = lo <= price <= hi
    entry = price * (1 + side * ADVERSE) if market else ideal
    if side * (entry - stop) <= 0 or side * (take - entry) <= 0:
        return (acc if reversed_ else None), {**res, "action": "skipped", "reason": "price already moved past the stop or target"}
    if F.in_policy(sig.get("timeframe")):
        # v2.14 (15m): the engine's 10-50x at the price the member gets; too wide for 10x -> skipped
        lev = F.engine_leverage(entry, stop, sym, sig.get("grade"), sig.get("timeframe"))
        if lev is None:
            return (acc if reversed_ else None), {**res, "action": "skipped", "reason": F.TOO_WIDE_REASON}
    else:
        safe = F.safe_leverage(entry, stop, MAX_LEV, None, buffer=1.5, symbol=sym)
        lev = int(p.get("suggested_leverage") or safe) if s["leverage"] == "signal" else int(s["leverage"])
        lev = max(1, min(lev, safe, MAX_LEV))           # never so high that liquidation comes before the stop
    from .bots import size_multiplier
    mult = size_multiplier(sig.get("grade"), sig.get("filter_score"), sig.get("filter_threshold")) if s["scale"] else 1.0
    margin = round(float(s["margin"]) * mult * size, 2)
    eq = equity_of(acc)
    room = eq * s["max_exposure_pct"] / 100 - in_use(acc)
    if margin > room:                        # shrink to the exposure room; skip when that halves the plan
        if room < margin / 2:
            return (acc if reversed_ else None), {**res, "action": "skipped",
                                                   "reason": f"exposure limit ({s['max_exposure_pct']:g}% of the account)"}
        margin = round(room, 2)
    if market:
        qty = margin * lev / entry
        fee = qty * entry * FEE
        if margin + fee > acc["wallet"] + 1e-9:
            return (acc if reversed_ else None), {**res, "action": "skipped", "reason": f"not enough virtual balance (${acc['wallet']:.2f})"}
        key = sym.replace("/", "")
        positions[key] = {"key": key, "symbol": sym, "side": side, "qty": qty, "entry": entry, "margin": margin, "leverage": lev,
                          "liq": liq_price(entry, side, lev, sym), "stop": stop, "take": take, "opened_at": now, "checked_at": now,
                          "funded_until": now, "funding": 0, "fees": fee, "auto": True, "signal": origin_of(sig)}
        t = acc.get("totals") or {}
        new = {**acc, "wallet": acc["wallet"] - margin - fee, "positions": positions, "totals": {**t, "fees": (t.get("fees") or 0) + fee}}
        return new, {**res, "action": "opened", "price": entry, "qty": qty, "margin": margin, "leverage": lev, "fee": fee,
                     "stop": stop, "take": take, "liq": positions[key]["liq"], "account_id": acc["id"]}
    reserve = margin * (1 + lev * MAKER)
    if reserve > acc["wallet"] + 1e-9:
        return (acc if reversed_ else None), {**res, "action": "skipped", "reason": f"not enough virtual balance (${acc['wallet']:.2f})"}
    oid = _rid(8)
    orders[oid] = {"id": oid, "symbol": sym, "side": side, "price": entry, "margin": margin, "leverage": lev, "stop": stop,
                   "take": take, "reserve": reserve, "created_at": now, "checked_at": now, "auto": True, "signal": origin_of(sig),
                   "expires_at": now + 6 * tf_ms(sig["timeframe"])}
    return {**acc, "wallet": acc["wallet"] - reserve, "orders": orders}, {
        **res, "action": "limit order", "price": entry, "margin": margin, "leverage": lev, "stop": stop, "take": take}


def run(sink, rows_by_tf: dict[str, list[dict[str, Any]]], now: int | None = None,
        users: dict[str, dict[str, Any]] | None = None, risk: str | None = None) -> dict[str, Any]:
    """`users`: the members' records (worker.load_users, re-read every 30 min); read here when not given.
    Only the auto-trade settings that are switched on are read (a query on `enabled`, not every member's settings)."""
    now = now or now_ms()
    sigs = candidates(rows_by_tf)
    if users is None:
        users = dict(sink.list("users"))
    out = {"members": 0, "opened": 0, "orders": 0, "skipped": 0, "push": []}
    for uid, raw in sink.query("auto_paper", "enabled", "==", True):
        s = settings_of(raw)
        if not s["enabled"]:
            continue
        # no record = an admin (membership.is_active); a member missing from a cached list (e.g. joined since the
        # last full read) is checked with one read instead of being taken for an admin
        u = users.get(uid)
        if u is None and uid not in users:
            u = sink.get(f"users/{uid}")
        if not membership.is_active(u, now):
            continue
        out["members"] += 1
        state = sink.get(f"auto_paper_state/{uid}") or {}
        done: dict[str, int] = dict(state.get("done") or {})
        # v3.1: the daily limit counts trades actually OPENED (or limit orders placed), not every look at a signal -
        # before, skipped looks filled the 20 a day and later signals were ignored without a word
        opened: dict[str, int] = dict(state.get("opened") or {})
        day = dict(state.get("day") or {})
        day_new = False
        if day.get("d") != now // 86_400_000:
            # audit F-04 (24 Nov 2026): remember the account value at the first run of the UTC day (1 read + 1 write per
            # member a day), not at the first candidate - so losses before the day's first signal count toward the limit
            acc0 = sink.get(f"paper/{uid}_futures")
            if acc0:
                day = {"d": now // 86_400_000, "eq": round(equity_of(acc0), 2), "dep": float(acc0.get("deposited") or 0)}
                day_new = True
        guard = {"risk": risk, "day": day} if risk is not None else {"day": day}
        mine = set((sink.get(f"user_coins/{uid}") or {}).get("symbols") or []) if s["coins"] == "mine" else None
        entries = []
        for sig in sigs:
            if sig["timeframe"] not in s["timeframes"] or (s["grades"] == "A" and sig.get("grade") != "A"):
                continue
            if mine is not None and sig["symbol"] not in mine:
                continue
            key = f"{sig['symbol']}|{sig['timeframe']}|{sig['side']}"
            if sum(1 for v in opened.values() if now - int(v) < 86_400_000) >= MAX_NEW_PER_DAY:
                entries.append({"ts": now, "symbol": sig["symbol"], "timeframe": sig["timeframe"], "grade": sig.get("grade"),
                                "side": "LONG" if int(sig["side"]) > 0 else "SHORT", "action": "skipped",
                                "reason": f"daily limit of {MAX_NEW_PER_DAY} new auto-trades reached"})
                break                                   # daily limit of new auto-trades reached
            # one entry per signal: the same call is not re-entered on later candles for 6 bars
            if now - int(done.get(key, 0)) < 6 * tf_ms(sig["timeframe"]):
                continue
            result = sink.transact(f"paper/{uid}_futures", lambda acc, sig=sig: place(acc, sig, s, now, guard))
            if result["action"] in ("opened", "limit order"):
                done[key] = now
                opened[key] = now
            else:
                # v3.1: a call skipped for a limit (open trades, one direction, exposure, a trade on the coin) is looked
                # at again after ONE candle, so it is taken as soon as room frees up (price checks still apply)
                done[key] = now - 5 * tf_ms(sig["timeframe"])
            if result.get("reversed"):
                acc_id = (sink.get(f"paper/{uid}_futures") or {}).get("id")
                sink.add("paper_futures_trades", {**result["reversed"], "account_id": acc_id, "uid": uid, "created_at": now,
                                                  "mode": "PAPER FUTURES"})
                out["reversed"] = out.get("reversed", 0) + 1
            entries.append(result)
            if result["action"] == "opened":
                out["opened"] += 1
                sink.add("paper_futures_trades", {"account_id": result["account_id"], "type": "OPEN", "symbol": sig["symbol"],
                                                  "side": sig["side"], "qty": result["qty"], "price": result["price"],
                                                  "mark_price": sig["price"], "leverage": result["leverage"], "margin": result["margin"],
                                                  "fee": result["fee"], "liquidation_price": result["liq"], "stop": result["stop"],
                                                  "take": result["take"], "hedge": False, "auto": True, "uid": uid,
                                                  "created_at": now, "mode": "PAPER FUTURES"})
            elif result["action"] == "limit order":
                out["orders"] += 1
            else:
                out["skipped"] += 1
            if s["notify"] and result["action"] != "skipped":
                out["push"].append({"uid": uid, "title": f"Auto-trade · {sig['symbol']} {result['side']}",
                                    "body": (f"{'Opened' if result['action'] == 'opened' else 'Limit order at'} "
                                             f"{result['price']:.6g} · margin ${result['margin']:.0f} at {result['leverage']}x · "
                                             f"stop {result['stop']:.6g} · target {result['take']:.6g} (practice account)"),
                                    "url": "/paper?market=futures", "tag": f"auto-{uid}-{sig['symbol']}"})
        if entries or not state or day_new:
            done = {k: v for k, v in done.items() if now - v < 14 * 86_400_000}
            opened = {k: v for k, v in opened.items() if now - v < 2 * 86_400_000}
            sink.set(f"auto_paper_state/{uid}", {"done": done, "opened": opened, "updated_at": now, "day": day,
                                                  "log": (entries + list(state.get("log") or []))[:60]})
    return out
