"""Stage 4 of the performance brief (owner, 2 Dec 2026: "why so few trades" - loosen a filter only on a test pass).
Research only, read-only, pre-holdout data only (runs on research_verdict.frozen_copy: nothing from 26 Nov 2026 on).

The ops review of 26 Nov - 2 Dec counted what holds calls back: grade A only (177), the volume wall (32), the portfolio /
timeframe limit (19). This study asks, on the models' untouched out-of-sample calls (last 30 % of every series, honest
entry, record exits, costs + funding), whether any of these could be loosened - or a pooled trade-outcome model added -
WITHOUT making results worse:

  b_short_15m / b_short_1h / b_short_15m_1h   grade-B SHORT calls allowed on 15m / 1h / both (live: grade A only there;
                                              longs stay grade A - the long side loses on unseen data, v3.6)
  no_vp                                       the volume wall alone removed (every timeframe)
  tf4 / tf5                                   4 / 5 running calls per timeframe and direction (live: 3)
  lgbm / lgbm_regime / catboost / catboost_regime
                                              one pooled model of "does this call end in profit", walk-forward by 30-day
                                              block (trained only on calls that had closed before the block), keeping the
                                              best-scored 70 %; with / without market-regime inputs

Baseline = today's live pipeline: grade rules + bigger-trend check + volume wall, liquidity-sweep guard (6 h), BTC shock
guard (12 h, z 1.5, 6 h), capital protection (drift + abnormal volatility + loss stop 3R day / 6R week) and 3 running
calls per timeframe and direction. The quota is counted in calls (live counts remaining risk, so a trade whose stop sits at
break-even frees its place - the study is slightly stricter than live on every variant alike).

Every variant is registered before any outcome is computed and judged by research_verdict (both halves, drawdown,
week-block bootstrap, Holm over all tests). A historical PASS is at most PROVISIONAL: by the owner's decision a winner goes
live WATCH-ONLY first and is switched on only after the forward holdout confirms it.
python -m app.research_stage4 --budget 14400 --out x.json"""
from __future__ import annotations

import argparse
import json
import time
from typing import Any, Callable

import numpy as np

from .config import MODEL_TIMEFRAMES

DAY = 86_400_000
H = 3_600_000
GUARD_VARIANTS = ("live", "b_short_15m", "b_short_1h", "b_short_15m_1h", "no_vp")
B_SHORT_TFS = {"b_short_15m": ("15m",), "b_short_1h": ("1h",), "b_short_15m_1h": ("15m", "1h")}
LIVE_QUOTA = 3
QUOTAS = {"tf4": 4, "tf5": 5}
META = {"lgbm": ("lgbm", False), "lgbm_regime": ("lgbm", True), "catboost": ("catboost", False),
        "catboost_regime": ("catboost", True)}
KEEP = 0.7                   # the pooled model keeps its best-scored 70 % (the trade filters' design share)
BLOCK_MS = 30 * DAY
MIN_TRAIN = 300
SWEEP_H, SHOCK_W, SHOCK_Z, SHOCK_H = 6, 12, 1.5, 6        # the live guards (v2.79, V3 BTC shock)
DRIFT_WINDOW = 100
REGISTERED = (["b_short_15m/all", "b_short_15m/15m", "b_short_1h/all", "b_short_1h/1h", "b_short_15m_1h/all",
               "no_vp/all", "no_vp/15m", "no_vp/1h", "no_vp/4h"] + [f"{k}/all" for k in QUOTAS] + [f"{k}/all" for k in META])


# ---- the pipeline after the per-series guards ------------------------------------------------------------------------

def key(t: dict[str, Any]) -> tuple:
    return (t["sym"], t["tf"], int(t["ts"]))


def quota(trades: list[dict[str, Any]], per_tf: int) -> list[dict[str, Any]]:
    """Time order; a call is refused while `per_tf` calls of its timeframe and direction are running."""
    kept, open_ = [], []
    for t in sorted(trades, key=lambda t: t["ts"]):
        open_ = [o for o in open_ if o["closed_ts"] > t["ts"]]
        if sum(1 for o in open_ if o["side"] == t["side"] and o["tf"] == t["tf"]) >= per_tf:
            continue
        kept.append(t)
        open_.append(t)
    return kept


def pipeline(trades: list[dict[str, Any]], per_tf: int = LIVE_QUOTA) -> list[dict[str, Any]]:
    """Today's live package on calls that passed the entry guards: capital protection (drift, abnormal volatility), the
    per-timeframe quota, then the loss stop (3R a day / 6R a week)."""
    from .research_risk import loss_stop
    calm = [t for t in trades if not t.get("drift_block") and not t.get("volatile")]
    return loss_stop(quota(calm, per_tf), 3, 6)


def _recent(ev: np.ndarray, t: int, hours: float) -> bool:
    i = int(np.searchsorted(ev, t, side="right")) - 1
    return i >= 0 and t - int(ev[i]) <= hours * H


def entry_guards(trades: list[dict[str, Any]], sweeps_against: Callable[[str, int], np.ndarray], up: np.ndarray,
                 dn: np.ndarray) -> list[dict[str, Any]]:
    """The live entry guards: no call against a liquidity sweep on its coin within 6 h, none against a BTC shock."""
    out = []
    for t in trades:
        ts, sd = int(t["ts"]), int(t["side"])
        if _recent(sweeps_against(t["sym"], sd), ts, SWEEP_H):
            continue
        if _recent(up if sd < 0 else dn, ts, SHOCK_H):                  # an up-shock stands against shorts
            continue
        out.append(t)
    return out


# ---- pooled trade-outcome model (walk-forward) ------------------------------------------------------------------------

def make_model(kind: str) -> Any:
    if kind == "lgbm":
        from lightgbm import LGBMClassifier
        return LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=15, min_child_samples=40, subsample=0.8,
                              subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, random_state=7, verbose=-1, n_jobs=2)
    if kind == "catboost":
        from catboost import CatBoostClassifier
        return CatBoostClassifier(iterations=300, depth=4, learning_rate=0.05, l2_leaf_reg=3.0, random_seed=7,
                                  verbose=False, thread_count=2)
    from sklearn.ensemble import HistGradientBoostingClassifier       # "sk": used by the unit tests only
    return HistGradientBoostingClassifier(max_iter=150, max_depth=3, learning_rate=0.05, random_state=7)


def _x(t: dict[str, Any], regime: bool) -> list[float]:
    return list(t["fx"]) + (list(t["fr"]) if regime else [])


def walk_forward(pool: list[dict[str, Any]], test: list[dict[str, Any]], kind: str, regime: bool, keep: float = KEEP,
                 block_ms: int = BLOCK_MS, min_train: int = MIN_TRAIN, make: Callable[[str], Any] = make_model) -> dict[str, Any]:
    """Score every test call with a model that saw only calls CLOSED before the call's 30-day block began. The model is
    fitted on the earlier 80 % of those (by closing time); the cut-off is the score that keeps `keep` of the later 20 %.
    Returns {kept: set of call keys, scored, blocks, auc}. A block with fewer than `min_train` earlier calls is left
    untouched (every call kept, not scored)."""
    if not test:
        return {"kept": set(), "scored": 0, "blocks": 0, "auc": None}
    t0 = min(int(t["ts"]) for t in test)
    kept: set = set()
    ys: list[int] = []
    ps: list[float] = []
    blocks = 0
    by_block: dict[int, list[dict[str, Any]]] = {}
    for t in test:
        by_block.setdefault((int(t["ts"]) - t0) // block_ms, []).append(t)
    for b in sorted(by_block):
        rows = by_block[b]
        start = t0 + b * block_ms
        train = sorted((p for p in pool if int(p["closed_ts"]) < start), key=lambda p: p["closed_ts"])
        if len(train) < min_train or len({p["r"] > 0 for p in train}) < 2:
            kept |= {key(t) for t in rows}
            continue
        cut = int(len(train) * 0.8)
        fit, hold = train[:cut], train[cut:]
        if len({p["r"] > 0 for p in fit}) < 2:
            kept |= {key(t) for t in rows}
            continue
        m = make(kind)
        m.fit(np.array([_x(p, regime) for p in fit], float), np.array([int(p["r"] > 0) for p in fit]))
        thr = float(np.quantile(m.predict_proba(np.array([_x(p, regime) for p in hold], float))[:, 1], 1 - keep))
        sc = m.predict_proba(np.array([_x(t, regime) for t in rows], float))[:, 1]
        blocks += 1
        for t, s in zip(rows, sc):
            ys.append(int(t["r"] > 0))
            ps.append(float(s))
            if s >= thr:
                kept.add(key(t))
    auc = None
    if len(set(ys)) == 2:
        from sklearn.metrics import roc_auc_score
        auc = round(float(roc_auc_score(ys, ps)), 4)
    return {"kept": kept, "scored": len(ys), "blocks": blocks, "auc": auc}


# ---- collection --------------------------------------------------------------------------------------------------------

def _f(x: Any) -> float:
    try:
        v = float(x)
        return v if np.isfinite(v) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _drift(ctx: Any, tune: np.ndarray, trades: list[dict[str, Any]]) -> None:
    """research_v265 drift rule: the last 100 resolved forecasts hit less often than the tuning period by 2 se."""
    if ctx.fwd_sign is None:
        return
    call = np.sign(ctx.P[:, 2] - ctx.P[:, 0])
    known = np.isfinite(ctx.fwd_sign) & (ctx.fwd_sign != 0) & (call != 0)
    hit = (call == ctx.fwd_sign) & known
    tk = tune & known
    ref = float(hit[tk].sum() / max(1, tk.sum()))
    se = np.sqrt(max(ref * (1 - ref), 1e-6) / DRIFT_WINDOW)
    kidx = np.flatnonzero(known)
    for t in trades:
        prev = kidx[kidx < int(t["j"])][-DRIFT_WINDOW:]
        t["drift_block"] = bool(len(prev) >= DRIFT_WINDOW and hit[prev].mean() < ref - 2 * se)


def _features(ctx: Any, d: dict[str, Any], t: dict[str, Any], tf_i: int) -> None:
    j, sd = int(t["j"]), int(t["side"])
    p = ctx.P[j]
    close = _f(ctx.close[j])
    t["fx"] = [_f(p[0]), _f(p[1]), _f(p[2]), sd * (_f(p[2]) - _f(p[0])), _f(d["confidence"][j]),
               1.0 if d["grade"][j] == "A" else 0.0, float(sd), float(tf_i), _f(ctx.atr[j]) / close * 100 if close else float("nan"),
               sd * _f(ctx.tech[j]), float((int(t["ts"]) // H) % 24)]
    t["fr"] = [_f(ctx.regime_score[j]), sd * _f(ctx.btc_regime[j]), sd * _f(ctx.btc_tech[j])]


def collect(db_url: str, budget_s: float) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[str], float, Any]:
    """({variant: test calls after the per-series guards}, tuning-part calls of the live variant, skipped, t0, runtime)."""
    from . import research_engine as RE
    from . import research_v213 as V
    from .db import Database
    from .ml import series_policy as SP
    from .research_ideas import Profiles, _masked
    from .services import analysis
    from .services.runtime import Runtime

    class _Prov:
        name = "binance"
    db = Database(db_url)
    rt = Runtime(db, _Prov())
    ex = db.one("SELECT exchange, COUNT(*) AS n FROM market_data GROUP BY exchange ORDER BY n DESC LIMIT 1")
    if ex:
        _Prov.name = ex["exchange"]
    t0 = time.time()
    syms = [r["symbol"] for r in db.query("SELECT DISTINCT symbol FROM model_versions WHERE active = 1 ORDER BY symbol")]
    news = RE._news_fn(rt.db)
    frames: dict = {}
    res: dict[str, list[dict[str, Any]]] = {k: [] for k in GUARD_VARIANTS}
    tune_calls: list[dict[str, Any]] = []
    skipped: list[str] = []
    # the timeframes the variants touch first, so a spent time budget drops only the rare long ones
    tfs = [tf for tf in ("15m", "1h", "4h", "12h", "1d", "3d") if tf in MODEL_TIMEFRAMES and tf in RE.TF_ORDER]
    for s, tf in [(s, tf) for tf in tfs for s in syms]:
        if time.time() > t0 + budget_s:
            skipped.append(f"{s} {tf}: time budget")
            continue
        try:
            b = RE.build(rt, s, tf, frames)
        except Exception as exc:
            skipped.append(f"{s} {tf}: {type(exc).__name__}")
            continue
        if b is None:
            continue
        ctx, paths = b
        tune, test, _ = RE._split(ctx)
        if tune.sum() < 150 or test.sum() < 30:
            continue
        d = SP.decide(ctx, tune, require_edge=False)
        prof = Profiles(rt, s, tf)
        vp = np.ones(ctx.n, bool)
        for j in np.flatnonzero(d["trade"]):
            p = prof.at(int(ctx.ts[j]))
            if p is None:
                continue
            px, atr, sd = float(ctx.close[j]), float(ctx.atr[j]), int(d["side"][j])
            lv = (p["poc"], p["vah"]) if sd > 0 else (p["poc"], p["val"])
            if any(0 < sd * (L - px) <= 0.5 * atr for L in lv):
                vp[j] = False
        a_only = tf in analysis.A_ONLY_TFS
        is_a = d["grade"] == "A"
        b_short = (d["grade"] == "B") & (d["side"] < 0)
        grade_live = is_a if a_only else np.ones(ctx.n, bool)
        masks = {"live": vp & grade_live, "no_vp": grade_live}
        for name, on in B_SHORT_TFS.items():
            masks[name] = vp & (is_a | b_short) if (a_only and tf in on) else masks["live"]

        def follow(mask: np.ndarray, rows: np.ndarray) -> list[dict[str, Any]]:
            dd = _masked(d, mask)
            tr = V._with_funding(ctx, dd, SP.run_series(ctx, paths, rows, dd, entry_mode="old", news=news))
            new = [{**t, "side": int(dd["side"][t["j"]]), "tf": tf, "sym": s} for t in tr]
            _drift(ctx, tune, new)
            for t in new:
                _features(ctx, d, t, tfs.index(tf))
            return new
        done: dict[bytes, list[dict[str, Any]]] = {}
        try:
            for name in GUARD_VARIANTS:
                sig = masks[name].tobytes()
                if sig not in done:
                    done[sig] = follow(masks[name], test)
                res[name] += done[sig]
            tune_calls += follow(masks["live"], tune)
        except Exception as exc:
            skipped.append(f"{s} {tf}: {type(exc).__name__}")
    return res, tune_calls, skipped, t0, rt


# ---- the study ---------------------------------------------------------------------------------------------------------

def judge(variants: dict[str, list[dict[str, Any]]], tune_calls: list[dict[str, Any]],
          guard: Callable[[list[dict[str, Any]]], list[dict[str, Any]]], make: Callable[[str], Any] = make_model,
          meta: dict[str, tuple[str, bool]] | None = None) -> dict[str, Any]:
    """Every registered verdict from the collected calls. `guard` = the live entry guards (sweep, BTC shock)."""
    from .research_turn import _affected, _slim
    from .research_verdict import curve, verdict
    meta = META if meta is None else meta
    live = guard(variants["live"])
    base = pipeline(live)
    base_keys = {key(t) for t in base}

    def v(new: list[dict[str, Any]], tf: str | None = None) -> dict[str, Any]:
        b = [t for t in base if tf is None or t["tf"] == tf]
        n = [t for t in new if tf is None or t["tf"] == tf]
        if not b:
            return {"verdict": "INCONCLUSIVE", "reason": "no baseline calls", "new": curve(n), "p_value": 1.0}
        return _slim(verdict(b, n, affected=_affected(b, n)))

    out: dict[str, Any] = {"base": curve(base), "base_by_tf": {tf: curve([t for t in base if t["tf"] == tf])
                                                                 for tf in sorted({t["tf"] for t in base})}}
    for name, tfs in (("b_short_15m", ("all", "15m")), ("b_short_1h", ("all", "1h")), ("b_short_15m_1h", ("all",)),
                      ("no_vp", ("all", "15m", "1h", "4h"))):
        new = pipeline(guard(variants[name]))
        added = [t for t in new if key(t) not in base_keys]
        out[name] = {**{tf: v(new, None if tf == "all" else tf) for tf in tfs},
                     "calls": len(new), "calls_added": curve(added),
                     "calls_added_by_tf": {tf: curve([t for t in added if t["tf"] == tf]) for tf in sorted({t["tf"] for t in added})}}
    for name, n in QUOTAS.items():
        new = pipeline(live, per_tf=n)
        added = [t for t in new if key(t) not in base_keys]
        out[name] = {"all": v(new), "calls": len(new), "calls_added": curve(added),
                     "calls_by_tf": {tf: sum(1 for t in new if t["tf"] == tf) for tf in sorted({t["tf"] for t in new})}}
    pool = tune_calls + variants["live"]
    for name, (kind, regime) in meta.items():
        try:
            wf = walk_forward(pool, live, kind, regime, make=make)
        except ImportError as exc:
            out[name] = {"all": {"verdict": "INCONCLUSIVE", "reason": f"library not installed ({exc.name})", "p_value": 1.0}}
            continue
        new = pipeline([t for t in live if key(t) in wf["kept"]])
        out[name] = {"all": v(new), "calls": len(new), "scored": wf["scored"], "blocks": wf["blocks"], "auc": wf["auc"],
                     "held_back": curve([t for t in base if key(t) not in {key(x) for x in new}])}
    return out


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    from .research_btc import _last_before, btc_z, shocks
    from .research_risk import regime_of
    from .research_sweep import sweeps
    from .research_verdict import register
    register("stage4", REGISTERED)
    variants, tune_calls, skipped, t0, rt = collect(db_url, budget_s)
    if not variants["live"]:
        return {"ok": False, "reason": "no test calls", "skipped": skipped[:20], "skipped_n": len(skipped)}
    cache: dict = {}
    zts, z = btc_z(rt, 24)
    seen: set[int] = set()
    for lst in list(variants.values()) + [tune_calls]:
        for t in lst:
            if id(t) in seen:
                continue
            seen.add(id(t))
            reg = regime_of(rt, t["sym"], int(t["ts"]), cache)
            t["volatile"] = reg.endswith("_volatile")
            zv = _last_before(zts, z, int(t["ts"]))
            trend = 1.0 if reg.startswith("trend_up") else -1.0 if reg.startswith("trend_down") else 0.0
            t["fr"] = list(t["fr"]) + [t["side"] * trend, 1.0 if t["volatile"] else 0.0,
                                       float("nan") if zv is None else t["side"] * zv]
    syms = sorted({t["sym"] for lst in variants.values() for t in lst})
    sw = {s: sweeps(rt, s) for s in syms}
    ev = {(s, sd): np.array(sorted(e["ts"] for e in (sw.get(s) or {}).get("events", []) if e["side"] == sd), np.int64)
          for s in syms for sd in (1, -1)}
    sts, sz = btc_z(rt, SHOCK_W)
    up, dn = shocks(sts, sz, SHOCK_Z)
    guard = lambda trades: entry_guards(trades, lambda sym, side: ev[(sym, -side)], up, dn)      # noqa: E731
    res = judge(variants, tune_calls, guard)
    ts = [int(t["ts"]) for t in variants["live"]]
    passes = [f"{k}/{tf}" for k, node in res.items() if isinstance(node, dict)
              for tf, x in node.items() if isinstance(x, dict) and x.get("verdict") == "PASS"]
    return {"ok": True, "calls_live_before_guards": len(variants["live"]), "tune_calls": len(tune_calls),
            "test_start": min(ts), "test_end": max(ts), "seconds": round(time.time() - t0, 1), "skipped": skipped[:20],
            "skipped_n": len(skipped), "raw_passes": passes, "variants": res,
            "notes": [__doc__.split("\n\n")[0].replace("\n", " "),
                      "quota counted in calls per timeframe and direction; live counts remaining risk (slightly looser)",
                      "calls_added = the calls a variant takes that the baseline does not, followed by the same rules",
                      "a PASS here is historical evidence only: watch-only first, switched on after the forward holdout"]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="sqlite:///./data/crypto_ai.db")
    ap.add_argument("--budget", type=float, default=14400)
    ap.add_argument("--out", default="-")
    a = ap.parse_args()
    from .research_verdict import run_study
    s = json.dumps(run_study("stage4", lambda u: run(u, a.budget), a.db), indent=1, default=str)
    print(s) if a.out == "-" else open(a.out, "w").write(s)
