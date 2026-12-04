"""Payload builders shared by the batch engine (published to Firestore) and the local HTTP API.

Every function returns plain data in exactly the shape the website expects.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from .backtest.strategies import STRATEGIES
from .config import HORIZONS, MODEL_TIMEFRAMES, MTF_TIMEFRAMES, TIMEFRAMES, settings
from .data.base import tf_ms
from .db import loads, now_ms
from .ml import trainer
from .ml.drift import drift_report
from .ml.models import REGISTRY, model_status
from .services import alerts, backtests, replay, tracking
from .services.runtime import Runtime
from .redact import error_text

ASSET_TIMEFRAMES = ["15m", "1h", "4h", "12h", "1d", "3d", "1w"]


def slug(symbol: str) -> str:
    return symbol.replace("/", "")


def meta(rt: Runtime, engine: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "app": "Crypto Intelligence AI", "mode": "ANALYSIS ONLY", "exchange": rt.exchange,
        "watchlist": _with_fut(rt.watchlist()), "timeframes": TIMEFRAMES, "asset_timeframes": ASSET_TIMEFRAMES,
        "model_timeframes": MODEL_TIMEFRAMES, "mtf_timeframes": MTF_TIMEFRAMES, "horizons": HORIZONS,
        "strategies": {k: {"label": v["label"], "params": v["params"]} for k, v in STRATEGIES.items()},
        "alert_types": alerts.ALERT_TYPES, "models": model_status(),
        "policy": {"min_confidence": settings.min_confidence, "min_model_agreement": settings.min_model_agreement,
                   "min_risk_reward": settings.min_risk_reward, "require_edge_for_ml": settings.require_edge_for_ml,
                   "require_edge_for_trade": settings.require_edge_for_trade, "edge_alpha": settings.edge_alpha,
                   "neutral_band_sigma": settings.neutral_band_sigma},
        "costs": {"fee_rate": settings.fee_rate, "slippage_bps": settings.slippage_bps, "spread_bps": settings.spread_bps},
        "engine": engine or {},
    }


def models(rt: Runtime, symbol: str, tf: str) -> dict[str, Any]:
    b = trainer.load_bundle(symbol, tf, rt.db)
    if b is None:
        return {"symbol": symbol, "timeframe": tf, "available": False, "training": rt.training.get(f"{symbol}|{tf}"),
                "reason": "no trained model for this symbol/timeframe yet", "libraries": model_status()}
    rows = [{"name": k, "label": "Ensemble" if k == "ensemble" else REGISTRY[k]["label"],
             "weight": b["weights"]["global"].get(k), "calibration_method": (b["calibration"].get(k) or {}).get("method"),
             "calibration_reason": (b["calibration"].get(k) or {}).get("reason"), **v} for k, v in b["metrics"].items()]
    return {
        "symbol": symbol, "timeframe": tf, "available": True, "version": b["version"], "trained_at": b["created_at"],
        "fast": b.get("fast", False),
        "n_samples": b["n_samples"], "n_oos": b["n_oos"], "data_start": b["data_start"], "data_end": b["data_end"],
        "models": rows, "weights": b["weights"]["global"], "weights_by_regime": b["weights"]["by_regime"],
        "has_skill": b["weights"]["has_skill"], "edge": b["edge"], "best_model": b["best_model"],
        "folds": b["folds"], "live_fit": b["live_fit"], "sizes": b["sizes"], "fold_reports": b["fold_reports"][-20:],
        "interval_coverage": b["interval_coverage"], "reliability": b["reliability"], "importance": b["importance"],
        "failures": b["failures"], "libraries": b["model_status"], "features": len(b["feature_names"]),
        "selective": b.get("selective"), "uses_htf": b.get("uses_htf"),
        "htf_gate": (b.get("extras") or {}).get("htf_gate"),
        "selection_note": "The best single model is only named as 'supported' if its out-of-sample Brier score is "
                          "significantly better than the class-prior baseline. Model choice never uses RMSE alone.",
    }


def performance_all(rt: Runtime) -> dict[str, Any]:
    rows = []
    for s in rt.symbols():
        for tf in MODEL_TIMEFRAMES:
            v = trainer.active_version(s, tf, rt.db)
            if not v:
                continue
            m = trainer.metrics_table(v["id"], rt.db).get("ensemble", {})
            live = tracking.live_stats(rt.db, s, tf, last=100)
            rows.append({"symbol": s, "timeframe": tf, "version": v["id"], "trained_at": v["created_at"],
                         "edge_confirmed": bool(v["edge_confirmed"]), "n_oos": v["n_oos"],
                         "oos_accuracy": m.get("accuracy"), "oos_directional_accuracy": m.get("directional_accuracy"),
                         "oos_brier": m.get("brier"), "oos_sharpe": m.get("sharpe"), "oos_net_return": m.get("net_return"),
                         "oos_max_drawdown": m.get("max_drawdown"), "oos_profit_factor": m.get("profit_factor"),
                         "live_n": live["resolved"], "live_accuracy": live["overall"]["accuracy"],
                         "live_30d": live["rolling"]["30d"]["accuracy"]})
    live = tracking.live_stats(rt.db)
    live.pop("recent", None)
    return {"rows": rows, "live": live, "signals": tracking.signal_summary(rt.db)}


def performance(rt: Runtime, symbol: str, tf: str) -> dict[str, Any]:
    live = tracking.live_stats(rt.db, symbol, tf)
    b = trainer.load_bundle(symbol, tf, rt.db)
    out: dict[str, Any] = {"symbol": symbol, "timeframe": tf, "live": live, "model": None, "drift": None}
    if b is None:
        out["reason"] = "no trained model for this symbol/timeframe yet"
        return out
    out["model"] = {"version": b["version"], "trained_at": b["created_at"], "n_oos": b["n_oos"],
                    "ensemble": b["metrics"]["ensemble"], "edge": b["edge"], "reliability": b["reliability"],
                    "interval_coverage": b["interval_coverage"],
                    "source": "walk-forward out-of-sample predictions (never seen during fitting)"}
    try:
        ds = rt.dataset(symbol, tf, b["uses_btc"])
        X = ds.X[b["feature_names"]].to_numpy(float)
        recent = X[np.isfinite(X).all(axis=1)][-200:]
        preds = rt.db.query("SELECT p_up FROM predictions WHERE symbol = ? AND timeframe = ? ORDER BY bar_ts DESC LIMIT 200",
                            (symbol, tf))
        p_up = np.array([p["p_up"] for p in preds], float) if len(preds) >= 30 else None
        out["drift"] = drift_report(b, recent, p_up, float(ds.X["vol_pct"].iloc[-1]), tracking.performance_windows(rt.db, b))
    except Exception as exc:
        out["drift"] = {"drift_detected": None, "error": error_text(exc, 200)}
    return out


def models_status(rt: Runtime) -> dict[str, Any]:
    rows = list(rt.training.values())
    for s in rt.symbols():          # the engine is short-lived: fill in active versions from the database
        for tf in MODEL_TIMEFRAMES:
            key = f"{s}|{tf}"
            if key in rt.training:
                continue
            v = trainer.active_version(s, tf, rt.db)
            if v:
                rows.append({"symbol": s, "timeframe": tf, "state": "done", "progress": 1.0, "version": v["id"],
                             "message": "NO STATISTICALLY CONFIRMED EDGE" if not v["edge_confirmed"] else "edge confirmed",
                             "finished_at": v["created_at"], "fast": (v.get("summary") or {}).get("fast")})
    return {"training": rows, "libraries": model_status()}


def contract_fields(r: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """v1 contract fields of a signal row (docs/v1-contract.md); old rows simply lack most of them."""
    p = payload if payload is not None else (loads(r.get("payload"), {}) if isinstance(r.get("payload"), str) else (r.get("payload") or {}))
    out = {"fill_status": r.get("fill_status") or (("FILLED" if r.get("side") else None) if r.get("status") != "INFO" else None),
           "peak_r": r.get("peak_r"), "peak_pct": r.get("peak_pct"), "exit_reason": r.get("exit_reason"),
           "managed": r.get("managed") or 0, "app_version": r.get("app_version"), "engine_version": r.get("engine_version")}
    if isinstance(p, dict) and p.get("ai"):
        out["ai"] = p["ai"]
    return out


def live_fields(r: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Small extras for a record row's live status / details sheet: which levels were hit, when a pullback filled,
    and the call's own time limit (v2.8 `horizon_bars` in the payload; older calls keep 30) with its wall-clock end."""
    p = payload if isinstance(payload, dict) else {}
    hb = int(p.get("horizon_bars") or tracking.DEFAULT_HORIZON)
    out: dict[str, Any] = {k: int(r.get(k) or 0) for k in ("tp1_hit", "tp2_hit", "tp3_hit", "stop_hit")}
    out["horizon_bars"] = hb
    try:
        out["expires_at"] = int(r["created_at"]) + tf_ms(r["timeframe"]) * hb
    except Exception:
        out["expires_at"] = None
    if r.get("filled_at"):
        out["filled_at"] = r["filled_at"]
    # v2.21 (owner, 5 Nov 2026): "let it run" calls show it on Results (they stay open after TP3, one exit at 1:rr)
    run = p.get("runner") if isinstance(p.get("runner"), dict) else None
    if run and run.get("on") and run.get("target") is not None:
        out["runner"] = {"on": True, "rr": float(run.get("rr") or 4.0), "target": float(run["target"])}
    return out


def horizon_text() -> str:
    """'250 candles on 15M, 200 on 1H, 100 on 4H, 30 on the others; calls published before 31 Oct 2026 keep 30'."""
    parts = [f"{n} {'candles ' if i == 0 else ''}on {tf.upper()}" for i, (tf, n) in enumerate(tracking.HORIZON_BARS.items())]
    return (", ".join(parts) + f", {tracking.DEFAULT_HORIZON} on the others; calls published before "
            f"31 Oct 2026 keep {tracking.DEFAULT_HORIZON}")


def signals(rt: Runtime) -> dict[str, Any]:
    rows = tracking.signal_history(rt.db, None, 300)
    for r in rows:
        r.update({k: v for k, v in contract_fields(r, r.get("payload")).items() if k not in ("ai",)})
        r.pop("atr", None)
        # the Signal log only shows the grade and the reason: the full payload made this document ~360 KB (slow on phones)
        p = r.get("payload") if isinstance(r.get("payload"), dict) else {}
        r["payload"] = {k: p[k] for k in ("grade", "decision_reason") if p.get(k) is not None}
    return {"signals": rows, "summary": tracking.signal_summary(rt.db)}


def decisions_recent(rt: Runtime) -> dict[str, Any]:
    return tracking.recent_decisions(rt.db, 100)


def alerts_view(rt: Runtime, user_id: str | None = None) -> dict[str, Any]:
    """Alert state and fired events. With `user_id`, only that user's rules (members never see each other's)."""
    rows = rt.db.query("SELECT * FROM alerts" + (" WHERE user_id = ?" if user_id else ""), (user_id,) if user_id else ())
    state = {a["id"]: {"last_fired_at": a["last_fired_at"], "last_state": a["last_state"]} for a in rows}
    if user_id:
        # this member's own events, however many other members there are
        ids = list(state)
        evs = rt.db.query(f"SELECT * FROM alert_events WHERE alert_id IN ({','.join('?' * len(ids))}) "
                          "ORDER BY created_at DESC LIMIT 100", tuple(ids)) if ids else []
    else:
        evs = alerts.events(rt.db, 100)
    return {"events": evs[:100], "state": state, "types": alerts.ALERT_TYPES}


def backtest_history(rt: Runtime) -> list[dict[str, Any]]:
    return backtests.history(rt)


def replay_ranges(rt: Runtime) -> dict[str, Any]:
    return {f"{slug(s)}_{tf}": replay.replay_range(rt, s, tf) for s in rt.symbols() for tf in FUTURES_TIMEFRAMES}


def settings_view(rt: Runtime) -> dict[str, Any]:
    return {"risk_profile": rt.risk_profile().__dict__, "signal_weights": rt.signal_weights(), "generated_at": now_ms()}


# ---- futures -----------------------------------------------------------------------------------------------
FUTURES_TIMEFRAMES = ("15m", "1h", "4h", "12h", "1d", "3d")


def futures(rt: Runtime, timeframe: str, analyses: dict[tuple[str, str], dict]) -> dict[str, Any]:
    from .engine import futures as F

    funding = getattr(rt, "funding_rates", None) or {}
    rows = [F.futures_view(analyses[(s, timeframe)], funding.get(s)) for s in rt.symbols() if (s, timeframe) in analyses]
    order = {"LONG": 0, "LONG ON PULLBACK": 0, "SHORT": 0, "NO TRADE": 1}
    rows.sort(key=lambda r: (order.get(r.get("action"), 2), -(r.get("confidence") or 0)))
    return {
        "timeframe": timeframe, "rows": rows,
        "funding_source": f"{next(iter(funding.values())).get('source') or 'Binance futures'} (live)" if funding else
            f"assumed {F.DEFAULT_FUNDING_RATE * 100:.2f}% per 8h: Binance's futures API is not reachable from the engine's "
            "server, your browser shows the live rate",
        "assumptions": {"maintenance_margin": F.MAINTENANCE_MARGIN, "maintenance_tiers": F.MAINTENANCE_TIERS,
                        "fee_rate": F.FUTURES_FEE_RATE,
                        "max_suggested_leverage": F.POLICY_MAX_LEVERAGE if F.in_policy(timeframe) else F.CARD_MAX_LEVERAGE,
                        "min_leverage": F.MIN_LEVERAGE if F.in_policy(timeframe) else None,
                        "leverage_chosen_by": "engine" if F.in_policy(timeframe) else "suggestion", "liquidation_buffer": 1.5},
    }


# ---- public track record ---------------------------------------------------------------------------------------

def roi_summary(xs: list[dict[str, Any]]) -> dict[str, Any]:
    """ROI on margin (return_pct x the card's suggested leverage) beside the price-return totals; same trades."""
    r = np.array([x["roi_pct"] for x in xs if x.get("roi_pct") is not None], float)
    if not len(r):
        return {}
    return {"avg_roi_pct": float(r.mean()), "total_roi_pct": float(r.sum()), "best_roi_pct": float(r.max()),
            "worst_roi_pct": float(r.min())}


def record_since(rt: Runtime) -> int:
    """Start of the counted record: the v2.0 launch (older signals stay in the database, labelled as the old engine)."""
    return int(rt.db.get_setting("record_since", 0) or 0)


def record_since_tf(rt: Runtime) -> dict[str, int]:
    """Later starts for single timeframes whose rules changed (v2.3: 15m restarted with the trading-costs rule)."""
    return {k: int(v) for k, v in (rt.db.get_setting("record_since_tf", {}) or {}).items()}


def record_for(rt: Runtime, timeframe: str) -> int:
    return max(record_since(rt), record_since_tf(rt).get(timeframe, 0))


def record_clause(rt: Runtime) -> tuple[str, tuple]:
    """SQL condition (and its values) for signals that count in the record: wins and losses alike."""
    sql, params = "created_at >= ?", [record_since(rt)]
    for tf, t in sorted(record_since_tf(rt).items()):
        sql += " AND (timeframe != ? OR created_at >= ?)"
        params += [tf, t]
    # v2.42 (owner, 16 Nov 2026, testing mode): a stopped test (15m grade B, 15-16 Nov) is not counted; it is disclosed
    # on Results with its own figures (`excluded_tests`), and its calls stay in the Signal log
    for x in record_excludes(rt):
        sql += (" AND NOT (timeframe = ? AND created_at >= ? AND created_at < ? "
                "AND COALESCE(json_extract(payload, '$.grade'), '') = ?)")
        params += [x["timeframe"], int(x["from"]), int(x["to"]), x["grade"]]
    return sql, tuple(params)


def record_excludes(rt: Runtime) -> list[dict[str, Any]]:
    v = rt.db.get_setting("record_excludes", None)
    return [x for x in v if isinstance(x, dict) and {"timeframe", "grade", "from", "to"} <= set(x)] if isinstance(v, list) else []


def excluded_tests(rt: Runtime) -> list[dict[str, Any]] | None:
    """Disclosure of each stopped test left out of the record: its calls, wins / losses and total after fees."""
    out = []
    for x in record_excludes(rt):
        rows = rt.db.query("SELECT * FROM signals WHERE status != 'INFO' AND side != 0 AND timeframe = ? AND created_at >= ? "
                           "AND created_at < ? AND COALESCE(json_extract(payload, '$.grade'), '') = ? AND created_at >= ?",
                           (x["timeframe"], int(x["from"]), int(x["to"]), x["grade"], record_since(rt)))
        if not rows:
            continue
        nets = [tracking.net_pct(r) for r in rows if r["status"] in tracking.CLOSED_STATUSES]
        nets = [n for n in nets if n is not None]
        out.append({"timeframe": x["timeframe"], "grade": x["grade"], "from": x["from"], "to": x["to"],
                    "note": x.get("note"), "calls": len(rows), "closed": len(nets),
                    "wins": sum(1 for n in nets if n > 0), "losses": sum(1 for n in nets if n <= 0),
                    "total_net_pct": round(sum(nets), 2) if nets else None,
                    "open": sum(1 for r in rows if r["status"] == "OPEN")})
    return out or None


def track_record(rt: Runtime, bot_report: dict[str, Any] | None = None, limit: int = 150) -> dict[str, Any]:
    """Everything a visitor needs to judge the app honestly, readable without an account (views/track_record):
    every trade signal since launch with its real outcome, the models' results on past data they never trained on
    (clearly a simulation), and the demo bots' results. Nothing is filtered for looks."""
    import numpy as np

    from .ml import direction as dirview, trainer

    since0 = record_since(rt)
    rc, rp = record_clause(rt)
    rows = rt.db.query(f"SELECT * FROM signals WHERE status != 'INFO' AND {rc} ORDER BY created_at DESC", rp)
    adj = tracking.adjustments_for(rt.db, [r["id"] for r in rows[:limit]])
    from .services import proof
    proofs = {} if not tracking.SEALED_PROOFS else proof.for_ids(rt.db, [r["id"] for r in rows[:limit]],
                           {r["id"] for r in rows[:limit] if r["status"] not in ("OPEN", "INFO")})
    sigs = []
    for r in rows:
        p = loads(r.get("payload"), {}) if isinstance(r.get("payload"), str) else (r.get("payload") or {})
        sigs.append({"id": r["id"], "symbol": r["symbol"], "timeframe": r["timeframe"], "side": "LONG" if r["side"] > 0 else "SHORT",
                     "decision": r["decision"], "grade": p.get("grade"), "created_at": r["created_at"], "entry": r["entry"],
                     "stop": r["stop"], "tp1": r["tp1"], "tp2": r["tp2"], "tp3": r["tp3"], "status": r["status"],
                     "closed_at": r["closed_at"], **tracking.margin_fields(r, p), **tracking.result_fields(r),
                     **contract_fields(r, p), **live_fields(r, p), **({"adjustments": adj[r["id"]]} if r["id"] in adj else {}),
                     **({"proof": proofs[r["id"]]} if r["id"] in proofs else {})})
    # never-filled pullback entries and void calls (no market data) have no result: listed, never counted
    closed = [x for x in sigs if x["status"] in tracking.CLOSED_STATUSES and x["return_pct"] is not None]

    def summ(xs: list[dict[str, Any]]) -> dict[str, Any]:
        r = np.array([x["return_pct"] for x in xs], float)
        if not len(r):
            return {"closed": 0}
        wins = r[r > 0]
        losses = r[r <= 0]
        g = np.array([x.get("gross_return_pct", x["return_pct"]) for x in xs], float)
        out = {"closed": int(len(r)), "win_rate": float((r > 0).mean()), "avg_return_pct": float(r.mean()),
               "total_return_pct": float(r.sum()), "best_pct": float(r.max()), "worst_pct": float(r.min()),
               "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else None,
               # v2.13: the figures above are NET (after the 0.15 % round trip and funding); gross kept for reference
               "net": True, "avg_gross_return_pct": float(g.mean()), "total_gross_return_pct": float(g.sum()),
               "gross_win_rate": float((g > 0).mean())}
        return {**out, **roi_summary(xs)}

    by_tf = {tf: summ([x for x in closed if x["timeframe"] == tf]) for tf in sorted({x["timeframe"] for x in closed})}
    by_side = {k: summ([x for x in closed if x["side"] == k]) for k in ("LONG", "SHORT")}     # v3.6: longs vs shorts, visible
    raw = {r["id"]: r for r in rows}
    quality = record_quality([{**x, "trough_r": raw[x["id"]].get("trough_r")} for x in closed],
                             {"open": sum(x["status"] == "OPEN" and x.get("fill_status") != "PENDING" for x in sigs),
                              "waiting_entry": sum(x["status"] == "OPEN" and x.get("fill_status") == "PENDING" for x in sigs),
                              "not_filled": sum(x["status"] == "NOT_FILLED" for x in sigs),
                              "void": sum(x["status"] == "VOID" for x in sigs)})
    by_grade = {g: summ([x for x in closed if (x["grade"] or "-") == g]) for g in sorted({x["grade"] or "-" for x in closed})}
    curve, acc = [], 0.0
    acc_roi = 0.0
    for x in sorted(closed, key=lambda x: x["closed_at"] or x["created_at"]):
        acc += x["return_pct"]
        acc_roi += x["roi_pct"] if x.get("roi_pct") is not None else 0.0
        curve.append({"ts": x["closed_at"] or x["created_at"], "cum_return_pct": acc, "cum_roi_pct": acc_roi})

    tested = []
    for s in rt.symbols():
        for tf in MODEL_TIMEFRAMES:
            try:
                b = trainer.load_bundle(s, tf, rt.db)
            except Exception:
                b = None
            if not b:
                continue
            pol = dirview.direction_policy(b.get("oos") or {}, b.get("version"))
            if not pol:
                continue
            best = pol.get("best") or {}
            o = b.get("oos") or {}
            ts = o.get("ts")
            days = (int(ts[-1]) - int(ts[0])) / 86_400_000 if ts is not None and len(ts) > 1 else None
            tested.append({"symbol": s, "timeframe": tf, "edge": pol.get("edge"), "all_calls_hit_rate": pol.get("base_hit_rate"),
                           "selective_hit_rate": best.get("hit_rate"), "selective_ci95": best.get("ci95"),
                           "selective_calls": best.get("n"), "coverage": best.get("coverage"), "tested_days": days,
                           "calls_per_day": (best.get("n") / days) if best.get("n") and days else None})
    bots = []
    for bt in (bot_report or {}).get("bots", []):
        st, cfg = bt.get("stats") or {}, bt.get("config") or {}
        if not cfg.get("enabled", True):
            continue
        from .services.bots import SCORECARD_IDS
        bots.append({"scorecard": cfg.get("id") in SCORECARD_IDS, "name": cfg.get("name") or cfg.get("id"), "mode": cfg.get("mode"), "market": cfg.get("market", "spot"), "timeframe": cfg.get("timeframe"),
                     "grades": cfg.get("grades"), "trades": st.get("trades"), "return_pct": st.get("return_pct"),
                     "benchmark_return_pct": st.get("benchmark_return_pct"), "win_rate": st.get("win_rate"),
                     "max_drawdown_pct": st.get("max_drawdown_pct"), "started_at": (bt.get("state") or {}).get("started_at")})
    first = min((x["created_at"] for x in sigs), default=None)
    out = {"generated_at": now_ms(), "since": first, "record_since": since0 or None,
           "restart": restart_note(rt), "results_net": True, "withdrawn": _withdrawn(rt), "excluded_tests": excluded_tests(rt), "record_since_tf": record_since_tf(rt) or None, "testing_since": rt.db.get_setting("testing_since", None), "live": {"summary": summ(closed), "by_timeframe": by_tf,
            "quality": quality, "by_side": by_side,
            "by_grade": by_grade, "open": sum(x["status"] == "OPEN" for x in sigs), "curve": curve[-500:],
            "not_filled": sum(x["status"] == "NOT_FILLED" for x in sigs), "void": sum(x["status"] == "VOID" for x in sigs),
            "signals": sigs[:limit]},
            "tested": sorted(tested, key=lambda t: (not t["edge"], -(t["selective_hit_rate"] or 0))),
            "bots": sorted(bots, key=lambda b: not b["scorecard"]),
            "method": {"live": "Every trade signal the engine published, followed candle by candle: half the position exits "
                               "at take-profit 1 (1:1), a quarter at take-profit 2 and a quarter at take-profit 3; after "
                               "take-profit 1 the stop moves to break-even, after take-profit 2 to take-profit 1. The rest "
                               f"exits at the stop or when the call's time limit runs out ({horizon_text()}). Entry = the market price when "
                               "the call was published (pullback calls: their limit, once the price trades through it). "
                               f"Results are after fees: a {tracking.cost_pct():.2f}% futures round trip (fees, slippage, spread) "
                               "and the funding paid or received while the trade was open; a trade counts as a win only "
                               "if it made money after fees.",
                       "tested": "Walk-forward test: the models are trained only on data before each test period and then "
                                 "scored on the following period, which they never saw. A simulation, not live results."}}
    out["achievements"] = achievements(rt, out, bot_report)
    # stage 2 (2 Dec 2026): monthly records (finished months frozen once) + per-day buckets for the period switch
    from .services import monthly_records
    out["monthly"] = monthly_records.public(monthly_records.months(rt, now_ms()))
    out["live"]["days"] = monthly_records.days(rt)
    out["last_7d"] = recent_summary(rt)            # v2.16: Results "Last 7 days" card (same numbers as the Telegram card)
    return out


def record_quality(closed: list[dict[str, Any]], counts: dict[str, int] | None = None) -> dict[str, Any]:
    """v3.6: deterministic quality figures of the WHOLE counted record (the page used to derive them from the newest 150
    rows only, which silently goes wrong once the record is longer). `closed` = rows with a net `return_pct`, entry, stop,
    status, hit flags. Every call belongs to exactly one outcome class:
      full_win     all three targets (or the runner target) reached
      partial_win  at least target 1 reached, the rest closed at the moved stop / time limit / by the admin, net > 0
      partial_flat target 1 reached but the net result is <= 0 (fees ate it) - never shown as a win
      time_win / time_loss   no target, closed at market by the time limit or the admin, by the sign of the net result
      stopped      the original (or admin) stop before any target
    R = net result / the call's planned risk (entry to the original stop). Figures in % assume equal size, no leverage."""
    import numpy as np
    rows = sorted(closed, key=lambda x: x.get("closed_at") or x.get("created_at") or 0)
    n = len(rows)
    out: dict[str, Any] = {"closed": n, "min_sample": MIN_SAMPLE, "sample_note": sample_note(n), "net": True,
                           "unresolved": dict(counts or {})}
    if not n:
        return out
    ret = np.array([float(x["return_pct"]) for x in rows], float)
    risk = np.array([abs(float(x["entry"]) - float(x["stop"])) / float(x["entry"]) * 100
                     if x.get("entry") and x.get("stop") is not None else np.nan for x in rows], float)
    ok = np.isfinite(risk) & (risk > 0)
    r = ret[ok] / risk[ok]
    cls = {"full_win": 0, "partial_win": 0, "partial_flat": 0, "time_win": 0, "time_loss": 0, "stopped": 0}
    hit = np.zeros((n, 3), bool)
    for i, x in enumerate(rows):
        st = x.get("status")
        h1 = bool(x.get("tp1_hit")) or st in ("TP1", "TP2", "TP3")
        h2 = bool(x.get("tp2_hit")) or st in ("TP2", "TP3")
        h3 = bool(x.get("tp3_hit")) or st == "TP3"
        hit[i] = (h1, h2, h3)
        if st == "TP3":
            cls["full_win"] += 1
        elif h1:
            cls["partial_win" if ret[i] > 0 else "partial_flat"] += 1
        elif st == "STOPPED":
            cls["stopped"] += 1
        else:
            cls["time_win" if ret[i] > 0 else "time_loss"] += 1
    wins, losses = ret[ret > 0], ret[ret <= 0]

    def dd(v: Any) -> float:
        return _max_drawdown([float(a) for a in v])

    def mean_of(key: str) -> float | None:
        v = [float(x[key]) for x in rows if x.get(key) is not None]
        return float(np.mean(v)) if v else None
    hold = [(x["closed_at"] - (x.get("filled_at") or x["created_at"])) / 3_600_000 for x in rows
            if x.get("closed_at") and (x.get("filled_at") or x.get("created_at"))]
    out.update({
        "outcomes": cls, "wins": int(len(wins)), "losses": int(len(losses)), "win_rate": float(len(wins) / n),
        "tp1_rate": float(hit[:, 0].mean()), "tp2_rate": float(hit[:, 1].mean()), "tp3_rate": float(hit[:, 2].mean()),
        "stop_rate": float(cls["stopped"] / n),
        "expectancy_pct": float(ret.mean()), "total_pct": float(ret.sum()),
        "avg_win_pct": float(wins.mean()) if len(wins) else None, "avg_loss_pct": float(losses.mean()) if len(losses) else None,
        "payoff_ratio": float(wins.mean() / -losses.mean()) if len(wins) and len(losses) and losses.mean() < 0 else None,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else None,
        "max_drawdown_pct": dd(ret), "recovery_factor": float(ret.sum() / dd(ret)) if dd(ret) > 0 else None,
        "streak": _streak([float(a) for a in ret]),
        "avg_hold_h": float(np.mean(hold)) if hold else None,
        "avg_peak_r": mean_of("peak_r"), "avg_trough_r": mean_of("trough_r"),
    })
    if len(r):
        se = float(r.std(ddof=1) / np.sqrt(len(r))) if len(r) > 1 else None
        out.update({"r_n": int(len(r)), "expectancy_r": float(r.mean()), "total_r": float(r.sum()), "max_drawdown_r": dd(r),
                    "ci95_r": [float(r.mean() - 1.96 * se), float(r.mean() + 1.96 * se)] if se is not None else None,
                    # a verdict needs a sample: under MIN_SAMPLE nothing is called an edge
                    "verdict": "too_early" if len(r) < MIN_SAMPLE or se is None else
                               "positive" if r.mean() - 1.96 * se > 0 else "negative" if r.mean() + 1.96 * se < 0 else "not_proven"})
    return out


# ---- v2.68 public results page (owner, 22 Nov 2026: shareable in Telegram / ads) -------------------------------------
def public_record(tr: dict[str, Any]) -> dict[str, Any]:
    """views/public_record (readable by anyone, page /record): the record's summary after fees, per timeframe, the last
    7 days, a daily running total and the last 30 CLOSED calls (coin, timeframe, side, how it ended, net %). Never an open
    call, never entry / stop / targets, never grades or anything a member pays for. Built from track_record, so the
    numbers are the same as on Results."""
    live = tr.get("live") or {}
    closed = [x for x in (live.get("signals") or []) if x.get("status") in tracking.CLOSED_STATUSES and x.get("return_pct") is not None]
    day: dict[str, float] = {}
    from datetime import datetime, timedelta, timezone
    dubai = timezone(timedelta(hours=4))
    for c in live.get("curve") or []:
        day[datetime.fromtimestamp(int(c["ts"]) / 1000, dubai).strftime("%Y-%m-%d")] = round(float(c["cum_return_pct"]), 3)
    keep = ("closed", "win_rate", "avg_return_pct", "total_return_pct", "profit_factor", "best_pct", "worst_pct")
    slim = lambda s: {k: (s or {}).get(k) for k in keep}                                   # noqa: E731
    return {"generated_at": now_ms(), "since": tr.get("record_since") or tr.get("since"), "restart": tr.get("restart"),
            "net": True, "summary": slim(live.get("summary")), "open": live.get("open"),
            "by_timeframe": {tf: slim(v) for tf, v in (live.get("by_timeframe") or {}).items()},
            "last_7d": {k: (tr.get("last_7d") or {}).get(k) for k in ("closed", "wins", "losses", "win_rate", "total_return_pct", "avg_return_pct")},
            "daily": [{"day": d, "cum": v} for d, v in sorted(day.items())][-120:],
            "recent": [{"symbol": x["symbol"], "timeframe": x["timeframe"], "side": x["side"], "status": x["status"],
                        "net_pct": x.get("return_pct"), "closed_at": x.get("closed_at")}
                       for x in sorted(closed, key=lambda x: x.get("closed_at") or 0, reverse=True)[:30]],
            "withdrawn": tr.get("withdrawn"), "excluded_tests": tr.get("excluded_tests"),
            "monthly": tr.get("monthly"),
            "method": ((tr.get("method") or {}).get("live"))}


# ---- v2.16 last 7 days (Results card + weekly Telegram card) ----------------------------------------------------
MIN_SAMPLE = 30


def sample_note(n: int) -> str | None:
    if n >= MIN_SAMPLE:
        return None
    return (f"Only {n} closed signal{'s' if n != 1 else ''}: too few to judge the method; results this short swing a lot."
            if n else "No signal closed in these 7 days.")


def recent_summary(rt: Runtime, days: int = 7, now: int | None = None) -> dict[str, Any]:
    """Calls of the counted record that CLOSED in the last `days` days, after fees (wins and losses alike; unfilled and
    void calls have no result and are not counted). No time stamps inside, so the track_record document only changes
    when a call enters or leaves the window."""
    now = now_ms() if now is None else now
    rc, rp = record_clause(rt)
    marks = ",".join("?" * len(tracking.CLOSED_STATUSES))
    rows = rt.db.query(f"SELECT * FROM signals WHERE status IN ({marks}) AND return_pct IS NOT NULL AND closed_at >= ? "
                       f"AND closed_at < ? AND {rc} ORDER BY closed_at", (*tracking.CLOSED_STATUSES, now - days * 86_400_000, now, *rp))
    xs = []
    for r in rows:
        f = tracking.result_fields(r)
        xs.append({"id": r["id"], "symbol": r["symbol"], "timeframe": r["timeframe"], "side": "LONG" if r["side"] > 0 else "SHORT",
                   "status": r["status"], "return_pct": float(f["return_pct"]), "gross_return_pct": float(f["gross_return_pct"])})
    n = len(xs)
    rets = [x["return_pct"] for x in xs]
    wins = sum(1 for v in rets if v > 0)
    pick = lambda x: {k: x[k] for k in ("symbol", "timeframe", "side", "status", "return_pct")}  # noqa: E731
    return {"days": days, "net": True, "closed": n, "wins": wins, "losses": n - wins,
            "win_rate": wins / n if n else None, "avg_return_pct": float(np.mean(rets)) if n else None,
            "total_return_pct": float(np.sum(rets)) if n else None,
            "avg_gross_return_pct": float(np.mean([x["gross_return_pct"] for x in xs])) if n else None,
            "best": pick(max(xs, key=lambda x: x["return_pct"])) if n else None,
            "worst": pick(min(xs, key=lambda x: x["return_pct"])) if n else None,
            "min_sample": MIN_SAMPLE, "sample_note": sample_note(n),
            "basis": f"Signals that closed in the last {days} days, after fees ({tracking.cost_pct():.2f}% round trip plus "
                     "funding), equal size, half at TP1 and a quarter at TP2 and TP3. Unfilled calls are not counted."}


# ---- weekly report (marketing, built on the full record) ------------------------------------------------------

WEEK = 7 * 86_400_000


def week_start(ts: int) -> int:
    """Monday 00:00 UTC of the week containing ts (1970-01-01 was a Thursday)."""
    return ts - ((ts - 4 * 86_400_000) % WEEK)


def weekly_report(rt: Runtime, start: int, bot_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Signals that CLOSED in [start, start + 1 week): best trades first, but with the complete totals (wins and
    losses), so the report can be posted as it is without misleading anyone."""
    import numpy as np

    from .services.bots import SCORECARD_IDS

    end = start + WEEK
    rc, rp = record_clause(rt)
    rows = rt.db.query("SELECT * FROM signals WHERE status NOT IN ('OPEN', 'INFO') AND return_pct IS NOT NULL "
                       f"AND closed_at >= ? AND closed_at < ? AND {rc} ORDER BY {tracking.net_sql()} DESC", (start, end, *rp))
    issued = rt.db.one(f"SELECT COUNT(*) AS n FROM signals WHERE status != 'INFO' AND {rc} AND created_at >= ? AND created_at < ?",
                       (*rp, start, end))["n"]
    trades = []
    for r in rows:
        p = loads(r.get("payload"), {}) if isinstance(r.get("payload"), str) else (r.get("payload") or {})
        trades.append({"symbol": r["symbol"], "timeframe": r["timeframe"], "side": "LONG" if r["side"] > 0 else "SHORT",
                       "grade": p.get("grade"), "entry": r["entry"], "status": r["status"], **tracking.result_fields(r),
                       **tracking.margin_fields(r, p), "created_at": r["created_at"], "closed_at": r["closed_at"]})
    # v2.37 share image: the week's running total in closing order (ROI on margin when every trade has one, else price)
    by_close = sorted(trades, key=lambda t: t.get("closed_at") or 0)
    use_roi = bool(by_close) and all(t.get("roi_pct") is not None for t in by_close)
    run, curve = 0.0, [0.0]
    for t in by_close:
        run += float(t["roi_pct"] if use_roi else t["return_pct"])
        curve.append(round(run, 2))
    if len(curve) > 61:
        step = (len(curve) - 1) / 60
        curve = [curve[round(i * step)] for i in range(61)]
    # best first by the headline number (ROI on margin; the price return where no leverage is known)
    trades.sort(key=lambda t: t["roi_pct"] if t.get("roi_pct") is not None else t["return_pct"], reverse=True)
    rets = np.array([t["return_pct"] for t in trades], float)
    wins = [t for t in trades if t["return_pct"] > 0]
    by_coin: dict[str, float] = {}
    for t in trades:
        by_coin[t["symbol"]] = by_coin.get(t["symbol"], 0.0) + t["return_pct"]
    bots = []
    for bt in (bot_report or {}).get("bots", []):
        cfg = bt.get("config") or {}
        if cfg.get("id") not in SCORECARD_IDS:
            continue
        eq = rt.db.query("SELECT ts, equity FROM bot_equity WHERE bot_id = ? AND ts < ? ORDER BY ts", (cfg["id"], end))
        before = [e for e in eq if e["ts"] < start]
        e0 = before[-1]["equity"] if before else (eq[0]["equity"] if eq else None)
        e1 = eq[-1]["equity"] if eq else None
        bots.append({"name": cfg.get("name"), "week_return_pct": (e1 / e0 - 1) * 100 if e0 and e1 else None,
                     "total_return_pct": (bt.get("stats") or {}).get("return_pct")})
    radar_best = None
    try:
        r = rt.db.one("SELECT symbol, ret_7d, btc_ret_7d FROM radar_picks WHERE evaluated_at >= ? AND evaluated_at < ? "
                      "ORDER BY ret_7d - btc_ret_7d DESC LIMIT 1", (start, end))
        if r:
            radar_best = {"symbol": r["symbol"], "ret_7d_pct": r["ret_7d"] * 100, "vs_btc_pct": (r["ret_7d"] - r["btc_ret_7d"]) * 100}
    except Exception:
        pass
    return {"week_start": start, "week_end": end, "generated_at": now_ms(), "complete": now_ms() >= end,
            "issued": issued, "closed": len(trades), "wins": len(wins), "losses": len(trades) - len(wins),
            "win_rate": float(len(wins) / len(trades)) if trades else None,
            "total_return_pct": float(rets.sum()) if len(rets) else None,
            "avg_return_pct": float(rets.mean()) if len(rets) else None,
            **roi_summary(trades),
            "best": trades[:5], "worst": trades[-1] if trades else None,
            "curve": curve if len(curve) > 1 else None, "curve_basis": "roi" if use_roi else "price",
            "best_coin": max(by_coin.items(), key=lambda kv: kv[1])[0] if by_coin else None,
            "scorecard_bots": bots, "radar_best": radar_best,
            "basis": "Signals that closed this week; each return assumes equal size, half closed at target 1 and a quarter at targets 2 and 3, "
                     f"after fees ({tracking.cost_pct():.2f}% round trip plus funding); a win is a trade that made money after fees. "
                     "ROI is on margin at the leverage each signal card suggested (price return x leverage); losses are multiplied the same way."}


def weekly_reports(rt: Runtime, bot_report: dict[str, Any] | None = None, weeks: int = 12) -> dict[str, Any]:
    """This week so far, last week, and the archive (newest first)."""
    now = now_ms()
    cur = week_start(now)
    rc, rp = record_clause(rt)
    first = rt.db.one(f"SELECT MIN(created_at) AS t FROM signals WHERE status != 'INFO' AND {rc}", rp)
    first_ts = int(first["t"]) if first and first["t"] else cur
    out = []
    for i in range(weeks):
        st = cur - i * WEEK
        if st + WEEK <= first_ts:
            break
        out.append(weekly_report(rt, st, bot_report))
    return {"generated_at": now, "reports": out}


def _withdrawn(rt: Runtime) -> dict[str, Any] | None:
    """v2.22: calls the admin withdrew (Hold) since the record start - shown so nothing disappears silently."""
    from .services.hold import HOLD_WINDOW_MIN, withdrawn_count
    n = withdrawn_count(rt.db, record_since(rt))
    return {"count": n, "window_min": HOLD_WINDOW_MIN} if n else None


def restart_note(rt: Runtime) -> dict[str, Any] | None:
    """The one restart line shown on Results (v2.14: the fresh restart replaces the v2.13 'record restarted' line)."""
    r = rt.db.get_setting("record_restart", None)
    if isinstance(r, dict) and r.get("text"):
        return {"at": r.get("at"), "text": str(r["text"])}
    return None


# ---- achievements (marketing badges, computed from the real record only) ----------------------------------------

def achievements(rt: Runtime, track: dict[str, Any], bot_report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Milestones the app has really reached. Locked ones show progress; nothing is unlocked by hand."""
    import numpy as np

    rc, rp = record_clause(rt)
    rows = rt.db.query("SELECT symbol, side, status, return_pct, return_net_pct, cost_pct, funding_pct, closed_at, created_at, "
                       "filled_at, entry, stop, payload FROM signals "
                       f"WHERE status NOT IN ('OPEN', 'INFO') AND return_pct IS NOT NULL AND {rc} ORDER BY closed_at", rp)
    for r in rows:
        r.update(tracking.margin_fields(r))
        r.update(tracking.result_fields(r))        # v2.13: net results (wins judged after fees)
        r.pop("payload", None)
    head = lambda r: r["roi_pct"] if r.get("roi_pct") is not None else r["return_pct"]  # noqa: E731
    out: list[dict[str, Any]] = []

    def add(aid, title, unlocked, value, detail, at=None, progress=None, **extra):
        out.append({"id": aid, "title": title, "unlocked": bool(unlocked), "value": value, "detail": detail,
                    "achieved_at": at if unlocked else None, "progress": None if unlocked else progress, **extra})

    n = len(rows)
    for goal in (10, 50, 100, 250, 500, 1000):
        hit = rows[goal - 1]["closed_at"] if n >= goal else None
        add(f"signals_{goal}", f"{goal} signals delivered", n >= goal, f"{goal}", f"{goal} trade signals published and followed to the end", hit,
            min(1.0, n / goal))
        if n < goal:
            break
    if rows:
        best = max(rows, key=head)
        lev = best.get("leverage")
        add("best_trade", "Best signal", best["return_pct"] > 0,
            f"{head(best):+.1f}%" + (" ROI" if best.get("roi_pct") is not None else ""),
            f"{best['symbol'].split('/')[0]} {'long' if best['side'] > 0 else 'short'}"
            + (f" · {lev}x margin · price {best['return_pct']:+.2f}%" if best.get("roi_pct") is not None else " · price move"),
            best["closed_at"], roi_pct=best.get("roi_pct"), leverage=lev, return_pct=best["return_pct"])
    streak = best_streak = 0
    streak_end = None
    for r in rows:
        streak = streak + 1 if r["return_pct"] > 0 else 0
        if streak > best_streak:
            best_streak, streak_end = streak, r["closed_at"]
    add("win_streak", "Winning streak", best_streak >= 3, f"{best_streak} in a row", "consecutive winning signals",
        streak_end, min(1.0, best_streak / 3))
    tp3 = [r for r in rows if r["status"] == "TP3"]
    add("all_targets", "All targets hit", len(tp3) >= 1, f"{len(tp3)}x", "signals that reached take-profit 3",
        tp3[-1]["closed_at"] if tp3 else None, 0.0)
    weeks: dict[int, float] = {}
    for r in rows:
        weeks[week_start(int(r["closed_at"]))] = weeks.get(week_start(int(r["closed_at"])), 0.0) + head(r)
    green = sorted(w for w, v in weeks.items() if v > 0)
    if weeks:
        bw = max(weeks.items(), key=lambda kv: kv[1])
        all_roi = all(r.get("roi_pct") is not None for r in rows if week_start(int(r["closed_at"])) == bw[0])
        add("best_week", "Best week", bw[1] > 0, f"{bw[1]:+.1f}%" + (" ROI" if all_roi else ""),
            "total ROI on margin of all signals closed that week" if all_roi else "total of all signals closed that week",
            bw[0] + WEEK - 1, roi_pct=bw[1] if all_roi else None)
    add("green_weeks", "Profitable weeks", len(green) >= 2, f"{len(green)} of {len(weeks)}", "weeks that closed in profit",
        green[-1] + WEEK - 1 if green else None, min(1.0, len(green) / 2))
    recent = [r for r in rows if r["closed_at"] >= now_ms() - 30 * 86_400_000]
    wr = float(np.mean([r["return_pct"] > 0 for r in recent])) if recent else 0.0
    add("win_rate_30d", "55%+ win rate this month", len(recent) >= 20 and wr >= 0.55, f"{wr:.0%}",
        f"over {len(recent)} signals in the last 30 days", now_ms(), min(1.0, len(recent) / 20) if len(recent) < 20 else wr / 0.55)
    for b in (bot_report or {}).get("bots", []):
        from .services.bots import SCORECARD_IDS
        cfg, st = b.get("config") or {}, b.get("stats") or {}
        if cfg.get("id") in SCORECARD_IDS and st.get("trades"):
            beat = (st.get("return_pct") or 0) > (st.get("benchmark_return_pct") or 0) and (st.get("return_pct") or 0) > 0
            add(f"bot_{cfg['id']}", f"Beat buy & hold · {cfg.get('timeframe', '').upper()}", beat and st["trades"] >= 10,
                f"{st.get('return_pct', 0):+.1f}%", f"scorecard bot vs {st.get('benchmark_return_pct') or 0:+.1f}% for holding",
                now_ms(), min(1.0, st["trades"] / 10))
    try:
        r = rt.db.one("SELECT symbol, ret_7d, btc_ret_7d, evaluated_at FROM radar_picks WHERE evaluated_at IS NOT NULL "
                      "ORDER BY ret_7d - btc_ret_7d DESC LIMIT 1")
        if r:
            ex = (r["ret_7d"] - r["btc_ret_7d"]) * 100
            add("radar_star", "Radar star pick", ex >= 10, f"+{r['ret_7d'] * 100:.0f}%",
                f"{r['symbol'].split('/')[0]} in 7 days ({ex:+.0f}% vs BTC)", r["evaluated_at"], max(0.0, min(1.0, ex / 10)))
    except Exception:
        pass
    edge = [t for t in track.get("tested", []) if t.get("edge")]
    add("proven_edges", "Proven AI edges", len(edge) >= 5, f"{len(edge)}", "coin/timeframes where the AI beat a coin flip on unseen data",
        now_ms(), min(1.0, len(edge) / 5))
    if track.get("since"):
        days = (now_ms() - track["since"]) / 86_400_000
        for goal in (30, 90, 180, 365):
            add(f"live_{goal}", f"{goal} days of public results", days >= goal, f"{int(days)} days", "every signal public since launch",
                track["since"] + goal * 86_400_000, min(1.0, days / goal))
            if days < goal:
                break
    return sorted(out, key=lambda a: (not a["unlocked"], -(a["achieved_at"] or 0)))


def wins_today(rt: Runtime, limit: int = 6) -> dict[str, Any]:
    """Public highlights for the sign-in page: winning signals closed in the last 24 h (else the last 7 days)."""
    now = now_ms()
    for hours, label in ((24, "today"), (24 * 7, "this week")):
        rc, rp = record_clause(rt)
        net = tracking.net_sql()
        rows = rt.db.query(f"SELECT * FROM signals WHERE status NOT IN ('OPEN', 'INFO') AND return_pct IS NOT NULL AND {net} > 0 "
                           f"AND closed_at >= ? AND {rc} ORDER BY {net} DESC LIMIT ?", (now - hours * 3_600_000, *rp, limit))
        if rows:
            break
    wins = [{"symbol": r["symbol"], "timeframe": r["timeframe"], "side": "LONG" if r["side"] > 0 else "SHORT",
             "entry": r["entry"], "status": r["status"], **tracking.result_fields(r), "closed_at": r["closed_at"],
             "exit_reason": r.get("exit_reason"), **tracking.margin_fields(r),
             "target": {"TP1": r["tp1"], "TP2": r["tp2"], "TP3": r["tp3"]}.get(r["status"])} for r in rows]
    # v2.5: the same window's complete count, so losses show beside the wins (never only the winners)
    rc, rp = record_clause(rt)
    marks = ",".join("?" * len(tracking.CLOSED_STATUSES))
    tot = rt.db.one(f"SELECT COUNT(*) AS n, SUM(CASE WHEN {tracking.net_sql()} <= 0 THEN 1 ELSE 0 END) AS losses FROM signals "
                    f"WHERE status IN ({marks}) AND return_pct IS NOT NULL AND closed_at >= ? AND {rc}",
                    (*tracking.CLOSED_STATUSES, now - hours * 3_600_000, *rp))
    return {"generated_at": now, "period": label if wins else None, "wins": wins, "net": True,
            "window_hours": hours, "closed": int(tot["n"] or 0), "losses": int(tot["losses"] or 0)}


# ---- admin scalping scorecard (15m grade-A demo calls; never part of the record) -------------------------------

SCALP_BOT_IDS = ("futures-signal-ab-15m", "futures-demo-a-15m")      # v2.11: the public 15m grade-A bot, else the old demo bot
SCALP_RECENT = 60          # recent trades listed in the view (the document stays far below Firestore's 1 MB)
SCALP_CURVE = 500


def _max_drawdown(values: list[float]) -> float:
    """Largest fall (percentage points) of a cumulative-return curve from its running peak; the curve starts at 0."""
    peak = dd = acc = 0.0
    for v in values:
        acc += v
        peak = max(peak, acc)
        dd = max(dd, peak - acc)
    return float(dd)


def _streak(rets: list[float]) -> dict[str, Any]:
    """Current streak (wins = return > 0, losses = return <= 0, as the record counts them) and the longest of each."""
    cur_kind, cur = None, 0
    best = {"win": 0, "loss": 0}
    for r in rets:
        kind = "win" if r > 0 else "loss"
        cur = cur + 1 if kind == cur_kind else 1
        cur_kind = kind
        best[kind] = max(best[kind], cur)
    return {"kind": cur_kind, "n": cur, "best_win": best["win"], "best_loss": best["loss"]}


def scalping_stats(closed: list[dict[str, Any]]) -> dict[str, Any]:
    """Scorecard numbers of closed scalp calls (sorted by close time, oldest first). Before fees, like the record.
    Owner request 2 Nov 2026: return = the trade's plain price return % (50/25/25 blended exits, no leverage); no ROI on
    margin anywhere on the scalping board."""
    if not closed:
        return {"closed": 0}
    rets = [float(x["return_pct"]) for x in closed]
    r = np.array(rets, float)
    wins, losses = r[r > 0], r[r <= 0]
    holds = [(x["closed_at"] - (x.get("filled_at") or x["created_at"])) / 60_000 for x in closed
             if x.get("closed_at") and (x.get("filled_at") or x.get("created_at"))]
    best = max(closed, key=lambda x: x["return_pct"])
    worst = min(closed, key=lambda x: x["return_pct"])
    pick = lambda x: {k: x.get(k) for k in ("id", "symbol", "side", "status", "return_pct", "closed_at", "rebuilt")}  # noqa: E731
    n = len(closed)
    out = {"closed": n, "wins": int(len(wins)), "losses": int(len(losses)), "win_rate": float(len(wins) / n),
           "avg_return_pct": float(r.mean()), "total_return_pct": float(r.sum()),
           "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else None,
           "best": pick(best), "worst": pick(worst),
           "avg_hold_min": float(np.mean(holds)) if holds else None,
           "hit_rates": {k: float(np.mean([1.0 if x.get(f"{k}_hit") else 0.0 for x in closed])) for k in ("tp1", "tp2", "tp3")},
           "stop_rate": float(np.mean([1.0 if x["status"] == "STOPPED" else 0.0 for x in closed])),
           "streak": _streak(rets), "max_drawdown_pct": _max_drawdown(rets),
           "by_status": {s: sum(x["status"] == s for x in closed) for s in tracking.CLOSED_STATUSES}}
    return out


def _scalp_bot(rt: Runtime, bot_report: dict[str, Any] | None) -> dict[str, Any] | None:
    """The 15m demo bot's book from the bots report (virtual money; its fills include fees and funding)."""
    bots = sorted((bot_report or {}).get("bots", []),
                  key=lambda b: SCALP_BOT_IDS.index((b.get("config") or {}).get("id")) if (b.get("config") or {}).get("id") in SCALP_BOT_IDS else 99)
    for bt in bots:
        cfg = bt.get("config") or {}
        if cfg.get("id") not in SCALP_BOT_IDS:
            continue
        st, state = bt.get("stats") or {}, bt.get("state") or {}
        trades = []
        for t in (bt.get("trades") or [])[:20]:
            info = t.get("info") if isinstance(t.get("info"), dict) else loads(t.get("info"), {}) or {}
            trades.append({"symbol": t.get("symbol"), "side": "LONG" if (t.get("side") or 0) > 0 else "SHORT",
                           "opened_at": t.get("opened_at"), "closed_at": t.get("closed_at"), "entry": t.get("entry"),
                           "exit": t.get("exit"), "pnl": t.get("pnl"),
                           "return_pct": t.get("return_pct"),      # P/L / position size (no leverage multiplication)
                           "exit_reason": t.get("exit_reason")})
        return {"id": cfg["id"], "name": cfg.get("name"), "enabled": bool(cfg.get("enabled", True)),
                "starting_balance": cfg.get("starting_balance"), "deposited": state.get("deposited") or cfg.get("starting_balance"),
                "equity": st.get("equity", state.get("equity")),
                "cash": state.get("cash"), "return_pct": st.get("return_pct"), "trades": st.get("trades", 0),
                "win_rate": st.get("win_rate"), "profit_factor": st.get("profit_factor"),
                "max_drawdown_pct": st.get("max_drawdown_pct"), "open_positions": st.get("open_positions", 0),
                "fees_paid": st.get("fees_paid"), "started_at": state.get("started_at"), "recent": trades}
    return None


def scalping(rt: Runtime, bot_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """views/scalping (admin; members only when the admin opens it): every 15m grade-A demo call logged since
    `scalping_since` in `scalp_signals`, with its real outcome - wins and losses alike, nothing filtered. Reads only
    `scalp_signals`, settings and the bots report."""
    since = tracking.scalp_since(rt.db)
    base = {"generated_at": now_ms(), "since": since, "timeframe": "15m", "grades": list(tracking.SCALP_GRADES),
            "label": "Demo results · 15m scalping · not public · before fees",
            "method": "Every live 15m grade-A call the engine issues to the demo bots, logged the moment it is issued "
                      "(it is never a public signal) and followed candle by candle with the track record's rules: entry "
                      "at the card's entry, half closes at target 1 (stop to break-even), a quarter at target 2 (stop to "
                      f"target 1), a quarter at target 3, or the stop; time limit {tracking.horizon_for('15m')} candles. "
                      "One call per coin at a time. Return = the trade's price return (no leverage), before fees.",
            "bot": _scalp_bot(rt, bot_report)}
    from .services import scalp_backfill
    bf = scalp_backfill.status(rt.db)
    if bf:
        base["backfill"] = bf
    if since is None:
        return {**base, "started": False, "summary": {"closed": 0}, "open": [], "recent": [], "curve": [],
                "not_filled": 0, "void": 0}
    rows = rt.db.query(f"SELECT * FROM {tracking.SCALP_TABLE} WHERE created_at >= ? AND side != 0 ORDER BY created_at DESC",
                       (since,))
    items = []
    for r in rows:
        p = loads(r.get("payload"), {}) or {}
        x = {"id": r["id"], "symbol": r["symbol"], "timeframe": r["timeframe"], "side": "LONG" if r["side"] > 0 else "SHORT",
             "decision": r["decision"], "grade": p.get("grade"), "created_at": r["created_at"], "entry": r["entry"],
             "stop": r["stop"], "tp1": r["tp1"], "tp2": r["tp2"], "tp3": r["tp3"], "status": r["status"],
             "closed_at": r["closed_at"], "return_pct": r["return_pct"],
             "leverage": tracking.margin_fields(r, p)["leverage"],      # the card's leverage: info only, no ROI figures
             "rebuilt": bool(p.get("backfilled")),
             **{k: v for k, v in contract_fields(r, p).items() if k not in ("ai", "app_version", "engine_version")},
             **live_fields(r, p)}
        if r["closed_at"] and r["status"] != "OPEN":
            x["hold_min"] = (r["closed_at"] - (r.get("filled_at") or r["created_at"])) / 60_000
        items.append(x)
    closed = sorted([x for x in items if x["status"] in tracking.CLOSED_STATUSES and x["return_pct"] is not None],
                    key=lambda x: (x["closed_at"] or x["created_at"], x["created_at"]))
    curve, acc = [], 0.0
    for x in closed:
        acc += x["return_pct"]
        curve.append({"ts": x["closed_at"] or x["created_at"], "cum_return_pct": acc, "rebuilt": x["rebuilt"]})
    done = [x for x in items if x["status"] != "OPEN"]
    done.sort(key=lambda x: (x["closed_at"] or x["created_at"]), reverse=True)
    return {**base, "started": True, "summary": scalping_stats(closed),
            "open": [x for x in items if x["status"] == "OPEN"], "recent": done[:SCALP_RECENT],
            "curve": curve[-SCALP_CURVE:], "not_filled": sum(x["status"] == "NOT_FILLED" for x in items),
            "void": sum(x["status"] == "VOID" for x in items), "logged": len(items),
            # rebuilt (1-2 Nov replay) vs logged live: both counted in `summary`, shown apart here
            "split": {"rebuilt": scalping_stats([x for x in closed if x["rebuilt"]]),
                      "live": scalping_stats([x for x in closed if not x["rebuilt"]])},
            "counts": {"rebuilt": sum(x["rebuilt"] for x in items), "live": sum(not x["rebuilt"] for x in items)}}


def scalping_core(v: dict[str, Any]) -> Any:
    """What must reach the admin at once: a call logged, filled, hitting a target or closing (not the bot's equity)."""
    return [v.get("since"), v.get("logged"), (v.get("summary") or {}).get("closed"),
            ((v.get("backfill") or {}).get("state"), (v.get("backfill") or {}).get("rebuilt")),
            [(x["id"], x["status"], x.get("fill_status"), x.get("tp1_hit"), x.get("tp2_hit")) for x in v.get("open") or []],
            ((v.get("bot") or {}).get("trades"), (v.get("bot") or {}).get("open_positions"))]


def _with_fut(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """v2.72: watchlist rows flag coins with no Binance spot market (`fut`), so the website takes their prices and charts
    from Binance USDⓈ-M futures."""
    from .data.futures_only import FUT_ONLY
    return [{**i, "fut": True} if str(i.get("symbol", "")).upper() in FUT_ONLY else i for i in items]
