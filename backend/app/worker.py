"""Batch engine for the Firebase deployment (always-on GitHub Actions job, one cycle every 5 minutes).

  python -m app.worker tick  [--budget 600] [--local DIR]     one engine cycle
  python -m app.worker train [--budget 2700] [--local DIR]    upgrade / refresh models (full model set)

One cycle:
  1. read the website's configuration from Firestore (watchlist, settings, alert rules, demo bots)
  2. update candles incrementally, take a ticker + order-book snapshot, fetch market context
  3. score outcomes of earlier predictions and signals
  4. train any missing model with the fast model set (bootstrap)
  5. run every analysis, evaluate alerts, run the demo bots, process queued jobs (backtests, replays ...)
  6. publish the results as Firestore documents (unchanged documents are skipped)
State (candles, models, predictions, bot books) lives in a local SQLite file that the scheduler caches
between runs; Firestore holds only what the website shows.
"""
from __future__ import annotations

import argparse
import os
import asyncio
import logging
import time
from typing import Any

from .config import MODEL_TIMEFRAMES, settings
from .db import Database, dumps, get_db, loads, new_id, now_ms
from .engine.signal import optimise_weights
from .features.dataset import InsufficientData
from .ml import trainer
from .ml.models import default_models, model_status
from .data import derivs
from .data.base import tf_ms
from .services import hesper, scalp_backfill
from .services import briefing, coin_reports
from .services import leaderboard, referrals
from .services import guardian
from .services import market_data, market_intel, market_regime, risk_state, turn_detector
from .services import perf_lab
from .services import market_extras
from .services import coin_scorecard
from .services import mystand
from .services import ai_advisor, alerts, sentiment, analysis, autopaper, backtests, health, market, market_insights, membership, news, radar, telegram, replay, scanner, tracking, training
from .services.bots import DEFAULT_BOTS, BotEngine
from .services.runtime import USER, Runtime
from .sinks import BaseSink, FirestoreSink, LocalSink
from . import views
from .redact import error_text, install_logging_redaction, redact

log = logging.getLogger("engine")
SCHEDULE_MIN = 4
HOURLY_TFS = {"12h", "1d", "3d", "1w"}


class StaticFeed:
    """Ticker snapshot taken once per cycle (the website streams live prices itself)."""

    def __init__(self, tickers: dict[str, dict[str, Any]], error: str | None = None):
        self.tickers = tickers
        self.taken_ms = now_ms()
        self.error = error

    def set_symbols(self, symbols: list[str]) -> None:
        return None

    def publish(self, message: dict[str, Any]) -> None:
        return None

    def health(self) -> dict[str, Any]:
        ok = bool(self.tickers)
        return {"status": "OK" if ok else "DOWN", "transport": "engine snapshot (website streams live prices)",
                "last_update_ms": self.taken_ms, "age_s": (now_ms() - self.taken_ms) / 1000, "reconnects": 0,
                "symbols": len(self.tickers), "last_error": self.error}


def norm_symbol(raw: str) -> str:
    s = str(raw).upper().replace("-", "/").replace("_", "/")
    if "/" not in s:
        s = f"{s[:-4]}/USDT" if s.endswith("USDT") and len(s) > 4 else f"{s}/USDT"
    return s


# ---- configuration from the website --------------------------------------------------------------------

def cleanup_bots(bots: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """v2.2 tidy-up of the demo bots: identical copies are removed, a bot whose id names another timeframe gets
    that timeframe (and restarts), and prediction trackers only take the model's confident calls (fewer trades,
    less fee drag)."""
    import re

    out, seen, removed, retimed, confident = [], {}, [], [], []
    for b in bots:
        b = dict(b)
        m = re.search(r"-(15m|1h|4h|12h|1d|3d)(?:$|-)", str(b.get("id", "")))
        if m and b.get("timeframe") != m.group(1):
            b["timeframe"] = m.group(1)
            b["reset_token"] = f"tf-{b.get('reset_token', '1')}"
            retimed.append(b["id"])
        if b.get("mode") == "prediction" and not b.get("confident_only"):
            b["confident_only"] = True
            confident.append(b["id"])
        sig = dumps({k: v for k, v in sorted(b.items()) if k not in ("id", "name", "reset_token")})
        if sig in seen:
            removed.append(b["id"])
            continue
        seen[sig] = b["id"]
        out.append(b)
    return out, {"removed_duplicates": removed, "timeframe_fixed": retimed, "confident_only": confident}

MAJOR_COINS = ["BTC/USDT", "ETH/USDT", "XRP/USDT", "BNB/USDT", "SOL/USDT", "DOGE/USDT", "TRX/USDT", "ADA/USDT",
               "LINK/USDT", "AVAX/USDT", "SUI/USDT", "XLM/USDT", "GRAM/USDT", "HBAR/USDT", "BCH/USDT", "LTC/USDT",
               "DOT/USDT", "UNI/USDT", "NEAR/USDT", "APT/USDT", "AAVE/USDT"]
# coins the exchange renamed: the old pair stops trading, the new one continues the same asset
# (Binance: Toncoin TON -> Gram GRAM, trading as GRAM/USDT from 2026-07-02)
RENAMED = {"TON/USDT": "GRAM/USDT"}
MSTR = "MSTR/USDT"           # v2.49 Strategy Inc. stock perpetual (futures only, data/futures_only.py)
SILVER = "XAG/USDT"          # v2.69 silver (XAG) perpetual, MEXC SILVER_USDT; watch only (analysis.WATCH_ONLY_COINS)
ANTHROPIC = "ANTHROPIC/USDT" # v2.65 Anthropic pre-IPO perpetual (futures only, MEXC ANTHROPIC_USDT)
GOLD = "PAXG/USDT"           # gold (tracks XAU/USD); added to the watchlist once in v2.1
MEMBER_COIN_LIMIT = 5        # default: coins one member can add for themselves (admin can change: config/limits)
MEMBER_COINS_MAX = 25        # default: all members together, on top of the admin's list (keeps the engine within its time)


# v2.4 testing mode: the 10 coins (ranked by proven out-of-sample edges on the bot timeframes, 28 Oct 2026) + gold
# Gold is PAXG (the app's gold: shown as GOLD, forex.com chart, gold notes on signals; longer tested history than XAUT)
TEST_COINS = ["BTC/USDT", "ETH/USDT", "BNB/USDT", "XRP/USDT", "SOL/USDT", "DOGE/USDT", "LTC/USDT", "AAVE/USDT",
              "AVAX/USDT", GOLD]


def member_limits(sink: BaseSink) -> tuple[int, int]:
    d = sink.get("config/limits") or {}
    try:
        per = max(0, min(50, int(d.get("member_coin_limit", MEMBER_COIN_LIMIT))))
        total = max(0, min(200, int(d.get("member_coins_max", MEMBER_COINS_MAX))))
    except (TypeError, ValueError):
        per, total = MEMBER_COIN_LIMIT, MEMBER_COINS_MAX
    return per, total


def clear_admin_practice(sink: BaseSink) -> dict[str, Any]:
    """Delete the admins' practice accounts (spot + futures), their practice trades and their auto-trade log.
    Auto-trade settings stay. Trades without an owner come from the old single shared (admin) account."""
    import os
    out: dict[str, Any] = {"accounts": 0, "trades": 0, "admins": 0}
    uids = [u for u in (sink.uid_for_email(e.strip()) for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()) if u]
    out["admins"] = len(uids)
    for uid in uids:
        for path in (f"paper/{uid}_spot", f"paper/{uid}_futures", f"auto_paper_state/{uid}"):
            if sink.get(path) is not None:
                sink.delete(path)
                out["accounts"] += 1
    for path in ("paper/current", "paper/futures"):          # legacy shared accounts from before memberships
        if sink.get(path) is not None:
            sink.delete(path)
            out["accounts"] += 1
    for col in ("paper_trades", "paper_futures_trades"):
        for did, d in sink.list(col):
            if not d.get("uid") or d.get("uid") in uids:
                sink.delete(f"{col}/{did}")
                out["trades"] += 1
    return out


def clear_all_practice(sink: BaseSink) -> dict[str, Any]:
    """Delete every person's practice accounts (spot + futures), practice trades and auto-trade logs, so all members
    restart from the starting balance. Auto-trade settings, memberships, watchlists and alerts stay."""
    out: dict[str, Any] = {"accounts": 0, "trades": 0, "auto_logs": 0}
    for did, _ in sink.list("paper"):
        sink.delete(f"paper/{did}")
        out["accounts"] += 1
    for did, _ in sink.list("auto_paper_state"):
        sink.delete(f"auto_paper_state/{did}")
        out["auto_logs"] += 1
    for col in ("paper_trades", "paper_futures_trades"):
        for did, _ in sink.list(col):
            sink.delete(f"{col}/{did}")
            out["trades"] += 1
    return out


def _off_bot(b: dict[str, Any]) -> bool:
    """A bot on a paused timeframe, or a public-signal bot on a demo-only timeframe (v2.6 / v2.8)."""
    from .services.analysis import DEMO_ONLY_TFS, PAUSED_TFS
    tf = b.get("timeframe")
    return tf in PAUSED_TFS or (tf in DEMO_ONLY_TFS and not b.get("demo_only"))


def _policy_bot(b: dict[str, Any]) -> dict[str, Any]:
    """v2.8 timeframe policy on one bot: 1h / 4h decision bots held as the record (200 / 100 candles), 1h grade A only."""
    from .services.analysis import A_ONLY_TFS
    from .services.bots import _HOLD
    tf = b.get("timeframe")
    if b.get("mode") == "decision" and tf in ("15m", "1h", "4h"):
        b = {**b, "max_hold_bars": _HOLD[tf]}
    # v2.40: 15m signals are public for grades A+B, but the 15m bot stays grade A (owner unchanged)
    if b.get("mode") == "decision" and (tf in A_ONLY_TFS or tf == "15m") and not b.get("test_only"):
        b = {**b, "grades": "A", "name": str(b.get("name") or "").replace("grades A+B", "grade A")}
    return b


def policy_default_bots() -> list[dict[str, Any]]:
    """The default bot line-up under the current timeframe policy: no bots on paused / demo-only timeframes (except
    demo bots on demo-only timeframes), grade A on A-only timeframes, 1h 200 candles, 4h 100 candles (used when config/bots is missing)."""
    from .services.analysis import DEMO_ONLY_TFS
    from .services.bots import DEMO_BOTS, FUTURES_3D
    out = [_policy_bot(dict(b)) for b in DEFAULT_BOTS + [FUTURES_3D] if not _off_bot(b)]
    out += [dict(b) for b in DEMO_BOTS if b["timeframe"] in DEMO_ONLY_TFS and not _off_bot(b)]
    return out


def drop_inline_proofs(sink: BaseSink, users: dict[str, dict[str, Any]], now: int) -> int:
    n = 0
    for uid, u in users.items():
        p = u.get("payment") if isinstance(u.get("payment"), dict) else None
        if not p or not p.get("proof") or p.get("status") == "submitted":
            continue
        sink.set(f"users/{uid}", {"payment": {**p, "proof": None, "has_proof": False, "proof_deleted_at": now}}, merge=True)
        n += 1
    return n


# Free plan: 50,000 Firestore reads a day. Listing every users document each 5-minute tick cost ~300 reads per member
# a day, so the full list is read at most every USERS_EVERY_S and kept (without screenshots) in the engine's settings;
# in between only the payments waiting to be checked are read (a narrow query, so a new proof still notifies the
# admin within minutes). Approvals / blocks reach alerts and auto-trade within USERS_EVERY_S.
USERS_EVERY_S = int(os.environ.get("USERS_EVERY_S", "1800"))


def _slim_user(u: dict[str, Any]) -> dict[str, Any]:
    p = u.get("payment")
    return {**u, "payment": {k: v for k, v in p.items() if k != "proof"} | {"proof": None if p.get("proof") is None else "inline"}} \
        if isinstance(p, dict) else dict(u)


def load_users(rt: Runtime, sink: BaseSink, force: bool = False) -> tuple[dict[str, dict[str, Any]], bool]:
    """(users by uid, fully re-read now?). See USERS_EVERY_S."""
    now = now_ms()
    cache = rt.db.get_setting("users_cache", None) or {}
    if force or not cache.get("users") or now - int(cache.get("at") or 0) >= USERS_EVERY_S * 1000:
        users = dict(sink.list("users"))
        rt.db.set_setting("users_cache", {"at": now, "users": {k: _slim_user(v) for k, v in users.items()}})
        return users, True
    users = dict(cache["users"])
    for uid, d in sink.query("users", "payment.status", "==", "submitted"):
        users[uid] = _slim_user(d)
    return users, False


# v2.21 (owner, 4 Nov 2026: "notifications are not coming when trades are closed or wins are made"): close / win
# pushes needed a rule each person had to create. Now the admin and every active member get one "My signals" rule
# (every coin, every timeframe: entry, TP1-3, close) once, as an ordinary alert document they can switch off or delete
# on the Alerts page. Done once per person (settings `auto_call_alerts`), so a deleted rule is never re-added; anyone
# who already has an every-coin call rule is left alone. One Firestore write per person, once.
AUTO_CALL_EVENTS = ["new", "entry", "tp1", "tp2", "tp3", "closed"]
OWNER_KEY = "__owner__"


def ensure_call_alerts(rt: Runtime, sink: BaseSink, users: dict[str, dict[str, Any]], remote: dict[str, Any], now: int) -> int:
    done = dict(rt.db.get_setting("auto_call_alerts", None) or {})
    have = {(a.get("owner_uid") or OWNER_KEY) for a in remote.values() if isinstance(a, dict)
            and a.get("type") in ("SIGNAL_UPDATES", "SIGNAL_CLOSED") and a.get("symbol") == alerts.ALL_SYMBOLS}
    targets = [OWNER_KEY] + sorted(uid for uid, u in users.items() if membership.is_active(u, now))
    made = 0
    for key in targets:
        if key in done:
            continue
        if key not in have:
            doc = {"type": "SIGNAL_UPDATES", "symbol": alerts.ALL_SYMBOLS, "timeframe": alerts.ALL_TFS,
                   "params": {"events": AUTO_CALL_EVENTS}, "cooldown_s": 60, "enabled": True, "created_at": now, "auto": True}
            if key != OWNER_KEY:
                doc |= {"owner_uid": key, "owner_email": (users.get(key) or {}).get("email")}
            sink.set(f"alerts/auto_calls_{'owner' if key == OWNER_KEY else key}", doc)
            made += 1
        done[key] = now
    if made or len(done) != len(rt.db.get_setting("auto_call_alerts", None) or {}):
        rt.db.set_setting("auto_call_alerts", done)
    # v2.30 (owner, 14 Nov 2026): the "My signals" rules made before "new" existed get it once (the person can switch it
    # off again on the Alerts page; it is never re-added after this one-time update)
    if not rt.db.get_setting("auto_call_new_v230", False):
        for aid, a in remote.items():
            if isinstance(a, dict) and a.get("auto") and a.get("type") == "SIGNAL_UPDATES":
                ev = (a.get("params") or {}).get("events")
                if isinstance(ev, list) and "new" not in ev:
                    params = {**(a.get("params") or {}), "events": ["new", *ev]}
                    sink.set(f"alerts/{aid}", {"params": params}, merge=True)
                    rt.db.execute("UPDATE alerts SET params = ? WHERE id = ?", (dumps(params), aid))
        rt.db.set_setting("auto_call_new_v230", True)
    return made


def watch_status() -> dict[str, Any]:
    """Scalar Health fields from the fast price watch's status file (app/watch.py), {} when it has not run."""
    import json as _json
    from pathlib import Path as _P
    url = settings.database_url
    try:
        f = _P(url.replace("sqlite:///", "")).parent / "watch_status.json"
        st = _json.loads(f.read_text()) if url.startswith("sqlite:///") and f.exists() else {}
        return {"watch_last_at": st.get("at"), "watch_coins": st.get("coins"), "watch_priced": st.get("priced"),
                "watch_sent_total": st.get("sent_total")} if st else {}
    except Exception:
        return {}


def flow_status() -> dict[str, Any]:
    """v2.62 order-flow recorder (app.flow_watch): last pass, coins recorded, recent errors, alerts and how often the
    price followed them (read from its own files; nothing is published while there are fewer than 20 alerts)."""
    try:
        from pathlib import Path as _P
        url = settings.database_url
        if not url.startswith("sqlite:///"):
            return {}
        folder = _P(url.replace("sqlite:///", "")).parent
        import json as _json
        f = folder / "flow_state.json"
        st = _json.loads(f.read_text()) if f.exists() else {}
        out: dict[str, Any] = {"flow_last_at": st.get("at"), "flow_coins": st.get("coins"), "flow_errors": len(st.get("errors") or [])} if st else {}
        if (folder / "flow.db").exists():
            from . import flow_watch
            out["flow_alerts"] = flow_watch.stats(flow_watch.FlowDB(str(folder / "flow.db")))
        return out
    except Exception:
        return {}


HESPER_AUDIENCE_EVERY_S = 1800


def hesper_members(rt: Runtime, sink: BaseSink, force: bool = False) -> list[str]:
    """v2.30: active members who see the Hesper challenge (config/hesper.visibility == 'members'), else none. One
    Firestore read at most every 30 min (or at once on a tick with a challenge event); kept in setting
    `hesper_push_members` for the fast price watch (app/watch.py, v2.31)."""
    now = now_ms()
    if not force and now - int(rt.db.get_setting("hesper_push_members_at", 0) or 0) < HESPER_AUDIENCE_EVERY_S * 1000:
        return list(rt.db.get_setting("hesper_push_members", None) or [])
    try:
        if ((sink.get("config/hesper") or {}).get("visibility") or "admin") != "members":
            uids: list[str] = []
        else:
            uids = sorted(uid for uid, u in load_users(rt, sink)[0].items() if membership.is_active(u, now))
    except Exception:
        return list(rt.db.get_setting("hesper_push_members", None) or [])
    rt.db.set_setting("hesper_push_members", uids)
    rt.db.set_setting("hesper_push_members_at", now)
    return uids


def publish_hesper(rt: Runtime, sink: BaseSink) -> None:
    """views/hesper: the Hesper Challenge, with Last Stand (v2.63) inside the same document (same readers, no new
    document or rule)."""
    hv = hesper.view(rt)
    lv = hesper.view(rt, hesper.LastStand)
    hv["laststand"] = lv
    sink.view("hesper", hv, min_interval_s=900, core=[hesper.core(hv), hesper.core(lv)])


def coin_busy(rt: Runtime, sym: str) -> bool:
    """True while anything still runs on the coin: a record call (open or waiting for entry), a bot position / order,
    or the Hesper Challenge trade / order."""
    if rt.db.one("SELECT 1 AS x FROM signals WHERE symbol = ? AND status = 'OPEN' LIMIT 1", (sym,)):
        return True
    for r in rt.db.query("SELECT state FROM bots"):
        st = loads(r["state"], {}) or {}
        if any(q.get("symbol") == sym for q in (st.get("positions") or []) + (st.get("pending") or [])):
            return True
    for c in (*hesper.CHALLENGES, mystand.CallBook):            # v2.63: Hesper Challenge and Last Stand; members' book
        hs = rt.db.get_setting(c.STATE_KEY, None) or {}
        if any(q.get("symbol") == sym for q in (hs.get("positions") or []) + (hs.get("pending") or [])):
            return True
    return False


def retire_coins(rt: Runtime, sink: BaseSink, doc: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """v2.32 (owner, 14 Nov 2026: "after they complete their running trades"): analysis.RETIRING_COINS get no new calls;
    each leaves config/watchlist once nothing runs on it. Flag RETIRE_FLAG when all are gone (then the coins may be
    re-added by the admin like any coin)."""
    if rt.db.get_setting(analysis.RETIRE_FLAG, False):
        return doc, []
    names = [norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]]
    gone = [c for c in analysis.RETIRING_COINS if c in names and not coin_busy(rt, c)]
    if gone:
        doc = {**doc, "symbols": [i for i, n in zip(doc["symbols"], names) if n not in gone], "updated_at": now_ms()}
        sink.set("config/watchlist", doc)
    left = [c for c in analysis.RETIRING_COINS if c in names and c not in gone]
    if not left:
        rt.db.set_setting(analysis.RETIRE_FLAG, True)
    return doc, gone


ALERT_COOLDOWN_MIN_S, ALERT_COOLDOWN_MAX_S = 60, 365 * 86_400     # same range as the Firestore rules
_SYMBOL_RE = __import__("re").compile(r"^[A-Za-z0-9]{1,20}([/_-]?[A-Za-z0-9]{2,10})?$")


def alert_row(a: Any, inactive: set[str] | frozenset = frozenset()) -> tuple | None:
    """(type, symbol, timeframe, params, cooldown_s, enabled) of one member-written alert, or None when it is malformed
    (wrong type, missing / odd symbol, bad cooldown ...). Never raises."""
    try:
        if not isinstance(a, dict) or a.get("type") not in alerts.ALERT_TYPES:
            return None
        sym = a.get("symbol")
        if not isinstance(sym, str) or not _SYMBOL_RE.match(sym.strip()):
            return None
        tf = a.get("timeframe", "4h")
        if not isinstance(tf, str) or not tf or len(tf) > 8:
            tf = "4h"
        params = a.get("params") or {}
        if not isinstance(params, dict):
            return None
        cd = a.get("cooldown_s", 3600)
        if isinstance(cd, bool) or not isinstance(cd, (int, float)) or cd != cd:
            cd = 3600
        cd = int(max(ALERT_COOLDOWN_MIN_S, min(ALERT_COOLDOWN_MAX_S, cd)))
        enabled = a.get("enabled", True)
        enabled = enabled if isinstance(enabled, bool) else True
        return (a["type"], norm_symbol(sym.strip()), tf, dumps(params), cd, int(enabled and a.get("owner_uid") not in inactive))
    except Exception:
        return None


# ---- one-time migrations: lost-state guard (v2.13) ---------------------------------------------------------
# Every one-time migration is guarded by a settings flag in the engine's SQLite file. If that file were ever lost
# (Actions cache gone, backup not restored), the old migrations would run again and wipe real data (members' practice
# accounts, bot books, the counted record). So: the completed flags are mirrored to Firestore `admin/migrations`
# (owner-only by the rules; the engine's service account bypasses them) and a flag counts as done when either has it;
# and on a database that looks brand new (no signals and no migration flag at all) every historical migration is marked
# done instead of run. A NEW migration must add its flag here.
MIGRATION_FLAGS = (
    "demo_1d_v264", "retire_bstocks_v232", "auto_call_new_v230", "drop_inline_proofs_v1", "testing_v24", "testing_v24b", "watchlist_majors_v2", "gold_paxg_v21", "support_email_v23",
    "fresh_start_v23", "pause_15m_v26", "tf_policy_v28", "demo_1d3d_v210", "scalping_v1", "public_15m_v211",
    "public_1d3d_v212", "reset_v1_done", "bots_lev20_v23", "reset_15m_v23", "members_practice_v23", "reset_15m_v23b",
    "bots_spotcap_v23", "bots_cleanup_v22", "fresh_start_v2", "tracking_be_v23b", "scalping_since_nov1",
    "scalp_backfill_v1", "honest_record_v213", "fresh_restart_v214", "fresh_restart_v218",
    "coins_growth_v216", "test_tp08_v240", "test_b_short_v32", "exclude_15m_b_v242", "mstr_v249", "anthropic_v265", "silver_v269", "mexc_clean_v269",
    "fresh_restart_v3", "restore_hesper_v3", "auto_limits_10_v31", "remove_xmr_v31", "bots_unrecorded_v31", "bots_unrecorded_trades_v31", "remove_anthropic_25nov_v31", "remove_paxg_bot_24nov_v31", "remove_waiting_ena_26nov_v31", "remove_sol_3dec_v37",
)
MIGRATIONS_DOC = "admin/migrations"
MIGRATIONS_RECHECK_MS = 6 * 3_600_000      # Firestore is read again at most this often while a flag is missing locally


def _flag_done(v: Any) -> bool:
    return v not in (None, False, 0, "", [], {})


def _local_flags(db: Database) -> dict[str, Any]:
    return {f: v for f in MIGRATION_FLAGS if _flag_done(v := db.get_setting(f, None))}


def _looks_fresh(db: Database) -> bool:
    """A brand-new (or lost) engine database: no signal ever logged and no one-time migration flag set."""
    try:
        n = int((db.one("SELECT COUNT(*) AS n FROM signals") or {}).get("n") or 0)
    except Exception:
        n = 0
    return n == 0 and not _local_flags(db)


def migration_guard(rt: Runtime, sink: BaseSink) -> dict[str, Any]:
    """Before sync_config's one-time migrations: take done flags from Firestore, and on a fresh database mark every
    historical migration done (never run destructive history - clearing practice accounts, bot books, restarting the
    record - on an empty state). Returns a note; never raises."""
    db, note = rt.db, {}
    local = _local_flags(db)
    missing = [f for f in MIGRATION_FLAGS if f not in local]
    if not missing:
        return note
    fresh = _looks_fresh(db)
    now = now_ms()
    checked = int(db.get_setting("migrations_fs_checked", 0) or 0)
    if fresh or now - checked >= MIGRATIONS_RECHECK_MS:
        try:
            remote = (sink.get(MIGRATIONS_DOC) or {}).get("flags") or {}
            db.set_setting("migrations_fs_checked", now)
        except Exception as exc:
            remote = {}
            note["firestore_error"] = f"{type(exc).__name__}"[:80]      # a fresh database still never runs history (below)
        taken = [f for f in missing if _flag_done(remote.get(f))]
        for f in taken:
            db.set_setting(f, remote[f])
        if taken:
            note["from_firestore"] = taken
            missing = [f for f in missing if f not in taken]
    if fresh and missing:
        for f in missing:
            db.set_setting(f, now if f == "reset_v1_done" else True)
        note["fresh_database_marked_done"] = missing
        log.warning("fresh engine database: %d historical one-time migrations marked done, not run", len(missing))
    return note


def mirror_migrations(rt: Runtime, sink: BaseSink) -> bool:
    """Copy the completed one-time migration flags to Firestore admin/migrations (only when the set grew). Never raises."""
    local = _local_flags(rt.db)
    if not local:
        return False
    mirrored = set(rt.db.get_setting("migrations_mirrored", []) or [])
    if set(local) <= mirrored:
        return False
    try:
        sink.set(MIGRATIONS_DOC, {"flags": {k: (v if isinstance(v, (bool, int, float, str)) else True) for k, v in local.items()},
                                  "updated_at": now_ms()}, merge=True)
        rt.db.set_setting("migrations_mirrored", sorted(set(local) | mirrored))
        return True
    except Exception as exc:
        log.warning("migration flags not mirrored: %s", type(exc).__name__)
        return False


# v2.16 (owner decision, 3 Nov 2026): five more large, liquid coins with years of Binance spot history and perpetual
# futures on Hyperliquid / OKX (the engine's futures data). Chosen from the majors not on the live watchlist (TRX and
# UNI are already there; TON is renamed GRAM with only months of history under the new name): LINK, ADA, SUI, DOT, NEAR.
GROWTH_COINS = ["LINK/USDT", "ADA/USDT", "SUI/USDT", "DOT/USDT", "NEAR/USDT"]


def add_growth_coins(rt: Runtime, doc: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Append GROWTH_COINS to the watchlist document (not pinned) - only coins the exchange lists and that are not on it
    yet (renames applied). Returns (document, added). The caller writes it and sets the one-time flag."""
    have = {RENAMED.get(n, n) for n in (norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc.get("symbols") or [])}
    add = []
    for m in GROWTH_COINS:
        m = RENAMED.get(m, m)
        if m in have or m in add:
            continue
        try:
            listed = m in asyncio.run(rt.provider.search_markets(m.split("/")[0], 50))
        except Exception:
            listed = False                    # unknown: not added (the admin can still add it on the website)
        if listed:
            add.append(m)
    if not add:
        return doc, []
    return {**doc, "symbols": list(doc.get("symbols") or []) + [{"symbol": m, "pinned": False} for m in add],
            "updated_at": now_ms()}, add


def sync_config(rt: Runtime, sink: BaseSink) -> dict[str, Any]:
    notes: dict[str, Any] = {}
    guard = migration_guard(rt, sink)
    if guard:
        notes["migrations"] = guard
    # memberships: pause the alerts of people who are no longer active; payment / renewal notifications
    _b = getattr(rt, "beat", None) or (lambda *_: None)
    _b("config: members")
    # the one-time inline-screenshot clean-up below needs the real documents: a full read until it has run
    users, _full = load_users(rt, sink, force=not rt.db.get_setting("drop_inline_proofs_v1", False))
    now = now_ms()
    inactive = membership.inactive_uids(users, now)
    msgs, seen = membership.notifications(users, rt.db.get_setting("membership_notified", {}), now)
    if msgs:
        _b("config: membership notifications")
        notes["membership_push"] = sink.send_push(msgs)
    rt.db.set_setting("membership_notified", seen)
    # owner request 31 Oct 2026: delete the old payment screenshots kept inside users/{uid} (all from free members);
    # a proof still waiting to be checked is kept. Once only.
    if not rt.db.get_setting("drop_inline_proofs_v1", False):
        notes["inline_proofs_deleted"] = drop_inline_proofs(sink, users, now)
        rt.db.set_setting("drop_inline_proofs_v1", True)
    if inactive:
        notes["inactive_members"] = len(inactive)
    # coins members added for themselves (active members only, a few each, capped overall)
    member_coins: list[str] = []
    per_member, all_members = member_limits(sink)
    for uid, d in (sink.list("user_coins") if per_member > 0 else []):     # testing mode: 0 extra coins, no read
        if uid in users and uid not in inactive:
            for x in (d.get("symbols") or [])[:per_member]:
                sym = norm_symbol(x)
                sym = RENAMED.get(sym, sym)
                if sym not in member_coins:
                    member_coins.append(sym)
    # v2.4 testing mode (owner request, 28 Oct 2026 09:25 Dubai): two weeks of focused testing on 10 coins chosen by
    # proven out-of-sample edges (most timeframes with an edge, then hit rate, liquid coins only) + gold; only the 5
    # futures bots run; every bot book, every practice account and the counted record restart now (wins and losses
    # alike; older signals stay in the Signal log). Members cannot add extra coins during the test.
    if not rt.db.get_setting("testing_v24", False) and not rt.db.get_setting("fresh_start_v23", False):
        rt.db.set_setting("testing_v24", True)         # a brand-new install starts clean anyway (and keeps its own coins)
        rt.db.set_setting("testing_v24b", True)
    if not rt.db.get_setting("testing_v24", False):
        _b("config: testing mode v2.4")
        sink.set("config/watchlist", {"symbols": [{"symbol": c, "pinned": c in ("BTC/USDT", GOLD)} for c in TEST_COINS],
                                      "updated_at": now_ms(), "testing_mode": True})
        sink.set("config/limits", {**(sink.get("config/limits") or {}), "member_coins_max": 0, "updated_at": now_ms()})
        fut = [{**b, "reset_token": "v24"} for b in DEFAULT_BOTS if b.get("market") == "futures"]
        sink.set("config/bots", {"bots": fut, "updated_at": now_ms(), "defaults_added": [b["id"] for b in DEFAULT_BOTS]})
        for t in ("bot_trades", "bot_equity", "bots"):
            rt.db.execute(f"DELETE FROM {t}")
        rt.db.execute("DELETE FROM app_settings WHERE key LIKE 'safety:%'")
        rt.db.set_setting("record_since", now_ms())
        rt.db.set_setting("record_since_tf", {})
        rt.db.set_setting("testing_since", now_ms())
        notes["testing_v24"] = {"coins": TEST_COINS, "bots": [b["id"] for b in fut], "practice": clear_all_practice(sink)}
        rt.db.set_setting("testing_v24", True)
        rt.db.set_setting("testing_v24b", True)
    if rt.db.get_setting("testing_v24", False) and not rt.db.get_setting("testing_v24b", False):
        # 28 Oct: the first testing list had XAUT as gold; the app's gold is PAXG (labels, chart, notes) - swap once
        doc = sink.get("config/watchlist") or {}
        items = [i for i in (doc.get("symbols") or []) if (i.get("symbol") if isinstance(i, dict) else i) != "XAUT/USDT"]
        if not any((i.get("symbol") if isinstance(i, dict) else i) == GOLD for i in items):
            items.append({"symbol": GOLD, "pinned": True})
        sink.set("config/watchlist", {**doc, "symbols": items, "updated_at": now_ms()})
        rt.db.set_setting("testing_v24b", True)
    if not rt.db.get_setting("remove_xmr_v31", False):
        # v3.1 (owner, 24 Nov 2026: "yes remove xmr"): Binance stopped XMR in Feb 2024, no live price anywhere we read;
        # it leaves the watchlist once (old candles and records kept; the admin can add it back like any coin)
        doc = sink.get("config/watchlist") or {}
        items = doc.get("symbols") or []
        keep = [i for i in items if norm_symbol(i.get("symbol") if isinstance(i, dict) else i) != "XMR/USDT"]
        if len(keep) != len(items):
            sink.set("config/watchlist", {**doc, "symbols": keep, "updated_at": now_ms()})
            notes["removed_xmr"] = True
        rt.db.set_setting("remove_xmr_v31", True)
    # watchlist
    _b("config: watchlist")
    doc = sink.get("config/watchlist")
    if doc is None or not isinstance(doc.get("symbols"), list):
        sink.set("config/watchlist", {"symbols": [{"symbol": w["symbol"], "pinned": bool(w["pinned"])}
                                                  for w in rt.watchlist()], "updated_at": now_ms()})
    else:
        if not rt.db.get_setting("watchlist_majors_v2", False):
            # v2.0: one-time expansion to the major coins (the admin can remove any of them afterwards;
            # coins without a proven edge get no AI-led signals, so quality is protected)
            have = {norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]}
            add = []
            for m in MAJOR_COINS:
                if m in have:
                    continue
                try:      # only coins the exchange really lists
                    if m in asyncio.run(rt.provider.search_markets(m.split("/")[0], 50)):
                        add.append(m)
                except Exception:
                    pass
            if add:
                doc = {**doc, "symbols": list(doc["symbols"]) + [{"symbol": m, "pinned": False} for m in add],
                       "updated_at": now_ms()}
                sink.set("config/watchlist", doc)
                notes["majors_added"] = add
            rt.db.set_setting("watchlist_majors_v2", True)
        if not rt.db.get_setting("gold_paxg_v21", False):
            # v2.1: gold signals. Forex.com has no free data feed; PAXG (one token = one troy ounce of gold, Binance
            # spot) tracks XAU/USD closely, so the models train on it and the website labels it as gold.
            have = {norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]}
            if GOLD not in have:
                try:
                    listed = GOLD in asyncio.run(rt.provider.search_markets("PAXG", 50))
                except Exception:
                    listed = False
                if listed:
                    doc = {**doc, "symbols": list(doc["symbols"]) + [{"symbol": GOLD, "pinned": True}], "updated_at": now_ms()}
                    sink.set("config/watchlist", doc)
                    notes["gold_added"] = GOLD
            rt.db.set_setting("gold_paxg_v21", True)
        if not rt.db.get_setting("coins_growth_v216", False):
            # v2.16: five more coins once (removing one later sticks); never on a fresh database (migration_guard)
            doc, grown = add_growth_coins(rt, doc)
            if grown:
                sink.set("config/watchlist", doc)
                notes["coins_growth_v216"] = grown
            rt.db.set_setting("coins_growth_v216", True)
        if not rt.db.get_setting("mstr_v249", False) and os.environ.get("ADD_MSTR", "1") != "0":
            # v2.49 (owner, 17 Nov 2026: "we want to have it on signals"): MSTR/USDT once, candles from MEXC futures
            # (data/futures_only.py). Signals start only where its nightly models prove an edge, like every coin.
            have = {norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]}
            if MSTR not in have:
                doc = {**doc, "symbols": list(doc["symbols"]) + [{"symbol": MSTR, "pinned": False}], "updated_at": now_ms()}
                sink.set("config/watchlist", doc)
                notes["mstr_v249"] = MSTR
            rt.db.set_setting("mstr_v249", True)
        if not rt.db.get_setting("anthropic_v265", False) and os.environ.get("ADD_MSTR", "1") != "0":
            # v2.65 (owner, 21 Nov 2026: "I wanted to add Anthropic"; ANT/USDT - Aragon, delisted by Binance in 2023 - was
            # added by mistake): ANT/USDT is replaced by ANTHROPIC/USDT once (candles from MEXC futures, like MSTR)
            names = [norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]]
            items = [i for i, n in zip(doc["symbols"], names) if n != "ANT/USDT"]
            if ANTHROPIC not in names:
                items.append({"symbol": ANTHROPIC, "pinned": False})
            if items != list(doc["symbols"]):
                doc = {**doc, "symbols": items, "updated_at": now_ms()}
                sink.set("config/watchlist", doc)
                notes["anthropic_v265"] = {"added": ANTHROPIC, "removed_ant": "ANT/USDT" in names}
            rt.db.set_setting("anthropic_v265", True)
        if not rt.db.get_setting("silver_v269", False) and os.environ.get("ADD_MSTR", "1") != "0":
            # v2.69 (owner, 22 Nov 2026): silver on the list to study its calls and direction; pinned so the coin
            # scorecard never suggests removing it. Watch only: never traded by bots / auto-trade, never in the record.
            have = {norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]}
            if SILVER not in have:
                doc = {**doc, "symbols": list(doc["symbols"]) + [{"symbol": SILVER, "pinned": True}], "updated_at": now_ms()}
                sink.set("config/watchlist", doc)
                notes["silver_v269"] = SILVER
            rt.db.set_setting("silver_v269", True)
        if not rt.db.get_setting("mexc_clean_v269", False):
            notes["mexc_clean_v269"] = clean_mexc_candles(rt)
            rt.db.set_setting("mexc_clean_v269", True)
        # renamed coins: rewrite the watchlist once so the website shows the new name too
        names = [norm_symbol(i["symbol"] if isinstance(i, dict) else i) for i in doc["symbols"]]
        if any(n in RENAMED for n in names):
            items, seen_syms = [], set()
            for i, n in zip(doc["symbols"], names):
                new = RENAMED.get(n, n)
                if new in seen_syms:
                    continue
                seen_syms.add(new)
                items.append({"symbol": new, "pinned": bool(i.get("pinned")) if isinstance(i, dict) else False})
            doc = {**doc, "symbols": items, "updated_at": now_ms()}
            sink.set("config/watchlist", doc)
            notes["renamed"] = {o: n for o, n in RENAMED.items() if o in names}
        doc, gone = retire_coins(rt, sink, doc)
        if gone:
            notes["retired"] = gone
        wanted = {}
        for item in doc["symbols"]:
            sym = norm_symbol(item["symbol"] if isinstance(item, dict) else item)
            wanted[sym] = bool(item.get("pinned")) if isinstance(item, dict) else False
        extra = [c for c in member_coins if c not in wanted][:all_members]
        for sym in extra:
            wanted[sym] = False
        if extra:
            notes["member_coins"] = extra
        current = set(rt.symbols())
        rejected = []
        for sym in set(wanted) - current:
            try:
                ok = sym in asyncio.run(rt.provider.search_markets(sym.split("/")[0], 50))
            except Exception:
                ok = True            # lookup failed: accept, candle sync will report a bad symbol
            if not ok:
                ok = add_futures_only(rt, sym)   # v2.72: no Binance spot market -> MEXC USDT perpetual, like silver
                if ok:
                    notes.setdefault("futures_only_added", []).append(sym)
            if ok:
                rt.add_symbol(sym)
            else:
                rejected.append(sym)
        for sym in current - set(wanted):
            rt.remove_symbol(sym)
        moved = delisted_to_mexc(rt)              # v3.1: a coin Binance stopped trading (XMR) follows MEXC instead
        if moved:
            notes["moved_to_mexc"] = moved
        for sym, pinned in wanted.items():
            rt.pin_symbol(sym, pinned)
        if rejected:
            notes["rejected_symbols"] = rejected
    # settings
    doc = sink.get("config/settings") or {}
    if isinstance(doc.get("risk_profile"), dict):
        from .engine.risk import RiskProfile

        rt.db.set_setting("risk_profile", RiskProfile.from_dict(doc["risk_profile"]).__dict__)
    if isinstance(doc.get("signal_weights"), dict):
        w = {k: max(0.0, float(v)) for k, v in doc["signal_weights"].items() if k in rt.signal_weights()}
        if sum(w.values()) > 0:
            rt.db.set_setting("signal_weights", w)
    # alert rules (website) -> local table, keeping the debounce state
    _b("config: alerts")
    remote = dict(sink.list("alerts"))
    local = {a["id"]: a for a in rt.db.query("SELECT * FROM alerts")}
    for aid in set(local) - set(remote):
        rt.db.execute("DELETE FROM alerts WHERE id = ?", (aid,))
    bad_alerts = 0
    for aid, a in remote.items():
        # member-written documents: one malformed alert is skipped (and counted), never stops the configuration step
        try:
            row = alert_row(a, inactive)
            if row is None:
                continue
            owner = a.get("owner_uid") if isinstance(a.get("owner_uid"), str) and a.get("owner_uid") else USER
            if aid in local:
                rt.db.execute("UPDATE alerts SET type = ?, symbol = ?, timeframe = ?, params = ?, cooldown_s = ?, enabled = ?, "
                              "user_id = ? WHERE id = ?", (*row, owner, aid))
            else:
                created = a.get("created_at")
                created = int(created) if isinstance(created, (int, float)) and not isinstance(created, bool) else now_ms()
                rt.db.execute("INSERT INTO alerts (id, user_id, type, symbol, timeframe, params, cooldown_s, enabled, created_at) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (aid, owner, *row, created))
        except Exception:
            bad_alerts += 1
    if bad_alerts:
        notes["bad_alerts_skipped"] = bad_alerts
    # v2.21 (owner, 4 Nov 2026): call notifications on by default (see ensure_call_alerts)
    try:
        made = ensure_call_alerts(rt, sink, users, remote, now_ms())
        if made:
            notes["call_alerts_added"] = made
    except Exception as exc:
        notes["call_alerts_error"] = f"{type(exc).__name__}"[:80]
    # support email moved to the app's own domain (owner request, 27 Oct 2026); runs once
    if not rt.db.get_setting("support_email_v23", False):
        m = sink.get("config/membership") or {}
        from . import brand
        sink.set("config/membership", {**m, "support_email": brand.SUPPORT_EMAIL, "updated_at": now_ms()})
        rt.db.set_setting("support_email_v23", True)
        notes["support_email"] = brand.SUPPORT_EMAIL
    # v2.3 fresh start (owner request, 27 Oct 2026): every bot book and the admin's practice trades are cleared -
    # wins and losses alike - the bot line-up becomes 5 spot + 5 futures signal bots, and the counted performance
    # record restarts now. Older signals stay in the Signal log; members' own practice accounts are not touched.
    if not rt.db.get_setting("fresh_start_v23", False):
        sink.set("config/bots", {"bots": [dict(b) for b in DEFAULT_BOTS], "updated_at": now_ms(),
                                 "defaults_added": [b["id"] for b in DEFAULT_BOTS]})
        for t in ("bot_trades", "bot_equity", "bots"):
            rt.db.execute(f"DELETE FROM {t}")
        rt.db.execute("DELETE FROM app_settings WHERE key LIKE 'safety:%'")     # safety switch history restarts too
        rt.db.set_setting("record_since", now_ms())
        notes["fresh_start_v23"] = {"bots": len(DEFAULT_BOTS), "admin_practice": clear_admin_practice(sink)}
        rt.db.set_setting("fresh_start_v23", True)
    # v2.6 (owner decision, 30 Oct 2026): 15m trade calls are paused (analysis.PAUSED_TFS), so the 15m demo bots are
    # removed once; their ids stay in defaults_added, so they are not added back automatically
    if not rt.db.get_setting("pause_15m_v26", False):
        doc = sink.get("config/bots") or {}
        if isinstance(doc.get("bots"), list):
            keep = [b for b in doc["bots"] if not _off_bot(b)]
            if len(keep) != len(doc["bots"]):
                sink.set("config/bots", {**doc, "bots": keep, "updated_at": now_ms()})
                notes["pause_15m_bots_removed"] = len(doc["bots"]) - len(keep)
        rt.db.set_setting("pause_15m_v26", True)
    # v2.8 timeframe policy (owner decision, 31 Oct 2026): 1d / 3d paused -> their bots go; 1h grade A only and held
    # up to 200 candles, 4h up to 100 (as the record); 15m comes back as one demo-only bot (grade A, TP1, 20x)
    if not rt.db.get_setting("tf_policy_v28", False):
        from .services.analysis import DEMO_ONLY_TFS
        from .services.bots import DEMO_15M
        doc = sink.get("config/bots") or {}
        if isinstance(doc.get("bots"), list):
            out = []
            for b in doc["bots"]:
                if _off_bot(b):
                    continue
                out.append(_policy_bot(b))
            added = []
            if "15m" in DEMO_ONLY_TFS and not any(b.get("id") == DEMO_15M["id"] for b in out):
                out.append(dict(DEMO_15M))
                added.append(DEMO_15M["id"])
            seen = sorted(set(doc.get("defaults_added") or []) | {DEMO_15M["id"]})
            sink.set("config/bots", {**doc, "bots": out, "defaults_added": seen, "updated_at": now_ms()})
            notes["tf_policy_v28"] = {"removed": len(doc["bots"]) - (len(out) - len(added)), "added": added}
        rt.db.set_setting("tf_policy_v28", True)
    # v2.10 (owner decision, 1 Nov 2026): 1d / 3d demo-only -> their demo bots are added once (removing one later sticks)
    if not rt.db.get_setting("demo_1d3d_v210", False):
        from .services.analysis import DEMO_ONLY_TFS
        from .services.bots import DEMO_BOTS
        doc = sink.get("config/bots") or {}
        if isinstance(doc.get("bots"), list):
            have = {b.get("id") for b in doc["bots"]}
            add = [dict(b) for b in DEMO_BOTS if b["timeframe"] in ("1d", "3d") and b["timeframe"] in DEMO_ONLY_TFS
                   and b["id"] not in have]
            seen = sorted(set(doc.get("defaults_added") or []) | {b["id"] for b in DEMO_BOTS})
            sink.set("config/bots", {**doc, "bots": doc["bots"] + add, "defaults_added": seen, "updated_at": now_ms()})
            notes["demo_1d3d_v210"] = [b["id"] for b in add]
        rt.db.set_setting("demo_1d3d_v210", True)
    # admin scalping log (Nov 2026): 15m grade-A demo calls are counted from this moment (set once, never moved)
    if not rt.db.get_setting("scalping_v1", False):
        if not rt.db.get_setting("scalping_since", None):
            rt.db.set_setting("scalping_since", now_ms())
        rt.db.set_setting("scalping_v1", True)
        notes["scalping_since"] = rt.db.get_setting("scalping_since", None)
    # v2.11 (owner decision, 2 Nov 2026): 15m goes public, grade A only, counted in the record like 1h / 4h. The 15m demo
    # bot becomes the normal 15m futures signal bot (grade A, standard 50/25/25 exits, 250 candles, fresh book); the
    # record counts 15m from now (record_since_tf); the scalping log keeps logging the same 15m grade-A calls.
    if not rt.db.get_setting("public_15m_v211", False):
        from .services.analysis import DEMO_ONLY_TFS
        from .services.bots import DEMO_15M, _sig_bot
        if "15m" not in DEMO_ONLY_TFS:
            doc = sink.get("config/bots") or {}
            if isinstance(doc.get("bots"), list):
                keep = [b for b in doc["bots"] if b.get("id") != DEMO_15M["id"]]
                if not any(b.get("timeframe") == "15m" and not b.get("demo_only") for b in keep):
                    keep.append({**_policy_bot(_sig_bot("15m", True)), "reset_token": "v211"})
                sink.set("config/bots", {**doc, "bots": keep, "updated_at": now_ms()})
                notes["public_15m_v211"] = [b["id"] for b in keep if b.get("timeframe") == "15m"]
            rt.db.set_setting("record_since_tf", {**(rt.db.get_setting("record_since_tf", {}) or {}), "15m": now_ms()})
        rt.db.set_setting("public_15m_v211", True)
    # v2.12 (owner decision, 2 Nov 2026): 1d / 3d go public, grade A only, counted in the record (30 candles). Their demo
    # bots are removed; a normal futures signal bot per timeframe is added (grade A, standard exits, 30 candles, fresh
    # book) unless a public bot is already there; the record counts 1d / 3d from now (record_since_tf). Calls already
    # open keep running; old 1d calls from before the v2.8 pause are judged by their own start as before.
    if not rt.db.get_setting("public_1d3d_v212", False):
        from .services.analysis import DEMO_ONLY_TFS
        from .services.bots import DEMO_BOTS, FUTURES_3D, _sig_bot
        tfs = [tf for tf in ("1d", "3d") if tf not in DEMO_ONLY_TFS]
        if tfs:
            doc = sink.get("config/bots") or {}
            if isinstance(doc.get("bots"), list):
                demo_ids = {b["id"] for b in DEMO_BOTS if b["timeframe"] in tfs}
                keep = [b for b in doc["bots"] if b.get("id") not in demo_ids]
                added = []
                for tf in tfs:
                    if not any(b.get("timeframe") == tf and not b.get("demo_only") for b in keep):
                        nb = {**_policy_bot(dict(FUTURES_3D) if tf == "3d" else _sig_bot(tf, True)), "reset_token": "v212"}
                        keep.append(nb)
                        added.append(nb["id"])
                seen = sorted(set(doc.get("defaults_added") or []) | {FUTURES_3D["id"]})
                sink.set("config/bots", {**doc, "bots": keep, "defaults_added": seen, "updated_at": now_ms()})
                notes["public_1d3d_v212"] = {"removed": sorted(demo_ids & {b.get("id") for b in doc["bots"]}), "added": added}
        rt.db.set_setting("public_1d3d_v212", True)
    # v2.64 (21 Nov 2026): 1d demo-only again -> its public bots go, the 1d demo bot comes back (once; removing it sticks)
    if not rt.db.get_setting("demo_1d_v264", False):
        from .services.analysis import DEMO_ONLY_TFS
        from .services.bots import DEMO_BOTS
        if "1d" in DEMO_ONLY_TFS:
            doc = sink.get("config/bots") or {}
            if isinstance(doc.get("bots"), list):
                keep = [b for b in doc["bots"] if not (b.get("timeframe") == "1d" and not b.get("demo_only"))]
                add = [{**dict(b), "grades": "A", "name": str(b.get("name") or "").replace("grades A+B", "grade A"),
                        "reset_token": "v264"} for b in DEMO_BOTS if b["timeframe"] == "1d"
                       and not any(k.get("id") == b["id"] for k in keep)]
                sink.set("config/bots", {**doc, "bots": keep + add, "updated_at": now_ms()})
                notes["demo_1d_v264"] = {"removed": [b.get("id") for b in doc["bots"] if b not in keep], "added": [b["id"] for b in add]}
        rt.db.set_setting("demo_1d_v264", True)
    # v2.42 (owner, 16 Nov 2026, testing mode with free test members): the 15m grade-B test (v2.40, 15-16 Nov) was
    # stopped; its calls are left out of the record and disclosed on Results with their own figures (views.excluded_tests)
    if not rt.db.get_setting("exclude_15m_b_v242", False):
        ex = [x for x in (rt.db.get_setting("record_excludes", None) or []) if isinstance(x, dict)]
        ex.append({"timeframe": "15m", "grade": "B", "from": 1794744000000, "to": now_ms(),
                   "note": "15m grade B was tested for a few hours and stopped"})
        rt.db.set_setting("record_excludes", ex)
        rt.db.set_setting("exclude_15m_b_v242", True)
        notes["exclude_15m_b_v242"] = True
    # v2.40 (owner, 15 Nov 2026): add the 15m TP1-0.8R test bot once (removing it later sticks)
    if not rt.db.get_setting("test_tp08_v240", False) and os.environ.get("TEST_BOT_TP08", "1") != "0":
        from .services.bots import TEST_TP08_15M
        doc = sink.get("config/bots") or {}
        if isinstance(doc.get("bots"), list):
            if not any(b.get("id") == TEST_TP08_15M["id"] for b in doc["bots"]):
                like = next((b for b in doc["bots"] if b.get("id") == "futures-signal-ab-15m"), {})
                nb = {**{k: like[k] for k in ("market", "leverage", "safe_leverage", "max_same_side") if k in like},
                      **TEST_TP08_15M}
                sink.set("config/bots", {**doc, "bots": doc["bots"] + [nb], "updated_at": now_ms()})
                notes["test_tp08_v240"] = [nb["id"]]
        rt.db.set_setting("test_tp08_v240", True)
    # Stage 4 follow-up (owner, 2 Dec 2026, option 3): add the grade-B short test bots once (removing one later sticks)
    if not rt.db.get_setting("test_b_short_v32", False) and os.environ.get("TEST_BOT_B_SHORT", "1") != "0":
        from .services.bots import TEST_B_SHORT_BOTS
        doc = sink.get("config/bots") or {}
        if isinstance(doc.get("bots"), list):
            add = [dict(b) for b in TEST_B_SHORT_BOTS if not any(x.get("id") == b["id"] for x in doc["bots"])]
            if add:
                sink.set("config/bots", {**doc, "bots": doc["bots"] + add, "updated_at": now_ms()})
                notes["test_b_short_v32"] = [b["id"] for b in add]
        rt.db.set_setting("test_b_short_v32", True)
    # v2.14 fresh restart (owner decision, 3 Nov 2026: "delete permanently", wins and losses alike): the record, bot
    # books, Hesper and their side tables are deleted and restart now (app/fresh_restart_v214.py). It also replaces the
    # v2.13 honest-record restart (flag honest_record_v213 is set by it, so the record restarts once, not twice).
    # Members' own practice accounts, trades and auto-trade logs are kept. Never on a fresh / empty database.
    from . import fresh_restart_v214
    if not rt.db.get_setting("fresh_restart_v214", None):
        _b("config: fresh restart v2.14")
        fr = fresh_restart_v214.maybe_run(rt, sink, now_ms())
        if fr is not None:
            notes["fresh_restart_v214"] = fr
    # v2.18 fresh restart (owner decision, 4 Nov 2026 13:10 Dubai: "clear the bots history of trades and delete them all…
    # clear the performance sheets and trades"): the same deletion as v2.14 again, after the 4 Nov morning updates -
    # wins and losses alike; members' practice accounts kept. Never on a fresh / empty database.
    if rt.db.get_setting("fresh_restart_v214", None) and not rt.db.get_setting("fresh_restart_v218", None):
        _b("config: fresh restart v2.18")
        fr = fresh_restart_v214.maybe_run(rt, sink, now_ms(), flag="fresh_restart_v218", token="v218", version="2.18")
        if fr is not None:
            notes["fresh_restart_v218"] = fr
    # V3.0 testing-results reset (owner typed "RESET TESTING RESULTS", 24 Nov 2026): ARCHIVE, not delete - every result
    # table is copied to archive_v3_<table> and checked before it is emptied (one transaction). Members' practice kept.
    if rt.db.get_setting("fresh_restart_v218", None) and not rt.db.get_setting("fresh_restart_v3", None):
        _b("config: V3.0 reset (archive)")
        from . import fresh_restart_v3
        fr = fresh_restart_v3.maybe_run(rt, sink, now_ms())
        if fr is not None:
            notes["fresh_restart_v3"] = {k: fr.get(k) for k in ("archived", "verify", "skipped")}
    # V3.0 (owner, 24 Nov 2026): the Hesper Challenge (main + Last Stand) history comes back from the archive
    if rt.db.get_setting("fresh_restart_v3", None) and not rt.db.get_setting("restore_hesper_v3", None):
        _b("config: restore Hesper history")
        from . import restore_hesper_v3
        rh = restore_hesper_v3.maybe_run(rt, now_ms())
        if rh is not None:
            notes["restore_hesper_v3"] = rh
    honest = honest_record_v213(rt)
    if honest is not None:
        notes["honest_record_v213"] = honest
    # v1.0.0 fresh start (owner request, 30 Oct 2026): runs once, only after the owner's typed approval (reset_v1.APPROVED)
    from . import reset_v1
    rv = reset_v1.maybe_run(rt, sink, now_ms())
    if rv is not None:
        notes["reset_v1"] = {k: v for k, v in rv.items() if k != "views_reset"}
    # demo bots
    _b("config: bots")
    doc = sink.get("config/bots")
    if doc is None or not isinstance(doc.get("bots"), list):
        # no line-up stored (e.g. the document was deleted): the defaults under the current timeframe policy
        from .services.bots import DEMO_BOTS
        bots_cfg = policy_default_bots()
        sink.set("config/bots", {"bots": bots_cfg, "updated_at": now_ms(),
                                 "defaults_added": sorted({b["id"] for b in DEFAULT_BOTS} | {b["id"] for b in DEMO_BOTS})})
    else:
        bots_cfg = doc["bots"]
        # one-time additions: default bots introduced in a later version are added once (deleting them later sticks)
        seen = set(doc.get("defaults_added") or [b.get("id") for b in bots_cfg])
        new = [_policy_bot(b) for b in DEFAULT_BOTS if b["id"] not in seen and b["id"] not in {x.get("id") for x in bots_cfg}
               and not _off_bot(b)]
        if new or not doc.get("defaults_added"):
            bots_cfg = bots_cfg + new
            sink.set("config/bots", {**doc, "bots": bots_cfg, "updated_at": now_ms(),
                                     "defaults_added": sorted(seen | {b["id"] for b in DEFAULT_BOTS})})
    if not rt.db.get_setting("bots_lev20_v23", False):
        # v2.3 (owner request): futures demo bots up to 20x, lowered per trade by the safe-leverage rule
        bots_cfg = [{**b, "leverage": 20.0, "safe_leverage": True} if b.get("market") == "futures" else b for b in bots_cfg]
        sink.set("config/bots", {**(sink.get("config/bots") or {}), "bots": bots_cfg, "updated_at": now_ms()})
        rt.db.set_setting("bots_lev20_v23", True)
        notes["bots_leverage"] = 20
    if not rt.db.get_setting("reset_15m_v23", False):
        # v2.3 (owner request): the 15m timeframe restarts under the trading-costs rule - its counted signal record
        # (results, achievements, weekly report, Telegram) starts now, wins and losses alike, and the two 15m bots
        # restart from their starting balance. Older 15m signals stay in the Signal log.
        rt.db.set_setting("record_since_tf", {**(rt.db.get_setting("record_since_tf", {}) or {}), "15m": now_ms()})
        rt.db.execute("DELETE FROM app_settings WHERE key LIKE 'safety:%:15m'")
        bots_cfg = [{**b, "reset_token": f"{b.get('reset_token', '1')}-15m"} if b.get("timeframe") == "15m" else b
                    for b in bots_cfg]
        sink.set("config/bots", {**(sink.get("config/bots") or {}), "bots": bots_cfg, "updated_at": now_ms()})
        rt.db.set_setting("reset_15m_v23", True)
        notes["reset_15m"] = [b["id"] for b in bots_cfg if b.get("timeframe") == "15m"]
    if not rt.db.get_setting("members_practice_v23", False):
        # v2.3 (owner request, 27 Oct 20:39 Dubai): testing restarts for everyone - all members' practice accounts,
        # practice trades and auto-trade logs are cleared (demo money only; settings and memberships kept)
        notes["members_practice_v23"] = clear_all_practice(sink)
        rt.db.set_setting("members_practice_v23", True)
    if not rt.db.get_setting("reset_15m_v23b", False):
        # v2.3 (owner request, 27 Oct 19:10 Dubai): second 15m restart after the no-flip / one-call-per-coin fix - the
        # counted 15m record and the two 15m bots start again now, wins and losses alike (same as reset_15m_v23).
        rt.db.set_setting("record_since_tf", {**(rt.db.get_setting("record_since_tf", {}) or {}), "15m": now_ms()})
        rt.db.execute("DELETE FROM app_settings WHERE key LIKE 'safety:%:15m'")
        bots_cfg = [{**b, "reset_token": f"{b.get('reset_token', '1')}-15mb"} if b.get("timeframe") == "15m" else b
                    for b in bots_cfg]
        sink.set("config/bots", {**(sink.get("config/bots") or {}), "bots": bots_cfg, "updated_at": now_ms()})
        rt.db.set_setting("reset_15m_v23b", True)
        notes["reset_15m_b"] = [b["id"] for b in bots_cfg if b.get("timeframe") == "15m"]
    if not rt.db.get_setting("bots_spotcap_v23", False):
        # v2.3: spot bots may use up to the whole balance per position (each trade still risks 1 % at its stop and
        # cannot spend more cash than it has); the old 25 % cap shrank tight-stop winners but not wide-stop losers
        bots_cfg = [{**b, "max_position_pct": 100.0} if b.get("market", "spot") != "futures" and b.get("mode", "decision") == "decision"
                    else b for b in bots_cfg]
        sink.set("config/bots", {**(sink.get("config/bots") or {}), "bots": bots_cfg, "updated_at": now_ms()})
        rt.db.set_setting("bots_spotcap_v23", True)
    if not rt.db.get_setting("bots_cleanup_v22", False):
        bots_cfg, cleaned = cleanup_bots(bots_cfg)
        sink.set("config/bots", {**(sink.get("config/bots") or {}), "bots": bots_cfg, "updated_at": now_ms()})
        rt.db.set_setting("bots_cleanup_v22", True)
        notes["bots_cleanup"] = cleaned
    if not rt.db.get_setting("fresh_start_v2", False):
        # v2.0 fresh start: every bot restarts with its starting balance and the counted track record begins now.
        # Older signals stay in the database (Signal log); they are just not counted in the v2.0 record.
        bots_cfg = [{**b, "reset_token": f"v2-{b.get('reset_token', '1')}"} for b in bots_cfg]
        sink.set("config/bots", {**(sink.get("config/bots") or {}), "bots": bots_cfg, "updated_at": now_ms()})
        rt.db.set_setting("record_since", now_ms())
        rt.db.set_setting("fresh_start_v2", True)
        notes["fresh_start_v2"] = True
    BotEngine(rt).sync_configs(bots_cfg)
    if not rt.db.get_setting("auto_limits_10_v31", False):
        # v3.1 (owner, 24 Nov 2026: "make the default trades for each user 10"): every member's auto-trade may hold
        # 10 open trades and 10 in one direction (each member can still lower it in Auto-trade settings)
        n = 0
        for uid, doc in sink.list("auto_paper"):
            want = {"max_open": max(10, int(doc.get("max_open") or 0)) if int(doc.get("max_open") or 0) <= 10 else int(doc["max_open"]),
                    "max_same_side": max(10, int(doc.get("max_same_side") or 0))}
            if any(doc.get(k) != v for k, v in want.items()):
                sink.set(f"auto_paper/{uid}", {**doc, **want, "updated_at": now_ms()})
                n += 1
        notes["auto_limits_10"] = n
        rt.db.set_setting("auto_limits_10_v31", True)
    # v3.1 (owner, 24 Nov 2026): every demo bot trades on $30,000 - topped up once (also a bot added later); books and
    # open trades unchanged, new trades sized on the larger equity with the same risk %
    added = BotEngine(rt).add_capital()
    if added:
        notes["bots_capital_30k"] = added
    if mirror_migrations(rt, sink):
        notes["migrations_mirrored"] = True
    return notes


def honest_record_v213(rt: Runtime, now: int | None = None) -> dict[str, Any] | None:
    """v2.13 record restart (flag `honest_record_v213`): merged into the v2.14 fresh restart (owner, 3 Nov 2026), which
    sets this flag itself. Never restarts the record on its own; only marks the flag. None when already done."""
    if rt.db.get_setting("honest_record_v213", False):
        return None
    rt.db.set_setting("honest_record_v213", True)
    return {"merged_into": "fresh_restart_v214"}


# ---- jobs queued by the website ---------------------------------------------------------------------------

def run_job(rt: Runtime, job: dict[str, Any], deadline: float, sink: BaseSink | None = None) -> dict[str, Any]:
    kind, p = job.get("type"), job.get("params") or {}
    if kind == "test_telegram":
        return telegram.test_post(sink)
    if kind == "telegram_post":
        return telegram.post_draft(sink, str(p.get("id") or ""))
    if kind == "test_push":
        if sink is None:
            return {"ok": False, "reason": "no publisher"}
        m = {"title": "Test notification", "body": "Notifications from Crypto Intelligence AI work on this device.",
             "url": "/settings", "tag": "test"}
        # only to the person who queued the test: for members the job owner's uid (from the job's `by` email), never
        # a uid taken from the job's params (the rules also require params.uid == the creator)
        if job.get("_admin"):
            if p.get("uid"):
                m["uid"] = str(p["uid"])
        else:
            owner = job.get("_owner_uid")
            if not owner:
                return {"ok": False, "reason": "the owner of this job could not be identified"}
            m["uid"] = owner
        res = sink.send_push([m])
        return {"ok": res.get("sent", 0) > 0, **res}
    if kind == "adjust_signal":
        # admin only: decided by the job creator's email (rules: `by` is the signed-in admin's), never by the params
        if not job.get("_admin"):
            raise PermissionError("only the admin can change a signal's stop-loss or take-profit")
        from .services import adjust
        try:
            if p.get("guardian_id"):                 # v2.19 Trade Guardian: re-validated, then the same adjust path
                return guardian.approve(rt, p, str(job.get("by") or ""), sink, job_created_at=job.get("created_at"))
            if p.get("action") == "close":           # v2.8: close the call now at the market price
                return adjust.close(rt, p, str(job.get("by") or ""), sink)
            return adjust.apply(rt, p, str(job.get("by") or ""), sink)
        except adjust.AdjustError as exc:
            raise ValueError(str(exc)) from None
    if kind == "hold_signal":
        # v2.22: admin only (job creator's email, like adjust_signal)
        if not job.get("_admin"):
            raise PermissionError("only the admin can hold a signal")
        from .services import hold as H
        try:
            return H.hold(rt, p, str(job.get("by") or ""), sink)
        except H.HoldError as exc:
            raise ValueError(str(exc)) from None
    if kind == "hesper_new_run":
        # v2.22: admin only (job creator's email): end the Hesper run now and start the next one at $100
        if not job.get("_admin"):
            raise PermissionError("only the admin can end a Hesper run")
        want = p.get("run")
        cur = (hesper.Hesper(rt).load() or {}).get("run")
        if want is not None and cur is not None and int(want) != int(cur):
            raise ValueError(f"run #{want} has already ended (run #{cur} is running now)")
        res = hesper.Hesper(rt).stop_run(by=str(job.get("by") or ""))       # v2.23: stops only; "Start new run" next
        if sink is not None:
            try:
                publish_hesper(rt, sink)           # the new run number changes `core`, so it goes out at once
            except Exception:
                pass
        return res
    if kind == "hesper_start_run":
        # v2.23: admin only: start the next Hesper run with the amount the admin chose
        if not job.get("_admin"):
            raise PermissionError("only the admin can start a Hesper run")
        try:
            amount = float(p.get("amount"))
        except (TypeError, ValueError):
            raise ValueError("enter a starting amount in USDT") from None
        res = hesper.Hesper(rt).start_new(amount, by=str(job.get("by") or ""))
        if sink is not None:
            try:
                publish_hesper(rt, sink)
            except Exception:
                pass
        return res
    if kind in ("laststand_start", "laststand_close", "laststand_stop"):
        # v2.63 Last Stand (admin only): start a run with any amount / close its trade (all or 50%) / end the run
        if not job.get("_admin"):
            raise PermissionError("only the admin can run Last Stand")
        ls = hesper.LastStand(rt)
        by = str(job.get("by") or "")
        if kind == "laststand_start":
            try:
                amount = float(p.get("amount"))
            except (TypeError, ValueError):
                raise ValueError("enter a starting amount in USDT") from None
            res = ls.start_new(amount, by=by)
        elif kind == "laststand_stop":
            res = ls.stop_run(by=by)
        else:
            try:
                fraction = float(p.get("fraction", 1))
            except (TypeError, ValueError):
                raise ValueError("choose Close all or Close 50%") from None
            res = ls.admin_close(fraction, by=by, pos_id=(str(p.get("id")) if p.get("id") else None))
            ev = res.pop("event", None)
            if ev and sink is not None:
                try:
                    sink.send_push(hesper.push_messages([ev], hesper_members(rt, sink)))
                except Exception:
                    pass
        if sink is not None:
            try:
                publish_hesper(rt, sink)
            except Exception:
                pass
        return res
    if kind in mystand.JOBS:
        # members' own Last Stand (2 Dec 2026): the person who queued it, identified by the job's signed email
        uid = job.get("_owner_uid")
        if job.get("_admin") and not uid and sink is not None:
            uid = sink.uid_for_email(str(job.get("by") or "").strip().lower())
        users = load_users(rt, sink)[0] if sink is not None else {}
        return mystand.job(rt, sink, kind, uid, p, users.get(uid), uid in users)
    if kind == "guardian_dismiss":
        # v2.19: admin only (job creator's email), like adjust_signal; nothing about the call changes
        if not job.get("_admin"):
            raise PermissionError("only the admin can dismiss a Trade Guardian recommendation")
        try:
            return guardian.dismiss(rt, p, str(job.get("by") or ""))
        except guardian.GuardianError as exc:
            raise ValueError(str(exc)) from None
    if kind == "backtest":
        p = {**p, "symbol": norm_symbol(p["symbol"])}
        return backtests.run(rt, p)
    if kind == "replay":
        return replay.replay(rt, norm_symbol(p["symbol"]), p.get("timeframe", "4h"), int(p["as_of"]),
                             int(p.get("bars_after", 30)), bool(p.get("with_model", True)))
    if kind == "optimise_weights":
        try:
            fr = rt.frame(norm_symbol(p["symbol"]), p.get("timeframe", "4h"))
        except InsufficientData as exc:
            return {"ok": False, "reason": str(exc)}
        return optimise_weights(fr.ind, fr.ind["close"].shift(-1) / fr.ind["close"] - 1)
    if kind == "train":
        syms = [norm_symbol(p["symbol"])] if p.get("symbol") else rt.symbols()
        tfs = [p["timeframe"]] if p.get("timeframe") else MODEL_TIMEFRAMES
        done, left = [], []
        for s in syms:
            for tf in tfs:
                if time.time() > deadline:
                    left.append(f"{s} {tf}")
                    continue
                st = training.train_one(rt, s, tf, fast=bool(p.get("fast", True)))
                done.append({"pair": f"{s} {tf}", "state": st["state"], "message": st.get("error") or st.get("message")})
        return {"trained": done, "not_reached": left,
                "note": "Pairs not reached in this cycle are trained by the daily training run." if left else None}
    raise ValueError(f"unknown job type {kind!r}")


def _admin_emails() -> set[str]:
    import os
    return {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").replace(";", ",").split(",") if e.strip()}


def process_jobs(rt: Runtime, sink: BaseSink, deadline: float) -> int:
    """Run queued website jobs. Limits (admins exempt): JOBS_PER_USER_PER_DAY per person (UTC day) and JOBS_PER_TICK
    per cycle; jobs over a limit fail with a clear message."""
    n = 0
    admins = _admin_emails()
    day = time.strftime("%Y-%m-%d", time.gmtime())
    counts = rt.db.get_setting("job_counts", {}) or {}
    if counts.get("day") != day:
        counts = {"day": day, "by": {}}
    this_tick = 0
    uid_cache: dict[str, str | None] = {}
    for jid, job in sink.queued_jobs():
        if time.time() > deadline:
            break
        who = str(job.get("by") or "").strip().lower()
        admin = bool(who) and who in admins
        job = {**job, "_admin": admin}
        if who and not admin:
            if who not in uid_cache:
                uid_cache[who] = sink.uid_for_email(who)
            job["_owner_uid"] = uid_cache[who]
        if not admin:
            used = int(counts["by"].get(who or "?", 0))
            limit_msg = None
            if used >= settings.jobs_per_user_per_day:
                limit_msg = (f"daily limit reached: at most {settings.jobs_per_user_per_day} requests per person per day; "
                             "please try again tomorrow")
            elif this_tick >= settings.jobs_per_tick:
                limit_msg = (f"the engine takes at most {settings.jobs_per_tick} requests per run; please try again in a "
                             "few minutes")
            if limit_msg:
                sink.set(f"jobs/{jid}", {"status": "failed", "error": limit_msg, "finished_at": now_ms()}, merge=True)
                n += 1
                continue
            counts["by"][who or "?"] = used + 1
            this_tick += 1
            rt.db.set_setting("job_counts", counts)
        sink.set(f"jobs/{jid}", {"status": "running", "started_at": now_ms()}, merge=True)
        try:
            result = run_job(rt, job, deadline, sink)
            sink.set(f"jobs/{jid}", {"status": "done", "json": dumps(result), "finished_at": now_ms()}, merge=True)
        except Exception as exc:
            plain = job.get("type") in ("adjust_signal", "guardian_dismiss", "hold_signal", "hesper_new_run", "hesper_start_run", "laststand_start", "laststand_close", "laststand_stop", *mystand.JOBS) and isinstance(exc, (PermissionError, ValueError))
            if not plain:
                log.exception("job %s failed", jid)
            # adjust_signal refusals carry a plain-language reason for the admin (no exception class name)
            sink.set(f"jobs/{jid}", {"status": "failed", "error": redact(str(exc) if plain else f"{type(exc).__name__}: {exc}")[:300],
                                     "finished_at": now_ms()}, merge=True)
        n += 1
    # clean-up of jobs older than 3 days: at most hourly, reading only the old ones (was: every job, every tick)
    if now_ms() - int(rt.db.get_setting("jobs_cleanup_at", 0) or 0) >= 3_600_000:
        cutoff = now_ms() - 3 * 86_400_000
        for jid, job in sink.query("jobs", "created_at", "<", cutoff):
            if (job.get("finished_at") or job.get("created_at") or now_ms()) < cutoff:
                sink.delete(f"jobs/{jid}")
        rt.db.set_setting("jobs_cleanup_at", now_ms())
    return n


def add_futures_only(rt: Runtime, symbol: str) -> bool:
    """v2.72 (owner: "we are displaying futures, so why not?"): a coin added from the website with no Binance spot market
    is followed on its MEXC USDT perpetual (candles, ticker, book) when MEXC lists one; remembered in setting
    `fut_only_extra` so every process (ticks, the fast price watch) knows it. False when MEXC has none."""
    from .data import futures_only as F
    sym = symbol.upper()
    if sym in F.FUT_ONLY:
        return True
    contract = F.mexc_contract_for(sym)
    if not contract:
        return False
    extra = dict(rt.db.get_setting(F.EXTRA_KEY, None) or {})
    extra[sym] = contract
    rt.db.set_setting(F.EXTRA_KEY, extra)
    F.FUT_ONLY[sym] = contract
    return True


DELISTED_AFTER_MS = 7 * 86_400_000
DELISTED_EVERY_MS = 6 * 3_600_000


def delisted_to_mexc(rt: Runtime, now: int | None = None) -> list[str]:
    """v3.1 (24 Nov 2026): a watchlist coin whose Binance spot candles stopped more than a week ago (delisted there, e.g.
    XMR in Feb 2024) is followed on its MEXC USDT perpetual from now on, like silver; checked at most every 6 h. Old
    candles are kept (nothing deleted); new ones come from MEXC. Coins MEXC does not list are left as they are."""
    from .data import futures_only as F
    now = now or now_ms()
    if now - int(rt.db.get_setting("delisted_check_at", 0) or 0) < DELISTED_EVERY_MS:
        return []
    rt.db.set_setting("delisted_check_at", now)
    moved, orphans = [], []
    for sym in rt.symbols():
        if sym.upper() in F.FUT_ONLY:
            continue
        row = rt.db.one("SELECT MAX(ts) AS ts FROM market_data WHERE symbol = ? AND timeframe = '1d'", (sym,))
        last = int(row["ts"]) if row and row.get("ts") else None
        if last is None or now - last < DELISTED_AFTER_MS:
            continue
        if add_futures_only(rt, sym):
            moved.append(sym)
            try:
                rt.store._cache.clear()
            except Exception:
                pass
        else:
            orphans.append({"symbol": sym, "last_candle": last})
    rt.db.set_setting("delisted_no_source", orphans)       # Health explains these (no live price anywhere we read)
    return moved


def clean_mexc_candles(rt: Runtime) -> int:
    """v2.69 one-time: stored MEXC candles whose high / low did not cover the open / close (ANTHROPIC ~9 % of 15m bars)
    are widened, the same rule `futures_only.mexc_rows` now applies to every new candle. Returns the rows fixed."""
    from .data.futures_only import FUT_ONLY
    syms = list(FUT_ONLY)
    marks = ",".join("?" * len(syms))
    where = f"symbol IN ({marks}) AND (high < MAX(open, close) OR low > MIN(open, close))"
    row = rt.db.one(f"SELECT COUNT(*) AS n FROM market_data WHERE {where}", tuple(syms))
    n = int(row["n"]) if row else 0
    if n:
        rt.db.execute(f"UPDATE market_data SET high = MAX(high, open, close), low = MIN(low, open, close) WHERE {where}",
                      tuple(syms))
        rt.store._cache.clear()
    return n


# ---- training ---------------------------------------------------------------------------------------------

def pairs_needing_full(rt: Runtime) -> list[tuple[str, str]]:
    """Models missing, trained with the fast set only, missing a now-available model family, or older than
    RETRAIN_INTERVAL_H - oldest first."""
    out = []
    for s in rt.symbols():
        for tf in MODEL_TIMEFRAMES:
            if not rt.store.is_current(rt.exchange, s, tf):
                continue
            v = trainer.active_version(s, tf, rt.db)
            if v is None:
                out.append((0, s, tf))
            elif (v.get("summary") or {}).get("fast") or now_ms() - v["created_at"] > settings.retrain_interval_h * 3.6e6 \
                    or _missing_models(v.get("summary") or {}, tf):
                # also retrain when a model family became available after this bundle was trained (e.g. torch)
                out.append((v["created_at"], s, tf))
    return [(s, tf) for _, s, tf in sorted(out)]


def _missing_models(summary: dict[str, Any], timeframe: str | None = None) -> bool:
    """A model family is installed now (and wanted on this timeframe) but this bundle has neither trained nor tried it."""
    tried = set(summary.get("models") or []) | set((summary.get("failures") or {}).keys())
    return bool(set(default_models(timeframe=timeframe)) - tried)


def train_until(rt: Runtime, pairs: list[tuple[str, str]], fast: bool, deadline: float) -> list[dict[str, Any]]:
    out = []
    for s, tf in pairs:
        if time.time() > deadline:
            break
        st = training.train_one(rt, s, tf, fast=fast)
        out.append({"pair": f"{s} {tf}", "state": st["state"], "seconds": st.get("seconds"),
                    "message": st.get("error") or st.get("message")})
        log.info("trained %s %s: %s", s, tf, st["state"])
    return out


# ---- publishing -------------------------------------------------------------------------------------------

PUSH_TITLES = {"NEW_SIGNAL": "New signal", "TRADE_SETUP": "Trade signal", "BUY_SIGNAL": "Buy signal", "SELL_SIGNAL": "Sell signal",
               # v2.16 call events and market mood
               "ENTRY_REACHED": "Entry reached", "TARGET_REACHED": "TP1 hit", "TP2_REACHED": "TP2 hit",
               "TP3_REACHED": "TP3 hit", "SIGNAL_CLOSED": "Signal closed", "STOP_REACHED": "Stop hit",
               "MOOD_CHANGE": "Market mood changed", "BIG_MONEY": "Big money move"}


def push_message(ev: dict[str, Any], owner: str | None = None) -> dict[str, str]:
    title = PUSH_TITLES.get(ev.get("type"), (ev.get("type") or "Alert").replace("_", " ").title())
    sym = "" if ev.get("symbol") == alerts.ALL_SYMBOLS else ev.get("symbol", "")
    msg = {"title": f"{title} · {sym}" if sym else title, "body": ev.get("message", ""), "url": "/alerts",
           "tag": ev.get("tag") or ev.get("id", "")}
    if owner and owner != USER:
        msg["uid"] = owner            # only this member's devices; without it, the admins' devices
    return msg


# Coin analysis pages carry live numbers, so they change every cycle; they are re-published at most this often
# (seconds) unless the trade call itself changes - then at once (Firebase free plan: 20,000 writes a day).
ANALYSIS_EVERY_S = {"15m": 900, "1h": 1800, "4h": 3600, "12h": 7200, "1d": 7200, "3d": 7200, "1w": 14400}
# v2.16 (25 coins on the free plan): the 15m coin pages' live numbers go out every 30 min (a new or changed call still
# goes out at once through `analysis_core`; the Signals boards and live prices are unaffected). Saves ~1,200 writes a day.
ANALYSIS_EVERY_S["15m"] = int(os.environ.get("ANALYSIS_15M_EVERY_S", "1800"))


def analysis_core(a: dict[str, Any]) -> Any:
    """The part of an analysis that must reach members at once when it changes: the call itself (new trade signals
    also go out at once on the Signals page)."""
    st = a.get("setup") if isinstance(a.get("setup"), dict) else {}
    call = a.get("call") or {}
    return [a.get("decision"), a.get("grade"), a.get("status"), st.get("side"), st.get("valid"),   # not the live levels
            a.get("record_status"), a.get("stale"), call.get("id"), call.get("status"), call.get("fill_status"),
            len(call.get("adjustments") or [])]        # an admin stop / TP1 change goes out at once


def publish(rt: Runtime, sink: BaseSink, engine: dict[str, Any], now: int, analyses: dict[tuple[str, str], dict]) -> None:
    if sink.lean:
        # near the day's write limit: only what members act on (signals, results, bots, futures boards, status)
        bot_report = BotEngine(rt).report()
        sink.view("signals", views.signals(rt))
        sink.view("bots", BotEngine.slim(bot_report))
        sink.view("track_record", views.track_record(rt, bot_report))
        sink.view("wins_today", views.wins_today(rt))
        for tf in views.FUTURES_TIMEFRAMES:
            if all((s, tf) in analyses for s in rt.symbols()):
                sink.view(f"futures_{tf}", views.futures(rt, tf, analyses))
        publish_status(rt, sink, engine)
        return
    for (s, tf), a in analyses.items():
        # the demo bots' held-back 15m call stays in the engine (bots read `analyses` directly), never in the view
        sink.view(f"analysis_{views.slug(s)}_{tf}", analysis.public_view(a), min_interval_s=ANALYSIS_EVERY_S.get(tf, 900),
                  core=analysis_core(a))
    for tf in MODEL_TIMEFRAMES:
        sink.view(f"dashboard_{tf}", scanner.dashboard(rt, tf), min_interval_s=600)
    publish_models(rt, sink)
    sink.view("performance", views.performance_all(rt))
    sink.view("signals", views.signals(rt))
    sink.view("alerts", views.alerts_view(rt, USER))
    for uid in {r["user_id"] for r in rt.db.query("SELECT DISTINCT user_id FROM alerts")} - {USER}:
        sink.view(f"alerts_u_{uid}", views.alerts_view(rt, uid))    # each member reads only their own
    sink.view("backtests", views.backtest_history(rt))
    sink.view("replay_ranges", views.replay_ranges(rt))
    sink.view("cross_asset_1d", scanner.cross_asset(rt, "1d"))
    bot_report = BotEngine(rt).report()
    sink.view("bots", BotEngine.slim(bot_report))
    tr = views.track_record(rt, bot_report)
    sink.view("track_record", tr)
    sink.view("public_record", views.public_record(tr), min_interval_s=1800)     # v2.68 public results page
    sink.view("weekly_report", views.weekly_reports(rt, bot_report))
    sink.view("wins_today", views.wins_today(rt))
    # one document with the last 100 trade-management decisions; written only when it changed (hash-deduplicated)
    sink.view("decisions_recent", views.decisions_recent(rt), min_interval_s=300)
    # admin scalping scorecard (one document, hash-deduplicated; the demo bot's equity moves every cycle, so changes
    # wait up to 15 min unless a trade opened / filled / closed - `core`). Never blocks the rest of the publish.
    if tracking.SCALPING_ON:                     # off since 2 Nov 2026 (15m is in the main record)
        try:
            sc = views.scalping(rt, bot_report)
            sink.view("scalping", sc, min_interval_s=900, core=views.scalping_core(sc))
        except Exception as exc:
            rt.record_error("scalping view", exc)
    # Road to Rich (admin only, one document; skipped in lean mode). Never blocks the rest of the publish.
    try:
        publish_hesper(rt, sink)
    except Exception as exc:
        rt.record_error("hesper view", exc)
    for tf in views.FUTURES_TIMEFRAMES:
        if all((s, tf) in analyses for s in rt.symbols()):
            sink.view(f"futures_{tf}", views.futures(rt, tf, analyses))
    sink.view("settings", views.settings_view(rt))
    ctx = rt.context_cache[1] if rt.context_cache else {"enabled": False, "reason": "not fetched"}
    sink.view("context", ctx, volatile=("fetched_at",))
    # one document for the Home page's market insights; at most hourly, and only when it changed (hash)
    mc = market_insights.view(rt.db, ctx, getattr(rt, "funding_rates", None), rt.symbols(), getattr(rt, "headlines", None))
    # v2.16: the AI market briefing rides in this document (no new Firestore document); a new briefing goes out at once
    brief = briefing.current(rt.db)
    mc["briefing"] = brief
    sink.view("market_context", mc, min_interval_s=3600, core=(brief or {}).get("at"))
    # v2.16 AI coin reports: one compact document for every coin, at most hourly, only when a report changed
    try:
        sink.view("coin_reports", coin_reports.view(rt.db, rt.symbols()), min_interval_s=3600)
    except Exception as exc:
        rt.record_error("coin reports view", exc)
    publish_status(rt, sink, engine)


# v2.16 (free plan, 25 coins): the per-model accuracy pages changed with every new candle (15m: ~96 writes a day per
# coin); they now go out at most hourly. Saves ~1,800 writes a day for 25 coins - more than the 5 new coins cost.
PERF_EVERY_S = int(os.environ.get("PERF_EVERY_S", "3600"))


def publish_models(rt: Runtime, sink: BaseSink) -> None:
    for s in rt.symbols():
        for tf in MODEL_TIMEFRAMES:
            sink.view(f"models_{views.slug(s)}_{tf}", views.models(rt, s, tf))
            sink.view(f"perf_{views.slug(s)}_{tf}", views.performance(rt, s, tf), min_interval_s=PERF_EVERY_S)
    sink.view("models_status", views.models_status(rt))


def publish_status(rt: Runtime, sink: BaseSink, engine: dict[str, Any]) -> None:
    h = health.report(rt)
    h["engine"] = engine
    try:
        from .services import safety
        h["safety"] = safety.overview(rt.db)
    except Exception:
        h["safety"] = []
    public, admin = health.split_errors(h)        # v2.13: raw errors only in the admin-only view
    sink.view(health.ADMIN_VIEW, public, volatile=())                 # v2.68: the full status, admin only
    sink.view("health", health.member_view(public), volatile=())      # members: engine age, feed, models ready
    sink.view(health.ERRORS_VIEW, admin, volatile=("generated_at",))   # written only when the errors change
    sink.view("meta", views.meta(rt, engine), volatile=())


def engine_info(rt: Runtime, current: dict[str, Any]) -> dict[str, Any]:
    last_train = rt.db.one("SELECT * FROM engine_runs WHERE kind = 'train' ORDER BY started_at DESC LIMIT 1")
    ticks = rt.db.one("SELECT COUNT(*) AS n FROM engine_runs WHERE kind = 'tick'")["n"]
    return {**current, "schedule_minutes": SCHEDULE_MIN, "ticks": ticks,
            "last_train": None if not last_train else {"started_at": last_train["started_at"],
                                                       "finished_at": last_train["finished_at"],
                                                       "detail": loads(last_train["detail"], {})}}


def _record(rt: Runtime, kind: str, started: int, status: str, detail: dict[str, Any]) -> None:
    rt.db.execute("INSERT INTO engine_runs (id, kind, started_at, finished_at, status, detail) VALUES (?, ?, ?, ?, ?, ?)",
                  (new_id(), kind, started, now_ms(), status, dumps(detail)))
    rt.db.execute("DELETE FROM engine_runs WHERE started_at < ?", (now_ms() - 30 * 86_400_000,))


# ---- entry points -----------------------------------------------------------------------------------------

ROLLBACK_GAP_MS = 10 * 60_000


def rollback_check(rt: Runtime, sink: BaseSink, now: int) -> dict[str, Any] | None:
    """v3.7 (owner, 4 Dec 2026: a won SUI call, already posted on Telegram, vanished from Results and the challenges).
    The engine state lives in the GitHub Actions cache; when GitHub evicts the newest saves, the next run restores an
    older copy and every record row since then is gone. The engine's heartbeat in Firestore (admin/engine_heartbeat,
    written every round) is outside the cache: if it is newer than this database's last finished round by more than 10
    minutes, the state went back in time. Logged in setting `state_rollbacks`, shown as an engine error and pushed to the
    admin. Costs one read, only when this database's last round is > 15 min old (normal gap: 4 min)."""
    try:
        r = rt.db.one("SELECT MAX(finished_at) AS t FROM engine_runs WHERE kind = 'tick'")
        last = int((r or {}).get("t") or 0)
        if not last or now - last < 15 * 60_000:
            return None
        hb = sink.get("admin/engine_heartbeat") or {}
        seen = int(hb.get("at") or 0)
        if seen - last < ROLLBACK_GAP_MS:
            return None                         # a plain pause: the engine was simply not running
        ev = {"at": now, "db_last_round": last, "heartbeat": seen, "lost_min": round((seen - last) / 60_000)}
        log_ = (rt.db.get_setting("state_rollbacks", None) or [])[-49:] + [ev]
        rt.db.set_setting("state_rollbacks", log_)
        rt.record_error("engine state", RuntimeError(f"state restored from an older copy: about {ev['lost_min']} min of "
                                                     "engine records are missing"))
        admins = [e for e in os.environ.get("ADMIN_EMAILS", "").replace(";", ",").split(",") if e.strip()]
        if admins:
            sink.send_push([{"title": "Engine restarted from older data",
                             "body": f"About {ev['lost_min']} min of engine records were lost in a restart. Check Results.",
                             "url": "/health", "tag": f"rollback-{last}"}])
        return ev
    except Exception as exc:
        log.warning("rollback check failed: %s", exc)
        return None


def tick(rt: Runtime, sink: BaseSink, budget_s: float = 600, now: int | None = None, fetch_context: bool = True) -> dict[str, Any]:
    t0 = time.time()
    started = now_ms() if now is None else now
    deadline = t0 + budget_s
    detail: dict[str, Any] = {"steps": {}}

    last_beat = [0.0]

    def beat(name: str, extra: dict | None = None) -> None:
        # tiny progress note (admin/engine_heartbeat) so a stuck or failing cycle can be seen from outside. Firestore
        # allows about one write per second to one document, so notes are spaced >= 60 s apart (they count against the daily write quota too) (except ones with
        # extra detail) and sent without retries (27 Oct: rapid notes were throttled and stalled the cycle)
        if not extra and time.time() - last_beat[0] < 60:
            return
        last_beat[0] = time.time()
        try:
            sink.set_quick("admin/engine_heartbeat", {"step": name, "at": now_ms(), "tick_started": started,
                                                "steps": {k: v.get("seconds", v.get("error")) for k, v in detail["steps"].items()},
                                                **(extra or {})})
        except Exception:
            pass

    rt.beat = beat                                      # lets long steps report sub-steps
    cur = {"name": None, "since": time.time()}

    def watch():
        # if one step runs longer than 2 minutes, record where the main thread is (stack) in the heartbeat
        import sys
        import threading
        import traceback
        main_id = threading.main_thread().ident
        last = None
        while not cur.get("stop"):
            time.sleep(20)
            if cur["name"] and time.time() - cur["since"] > 120 and cur["name"] != last:
                fr = sys._current_frames().get(main_id)
                stack = "".join(traceback.format_stack(fr)[-14:]) if fr else ""
                beat(cur["name"], {"slow_for_s": int(time.time() - cur["since"]), "stack": stack[-3500:]})
                last = cur["name"]
    import threading as _th
    _th.Thread(target=watch, daemon=True, name="step-watch").start()

    def step(name: str, fn):
        s0 = time.time()
        cur.update(name=name, since=s0)
        beat(name)
        try:
            out = fn()
            detail["steps"][name] = {"ok": True, "seconds": round(time.time() - s0, 1)}
            return out
        except Exception as exc:   # one failing step must not stop the cycle
            log.exception("step %s failed", name)
            rt.record_error(f"engine {name}", exc)
            detail["steps"][name] = {"ok": False, "error": error_text(exc, 200)}
            return None

    detail["state_rollback"] = rollback_check(rt, sink, started)   # before any step writes the heartbeat
    detail["config"] = step("config", lambda: sync_config(rt, sink))
    step("candles", lambda: asyncio.run(market.sync_all(rt)))

    def snapshot():
        try:
            rt.feed = StaticFeed(asyncio.run(rt.provider.fetch_tickers(rt.symbols())))
        except Exception as exc:
            rt.feed = StaticFeed({}, error_text(exc, 200))
        for s in rt.symbols():
            asyncio.run(market.refresh_order_book(rt, s))
        asyncio.run(market.clock_skew(rt))
        rt.funding_rates = market.funding_rates(rt.symbols())
    step("snapshot", snapshot)
    if fetch_context:
        step("context", lambda: asyncio.run(market.external_context(rt)))
        detail["news"] = step("news", lambda: sync_news(rt))
        detail["derivs"] = step("derivs", lambda: derivs.sync(rt.db, rt.symbols(), max_calls=40))
        detail["crowd"] = step("crowd", lambda: derivs.sync_crowd(rt.db, rt.symbols(), max_files=25))
        # v2.80 liquidation history from Coinalyze (needs the COINALYZE_API_KEY secret; research data, not used by calls)
        if now_ms() - int(rt.db.get_setting("coinalyze_at", 0) or 0) >= 3_300_000:
            from .data import coinalyze
            detail["liquidations"] = step("liquidations", lambda: coinalyze.hourly(rt.db, rt.symbols()))
            rt.db.set_setting("coinalyze_at", now_ms())
        # Home-page market insights: hourly dominance snapshot (CoinGecko /global, fetched above) and, at most every
        # 6 hours, the altcoin season index (Binance spot daily closes)
        detail["insights"] = step("insights", lambda: {
            "snapshot": market_insights.record_snapshot(rt.db, rt.context_cache[1] if rt.context_cache else None),
            "altseason": market_insights.refresh_altseason(rt.db, rt.provider)})
    if not rt.db.get_setting("tracking_be_v23b", False):    # one-time: re-follow every signal that reached TP1
        detail["tracking_be_v23b"] = tracking.reopen_for_break_even(rt.db)  # (wins and losses alike) under the BE rule
        rt.db.set_setting("tracking_be_v23b", True)
    step("outcomes", lambda: (tracking.resolve_outcomes(rt), tracking.update_signal_outcomes(rt),
                                  tracking.update_signal_outcomes(rt, table="shadow_signals"),
                                  tracking.update_signal_outcomes(rt, table="held_signals")))
    # v2.24 proof checks: would-be calls the filters blocked, followed like the record (own step: never stops the above)
    step("rejected_outcomes", lambda: tracking.update_signal_outcomes(rt, table="rejected_signals"))
    # admin scalping log: its own step, so a problem there never stops the record's outcomes above
    if tracking.SCALPING_ON:
        step("scalp_outcomes", lambda: tracking.update_signal_outcomes(rt, table=tracking.SCALP_TABLE))
    # 1-2 Nov scalping rebuild (owner request 2 Nov 2026): a slice per tick until done (flag scalp_backfill_v1)
    if tracking.SCALPING_ON and not rt.db.get_setting(scalp_backfill.DONE_FLAG, False):
        detail["scalp_backfill"] = step("scalp_backfill", lambda: scalp_backfill.run(
            rt, budget_s=min(float(os.environ.get("SCALP_BACKFILL_BUDGET_S", 120)), max(0.0, deadline - time.time() - 300)),
            max_analyses=int(os.environ.get("SCALP_BACKFILL_MAX", 150))))
    missing = [(s, tf) for s in rt.symbols() for tf in MODEL_TIMEFRAMES
               if trainer.active_version(s, tf, rt.db) is None and rt.store.is_current(rt.exchange, s, tf)]
    detail["bootstrap"] = step("bootstrap", lambda: train_until(rt, missing, True, t0 + budget_s * 0.5))

    analyses: dict[tuple[str, str], dict] = {}
    fired_events: list[dict[str, Any]] = []

    def analyse():
        hourly = (started // 900_000) % 4 == 0
        fired = 0
        for s in rt.symbols():
            for tf in views.ASSET_TIMEFRAMES:
                if tf in HOURLY_TFS and not hourly and rt.db.one("SELECT 1 FROM published WHERE doc_id = ?",
                                                                 (f"analysis_{views.slug(s)}_{tf}",)):
                    continue
                a = analysis.analyze(rt, s, tf, detail=True, use_cache=False)
                analyses[(s, tf)] = a
                evs = alerts.evaluate(rt.db, a)
                fired += len(evs)
                fired_events.extend(evs)
        return fired
    # V3.0 market risk state (services/risk_state.py): one deterministic state from recorded inputs every tick;
    # shown + stored on calls (shadow), applied only to members' practice auto-trade.
    # V3.2 (Fable 5.2 audit R-16): computed BEFORE the analyses, so each call stores this tick's state, not the last one
    detail["risk_state"] = step("risk_state", lambda: risk_state.run(rt, sink))
    # V3.3 market intelligence (context only: stored with each call and shown to the admin, never decides)
    detail["market_intel"] = step("market_intel", lambda: market_intel.run(rt))
    # V3.4 Stage 3A market regime (context only: one label for the whole market with its evidence; never decides)
    if os.environ.get("MARKET_REGIME", "1") != "0" and now_ms() - int((rt.db.get_setting("market_regime", {}) or {}).get("at") or 0) \
            >= int(os.environ.get("MARKET_REGIME_EVERY_S", "600")) * 1000 - 30_000:
        detail["market_regime"] = step("market_regime", lambda: market_regime.run(rt, sink))
    detail["alerts_fired"] = step("analyses", analyse)
    # v2.16 smarter alerts: entry / TP / early-close events of the public calls, and market-mood flips (own step)
    def call_alerts():
        evs = alerts.lifecycle(rt.db) + (alerts.mood(rt.db, analyses) if analyses else [])
        fired_events.extend(evs)
        return len(evs)
    detail["call_alerts"] = step("call_alerts", call_alerts)
    # v2.16 AI market briefing and coin reports (advisory text only; on the hourly analyses; Gemini within its budget)
    if analyses:
        detail["briefing"] = step("briefing", lambda: briefing.run(
            rt.db, analyses, rt.context_cache[1] if rt.context_cache else None))
        detail["coin_reports"] = step("coin_reports", lambda: coin_reports.run(rt.db, analyses, rt.symbols()))
    # Gemini advisor (advisory notes only; off without GEMINI_API_KEY): new calls and closed calls, bounded per cycle
    detail["ai"] = step("ai_advisor", lambda: ai_advisor.run(rt.db))
    detail["sentiment"] = step("news_sentiment", lambda: sentiment.collect(rt.db, getattr(rt, "headlines", None)))
    detail["bot_admin_closes"] = step("bot_admin_closes", lambda: BotEngine(rt).reconcile_admin_closes())   # v3.1
    # v3.7: old model files out of the state every 6 h (it had reached 8.4 GB against the 10 GB cache limit)
    if now_ms() - int(rt.db.get_setting("prune_models_at", 0) or 0) >= 6 * 3_600_000:
        detail["prune_models"] = step("prune_models", lambda: trainer.prune_files(rt.db))
        rt.db.set_setting("prune_models_at", now_ms())
    if not rt.db.get_setting("remove_paxg_bot_24nov_v31", False):
        from .services import owner_removals as _orm
        detail["remove_paxg_bot_24nov"] = step("remove_paxg_bot_24nov", lambda: _orm.remove_paxg_bot_trade_24nov(rt))
        rt.db.set_setting("remove_paxg_bot_24nov_v31", True)
    if not rt.db.get_setting("remove_anthropic_25nov_v31", False):
        # owner, 25 Nov 2026 (testing mode): the two Anthropic calls of 25 Nov out of the record, bots and challenges
        from .services import owner_removals
        detail["remove_anthropic_25nov"] = step("remove_anthropic_25nov", lambda: owner_removals.remove_anthropic_25nov(rt))
        rt.db.set_setting("remove_anthropic_25nov_v31", True)
    if not rt.db.get_setting("remove_waiting_ena_26nov_v31", False):
        # owner, 26 Nov 2026 (testing mode): calls still waiting for entry + the challenges' ENA trade from the updates night
        from .services import owner_removals as _orw
        detail["remove_waiting_ena_26nov"] = step("remove_waiting_ena_26nov", lambda: _orw.remove_waiting_and_ena_26nov(rt))
        rt.db.set_setting("remove_waiting_ena_26nov_v31", True)
    if rt.db.get_setting("fix_sui_4dec_done", None) and not rt.db.get_setting("fix_sui_4dec_ch_done", None):
        from .services import owner_removals as _orc
        res = step("fix_sui_4dec_ch", lambda: _orc.fix_sui_4dec_challenges(rt))
        detail["fix_sui_4dec_ch"] = res
        if res is not None:                       # an error is retried next round
            rt.db.set_setting("fix_sui_4dec_ch_done", res)
    if rt.db.get_setting("restore_sui_4dec_done", None) and not rt.db.get_setting("fix_sui_4dec_done", None):
        from .services import owner_removals as _orf
        res = step("fix_sui_4dec", lambda: _orf.fix_sui_4dec(rt))
        detail["fix_sui_4dec"] = res
        rt.db.set_setting("fix_sui_4dec_done", res or {"error": True})
    if not rt.db.get_setting("restore_sui_4dec_done", None):
        # owner, 4 Dec 2026: the 15M SUI short lost in the restart onto an older state copy, put back from the Telegram post
        from .services import owner_removals as _orr
        res = step("restore_sui_4dec", lambda: _orr.restore_sui_4dec(rt))
        detail["restore_sui_4dec"] = res
        rt.db.set_setting("restore_sui_4dec_done", res or {"error": True})
    if not rt.db.get_setting("remove_sol_3dec_v37", False):
        # owner, 3 Dec 2026: the SOL entry the challenges took while the record still waited for its entry
        from .services import owner_removals as _ors
        detail["remove_sol_3dec"] = step("remove_sol_3dec", lambda: _ors.remove_unfilled_sol_3dec(rt))
        rt.db.set_setting("remove_sol_3dec_v37", True)
    if not rt.db.get_setting("bots_unrecorded_trades_v31", False):
        # one-time (owner, 25 Nov 2026): the trades closed by the cleanup below never belonged in the bot books
        detail["bots_unrecorded_removed"] = step("bots_unrecorded_removed", lambda: BotEngine(rt).remove_unrecorded_trades())
        rt.db.set_setting("bots_unrecorded_trades_v31", True)
    if not rt.db.get_setting("bots_unrecorded_v31", False):
        detail["bots_unrecorded"] = step("bots_unrecorded", lambda: BotEngine(rt).close_unrecorded())
        rt.db.set_setting("bots_unrecorded_v31", True)
    detail["bot_events"] = len(step("bots", lambda: BotEngine(rt).run(started)) or [])
    # Road to Rich (admin, 2 Nov 2026): Hesper's all-in demo runs - its own step and tables, after the bots
    # v3.7 (owner, 4 Dec 2026): no challenge position may sit on a call that never reached its entry (self-healing)
    from .services import owner_removals as _heal
    healed = step("challenge_unfilled", lambda: _heal.heal_unfilled(rt)) or {}
    if healed.get("open") or healed.get("members"):
        detail["challenge_unfilled"] = healed
    hesper_events = step("hesper", lambda: hesper.Hesper(rt).run(started)) or []
    hesper_events += step("laststand", lambda: hesper.LastStand(rt).run(started)) or []    # v2.63
    detail["hesper"] = len(hesper_events)
    # members' own Last Stand (2 Dec 2026): one reference book + each member's small ledger (services/mystand.py)
    if mystand.ENABLED:
        detail["member_stand"] = step("member_stand", lambda: mystand.tick(rt, sink, started, load_users(rt, sink)[0]))
    if hesper_events:            # v2.30: the admin (and members when the challenge is shown to them) get a push
        detail["hesper_push"] = step("hesper_push", lambda: sink.send_push(
            hesper.push_messages(hesper_events, hesper_members(rt, sink, force=True))))
    else:                        # v2.31: keeps the fast watch's member list fresh (one read per 30 min at most)
        step("hesper_audience", lambda: len(hesper_members(rt, sink)))
    # v2.19 Trade Guardian (admin, recommend-only): early warnings on open calls; never changes a call by itself and
    # never blocks the tick (it catches its own errors; the step wrapper catches anything else)
    if guardian.ENABLED:
        detail["guardian"] = step("guardian", lambda: guardian.Guardian(rt, sink).run(analyses))
    # v2.22 live market data (OKX, stablecoins -> SQLite only) and the admin-only market turn detector (recommend-only,
    # never changes a call): hourly, each in its own step so a slow or failing source never stops the tick
    if fetch_context and now_ms() - int(rt.db.get_setting("market_turn_at", 0) or 0) >= turn_detector.PUBLISH_EVERY_S * 1000 - 120_000:
        detail["market_data"] = step("market_data", lambda: market_data.run(rt.db, rt.symbols()))
        detail["market_turn"] = step("market_turn", lambda: turn_detector.publish(rt, sink, rt.symbols()))
        rt.db.set_setting("market_turn_at", now_ms())
    # v2.75 members' market extras (open interest, funding, liquidation map estimate, options / volatility, traditional
    # markets, token unlocks) -> views/derivs, hourly; skipped in lean mode
    if fetch_context and not sink.lean and now_ms() - int(rt.db.get_setting("market_extras_at", 0) or 0) >= market_extras.EVERY_S * 1000 - 120_000:
        detail["market_extras"] = step("market_extras", lambda: market_extras.publish(rt, sink))
        rt.db.set_setting("market_extras_at", now_ms())
    # v2.25 Performance Lab (admin, read-only study of the record): every 2 h, its own step
    if now_ms() - int(rt.db.get_setting("perf_lab_at", 0) or 0) >= perf_lab.EVERY_S * 1000 - 120_000:
        detail["perf_lab"] = step("perf_lab", lambda: perf_lab.publish(rt, sink))
        # V3.4 Stage 4 model registry + health (admin only, report; changes nothing)
        from .services import model_registry
        detail["model_registry"] = step("model_registry", lambda: model_registry.publish(rt, sink))
        from .services import strategy_select           # V3.4 Stage 4D measured suitability per strategy x regime
        detail["strategy_suitability"] = step("strategy_suitability", lambda: strategy_select.refresh(rt))
        rt.db.set_setting("perf_lab_at", now_ms())
    # publish what the cycle has so far before running website jobs: a "train" job takes minutes, and signals must
    # not wait for it
    detail["written_early"] = step("publish_early", sink.flush) or 0
    rt.adjusted_ids = set()
    detail["jobs"] = step("jobs", lambda: process_jobs(rt, sink, deadline))
    if guardian.ENABLED:                     # an Apply / Dismiss changed a recommendation: show it this cycle (hash-dedup)
        step("guardian_publish", lambda: guardian.Guardian(rt, sink).publish())
    if rt.adjusted_ids:                      # an admin changed a call's stop / TP1: publish the new levels this cycle
        for (s, tf), a in analyses.items():
            if (a.get("call") or {}).get("id") in rt.adjusted_ids:
                a["call"] = tracking.current_call(rt.db, s, tf)
    engine = engine_info(rt, {"last_tick_started": started, "last_tick_finished": now_ms(),
                              "last_tick_seconds": round(time.time() - t0, 1),
                              "data_host": getattr(rt.provider, "host_used", None),
                              "failed_steps": [k for k, v in detail["steps"].items() if not v["ok"]]})
    engine["ticks"] += 1                     # include this cycle (it is recorded after publishing)
    try:                                        # v2.68 where a round's time goes (admin Health only): this round + last 48
        secs = {k: v.get("seconds") for k, v in detail["steps"].items() if v.get("ok") and v.get("seconds") is not None}
        hist = (rt.db.get_setting("step_times", None) or [])[-47:] + [{"at": started, "total": round(time.time() - t0, 1), "s": secs}]
        rt.db.set_setting("step_times", hist)
        tot: dict[str, list[float]] = {}
        for h in hist:
            for k, v in (h.get("s") or {}).items():
                tot.setdefault(k, []).append(float(v))
        engine["step_seconds"] = dict(sorted(secs.items(), key=lambda kv: -kv[1])[:12])
        engine["step_seconds_avg"] = dict(sorted(((k, round(sum(v) / len(hist), 1)) for k, v in tot.items()), key=lambda kv: -kv[1])[:15])
        engine["step_seconds_max"] = dict(sorted(((k, max(v)) for k, v in tot.items()), key=lambda kv: -kv[1])[:8])
        engine["round_seconds_avg"] = round(sum(h["total"] for h in hist) / len(hist), 1)
        engine["round_seconds_max"] = max(h["total"] for h in hist)
        engine["rounds_measured"] = len(hist)
    except Exception:
        pass
    engine.update(watch_status())
    try:                                        # v2.64 15m trade-filter safety net (analysis.filter_off)
        from .services.analysis import FILTER_OFF_TFS
        engine["filter_off"] = {tf: {"since": rt.db.get_setting(f"filter_off_since|{tf}", None),
                                     "check": rt.db.get_setting(f"filter_off_check|{tf}", None),
                                     "revoked": rt.db.get_setting(f"filter_off_revoked|{tf}", None)} for tf in FILTER_OFF_TFS}
    except Exception:
        pass
    engine.update(flow_status())                 # v2.62 order-flow recorder + big-money alerts                # v2.31 fast price watch: last pass, coins priced, early pushes sent
    engine["firestore_writes_today"] = sink.writes_today()     # Firebase free plan: 20,000 a day (engine writes only)
    engine["firestore_write_budget"] = sink.DAILY_BUDGET
    engine["firestore_reads_today"] = sink.reads_today()       # free plan: 50,000 reads a day (engine reads only)
    engine["firestore_read_limit"] = sink.READ_LIMIT
    est = step("member_writes", lambda: sink.refresh_member_estimate()) or {}
    engine["firestore_members_active"] = est.get("active", 0)          # people seen in the last 24 h
    engine["firestore_member_reserve"] = sink.member_reserve()         # writes kept for them (estimate)
    engine["firestore_engine_budget"] = sink.engine_budget()           # the engine goes lean at this count
    engine["firestore_free_limit"] = 20000
    engine["firestore_lean"] = sink.lean
    try:                                                         # v2.67 edge views + which documents use the writes
        es = sink.edge_status() if hasattr(sink, "edge_status") else {}
        engine["edge"] = {"on": bool(getattr(sink, "edge_on", lambda: False)()), "healthy": bool(getattr(sink, "edge_healthy", lambda: False)()),
                          "ok_at": es.get("ok_at"), "fail_at": es.get("fail_at"), "sent_today": es.get("sent_today"), "error": es.get("last_error")}
        ew = rt.db.get_setting("edge_watch_status", None) or {}          # v3.1 Cloudflare price-alert watcher
        engine["alert_watcher"] = {**({k: ew.get(k) for k in ("at", "armed", "armed_at", "sent_total", "error", "idle")} if ew else {}),
                                   "engine_step": rt.db.get_setting("edge_watch_last", None)}
        wb = rt.db.get_setting("fs_writes_by", None) or {}
        engine["firestore_writes_by"] = dict(sorted((wb.get("n") or {}).items(), key=lambda kv: -kv[1])[:12])
    except Exception:
        pass
    step("publish", lambda: publish(rt, sink, engine, started, analyses))
    if analyses:
        res = step("auto_paper", lambda: _auto_paper(rt, sink, analyses))
        detail["auto_paper"] = res
    if fetch_context and hasattr(rt.provider, "_get_sync") and now_ms() - int(rt.db.get_setting("radar_at", 0) or 0) > 55 * 60_000:
        def run_radar():
            r = radar.scan(rt.db, rt.provider, rt.symbols())
            try:                 # v2.33 coin scorecard (record only; suggestions, nothing removed automatically)
                r["scorecard"] = coin_scorecard.build(rt, rt.watchlist())
            except Exception as exc:
                rt.record_error("coin scorecard", exc)
            if os.environ.get("FAST_RADAR", "1") != "0":   # V3.3 Fast Opportunity Radar: display only, never traded
                try:
                    from .services import fast_radar
                    r["fast"] = fast_radar.scan(rt.db, rt.provider)
                except Exception as exc:
                    rt.record_error("fast radar", exc)
            # V3.4 Stage 3D isolated Fast Opportunity PAPER strategy (own book, own record, central portfolio check;
            # never a signal; results only in admin reports, never in this member view)
            if os.environ.get("FAST_STRATEGY", "1") != "0":
                try:
                    from .services import fast_strategy
                    detail["fast_strategy"] = fast_strategy.run(rt)
                except Exception as exc:
                    rt.record_error("fast strategy", exc)
            rt.db.set_setting("radar_at", now_ms())
            sink.view("radar", r)
            return {"screened": r["screened"], "picks": [p["symbol"] for p in r["picks"][:5]]}
        detail["radar"] = step("radar", run_radar)
    if fetch_context:
        def _btc15():
            try:
                df = rt.candles("BTC/USDT", "15m")
                return df.tail(400) if df is not None else None
            except Exception:
                return None
        step("news_publish", lambda: sink.view("news", news.news_view(rt.db, getattr(rt, "headlines", None),
                                                                        getattr(rt, "calendar_status", None), _btc15())))
        due = news.due_notifications(rt.db)
        if due:
            detail["news_push"] = step("news_push", lambda: sink.send_push(due))
            detail["news_telegram"] = step("news_telegram", lambda: telegram.post_news(sink, due))
    if fetch_context:                    # v3.1 Cloudflare price-alert watcher: what to watch, what it sent
        from .services import edge_watch
        detail["edge_watch"] = step("edge_watch", lambda: edge_watch.run(rt, sink))
        try:
            rt.db.set_setting("edge_watch_last", {"at": now_ms(), "result": detail["edge_watch"]})
        except Exception:
            pass
    last_week = views.week_start(now_ms()) - views.WEEK
    if int(rt.db.get_setting("weekly_report_notified", 0) or 0) < last_week and now_ms() - views.week_start(now_ms()) > 4 * 3_600_000:
        def weekly_push():
            r = views.weekly_report(rt, last_week)
            rt.db.set_setting("weekly_report_notified", last_week)
            body = (f"{r['closed']} signals closed, win rate {r['win_rate']:.0%}, total {r['total_return_pct']:+.1f}%. "
                    "Open Report to download the post image.") if r["closed"] else "No signals closed last week. The report is ready to view."
            return sink.send_push([{"title": "Your weekly report is ready", "body": body, "url": "/report", "tag": "weekly-report"}])
        detail["weekly_push"] = step("weekly_push", weekly_push)
    if fetch_context:
        detail["telegram"] = step("telegram", lambda: telegram.run(rt, sink, views.wins_today(rt), views.weekly_reports(rt, None, weeks=2)))
    if fired_events:
        owners = {r["id"]: r["user_id"] for r in rt.db.query("SELECT id, user_id FROM alerts")}
        detail["push"] = step("push", lambda: sink.send_push(
            [push_message(e, owners.get(e.get("alert_id"))) for e in fired_events]))
    # v2.16 community: practice leaderboard (hourly at most, skipped in lean mode) and referral counts (only when the
    # users cache changed). Both only add documents; neither touches signals, the record or the bots.
    detail["leaderboard"] = step("leaderboard", lambda: leaderboard.run(rt, sink, allow_rest=fetch_context))
    detail["referrals"] = step("referrals", lambda: referrals.sync(rt, sink))
    beat("publish", {"pending_docs": len(sink.pending),
                     "pending_mb": round(sum(len(v.get("json") or "") for v in sink.pending.values()) / 1e6, 2)})
    detail["written"] = step("publish", sink.flush) or 0
    beat("done", {"written": detail["written"]})
    detail["skipped_unchanged"] = sink.skipped
    detail["deferred"] = getattr(sink, "deferred", 0)
    detail["held_for_quota"] = getattr(sink, "held", 0)
    status = "ok" if all(v["ok"] for v in detail["steps"].values()) else "partial"
    _record(rt, "tick", started, status, detail)
    detail["status"], detail["seconds"] = status, round(time.time() - t0, 1)
    return detail


def _auto_paper(rt: Runtime, sink: BaseSink, analyses: dict[tuple[str, str], dict]) -> dict[str, Any]:
    """New futures signals into the paper accounts of members who switched auto-trading on."""
    rows = {tf: views.futures(rt, tf, analyses)["rows"] for tf in views.FUTURES_TIMEFRAMES if any(k[1] == tf for k in analyses)}
    # v3.7: the record's call as it is NOW (an analysis may be cached from before its entry filled)
    for tf, rs_ in rows.items():
        for r in rs_:
            if r.get("side") in (1, -1):
                r["call"] = tracking.current_call(rt.db, r["symbol"], tf)
    rs = risk_state.current(rt.db)
    # audit F-02: a stale / missing risk state is passed as UNKNOWN (half size), never left out
    r = autopaper.run(sink, rows, users=load_users(rt, sink)[0], risk=(rs or {}).get("state") or "UNKNOWN")
    msgs = r.pop("push")
    if msgs:
        r["push"] = sink.send_push(msgs)
    return r


def sync_news(rt: Runtime) -> dict[str, Any]:
    """Calendar at most hourly (it changes slowly), headlines every cycle."""
    last = int(rt.db.get_setting("calendar_synced_at", 0) or 0)
    if now_ms() - last > 3_600_000:
        rt.calendar_status = news.sync_calendar(rt.db)
        if not rt.calendar_status.get("errors") or rt.calendar_status.get("events"):
            rt.db.set_setting("calendar_synced_at", now_ms())
    rt.headlines = news.headlines()
    return {"calendar": getattr(rt, "calendar_status", None) or "fresh", "headlines": len(rt.headlines.get("items", [])),
            "errors": rt.headlines.get("errors")}


def train(rt: Runtime, sink: BaseSink, budget_s: float = 2700) -> dict[str, Any]:
    t0 = time.time()
    started = now_ms()
    asyncio.run(market.sync_all(rt))
    try:                       # futures history for the models: plenty of requests allowed here (backfill)
        log.info("derivs: %s", derivs.sync(rt.db, rt.symbols(), max_calls=600))
    except Exception as exc:
        log.warning("derivs sync failed: %s", exc)
    pairs = pairs_needing_full(rt)
    done = train_until(rt, pairs, False, t0 + budget_s)
    detail = {"trained": done, "remaining": max(0, len(pairs) - len(done)), "libraries": model_status()}
    _record(rt, "train", started, "ok", detail)
    publish_models(rt, sink)
    publish_status(rt, sink, engine_info(rt, {"last_train_seconds": round(time.time() - t0, 1)}))
    sink.flush()
    return detail


# ---- parallel nightly training (train.yml: 15 slices on separate machines, then one merge) -------------------

TF_COST = {"15m": 6, "1h": 5, "4h": 3, "12h": 2, "1d": 2, "3d": 1}


# V3.2 (Fable 5.2 audit R-13): a slice trains on a COPY of the engine state restored from the Actions cache, which the
# engine saves about every 64 minutes. The live check `is_current` (newest candle within 2 bars) then silently dropped
# 15m pairs whenever that copy was more than ~30 minutes old, and a pair whose feed lags never trained and was never
# reported. Training does not need the forming candle: a pair is trainable when its newest candle is within
# max(2 bars, TRAIN_MAX_LAG_H); everything due but not trainable is listed in the slice manifest and the merge report.
TRAIN_MAX_LAG_H = float(os.environ.get("TRAIN_MAX_LAG_H", "6"))
STALE_MODEL_H = 48


def trainable(rt: Runtime, symbol: str, timeframe: str, now: int | None = None) -> bool:
    if rt.store.is_current(rt.exchange, symbol, timeframe):
        return True
    last = rt.store.last_ts(rt.exchange, symbol, timeframe)
    now = now_ms() if now is None else now
    return last is not None and last + max(2 * tf_ms(timeframe), TRAIN_MAX_LAG_H * 3.6e6) >= now


def shard_pairs(rt: Runtime, shard: int, of: int, max_age_h: float = 12,
                explain: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """Every model that is missing, fast-only, missing a model family, or older than `max_age_h`, spread over
    `of` slices so each gets a similar amount of work (heavy timeframes dealt out first). `explain` (optional) receives
    the pairs that were due but whose candles are too old to train on ('not_trainable')."""
    pairs, blocked = [], []
    for s in rt.symbols():
        for tf in MODEL_TIMEFRAMES:
            v = trainer.active_version(s, tf, rt.db)
            due = v is None or (v.get("summary") or {}).get("fast") or now_ms() - v["created_at"] > max_age_h * 3.6e6 \
                or _missing_models(v.get("summary") or {}, tf)
            if not due:
                continue
            if not trainable(rt, s, tf):
                blocked.append(f"{s} {tf}")
                continue
            pairs.append((s, tf))
    if explain is not None:
        explain["not_trainable"] = blocked
    # v2.16: within a cost tier, missing models first, then the oldest (new coins get their models on the first night,
    # and a pair a slice could not reach last night goes first the next night)
    age = {p: (lambda v: 0 if v is None else int(v["created_at"]))(trainer.active_version(p[0], p[1], rt.db)) for p in pairs}
    pairs.sort(key=lambda p: (-TF_COST.get(p[1], 1), age[p], p[0]))
    return [p for i, p in enumerate(pairs) if i % of == shard]


def train_shard(rt: Runtime, shard: int, of: int, budget_s: float, out_dir: str) -> dict[str, Any]:
    """Train one slice on a copy of the engine state and write the new models + their records to `out_dir`.
    Nothing is published from here; the merge job registers the results in the real state."""
    import shutil
    from pathlib import Path

    t0 = time.time()
    why: dict[str, Any] = {}
    pairs = shard_pairs(rt, shard, of, explain=why)
    done = train_until(rt, pairs, False, t0 + budget_s)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    records = []
    for d in done:
        s, tf = d["pair"].rsplit(" ", 1)
        st = rt.training.get(f"{s}|{tf}", {})
        if st.get("state") != "done" or not st.get("version"):
            continue
        bundle = trainer.load_bundle(s, tf, rt.db)
        if bundle is None or bundle["version"] != st["version"]:
            continue
        rec = trainer.bundle_record(bundle)
        src = trainer.active_version(s, tf, rt.db)["path"]
        shutil.copyfile(src, out / f"{rec['version']}.joblib")
        records.append(rec)
    not_exported = [d["pair"] for d in done if d.get("state") == "done"
                    and not any(r.get("symbol") == d["pair"].rsplit(" ", 1)[0] and r.get("timeframe") == d["pair"].rsplit(" ", 1)[1]
                                for r in records)]
    (out / "manifest.json").write_text(dumps({
        "shard": shard, "of": of, "records": records, "trained": done, "seconds": round(time.time() - t0, 1),
        # V3.2 (audit R-13): enough to tell, from the merge report alone, why a slice exported nothing
        "pairs": [f"{p[0]} {p[1]}" for p in pairs], "not_trainable": [p for i, p in enumerate(why.get("not_trainable", []))
                                                                         if i % of == shard],
        "not_reached": [f"{p[0]} {p[1]}" for p in pairs[len(done):]], "not_exported": not_exported,
        "state_newest_candle": rt.store.last_ts(rt.exchange, "BTC/USDT", "15m")}))
    return {"shard": shard, "pairs": len(pairs), "trained": len(done), "exported": len(records),
            "remaining": max(0, len(pairs) - len(done))}


def model_freshness(rt: Runtime, now: int | None = None) -> dict[str, Any]:
    """Models older than STALE_MODEL_H (or missing), with whether their candles are trainable - never hidden."""
    now = now_ms() if now is None else now
    stale = []
    for s in rt.symbols():
        for tf in MODEL_TIMEFRAMES:
            v = trainer.active_version(s, tf, rt.db)
            age = None if v is None else round((now - int(v["created_at"])) / 3.6e6, 1)
            if v is None or age > STALE_MODEL_H:
                stale.append({"pair": f"{s} {tf}", "age_h": age, "trainable": trainable(rt, s, tf, now)})
    return {"older_than_h": STALE_MODEL_H, "n": len(stale), "models": stale[:60]}


def train_merge(rt: Runtime, sink: BaseSink, in_dir: str) -> dict[str, Any]:
    """Register the models the slices trained (a newer model already active wins), tidy old model files,
    refresh the futures history for the next night, and publish."""
    from pathlib import Path

    t0 = time.time()
    started = now_ms()
    imported, skipped, shards, failed = 0, 0, 0, []
    due, trained_n, not_trainable, not_reached, not_exported, missing_file, older = 0, 0, [], [], [], [], []
    invalid: list[dict[str, Any]] = []        # V3.4: failed validation (file does not load, too few OOS predictions ...)
    held: list[str] = []                      # V3.4: valid but the live (champion) model was kept
    verified, unverified = 0, []
    for m in sorted(Path(in_dir).glob("**/manifest.json")):
        shards += 1
        data = loads(m.read_text(), {}) or {}
        due += len(data.get("pairs") or [])
        trained_n += sum(1 for t in data.get("trained", []) if t.get("state") == "done")
        not_trainable += data.get("not_trainable") or []
        not_reached += data.get("not_reached") or []
        not_exported += data.get("not_exported") or []
        for rec in data.get("records", []):
            f = m.parent / f"{rec['version']}.joblib"
            if not f.exists():
                missing_file.append(rec.get("version"))
                skipped += 1
            elif trainer.import_bundle(rec, str(f), rt.db):
                imported += 1
                # V3.2 verification: prove the import - the version is now the active one and its file loads
                act = trainer.active_version(rec["symbol"], rec["timeframe"], rt.db)
                try:
                    b = trainer.load_bundle(rec["symbol"], rec["timeframe"], rt.db)
                except Exception:
                    b = None
                if act is not None and act["id"] == rec["version"] and b is not None and b.get("version") == rec["version"]:
                    verified += 1
                else:
                    # V3.4 Stage 4E: say WHY it is not live - failed validation, held by the champion, or unverified
                    last = next((e for e in reversed(rt.db.get_setting(trainer.ACTIVATION_LOG, []) or [])
                                 if e.get("version") == rec.get("version")), None)
                    if last and last.get("problems"):
                        invalid.append({"version": rec.get("version"), "problems": last["problems"][:3]})
                    elif last and not last.get("activated"):
                        held.append(rec.get("version"))
                    else:
                        unverified.append(rec.get("version"))
            else:
                skipped += 1
                older.append(rec.get("version"))          # a newer model is already active (expected, not an error)
        failed += [t for t in data.get("trained", []) if t.get("state") == "failed"]
    pruned = trainer.prune_files(rt.db)
    try:
        asyncio.run(market.sync_all(rt))
        derivs_note = {"funding": derivs.sync(rt.db, rt.symbols(), max_calls=600),
                       "crowd": derivs.sync_crowd(rt.db, rt.symbols(), max_files=2500)}
    except Exception as exc:
        derivs_note = f"failed: {exc}"
    try:                              # v2.6: per-series evidence for the gates (cached; used only where enabled)
        from .services import series_nightly
        series_note = series_nightly.run(rt, budget_s=float(os.environ.get("SERIES_POLICY_BUDGET_S", 900)))
    except Exception as exc:
        series_note = f"failed: {type(exc).__name__}: {exc}"[:300]
    expected = int(os.environ.get("SHARDS", "0") or 0)
    fresh = model_freshness(rt)
    problems = []
    if expected and shards < expected:
        problems.append(f"{expected - shards} of {expected} slice manifests missing (slice failed or artifact not uploaded)")
    if unverified:
        problems.append(f"{len(unverified)} imported models are not active / do not load after import")
    if invalid:
        problems.append(f"{len(invalid)} trained models failed validation and were kept inactive (live models unchanged)")
    if missing_file:
        problems.append(f"{len(missing_file)} exported models have no file in the artifact")
    if failed:
        problems.append(f"{len(failed)} models failed to train")
    if not_reached:
        problems.append(f"{len(not_reached)} due models not reached within the slice budget")
    if not_trainable:
        problems.append(f"{len(not_trainable)} due models skipped: their candles are too old to train on")
    if fresh["n"]:
        problems.append(f"{fresh['n']} models older than {STALE_MODEL_H} h or missing")
    if shards and due == 0 and imported == 0:
        problems.append("no model was due in any slice (all younger than 12 h, or every due pair untrainable)")
    detail = {"shards": shards, "imported": imported, "skipped": skipped, "pruned_files": pruned,
              "failed": failed[:20], "derivs": derivs_note, "series_policy": series_note,
              # V3.2 (audit R-13): why a merge imported what it did
              "expected_shards": expected or None, "due": due, "trained": trained_n,
              "imported_verified": verified, "imported_unverified": unverified[:20],
              "invalid": invalid[:20], "held_by_champion": held[:40],
              "outcome": {"completed": verified, "held": len(held), "failed_validation": len(invalid),
                          "failed_training": len(failed), "unverified": len(unverified),
                          "skipped_older": len(older), "not_reached": len(not_reached),
                          "not_trainable": len(not_trainable)},
              "not_trainable": not_trainable[:60], "not_reached": not_reached[:60], "not_exported": not_exported[:20],
              "missing_files": missing_file[:20], "skipped_older": len(older), "stale_models": fresh,
              "problems": problems}
    _record(rt, "train", started, "warn" if problems else "ok", detail)
    if problems:
        log.warning("train merge: %s", "; ".join(problems))
    publish_models(rt, sink)          # health/status stays with the 5-minute engine (it has the live price feed)
    sink.flush()
    return detail


def scalp_backfill_cli(rt: Runtime, budget: float | None = None) -> dict[str, Any]:
    """`python -m app.worker scalp-backfill`: runs the rebuild slice after slice (no Firestore writes; the engine
    publishes views/scalping on its next tick)."""
    t0, out = time.time(), {}
    while True:
        left = None if budget is None else budget - (time.time() - t0)
        if left is not None and left <= 0:
            break
        out = scalp_backfill.run(rt, budget_s=min(300.0, left) if left is not None else 300.0, max_analyses=10_000)
        log.info("scalp backfill: %s", dumps(out)[:500])
        if out.get("done"):
            break
    return {**out, "status": scalp_backfill.status(rt.db)}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    install_logging_redaction()                   # the job logs are public: no token / key ever reaches them
    ap = argparse.ArgumentParser(prog="python -m app.worker")
    ap.add_argument("command", choices=["tick", "train", "train-shard", "train-merge", "scalp-backfill"])
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--of", type=int, default=1)
    ap.add_argument("--out", default="shard-out", help="train-shard: folder for the trained models")
    ap.add_argument("--in", dest="inp", default="shards", help="train-merge: folder with the slices' output")
    ap.add_argument("--budget", type=float, default=None, help="seconds")
    ap.add_argument("--local", default=None, help="write to this folder instead of Firestore (dry run)")
    a = ap.parse_args()
    settings.ensure_dirs()
    db = get_db()
    rt = Runtime(db, market.make_provider())
    sink: BaseSink = LocalSink(a.local, db) if a.local else FirestoreSink(db, settings_project())
    if a.command == "tick":
        out = tick(rt, sink, a.budget or 600)
    elif a.command == "train-shard":
        out = train_shard(rt, a.shard, a.of, a.budget or 3000, a.out)
    elif a.command == "train-merge":
        out = train_merge(rt, sink, a.inp)
    elif a.command == "scalp-backfill":           # manual run of the 1-2 Nov scalping rebuild (until done or --budget)
        out = scalp_backfill_cli(rt, a.budget)
    else:
        out = train(rt, sink, a.budget or 2700)
    if a.command == "tick":                       # read by scripts/engine_loop.py (the summary below is cut at 2000 chars)
        print(f'tick written: {{"written": {int(out.get("written") or 0) + int(out.get("written_early") or 0)}}}', flush=True)
    log.info("finished: %s", dumps({k: v for k, v in out.items() if k != "trained"})[:2000])
    asyncio.run(rt.provider.close())


def settings_project() -> str | None:
    import os

    return os.environ.get("FIREBASE_PROJECT_ID") or None


if __name__ == "__main__":
    main()
