"""DEMO TRADING BOTS. Virtual money only - this module never talks to an exchange's trading API.

Two kinds of bot, both run by the engine on every cycle, on either market:

* market = spot     - 1x, the full position value is set aside (shorts are simulated the same way)
* market = futures  - USDT-margined perpetual, isolated margin: only margin = notional / leverage is set aside,
                      futures fees, funding paid / received every 8 hours, and liquidation when price reaches
                      the liquidation price (the remaining margin is lost). With `safe_leverage` the bot lowers
                      leverage so the liquidation price always sits well beyond the stop.


* decision   - trades only the engine's final decisions (BUY / BUY ON PULLBACK / SELL) with the trade plan's
               entry, stop and three targets, risk-based sizing, half the position closed at TP1 (1:1) and a
               quarter at TP2 and TP3, the stop moved to break-even after TP1 and trailed to TP1 after TP2. Measures what following the signals earns.
* prediction - trades every ensemble call (UP -> long, DOWN -> short) for exactly one bar of its timeframe,
               with no other filter. Measures the raw accuracy and payoff of the model's predictions.

Honesty rules:
* entries fill at the price available when the engine runs (never at an earlier close), plus spread and
  slippage, and pay the trading fee
* stops and targets are checked against every closed 15-minute candle since the previous check; when one
  candle touches both, the stop is assumed to fill first
* nothing is back-filled: statistics only contain trades the bot actually took after it started
"""
from __future__ import annotations

import copy
import os
from typing import Any

import numpy as np

from ..config import settings
from ..data.base import tf_ms
from ..db import Database, dumps, loads, new_id, now_ms
from ..engine import futures as F
from ..engine import manage as MG
from ..engine.setup import TP_SPLIT
from . import analysis
from .runtime import Runtime

PATH_TF = "15m"
NO_FLIP_TFS = ("15m",)       # timeframes whose bots never reverse on an opposite signal (held to stop / targets)
MIN_NOTIONAL = 10.0          # USDT: smaller trades are skipped (a bot with no free cash must not open dust positions)
CONF_BUCKETS = (0.0, 0.45, 0.5, 0.55, 0.6, 1.0001)
MAX_EQUITY_POINTS = 3000

# v2.3: futures bots use up to 20x per trade; `safe_leverage` lowers it trade by trade so the liquidation price stays
# 1.5x the stop distance beyond the entry (tight stops -> up to 20x, wide stops -> less). v2.14: on 15m
# (futures.POLICY_TFS) the engine's 10-50x is used instead (stop too wide for 10x -> no trade). Size still comes from the
# risk per trade, so leverage frees margin and lifts the cap on position size rather than the risk taken.
_FUT = {"market": "futures", "safe_leverage": True}
# v2.3 fresh start: 5 spot + 5 futures bots, each trading exactly what the Signals page shows (grades A and B) on one
# timeframe. The futures 1H / 4H bots keep the scorecard ids. reset_token "v23" restarts every bot with a clean book.
_HOLD = {"15m": 250, "1h": 200, "4h": 100, "12h": 30, "1d": 30, "3d": 30}     # v2.11: 15m 250 (as the record)     # v2.8: 1h 200, 4h 100 (as the record)


def demo_view(a: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """v2.8: a demo-only bot sees the call held back from the public list (analysis `demo`), others the public one."""
    if cfg.get("test_only"):
        # Stage 4 test bot: ONLY the held-back test call (analysis `test`); never a public or a demo call
        t = a.get("test")
        return {**a, "decision": t["decision"], "grade": t["grade"]} if t else {**a, "decision": "NO TRADE", "grade": None}
    d = a.get("demo") if cfg.get("demo_only") else None
    return {**a, "decision": d["decision"], "grade": d["grade"]} if d else a


# v3.1 (owner, 25 Nov 2026): bots on public timeframes trade the record's call itself (levels, entry, leverage); env
# RECORD_MIRROR=0 restores the bots' own plan
RECORD_MIRROR = os.environ.get("RECORD_MIRROR", "1") != "0"

# v2.8 (owner decision 31 Oct 2026): 15m runs in this demo bot only - grade A, up to 20x (safe leverage per trade),
# the whole position closes at TP1, held up to 250 candles; never on the public signal list or record
DEMO_15M = {"id": "futures-demo-a-15m", "name": "Futures demo bot 15M · grade A · TP1", "enabled": True,
            "mode": "decision", "timeframe": "15m", "symbols": "all", "starting_balance": 10_000.0,
            "risk_per_trade_pct": 1.0, "max_position_pct": 20.0, "max_open_positions": 6, "allow_short": True,
            "pending_bars": 6, "max_hold_bars": 250, "reset_token": "v28", "grades": "A", "demo_only": True,
            "tp1_only": True, "leverage": 20.0, **_FUT}


# v2.10 (owner decision 1 Nov 2026): 1d and 3d run in demo bots only, like 15m - never public, never in the record.
# Standard exits (50/25/25, break-even after TP1), grades A+B to collect enough trades, 30 candles.
def _demo_bot(tf: str) -> dict[str, Any]:
    return {"id": f"futures-demo-ab-{tf}", "name": f"Futures demo bot {tf.upper()} · grades A+B", "enabled": True,
            "mode": "decision", "timeframe": tf, "symbols": "all", "starting_balance": 10_000.0,
            "risk_per_trade_pct": 1.0, "max_position_pct": 20.0, "max_open_positions": 6, "allow_short": True,
            "pending_bars": 6, "max_hold_bars": 30, "reset_token": "v210", "grades": "AB", "demo_only": True,
            "leverage": 20.0, **_FUT}


DEMO_BOTS = [DEMO_15M, _demo_bot("1d"), _demo_bot("3d")]

# v2.40 (owner, 15 Nov 2026): exit test - the 15m signal bot's twin with TP1 at 0.8R instead of 1R (the exit study's
# only candidate, research_exits.py). Same calls, grade, leverage and other exits; compare the two books after ~2 weeks.
TEST_TP08_15M = {"id": "futures-test-tp08-15m", "name": "Test bot 15M · grade A · TP1 0.8R", "enabled": True,
                 "mode": "decision", "timeframe": "15m", "symbols": "all", "starting_balance": 10_000.0,
                 "risk_per_trade_pct": 1.0, "max_position_pct": 20.0, "max_open_positions": 6, "allow_short": True,
                 "pending_bars": 6, "max_hold_bars": 250, "reset_token": "v240", "grades": "A", "tp1_r": 0.8,
                 "leverage": 20.0, **_FUT}


# Stage 4 follow-up (owner, 2 Dec 2026, option 3 "demo bot only"): the study's strongest lead - grade-B SHORT calls on
# 1h and 15m - runs on labelled test bots with virtual money. Never public, never in the record (analysis `test`).
# `demo_only` keeps them on their own plan (no record call exists to mirror); the signal bots' exits and time limits.
def _test_b_short(tf: str) -> dict[str, Any]:
    return {"id": f"futures-test-bshort-{tf}", "name": f"Test bot {tf.upper()} · grade-B shorts", "enabled": True,
            "mode": "decision", "timeframe": tf, "symbols": "all", "starting_balance": 10_000.0,
            "risk_per_trade_pct": 1.0, "max_position_pct": 20.0, "max_open_positions": 6, "allow_short": True,
            "pending_bars": 6, "max_hold_bars": _HOLD[tf], "reset_token": "v32b", "grades": "B", "demo_only": True,
            "test_only": True, "leverage": 20.0, **_FUT}


TEST_B_SHORT_BOTS = [_test_b_short("1h"), _test_b_short("15m")]


def _sig_bot(tf: str, futures: bool) -> dict[str, Any]:
    base = {"id": f"{'futures-' if futures else ''}signal-ab-{tf}",
            "name": f"{'Futures' if futures else 'Spot'} signal bot {tf.upper()} · grades A+B", "enabled": True,
            "mode": "decision", "timeframe": tf, "symbols": "all", "starting_balance": 10_000.0, "risk_per_trade_pct": 1.0,
            "max_position_pct": 20.0 if futures else 100.0, "max_open_positions": 6, "allow_short": True, "pending_bars": 6,
            "max_hold_bars": _HOLD[tf], "reset_token": "v23", "grades": "AB"}
    return {**base, "leverage": 20.0, **_FUT} if futures else {**base, "market": "spot", "leverage": 1.0}


BOT_TFS = ("15m", "1h", "4h", "12h", "1d")
DEFAULT_BOTS: list[dict[str, Any]] = [_sig_bot(tf, False) for tf in BOT_TFS] + [_sig_bot(tf, True) for tf in BOT_TFS]
# v2.12 (owner decision 2 Nov 2026): 3d is public (grade A) -> one futures signal bot. Kept out of DEFAULT_BOTS so the
# one-time "new default bot" rule never adds a spot 3d bot to existing line-ups; added by the `public_1d3d_v212` migration.
FUTURES_3D: dict[str, Any] = _sig_bot("3d", True)
BOT_CAPITAL = 30_000.0          # v3.1: every demo bot trades on $30,000 (risk % per trade unchanged)


def size_multiplier(grade: str | None, filter_score: float | None = None, filter_threshold: float | None = None) -> float:
    """Bigger on stronger calls, smaller on weaker ones (0.5x - 1.5x of the normal risk): grade A 1.2x, grade B 0.8x,
    plus up to +30 % when the trade filter scores the setup well above its bar."""
    m = 1.2 if grade == "A" else 0.8 if grade == "B" else 1.0
    if filter_score is not None and filter_threshold:
        m *= float(np.clip(1 + (filter_score - filter_threshold) * 2, 1.0, 1.3))
    return float(np.clip(m, 0.5, 1.5))


# the bots that take exactly the calls members see on the Signals page (futures, every coin, the grades each timeframe
# publishes): the app's own scorecard, shown first on the public track record. v2.49 (owner, 17 Nov 2026): every public
# timeframe, not only the 1h / 4h of Oct 2026 (15m / 12h / 1d / 3d calls went public later and their bots lacked the badge)
SCORECARD_IDS = tuple(f"futures-signal-ab-{tf}" for tf in ("15m", "1h", "4h", "12h", "1d", "3d"))
FIELDS = {"name": str, "enabled": bool, "mode": str, "timeframe": str, "symbols": (str, list),
          "starting_balance": float, "risk_per_trade_pct": float, "max_position_pct": float,
          "max_open_positions": int, "allow_short": bool, "pending_bars": int, "max_hold_bars": int,
          "position_pct": float, "min_probability": float, "reset_token": str, "market": str, "leverage": float,
          "safe_leverage": bool, "confident_only": bool, "grades": str, "edge_sizing": bool, "max_same_side": int,
          "demo_only": bool, "tp1_only": bool, "tp1_r": float, "test_only": bool}


def clean_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate a bot config coming from the website. Unknown or malformed fields are dropped."""
    market = "futures" if raw.get("market") == "futures" else "spot"
    base = next((copy.deepcopy(b) for b in DEFAULT_BOTS if b["mode"] == raw.get("mode") and b.get("market", "spot") == market),
                copy.deepcopy(DEFAULT_BOTS[0]))
    out = {**base, "id": str(raw.get("id") or new_id()[:8])}
    for k, typ in FIELDS.items():
        if k not in raw or raw[k] is None:
            continue
        v = raw[k]
        try:
            if typ is float:
                v = float(v)
            elif typ is int:
                v = int(v)
            elif typ is bool:
                v = bool(v)
            elif typ is str:
                v = str(v)
            elif not isinstance(v, (str, list)):
                continue
        except (TypeError, ValueError):
            continue
        out[k] = v
    if out["mode"] not in ("decision", "prediction"):
        out["mode"] = "decision"
    if out["timeframe"] not in ("15m", "1h", "4h", "12h", "1d", "3d"):
        out["timeframe"] = "4h"
    out["starting_balance"] = max(100.0, out["starting_balance"])
    out["risk_per_trade_pct"] = float(np.clip(out.get("risk_per_trade_pct", 1.0), 0.05, 10))
    out["max_position_pct"] = float(np.clip(out.get("max_position_pct", 25.0), 1, 100))
    out["position_pct"] = float(np.clip(out.get("position_pct", 10.0), 1, 100))
    out["min_probability"] = float(np.clip(out.get("min_probability", 0.4), 0.34, 0.95))
    out["max_open_positions"] = int(np.clip(out.get("max_open_positions", 5), 1, 50))
    out["market"] = "futures" if out.get("market") == "futures" else "spot"
    out["leverage"] = float(np.clip(out.get("leverage", 1.0), 1, F.MAX_LEVERAGE)) if out["market"] == "futures" else 1.0
    out["safe_leverage"] = bool(out.get("safe_leverage", True))
    out["confident_only"] = bool(out.get("confident_only", False))
    return out


class BotEngine:
    def __init__(self, rt: Runtime):
        self.rt = rt
        self.db: Database = rt.db
        self.adverse = (settings.slippage_bps + settings.spread_bps / 2) / 1e4
        self.fee = settings.fee_rate
        self.funding: dict[str, dict[str, Any]] = getattr(rt, "funding_rates", None) or {}

    # ---- configuration ----------------------------------------------------------------------------------
    def sync_configs(self, configs: list[dict[str, Any]]) -> None:
        """Mirror the website's bot list. A changed reset_token (or starting balance) restarts that bot."""
        wanted = {c["id"]: c for c in (clean_config(c) for c in configs)}
        have = {r["id"]: r for r in self.db.query("SELECT * FROM bots")}
        for bid in set(have) - set(wanted):
            self._wipe(bid)
            self.db.execute("DELETE FROM bots WHERE id = ?", (bid,))
        for bid, cfg in wanted.items():
            row = have.get(bid)
            old = loads(row["config"], {}) if row else None
            if row is None or row["reset_token"] != cfg["reset_token"] or old.get("starting_balance") != cfg["starting_balance"] \
                    or old.get("mode") != cfg["mode"] or old.get("timeframe") != cfg["timeframe"] \
                    or old.get("market", "spot") != cfg["market"]:
                self._wipe(bid)
                self.db.execute("DELETE FROM bots WHERE id = ?", (bid,))
                self.db.execute("INSERT INTO bots (id, config, state, reset_token, created_at) VALUES (?, ?, ?, ?, ?)",
                                (bid, dumps(cfg), dumps(self._fresh_state(cfg)), cfg["reset_token"], now_ms()))
            else:
                self.db.execute("UPDATE bots SET config = ? WHERE id = ?", (dumps(cfg), bid))

    def add_capital(self, target: float = None, now: int | None = None) -> list[str]:
        """v3.1 (owner, 24 Nov 2026: "increase the equity for bots to 30k, the current trades end as per the taken amount,
        the new ones per the new equity, keep the % unchanged"): each bot's cash is topped up to `target` capital ONCE,
        like Add funds on a practice account. Books are not reset; open trades keep their size; new trades size from the
        larger equity with the same risk %. Return % is measured against the money put in (`deposited`)."""
        target = BOT_CAPITAL if target is None else float(target)
        now = now or now_ms()
        done = []
        for row in self.db.query("SELECT id, config, state FROM bots"):
            cfg, state = loads(row["config"], {}), loads(row["state"], {})
            dep = float(state.get("deposited") or cfg.get("starting_balance") or 0)
            if not state or dep >= target:
                continue
            add = target - dep
            state["cash"] = float(state.get("cash", 0.0)) + add
            state["deposited"] = target
            state["deposits"] = (state.get("deposits") or []) + [{"at": now, "amount": add}]
            self.db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))
            done.append(row["id"])
        return done

    def _wipe(self, bid: str) -> None:
        self.db.execute("DELETE FROM bot_trades WHERE bot_id = ?", (bid,))
        self.db.execute("DELETE FROM bot_equity WHERE bot_id = ?", (bid,))

    def _fresh_state(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return {"cash": cfg["starting_balance"], "positions": [], "pending": [], "started_at": now_ms(),
                "start_prices": {}, "last_bar": {}, "last_entry_bar": {}, "fees_paid": 0.0, "notes": [],
                "funding_paid": 0.0, "liquidations": 0}

    def bots(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        return [(loads(r["config"], {}), loads(r["state"], {})) for r in self.db.query("SELECT * FROM bots ORDER BY created_at")]

    # ---- market access ------------------------------------------------------------------------------------
    def _price(self, symbol: str) -> float | None:
        px = self.rt.live_price(symbol)
        if px is None:
            df = self.rt.candles(symbol, PATH_TF)
            px = float(df["close"].iloc[-1]) if not df.empty else None
        return px

    def _path15(self, symbol: str, after_ts: int) -> list[tuple[int, float, float, float, float]]:
        """Closed 15m candles opened after `after_ts`: (open_ts, open, high, low, close)."""
        df = self.rt.candles(symbol, PATH_TF)
        df = df[df["ts"] > after_ts]
        return list(zip(df["ts"].astype(int), df["open"], df["high"], df["low"], df["close"]))

    def _path(self, symbol: str, after_ts: int) -> list[tuple[int, float, float, float, float, int]]:
        """v3.1: closed 15m candles after `after_ts`, then the closed 1-minute candles since the last of them
        (services/m1tail.py), each with its duration: (open_ts, open, high, low, close, ms)."""
        from . import m1tail
        return m1tail.path(self.rt, symbol, after_ts, self.rt.candles(symbol, PATH_TF))

    # ---- one cycle --------------------------------------------------------------------------------------
    def run(self, now: int | None = None) -> list[dict[str, Any]]:
        now = now_ms() if now is None else now
        events: list[dict[str, Any]] = []
        for cfg, state in self.bots():
            if not cfg.get("enabled", True):
                self._mark(cfg, state, now)
                continue
            syms = self.rt.symbols() if cfg["symbols"] == "all" else [s for s in cfg["symbols"] if s in self.rt.symbols()]
            for s in syms:
                if s not in state["start_prices"]:
                    px = self._price(s)
                    if px:
                        state["start_prices"][s] = px
            self._funding(state, now)
            if cfg["mode"] == "decision":
                events += self._manage_decision(cfg, state, now)
                events += self._enter_decision(cfg, state, syms, now)
            else:
                events += self._run_prediction(cfg, state, syms, now)
            self._mark(cfg, state, now)
        return events

    RECORD_FRESH_MS = 15 * 60_000

    def _record_call(self, cfg: dict[str, Any], a: dict[str, Any], side: int, now: int) -> dict[str, Any] | bool | None:
        """v3.1: the record call a bot on a PUBLIC timeframe must mirror: {id, entry, stop, targets, leverage, runner}
        when the record's call on this coin / timeframe is OPEN, on the same side, FILLED and filled within the last
        RECORD_FRESH_MS (a bot never enters an old call at a stale price); False = do not trade; None = demo-only
        timeframe or demo bot (its own plan, as before)."""
        if cfg.get("demo_only") or cfg.get("timeframe") in analysis.DEMO_ONLY_TFS or not RECORD_MIRROR:
            return None
        call = a.get("call") or {}
        if call.get("status") != "OPEN" or (1 if call.get("side") == "LONG" else -1) != side or call.get("fill_status") != "FILLED":
            return False
        row = self.db.one("SELECT * FROM signals WHERE id = ?", (call.get("id"),))
        if not row or row.get("status") != "OPEN" or row.get("entry") is None:
            return False
        filled = int(row.get("filled_at") or row.get("created_at") or 0)
        if now - filled > self.RECORD_FRESH_MS:
            return False
        pay = loads(row.get("payload"), {}) if isinstance(row.get("payload"), str) else (row.get("payload") or {})
        tps = [float(t) for t in (row.get("tp1"), row.get("tp2"), row.get("tp3")) if t is not None]
        if not tps:
            return False
        from . import tracking
        return {"id": row["id"], "entry": float(row["entry"]), "stop": float(row["stop"]), "targets": tps,
                "leverage": tracking.margin_fields(row, pay).get("leverage"), "runner": pay.get("runner") or {}}

    def remove_unrecorded_trades(self) -> list[dict[str, Any]]:
        """v3.1 one-time (owner, 25 Nov 2026): trades a bot took on a call that was NOT in the track record (re-taken
        after the admin closed the call, the bug fixed on 24-25 Nov) were closed at market by `close_unrecorded`; they
        never belonged in the books. They are moved to `bot_trades_removed` (kept, never lost), and the bot's cash and
        later equity points are set back as if the trade had not happened. Only those: a trade from a real record call
        (wins and losses alike) is never touched."""
        self.db.execute("CREATE TABLE IF NOT EXISTS bot_trades_removed (id TEXT PRIMARY KEY, bot_id TEXT, removed_at INTEGER, "
                        "reason TEXT, row TEXT)")
        out = []
        for row in self.db.query("SELECT id, config, state FROM bots"):
            cfg, state = loads(row["config"], {}), loads(row["state"], {})
            tf = cfg.get("timeframe")
            if cfg.get("mode") != "decision" or cfg.get("demo_only") or tf in analysis.DEMO_ONLY_TFS:
                continue
            for t in self.db.query("SELECT * FROM bot_trades WHERE bot_id = ? AND exit_reason = 'closed by admin'", (cfg["id"],)):
                # a real admin close has its record adjustment within minutes of the trade's close
                real = self.db.one("SELECT 1 AS x FROM signal_adjustments a JOIN signals s ON s.id = a.signal_id WHERE a.field = 'close' "
                                   "AND s.symbol = ? AND s.timeframe = ? AND s.side = ? AND ABS(a.at - ?) <= 600000 LIMIT 1",
                                   (t["symbol"], tf, 1 if int(t["side"]) > 0 else -1, int(t["closed_at"])))
                rec = self.db.one("SELECT 1 AS x FROM signals WHERE symbol = ? AND timeframe = ? AND side = ? AND created_at <= ? "
                                  "AND (closed_at IS NULL OR closed_at >= ?) LIMIT 1",
                                  (t["symbol"], tf, 1 if int(t["side"]) > 0 else -1, int(t["opened_at"]) + 1_200_000, int(t["opened_at"])))
                if real or rec:
                    continue
                pnl = float(t["pnl"] or 0.0)
                self.db.execute("INSERT INTO bot_trades_removed (id, bot_id, removed_at, reason, row) VALUES (?, ?, ?, ?, ?) "
                                "ON CONFLICT (id) DO NOTHING", (t["id"], cfg["id"], now_ms(), "not in the track record", dumps(t)))
                self.db.execute("DELETE FROM bot_trades WHERE id = ?", (t["id"],))
                state["cash"] = float(state.get("cash", 0.0)) - pnl
                self.db.execute("UPDATE bot_equity SET equity = equity - ? WHERE bot_id = ? AND ts >= ?", (pnl, cfg["id"], int(t["closed_at"])))
                out.append({"bot": cfg["id"], "pnl": round(pnl, 2)})
            self.db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))
        return out

    def settle(self, now: int | None = None) -> list[dict[str, Any]]:
        """v3.1: follow the open trades only (no new entries) - run right after an admin "Close now" so the bots close
        in the same engine cycle instead of the next one."""
        now = now_ms() if now is None else now
        events: list[dict[str, Any]] = []
        for cfg, state in self.bots():
            if not cfg.get("enabled", True) or cfg.get("mode") != "decision":
                continue
            events += self._manage_decision(cfg, state, now)
            self._mark(cfg, state, now)
        return events

    def _mark(self, cfg: dict[str, Any], state: dict[str, Any], now: int) -> None:
        eq = self.equity(state)
        bench = self._benchmark(cfg, state)
        self.db.execute("INSERT INTO bot_equity (bot_id, ts, equity, benchmark) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (bot_id, ts) DO UPDATE SET equity = excluded.equity, benchmark = excluded.benchmark",
                        (cfg["id"], now, eq, bench))
        n = self.db.one("SELECT COUNT(*) AS n FROM bot_equity WHERE bot_id = ?", (cfg["id"],))["n"]
        if n > MAX_EQUITY_POINTS:   # thin the oldest half to every other point
            rows = self.db.query("SELECT ts FROM bot_equity WHERE bot_id = ? ORDER BY ts LIMIT ?", (cfg["id"], n // 2))
            self.db.executemany("DELETE FROM bot_equity WHERE bot_id = ? AND ts = ?",
                                [(cfg["id"], r["ts"]) for r in rows[1::2]])
        state["equity"], state["benchmark"], state["updated_at"] = eq, bench, now
        self.db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), cfg["id"]))

    def equity(self, state: dict[str, Any]) -> float:
        eq = state["cash"]
        for p in state["positions"]:
            px = self._price(p["symbol"]) or p["entry"]
            value = p["qty_open"] * _coll(p) + p["side"] * p["qty_open"] * (px - p["entry"])
            eq += max(0.0, value) if p.get("lev", 1) > 1 else value     # isolated margin cannot go below zero
        for o in state["pending"]:
            eq += o.get("reserved", 0.0)
        return float(eq)

    def _benchmark(self, cfg: dict[str, Any], state: dict[str, Any]) -> float | None:
        rel = [self._price(s) / p0 for s, p0 in state["start_prices"].items() if p0 and self._price(s)]
        return float(cfg["starting_balance"] * np.mean(rel)) if rel else None

    # ---- fills ------------------------------------------------------------------------------------------
    def _open(self, state: dict[str, Any], symbol: str, side: int, raw_px: float, qty: float, now: int,
              info: dict[str, Any], stop: float | None = None, targets: list[float] | None = None,
              exit_at: int | None = None, fill_raw: bool = False, lev: float = 1.0,
              cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
        fut = (cfg or {}).get("market") == "futures"
        fee_rate = F.FUTURES_FEE_RATE if fut else self.fee
        lev = max(1.0, float(lev)) if fut else 1.0
        fill = raw_px if fill_raw else raw_px * (1 + side * self.adverse)
        fee = qty * fill * fee_rate
        cost = qty * fill / lev + fee
        if qty <= 0 or cost > state["cash"] + 1e-9:
            return None
        state["cash"] -= cost
        state["fees_paid"] = state.get("fees_paid", 0.0) + fee
        pos = {"id": new_id()[:12], "symbol": symbol, "side": side, "entry": fill, "qty": qty, "qty_open": qty,
               "stop": stop, "stop0": stop, "targets": targets or [], "tp_hit": 0, "opened_at": now,
               "last_check": _first_full_candle(now), "exit_at": exit_at, "realized": -fee, "fees": fee,
               "exit_value": 0.0, "info": info, "lev": lev, "coll": fill / lev, "fee_rate": fee_rate,
               "market": "futures" if fut else "spot", "funding": 0.0, "funded_until": now,
               "liq": F.liquidation_price(fill, side, lev, symbol=symbol) if fut else None, "margin": qty * fill / lev}
        state["positions"].append(pos)
        return pos

    def _reduce(self, state: dict[str, Any], pos: dict[str, Any], qty: float, raw_px: float, at_stop_or_target: bool) -> None:
        # stop and target fills already include the adverse move of hitting a level; only slippage is added
        px = raw_px * (1 - pos["side"] * (settings.slippage_bps / 1e4 if at_stop_or_target else self.adverse))
        fee = qty * px * pos.get("fee_rate", self.fee)
        pnl = pos["side"] * qty * (px - pos["entry"]) - fee
        state["cash"] += qty * _coll(pos) + pos["side"] * qty * (px - pos["entry"]) - fee
        state["fees_paid"] = state.get("fees_paid", 0.0) + fee
        pos["qty_open"] -= qty
        pos["realized"] += pnl
        pos["fees"] += fee
        pos["exit_value"] += qty * px

    def _liquidate(self, state: dict[str, Any], pos: dict[str, Any]) -> None:
        """Isolated margin: the margin still in the position is lost; nothing comes back to the cash balance."""
        lost = pos["qty_open"] * _coll(pos)
        pos["realized"] -= lost
        pos["exit_value"] += pos["qty_open"] * pos["liq"]
        pos["qty_open"] = 0.0
        state["liquidations"] = state.get("liquidations", 0) + 1

    def _liq_hit(self, pos: dict[str, Any], op: float, hi: float, lo: float) -> bool:
        liq = pos.get("liq")
        if liq is None:
            return False
        side = pos["side"]
        if not ((lo <= liq) if side > 0 else (hi >= liq)):
            return False
        stop = pos.get("stop")
        # a stop between the price and the liquidation level fills first, unless the candle opened beyond it
        protected = stop is not None and side * (stop - liq) > 0 and side * (op - liq) > 0 and side * (op - stop) > 0
        return not protected

    def _funding(self, state: dict[str, Any], now: int) -> None:
        """Futures funding every 8 hours on the open notional (longs pay a positive rate, shorts receive it)."""
        for pos in state["positions"]:
            if pos.get("market") != "futures":
                continue
            times = F.funding_times(pos.get("funded_until", pos["opened_at"]), now)
            if not times:
                continue
            rate = (self.funding.get(pos["symbol"]) or {}).get("rate")
            rate = F.DEFAULT_FUNDING_RATE if rate is None else rate
            px = self._price(pos["symbol"]) or pos["entry"]
            amount = len(times) * pos["side"] * pos["qty_open"] * px * rate
            state["cash"] -= amount
            pos["funding"] = pos.get("funding", 0.0) + amount
            pos["realized"] -= amount
            state["funding_paid"] = state.get("funding_paid", 0.0) + amount
            pos["funded_until"] = times[-1]

    def _close_trade(self, bot_id: str, state: dict[str, Any], pos: dict[str, Any], now: int, reason: str,
                     correct: bool | None = None) -> dict[str, Any]:
        state["positions"] = [p for p in state["positions"] if p["id"] != pos["id"]]
        avg_exit = pos["exit_value"] / pos["qty"] if pos["qty"] else pos["entry"]
        risk = abs(pos["entry"] - pos["stop0"]) * pos["qty"] if pos.get("stop0") else None
        notional = pos["qty"] * pos["entry"]
        if correct is None:
            correct = pos["side"] * (avg_exit - pos["entry"]) > 0
        trade = {"id": pos["id"], "bot_id": bot_id, "symbol": pos["symbol"], "side": pos["side"],
                 "opened_at": pos["opened_at"], "closed_at": now, "entry": pos["entry"], "exit": avg_exit,
                 "qty": pos["qty"], "pnl": pos["realized"], "fees": pos["fees"],
                 "return_pct": pos["realized"] / notional * 100 if notional else 0.0,
                 "r_multiple": pos["realized"] / risk if risk else None, "exit_reason": reason,
                 "correct": int(bool(correct)),
                 "info": dumps({**pos["info"], "tp_hit": pos["tp_hit"], "market": pos.get("market", "spot"),
                                "leverage": pos.get("lev", 1.0), "margin": pos.get("margin"),
                                "funding": pos.get("funding", 0.0), "liquidation_price": pos.get("liq"),
                                "roe_pct": pos["realized"] / pos["margin"] * 100 if pos.get("margin") else None})}
        self.db.execute("INSERT INTO bot_trades (id, bot_id, symbol, side, opened_at, closed_at, entry, exit, qty, pnl, fees, "
                        "return_pct, r_multiple, exit_reason, correct, info) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT (id) DO NOTHING", list(trade.values()))
        return trade

    # ---- decision bots ----------------------------------------------------------------------------------
    def _manage_decision(self, cfg: dict[str, Any], state: dict[str, Any], now: int) -> list[dict[str, Any]]:
        from . import m1tail
        events = []
        tf = tf_ms(cfg["timeframe"])
        step = tf_ms(PATH_TF)
        # pending limit orders (BUY ON PULLBACK): fill when a candle trades through the limit
        for o in list(state["pending"]):
            filled = False
            for ts, op, hi, lo, cl, cs in self._path(o["symbol"], o["last_check"]):
                if ts + cs > o["expires_at"]:
                    break
                o["last_check"] = m1tail.mark(ts, cs)
                touched = lo <= o["limit"] if o["side"] > 0 else hi >= o["limit"]
                if touched:
                    px = min(op, o["limit"]) if o["side"] > 0 else max(op, o["limit"])
                    state["cash"] += o["reserved"]
                    state["pending"].remove(o)
                    pos = self._open(state, o["symbol"], o["side"], px, o["qty"], ts, o["info"], o["stop"], o["targets"],
                                     fill_raw=True, lev=o.get("lev", 1.0), cfg=cfg)
                    if pos:
                        pos["last_check"] = ts - step if cs >= step else ts - 60_000 + 1   # re-check this same candle for the stop
                        if o.get("adj"):
                            pos["adj"] = list(o["adj"])
                        events.append({"bot": cfg["id"], "type": "fill", "symbol": o["symbol"], "price": px})
                    filled = True
                    break
            if not filled and o in state["pending"] and (now >= o["expires_at"]):
                state["cash"] += o["reserved"]
                state["pending"].remove(o)
                events.append({"bot": cfg["id"], "type": "expired", "symbol": o["symbol"]})
        # open positions: walk every closed 15m candle since the last check
        mp = settings.manage_params()
        for pos in list(state["positions"]):
            side = pos["side"]
            done = None
            ac = pos.get("admin_close")
            for ts, op, hi, lo, cl, cs in self._path(pos["symbol"], pos["last_check"]):
                if ac and ts + cs > int(ac["at"]):
                    break                     # v2.8: the admin closed the call before this candle closed
                pos["last_check"] = m1tail.mark(ts, cs)
                self._admin_levels(pos, ts)
                if self._liq_hit(pos, op, hi, lo):
                    self._liquidate(state, pos)
                    done = ("liquidated", ts + cs)
                    break
                stop_hit = (lo <= pos["stop"]) if side > 0 else (hi >= pos["stop"])
                if stop_hit:
                    px = min(op, pos["stop"]) if side > 0 else max(op, pos["stop"])
                    self._reduce(state, pos, pos["qty_open"], px, True)
                    done = ("admin stop" if pos.get("admin_stop") is not None and abs(pos["stop"] - pos["admin_stop"]) < 1e-12
                            else "atr trail" if pos.get("mg_trailed") else "trailing stop" if pos["tp_hit"] >= 2
                            else "breakeven stop" if pos["tp_hit"] else "stop", ts + cs)
                    break
                # v2.5 managed exits (MANAGED_EXITS, shared rules in engine/manage.py): give-back before TP1
                mg = self._mg(pos, mp)
                if mg is not None:
                    gb = MG.giveback_exit(mg, op, hi, lo, mp, pos["tp_hit"] >= 1)
                    if gb is not None:
                        self._reduce(state, pos, pos["qty_open"], gb, True)
                        done = ("giveback", ts + cs)
                        break
                    MG.observe(mg, hi, lo, cl)
                run_t = (pos.get("info") or {}).get("run_target")
                if run_t:
                    # runner: nothing closes at TP1-3; each target moves the stop up one step, the whole position
                    # closes at the runner target
                    while pos["tp_hit"] < len(pos["targets"]) and (
                            (hi >= pos["targets"][pos["tp_hit"]]) if side > 0 else (lo <= pos["targets"][pos["tp_hit"]])):
                        pos["tp_hit"] += 1
                        pos["stop"] = pos["entry"] if pos["tp_hit"] == 1 else pos["targets"][pos["tp_hit"] - 2]
                        self._protect(pos)
                    if (hi >= run_t) if side > 0 else (lo <= run_t):
                        px = max(op, run_t) if side > 0 else min(op, run_t)
                        self._reduce(state, pos, pos["qty_open"], px, True)
                        done = ("runner target", ts + cs)
                        break
                while not run_t and pos["tp_hit"] < len(pos["targets"]):
                    tp = pos["targets"][pos["tp_hit"]]
                    if not ((hi >= tp) if side > 0 else (lo <= tp)):
                        break
                    px = max(op, tp) if side > 0 else min(op, tp)
                    split = TP_SPLIT if len(pos["targets"]) == len(TP_SPLIT) else [1 / len(pos["targets"])] * len(pos["targets"])
                    leg = pos["qty_open"] if pos["tp_hit"] == len(pos["targets"]) - 1 else (
                        pos["qty"] * split[pos["tp_hit"]] * float(pos.get("leg_scale") or 1.0))   # v2.63 Last Stand half close
                    self._reduce(state, pos, min(leg, pos["qty_open"]), px, True)
                    pos["tp_hit"] += 1
                    if pos["tp_hit"] == 1:
                        pos["stop"] = pos["entry"]            # protect the rest at break-even
                    elif pos["tp_hit"] == 2 and pos["targets"]:
                        pos["stop"] = pos["targets"][0]       # trail: after TP2 the last quarter is locked in at TP1
                    self._protect(pos)
                if pos["qty_open"] <= pos["qty"] * 1e-9:
                    done = (f"TP{pos['tp_hit']}", ts + cs)
                    break
                if mg is not None:
                    lvl = MG.trail_level(mg, pos["stop"], mp, pos["tp_hit"] >= 1)
                    if lvl != pos["stop"]:
                        pos["stop"], pos["mg_trailed"] = lvl, True
                    if MG.time_exit_due(mg, ts + cs, pos["opened_at"], tf, cl, mp, pos["tp_hit"] >= 1):
                        self._reduce(state, pos, pos["qty_open"], cl, False)
                        done = ("time stop", ts + cs)
                        break
                    pos["mg"] = mg
                if ts + cs >= pos["opened_at"] + cfg.get("max_hold_bars", 42) * tf:
                    self._reduce(state, pos, pos["qty_open"], cl, False)
                    done = ("time exit", ts + cs)
                    break
            if not done and ac:
                self._reduce(state, pos, pos["qty_open"], float(ac["price"]), False)
                done = ("closed by admin", int(ac["at"]))
            if done:
                t = self._close_trade(cfg["id"], state, pos, done[1], done[0])
                events.append({"bot": cfg["id"], "type": "close", "symbol": pos["symbol"], "reason": done[0], "pnl": t["pnl"]})
        events += self._reversals(cfg, state, now)
        return events

    # ---- admin adjustments (v2.7, services/adjust.py) ---------------------------------------------------------
    @staticmethod
    def _protect(pos: dict[str, Any]) -> None:
        """After TP1 the stop is the more protective of the rule stop and the admin stop (engine/manage.py)."""
        a = pos.get("admin_stop")
        if a is not None and pos.get("tp_hit"):
            pos["stop"] = MG.protective(pos["side"], pos["stop"], a)

    @staticmethod
    def _admin_levels(pos: dict[str, Any], ts: int) -> None:
        """Apply queued admin changes from the first candle opening at/after their time (forward-only)."""
        q = pos.get("adj") or []
        while q and int(q[0]["at"]) <= ts:
            a = q.pop(0)
            if a["field"] == "stop":
                pos["admin_stop"] = float(a["new"])
                pos["stop"] = MG.effective_stop(pos["side"], pos["stop"], pos["admin_stop"], bool(pos["tp_hit"]))
            elif a["field"] == "tp1" and not pos["tp_hit"] and pos.get("targets"):
                pos["targets"][0] = float(a["new"])
        pos["adj"] = q

    def apply_adjustment(self, sig: dict[str, Any], changes: list[tuple[str, float]], at: int) -> int:
        """Queue the admin's change on every bot position / pending entry taken from this call (same coin, timeframe,
        side and signal candle). Applied forward-only in `_manage_decision`. Returns how many were updated."""
        n = 0
        # a bot may have entered on a later candle of the same open call (the record keeps one call per coin/timeframe)
        side, tf, bar = int(sig["side"]), sig["timeframe"], int(sig["bar_ts"])
        for row in self.db.query("SELECT id, config, state FROM bots"):
            cfg, state = loads(row["config"], {}), loads(row["state"], {})
            if cfg.get("mode") != "decision" or cfg.get("timeframe") != tf:
                continue
            hit = 0
            for x in list(state.get("positions") or []) + list(state.get("pending") or []):
                info = x.get("info") or {}
                if x.get("symbol") == sig["symbol"] and int(x.get("side") or 0) == side and int(info.get("bar_ts") or 0) >= bar:
                    x["adj"] = list(x.get("adj") or []) + [{"at": int(at), "field": f, "new": float(v)} for f, v in changes]
                    hit += 1
            if hit:
                self.db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))
                n += hit
        return n

    def apply_close(self, sig: dict[str, Any], price: float, at: int) -> int:
        """v2.8: every bot position taken from this call closes at `price` (after the candles that closed before
        `at` are followed normally); a pending entry from it is cancelled. Returns how many were changed."""
        n = 0
        side, tf, bar = int(sig["side"]), sig["timeframe"], int(sig["bar_ts"])
        for row in self.db.query("SELECT id, config, state FROM bots"):
            cfg, state = loads(row["config"], {}), loads(row["state"], {})
            if cfg.get("mode") != "decision" or cfg.get("timeframe") != tf:
                continue
            hit = 0
            # v3.1 (owner, 24 Nov 2026: "trades closed by admin / Trade Guardian are still running on bots"): a bot can
            # hold the same coin and direction on this timeframe from an EARLIER candle of the call (or the call before
            # it, when the record kept one call per coin) - the signal-candle match missed those. Every position the bot
            # holds on this coin, side and timeframe that was opened before the close is closed with it.
            mine = lambda x: x.get("symbol") == sig["symbol"] and int(x.get("side") or 0) == side and \
                (int((x.get("info") or {}).get("bar_ts") or 0) >= bar or int(x.get("opened_at") or x.get("placed_at") or 0) <= int(at))
            for x in state.get("positions") or []:
                if mine(x) and not x.get("admin_close") and int(x.get("opened_at") or 0) <= int(at):
                    x["admin_close"] = {"at": int(at), "price": float(price)}
                    hit += 1
            for o in list(state.get("pending") or []):
                if mine(o) and int(o.get("placed_at") or 0) <= int(at):
                    state["cash"] = state.get("cash", 0.0) + o.get("reserved", 0.0)
                    state["pending"].remove(o)
                    hit += 1
            if hit:
                self.db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))
                n += hit
        return n

    def close_unrecorded(self, now: int | None = None) -> int:
        """v3.1 one-time (owner, 25 Nov 2026): a bot position on a public timeframe whose call is not running in the
        track record (taken again after the admin closed the call) closes at the current price, like an admin close.
        Demo-only timeframes and demo bots are left alone (they never have a record call)."""
        now = now or now_ms()
        n = 0
        for row in self.db.query("SELECT id, config, state FROM bots"):
            cfg, state = loads(row["config"], {}), loads(row["state"], {})
            tf = cfg.get("timeframe")
            if cfg.get("mode") != "decision" or cfg.get("demo_only") or tf in analysis.DEMO_ONLY_TFS:
                continue
            hit = 0
            for x in state.get("positions") or []:
                if x.get("admin_close"):
                    continue
                oc = self.db.one("SELECT id FROM signals WHERE symbol = ? AND timeframe = ? AND status = 'OPEN' AND side = ? LIMIT 1",
                                 (x["symbol"], tf, 1 if int(x["side"]) > 0 else -1))
                if oc is None:
                    px = self._price(x["symbol"])
                    if px is not None:
                        x["admin_close"] = {"at": int(now), "price": float(px), "why": "not in the track record"}
                        hit += 1
            if hit:
                self.db.execute("UPDATE bots SET state = ? WHERE id = ?", (dumps(state), row["id"]))
                n += hit
        return n

    def reconcile_admin_closes(self, since_ms: int = 3 * 86_400_000) -> int:
        """v3.1: calls the admin (or Trade Guardian through the admin) closed in the last 3 days are applied to the bots
        again, so a position the earlier close missed closes too (at the admin's price and time). Idempotent."""
        now = now_ms()
        n = 0
        for a in self.db.query("SELECT signal_id, at, new FROM signal_adjustments WHERE field = 'close' AND at >= ?", (now - since_ms,)):
            sig = self.db.one("SELECT * FROM signals WHERE id = ?", (a["signal_id"],))
            if sig and a.get("new") is not None:
                n += self.apply_close(sig, float(a["new"]), int(a["at"]))
        return n

    @staticmethod
    def _mg(pos: dict[str, Any], mp: dict[str, Any]) -> dict[str, Any] | None:
        """Managed-exit state of a position (None when MANAGED_EXITS is off or the trade is a runner)."""
        if not mp.get("managed") or (pos.get("info") or {}).get("run_target") or not pos.get("stop0"):
            return None
        mg = pos.get("mg")
        if mg is None:
            mg = MG.new_state(pos["side"], pos["entry"], pos["stop0"], (pos.get("info") or {}).get("atr"))
        return mg

    def _signal_side(self, cfg: dict[str, Any], symbol: str) -> int:
        """+1 / -1 when the bot's timeframe currently has a tradable call it would take, else 0."""
        a = analysis.analyze(self.rt, symbol, cfg["timeframe"], detail=False)
        if a.get("status") != "OK" or a.get("decision") not in analysis.TRADE_DECISIONS:
            return 0
        if a.get("grade") and a["grade"] not in str(cfg.get("grades") or "A"):
            return 0
        if not (a.get("setup") or {}).get("valid"):
            return 0
        return 1 if a["decision"] in ("BUY", "BUY ON PULLBACK") else -1

    def _reversals(self, cfg: dict[str, Any], state: dict[str, Any], now: int) -> list[dict[str, Any]]:
        """The call flipped (long -> short or back): close the open trade at market, profit or loss, and drop any
        pending entry the other way. The new direction is then entered like any fresh signal (no hedging: one
        position per coin)."""
        events = []
        if cfg.get("timeframe") in NO_FLIP_TFS:
            # v2.3: on 15m the call can swing within the hour; flipping cut winners early and entered losers, so a
            # 15m trade is held to its own stop, targets or time limit
            return events
        for pos in list(state["positions"]):
            side = self._signal_side(cfg, pos["symbol"])
            if side == 0 or side == pos["side"]:
                continue
            px = self._price(pos["symbol"])
            if not px:
                continue
            in_profit = pos["side"] * (px - pos["entry"]) > 0
            self._reduce(state, pos, pos["qty_open"], px, False)
            reason = "signal reversed (profit taken)" if in_profit else "signal reversed (loss cut)"
            t = self._close_trade(cfg["id"], state, pos, now, reason)
            events.append({"bot": cfg["id"], "type": "close", "symbol": pos["symbol"], "reason": reason, "pnl": t["pnl"]})
        for o in list(state["pending"]):
            side = self._signal_side(cfg, o["symbol"])
            if side and side != o["side"]:
                state["cash"] += o["reserved"]
                state["pending"].remove(o)
                events.append({"bot": cfg["id"], "type": "expired", "symbol": o["symbol"], "reason": "signal reversed"})
        return events

    def _enter_decision(self, cfg: dict[str, Any], state: dict[str, Any], syms: list[str], now: int) -> list[dict[str, Any]]:
        events = []
        busy = {p["symbol"] for p in state["positions"]} | {o["symbol"] for o in state["pending"]}
        max_same = int(cfg.get("max_same_side") or 3)
        for s in syms:
            if s in busy or len(state["positions"]) + len(state["pending"]) >= cfg["max_open_positions"]:
                continue
            a = demo_view(analysis.analyze(self.rt, s, cfg["timeframe"], detail=False), cfg)
            if a.get("status") != "OK" or a.get("decision") not in analysis.TRADE_DECISIONS:
                continue
            if a.get("grade") and a["grade"] not in str(cfg.get("grades") or "A"):
                continue
            setup = a.get("setup") or {}
            if not setup.get("valid") or state["last_entry_bar"].get(s) == a["bar_ts"]:
                continue
            side = int(setup["side_int"])
            if side < 0 and not cfg.get("allow_short", True):
                continue
            # many coins signalling the same way at once is really one bet on the market: cap it
            same = sum(1 for p in state["positions"] if p["side"] == side) + sum(1 for o in state["pending"] if o["side"] == side)
            if same >= max_same:
                continue
            # V3.3 portfolio risk controller on this bot's own book (open risk, per side, BTC-correlated, per coin,
            # conflicting positions); an unreadable book refuses the entry. Open positions are never touched.
            from . import portfolio_risk as PR
            if not PR.book_check(self.rt, state, s, side).get("allowed", False):
                continue
            px = self._price(s)
            if px is None:
                continue
            stop, targets = float(setup["stop"]), [float(t["price"]) for t in setup["targets"]]
            rec = self._record_call(cfg, a, side, now)
            if rec is False:
                continue                              # public timeframe but no fresh filled record call: not taken
            if rec:
                # v3.1 (owner, 25 Nov 2026: bots must show what the record shows): the record's own levels, entry and
                # leverage - the same trade, not a look-alike
                stop, targets, px = rec["stop"], rec["targets"], rec["entry"]
            elif a["decision"] != "BUY ON PULLBACK" and (a.get("price_quality") or {}).get("quality", "live") != "live":
                continue                              # V3.2 (audit R-14): no market fill at an old candle close
            if cfg.get("tp1_only"):
                targets = targets[:1]                 # v2.8 15m demo: the whole position closes at TP1
            # the plan must still make sense at the price the bot can actually get
            if side * (px - stop) <= 0 or side * (targets[0] - px) <= 0:
                continue
            # v2.3: spot pays twice the futures fee - skip a trade whose target 1 would mostly go to costs
            if cfg.get("market") != "futures" and not analysis.beats_costs(px, stop, futures=False):
                continue
            fc = a.get("forecast") or {}
            info = {"signal": a["signal"]["signal"], "decision": a["decision"], "confidence": a.get("confidence"),
                    "grade": a.get("grade"),           # v2.17: shown to members instead of the confidence %
                    "p_up": (fc.get("probabilities") or {}).get("up"), "p_down": (fc.get("probabilities") or {}).get("down"),
                    "predicted": fc.get("predicted"), "model_version": fc.get("model_version"),
                    "edge_confirmed": fc.get("edge_confirmed"), "rr": setup.get("risk_reward"),
                    "bar_ts": a["bar_ts"], "timeframe": cfg["timeframe"], "atr": setup.get("atr")}
            run = (rec or {}).get("runner") if rec else (setup.get("runner") or {})
            run = run or {}
            if run.get("on") and run.get("target") and not cfg.get("tp1_only"):
                info["run_target"] = float(run["target"])         # v2.3: AI let-it-run exit for this trade
            if rec:
                info["signal_id"] = rec["id"]
            eq = self.equity(state)
            entry = px if rec else float(setup["ideal_entry"]) if a["decision"] == "BUY ON PULLBACK" else px
            risk_per_unit = abs(entry - stop)
            if cfg.get("tp1_r") and len(targets) > 1:
                # v2.40 test bot: TP1 at tp1_r x the risk from its own entry (the exit study's best 15m candidate)
                t1 = entry + side * float(cfg["tp1_r"]) * risk_per_unit
                if side * (targets[1] - t1) > 0 and side * (t1 - px) > 0:
                    targets = [t1] + targets[1:]
                    info["tp1_r"] = float(cfg["tp1_r"])
            fut = cfg.get("market") == "futures"
            lev = 1.0
            if fut:
                if rec and rec.get("leverage"):       # v3.1: the card's leverage (same ROI as the record)
                    lev = float(rec["leverage"])
                elif F.in_policy(cfg["timeframe"]):
                    # v2.14 (15m): leverage chosen by the engine (10-50x from stop distance, coin tier and grade); a
                    # trade whose stop is too wide for 10x is skipped (liquidation never before the stop)
                    el = F.engine_leverage(entry, stop, s, a.get("grade"), cfg["timeframe"])
                    if el is None:
                        continue
                    lev = float(el)
                else:                                   # v2.13: up to the bot's leverage, lowered to the safe one
                    lev = cfg.get("leverage", 1.0)
                    if cfg.get("safe_leverage", True):
                        lev = float(min(lev, F.safe_leverage(entry, stop, lev, symbol=s)))
            fee_rate = F.FUTURES_FEE_RATE if fut else self.fee
            # risk-based size (the stop decides the loss, not the leverage); the margin per position is capped
            mult = size_multiplier(a.get("grade"), a.get("filter_score"), a.get("filter_threshold")) if cfg.get("edge_sizing", True) else 1.0
            info["size_mult"] = mult
            qty = eq * cfg["risk_per_trade_pct"] * mult / 100 / risk_per_unit
            qty = min(qty, eq * cfg["max_position_pct"] / 100 * lev / entry,
                      state["cash"] * 0.995 / (entry * (1 / lev + fee_rate)))
            info["leverage"] = lev
            if qty <= 0 or qty * entry < MIN_NOTIONAL:
                continue
            # v2.3: when the position cap shrinks a trade below half its planned risk, the win is tiny while fees stay:
            # skip it (otherwise tight-stop winners are capped but wide-stop losers are not)
            planned = eq * cfg["risk_per_trade_pct"] * mult / 100 / risk_per_unit
            if qty < 0.5 * planned:
                continue
            state["last_entry_bar"][s] = a["bar_ts"]
            if not rec and a["decision"] == "BUY ON PULLBACK" and side * (px - entry) > 0:
                reserved = qty * entry * (1 / lev + fee_rate)
                state["cash"] -= reserved
                state["pending"].append({"symbol": s, "side": side, "limit": entry, "qty": qty, "reserved": reserved, "lev": lev,
                                         "stop": stop, "targets": targets, "placed_at": now, "info": info,
                                         "last_check": _first_full_candle(now),
                                         "expires_at": now + cfg.get("pending_bars", 6) * tf_ms(cfg["timeframe"])})
                events.append({"bot": cfg["id"], "type": "limit", "symbol": s, "price": entry})
            else:
                if self._open(state, s, side, px, qty, now, info, stop, targets, lev=lev, cfg=cfg, fill_raw=bool(rec)):
                    events.append({"bot": cfg["id"], "type": "open", "symbol": s, "side": side, "price": px})
        return events

    # ---- prediction trackers ----------------------------------------------------------------------------
    def _run_prediction(self, cfg: dict[str, Any], state: dict[str, Any], syms: list[str], now: int) -> list[dict[str, Any]]:
        events = []
        tf = cfg["timeframe"]
        step = tf_ms(PATH_TF)
        # 0) futures: liquidation can happen before the bar ends
        for pos in list(state["positions"]):
            if pos.get("liq") is None:
                continue
            for ts, op, hi, lo, cl in self._path15(pos["symbol"], pos["last_check"]):
                if ts + step > pos["exit_at"]:
                    break
                pos["last_check"] = ts
                if self._liq_hit(pos, op, hi, lo):
                    self._liquidate(state, pos)
                    t = self._close_trade(cfg["id"], state, pos, ts + step, "liquidated", correct=False)
                    events.append({"bot": cfg["id"], "type": "liquidated", "symbol": pos["symbol"], "pnl": t["pnl"]})
                    break
        # 1) close every position whose bar has finished, at the close of the candle ending at exit_at
        for pos in list(state["positions"]):
            if now < pos["exit_at"]:
                continue
            path = [c for c in self._path15(pos["symbol"], pos["opened_at"] - step) if c[0] + step <= pos["exit_at"]]
            px = path[-1][4] if path and path[-1][0] + step == pos["exit_at"] else self._price(pos["symbol"])
            if px is None:
                continue
            self._reduce(state, pos, pos["qty_open"], px, False)
            t = self._close_trade(cfg["id"], state, pos, max(now, pos["exit_at"]), "bar closed",
                                  correct=pos["side"] * (px - pos["info"]["entry_ref"]) > 0)
            events.append({"bot": cfg["id"], "type": "close", "symbol": pos["symbol"], "pnl": t["pnl"]})
        # 2) act on new predictions (one per symbol per bar)
        busy = {p["symbol"] for p in state["positions"]}
        for s in syms:
            if s in busy:
                continue
            fc = analysis.model_forecast(self.rt, s, tf)
            if not fc.get("available") or state["last_bar"].get(s) == fc["bar_ts"]:
                continue
            bar_close = fc["bar_ts"] + tf_ms(tf)
            if now - bar_close > tf_ms(tf) * 0.75:
                state["last_bar"][s] = fc["bar_ts"]          # too late to act on this bar honestly
                continue
            state["last_bar"][s] = fc["bar_ts"]
            cls = fc["predicted_class"]
            side = 1 if cls == 2 else -1 if cls == 0 else 0
            if side == 0 or fc["p_max"] < cfg["min_probability"] or (side < 0 and not cfg.get("allow_short", True)):
                continue
            if cfg.get("confident_only") and not (fc.get("confident_call") or {}).get("is_confident"):
                continue    # only calls above the model's out-of-sample confident-call threshold
            px = self._price(s)
            if px is None:
                continue
            eq = self.equity(state)
            fut = cfg.get("market") == "futures"
            lev = float(cfg.get("leverage", 1.0)) if fut else 1.0
            fee_rate = F.FUTURES_FEE_RATE if fut else self.fee
            margin = min(eq * cfg["position_pct"] / 100, state["cash"] * 0.995 / (1 + fee_rate * lev))
            qty = margin * lev / px
            if qty * px < MIN_NOTIONAL:
                continue
            info = {"predicted": fc["predicted"], "p_max": fc["p_max"], "p_up": fc["probabilities"]["up"],
                    "p_down": fc["probabilities"]["down"], "confidence": (fc.get("confidence") or {}).get("confidence"),
                    "model_version": fc["model_version"], "edge_confirmed": fc["edge_confirmed"],
                    "bar_ts": fc["bar_ts"], "entry_ref": px, "entry_delay_min": round((now - bar_close) / 60000, 1),
                    "expected_return": fc.get("expected_return"), "timeframe": tf}
            info["leverage"] = lev
            if self._open(state, s, side, px, qty, now, info, exit_at=bar_close + tf_ms(tf), lev=lev, cfg=cfg):
                events.append({"bot": cfg["id"], "type": "open", "symbol": s, "side": side, "price": px})
        return events

    # ---- reporting --------------------------------------------------------------------------------------
    PUBLISH_TRADES, PUBLISH_CURVE = 60, 300

    @classmethod
    def slim(cls, rep: dict[str, Any]) -> dict[str, Any]:
        """v2.38: the published `views/bots` (was ~390 KB: 300 trades and 600 curve points per bot, too heavy for
        low-memory phones): the latest PUBLISH_TRADES trades and at most PUBLISH_CURVE curve points per bot. Stats are
        computed on everything before this, so no figure changes; the engine keeps using the full report."""
        out = dict(rep)
        bots = []
        for b in rep.get("bots") or []:
            curve = b.get("equity_curve") or []
            step = max(1, -(-len(curve) // cls.PUBLISH_CURVE))
            c = curve[::step]
            if curve and c[-1] is not curve[-1]:
                c = c + [curve[-1]]
            bots.append({**b, "trades": (b.get("trades") or [])[: cls.PUBLISH_TRADES], "equity_curve": c})
        out["bots"] = bots
        return out

    def report(self) -> dict[str, Any]:
        out = []
        for cfg, state in self.bots():
            trades = self.db.query("SELECT * FROM bot_trades WHERE bot_id = ? ORDER BY closed_at DESC", (cfg["id"],))
            for t in trades:
                t["info"] = loads(t["info"], {})
            eq = self.db.query("SELECT ts, equity, benchmark FROM bot_equity WHERE bot_id = ? ORDER BY ts", (cfg["id"],))
            deps = state.get("deposits") or []
            if deps:
                # v3.1: added capital is not profit - earlier points are shown on the same base (curve stays continuous,
                # drawdowns and P/L unchanged); buy & hold is scaled to the same capital
                scale = float(state.get("deposited") or cfg["starting_balance"]) / float(cfg["starting_balance"] or 1)
                eq = [{**e, "equity": e["equity"] + sum(d["amount"] for d in deps if e["ts"] < d["at"]),
                       "benchmark": (e["benchmark"] * scale) if e.get("benchmark") else e.get("benchmark")} for e in eq]
            step = max(1, len(eq) // 600)
            curve = eq[::step] + ([eq[-1]] if eq and (len(eq) - 1) % step else [])
            out.append({"config": cfg, "state": {k: state.get(k) for k in ("cash", "equity", "benchmark", "started_at",
                                                                          "updated_at", "fees_paid", "funding_paid",
                                                                          "liquidations", "deposited", "deposits")},
                        "positions": state["positions"], "pending": state["pending"],
                        "stats": trade_stats(trades, cfg, state, eq), "trades": trades[:300], "equity_curve": curve})
        return {"bots": out, "defaults": DEFAULT_BOTS, "path_timeframe": PATH_TF,
                "costs": {"fee_rate": self.fee, "futures_fee_rate": F.FUTURES_FEE_RATE, "slippage_bps": settings.slippage_bps,
                          "spread_bps": settings.spread_bps, "maintenance_margin": F.MAINTENANCE_MARGIN,
                          "default_funding_rate": F.DEFAULT_FUNDING_RATE},
                "funding": self.funding,
                "generated_at": now_ms()}


def _first_full_candle(now: int) -> int:
    """`last_check` value so the path starts with the first 15m candle that opened at or after `now`
    (a candle already in progress at entry time is skipped: part of it happened before the entry)."""
    step = tf_ms(PATH_TF)
    return now - step if now % step == 0 else now - now % step


def _bucket_stats(trades: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    rows = []
    for lo, hi in zip(CONF_BUCKETS[:-1], CONF_BUCKETS[1:]):
        sel = [t for t in trades if t["info"].get(key) is not None and lo <= t["info"][key] < hi]
        if sel:
            rows.append({"lo": lo, "hi": min(hi, 1.0), "n": len(sel),
                         "mean": float(np.mean([t["info"][key] for t in sel])),
                         "hit_rate": float(np.mean([t["correct"] for t in sel])),
                         "win_rate": float(np.mean([t["pnl"] > 0 for t in sel])),
                         "avg_return_pct": float(np.mean([t["return_pct"] for t in sel]))})
    return rows


def trade_stats(trades: list[dict[str, Any]], cfg: dict[str, Any], state: dict[str, Any],
                equity: list[dict[str, Any]]) -> dict[str, Any]:
    start = float(state.get("deposited") or cfg["starting_balance"])     # v3.1: money put in (start + added capital)
    eq_now = state.get("equity", start)
    bench = state.get("benchmark")
    curve = np.array([e["equity"] for e in equity]) if equity else np.array([start])
    peak = np.maximum.accumulate(curve)
    n = len(trades)
    base = {"trades": n, "return_pct": (eq_now / start - 1) * 100, "equity": eq_now,
            "benchmark_return_pct": (bench / float(cfg["starting_balance"]) - 1) * 100 if bench else None,
            "max_drawdown_pct": float((curve / peak - 1).min() * 100), "open_positions": len(state["positions"]),
            "fees_paid": state.get("fees_paid", 0.0), "funding_paid": state.get("funding_paid", 0.0),
            "liquidations": state.get("liquidations", 0)}
    if not n:
        return {**base, "note": "No closed trades yet. Statistics appear after the first trade closes."}
    pnl = np.array([t["pnl"] for t in trades])
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    rs = [t["r_multiple"] for t in trades if t["r_multiple"] is not None]
    k = int(sum(t["correct"] for t in trades))
    from ..ml.metrics import wilson

    lo, hi = wilson(k, n)
    key = "p_max" if cfg["mode"] == "prediction" else "confidence"
    by_symbol = {}
    for t in trades:
        d = by_symbol.setdefault(t["symbol"], {"n": 0, "pnl": 0.0, "correct": 0})
        d["n"] += 1
        d["pnl"] += t["pnl"]
        d["correct"] += t["correct"]
    return {
        **base, "win_rate": float(len(wins) / n), "direction_accuracy": k / n, "direction_ci95": [lo, hi],
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None,
        "avg_return_pct": float(np.mean([t["return_pct"] for t in trades])),
        "avg_r": float(np.mean(rs)) if rs else None, "total_pnl": float(pnl.sum()),
        "best_pct": float(max(t["return_pct"] for t in trades)), "worst_pct": float(min(t["return_pct"] for t in trades)),
        "longs": sum(t["side"] > 0 for t in trades), "shorts": sum(t["side"] < 0 for t in trades),
        "long_accuracy": _mean([t["correct"] for t in trades if t["side"] > 0]),
        "short_accuracy": _mean([t["correct"] for t in trades if t["side"] < 0]),
        "by_confidence": _bucket_stats(trades, key), "confidence_key": key,
        "by_exit": {r: sum(t["exit_reason"] == r for t in trades) for r in sorted({t["exit_reason"] for t in trades})},
        "by_symbol": [{"symbol": s, **d, "accuracy": d["correct"] / d["n"]} for s, d in sorted(by_symbol.items())],
        "avg_hold_h": float(np.mean([(t["closed_at"] - t["opened_at"]) / 3.6e6 for t in trades])),
        "avg_leverage": _mean([t["info"].get("leverage") or 1.0 for t in trades]),
        "avg_roe_pct": _mean([t["info"]["roe_pct"] for t in trades if t["info"].get("roe_pct") is not None]),
        "long_pnl": float(sum(t["pnl"] for t in trades if t["side"] > 0)),
        "short_pnl": float(sum(t["pnl"] for t in trades if t["side"] < 0)),
    }


def _mean(v: list[float]) -> float | None:
    return float(np.mean(v)) if v else None


def _coll(pos: dict[str, Any]) -> float:
    """Cash set aside per unit: the entry price for spot (1x), entry / leverage for futures."""
    return pos.get("coll", pos["entry"])
