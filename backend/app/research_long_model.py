"""v3.7 long specialist (owner, 29 Nov 2026: "why don't we come up with a model which is trained on longs?"). Research only.

The long calls of the out-of-sample replay (15m / 1h / 4h, live rules, honest entry, costs + funding) lose on both parts,
and no rule found so far separates the good ones. This trains ONE pooled model on a different question than the
ensemble's next-candle forecast: "does this long call end positive after costs?" It sees the call (model probabilities,
technical tilt and its parts, grade, stretch from EMA21, stop distance), the coin (returns over 6 / 24 / 96 candles,
ATR %), BTC (returns 6 h / 24 h / 72 h / 7 d, 24 h realised volatility, distance from its 200-hour average) and breadth
(share of the study's coins up over 24 h). It may only veto longs; shorts are never touched.

No look-ahead: features use candles closed by the call time. The threshold is set on calls the model was not fitted on
(fit on the first 75 % of the training calls, threshold = score quantile of the last 25 %). Two windows:
  tune   out-of-fold: 5 time-ordered folds, expanding window, 5-day embargo; the first fold has no earlier data, so its
         longs are all kept
  test   fitted on every tune long, applied to the untouched test longs
Registered: keep the best-scored 50 % or 30 % of longs, on each window (4 verdicts, Holm). Live only if a variant passes
BOTH windows, and then by owner decision."""
from __future__ import annotations

from typing import Any

import numpy as np

from . import research_exits as RX

H = 3_600_000
EMBARGO_MS = 5 * 24 * H
KEEPS = {"keep50": 0.5, "keep30": 0.3}
COMPS = ("sc_trend", "sc_momentum", "sc_volume", "sc_structure", "sc_volatility")
NAMES = (["p_down", "p_flat", "p_up", "tech", "grade_a", "stretch", "atr_pct", "risk_pct", "ret6", "ret24", "ret96", "prev",
          "coin_btc_regime", "tf_min"] + list(COMPS) +
         ["btc_6h", "btc_24h", "btc_72h", "btc_7d", "btc_vol24", "btc_vs_ma200", "breadth24", "pullback"])


def _f(v: Any) -> float:
    try:
        v = float(v)
        return v if np.isfinite(v) else np.nan
    except Exception:
        return np.nan


def row_hook(ctx: Any, dd: dict, part: str, mask: Any, trades: list[dict[str, Any]]) -> None:
    tfm = {"15m": 15, "1h": 60, "4h": 240}.get(ctx.tf, np.nan)
    for t in trades:
        if int(t["side"]) <= 0:
            continue
        j = int(t["j"])
        c, atr = float(ctx.close[j]), float(ctx.atr[j])

        def ret(k: int) -> float:
            return _f(c / ctx.close[j - k] - 1) if j >= k and int(ctx.rows[j]) - int(ctx.rows[j - k]) == k and ctx.close[j - k] > 0 else np.nan
        g = {"p_down": _f(ctx.P[j, 0]), "p_flat": _f(ctx.P[j, 1]), "p_up": _f(ctx.P[j, 2]), "tech": _f(ctx.tech[j]),
             "grade_a": 1.0 if str(dd["grade"][j]) == "A" else 0.0,
             "stretch": _f((c - ctx.ema21[j]) / atr) if atr > 0 else np.nan, "atr_pct": _f(atr / c * 100) if c > 0 else np.nan,
             "risk_pct": _f(t.get("risk_pct")), "ret6": ret(6), "ret24": ret(24), "ret96": ret(96), "prev": ret(1),
             "coin_btc_regime": _f(ctx.btc_regime[j]) if getattr(ctx, "btc_regime", None) is not None else np.nan,
             "tf_min": tfm, "pullback": 1.0 if t.get("dec") == "BUY ON PULLBACK" else 0.0}
        for k in COMPS:
            g[k] = _f(ctx.comps[k][j])
        t["g"] = g


def market_features(rt: Any, trades: list[dict[str, Any]]) -> None:
    """BTC and breadth at each long call, from 1h candles closed by the call time."""
    lg = [t for t in trades if t["side"] > 0 and "g" in t]
    d = rt.candles("BTC/USDT", "1h")
    bts, bc = d["ts"].to_numpy(np.int64) + H, d["close"].to_numpy(float)
    lr = np.diff(np.log(np.maximum(bc, 1e-12)), prepend=np.nan)
    series = {}
    for s in sorted({t["sym"] for t in trades}):
        try:
            x = rt.candles(s, "1h")
            series[s] = (x["ts"].to_numpy(np.int64) + H, x["close"].to_numpy(float))
        except Exception:
            pass
    for t in lg:
        ts, g = int(t["ts"]), t["g"]
        i = int(np.searchsorted(bts, ts, side="right")) - 1
        ok = i >= 200 and ts - bts[i] <= 2 * H
        for name, k in (("btc_6h", 6), ("btc_24h", 24), ("btc_72h", 72), ("btc_7d", 168)):
            g[name] = _f(bc[i] / bc[i - k] - 1) if ok else np.nan
        g["btc_vol24"] = _f(np.nanstd(lr[i - 23:i + 1])) if ok else np.nan
        g["btc_vs_ma200"] = _f(bc[i] / np.mean(bc[i - 199:i + 1]) - 1) if ok else np.nan
        ups, n = 0, 0
        for sts, sc in series.values():
            q = int(np.searchsorted(sts, ts, side="right")) - 1
            if q >= 24 and ts - sts[q] <= 2 * H and sc[q - 24] > 0:
                n += 1
                ups += sc[q] > sc[q - 24]
        g["breadth24"] = ups / n if n >= 5 else np.nan


def _xy(tr: list[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray]:
    return (np.array([[t["g"].get(k, np.nan) for k in NAMES] for t in tr], float).reshape(len(tr), len(NAMES)),
            np.array([1 if t["r"] > 0 else 0 for t in tr], int))


def fit_scores(train: list[dict[str, Any]], evalu: list[dict[str, Any]], keeps: dict[str, float]) -> dict[str, Any] | None:
    """train / evalu: long calls (train sorted by time, all before evalu). Fit on the first 75 % of train, thresholds =
    score quantiles of the last 25 % (never fitted on). Returns the evalu scores and one threshold per keep share."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    train = sorted(train, key=lambda t: t["ts"])
    cut = int(len(train) * 0.75)
    a, b = train[:cut], train[cut:]
    if len(a) < 80 or len(b) < 30 or not evalu:
        return None
    xa, ya = _xy(a)
    if len(set(ya.tolist())) < 2:
        return None
    m = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=20,
                                       l2_regularization=1.0, random_state=7)
    # a feature with no value at all in the fitting calls (e.g. a context series missing) breaks the binning: leave it out
    cols = np.where(np.isfinite(xa).sum(axis=0) >= 2)[0]
    if not len(cols):
        return None
    m.fit(xa[:, cols], ya)
    sb, se = m.predict_proba(_xy(b)[0][:, cols])[:, 1], m.predict_proba(_xy(evalu)[0][:, cols])[:, 1]
    return {"scores": se, "thr": {k: float(np.quantile(sb, 1 - share)) for k, share in keeps.items()},
            "fit_n": len(a), "calib_n": len(b), "features_used": int(len(cols))}


def _auc(y: np.ndarray, s: np.ndarray) -> float | None:
    from sklearn.metrics import roc_auc_score
    return round(float(roc_auc_score(y, s)), 3) if len(set(y.tolist())) == 2 else None


def window(base: list[dict[str, Any]], scored: dict[int, dict[str, bool]], auc: dict[str, Any]) -> dict[str, Any]:
    """base: capped calls of the window; scored: id(trade) -> {keep name: kept?} for the longs the model judged."""
    from .research_tpsl_v36 import _cell
    from .research_verdict import verdict
    out: dict[str, Any] = {"longs": sum(1 for t in base if t["side"] > 0), "longs_judged": len(scored), **auc}
    for k in KEEPS:
        new = [t for t in base if t["side"] < 0 or scored.get(id(t), {}).get(k, True)]
        judged = [t for t in base if id(t) in scored]
        out[k] = {"kept_longs": _cell([t for t in judged if scored[id(t)][k]]),
                  "vetoed_longs": _cell([t for t in judged if not scored[id(t)][k]]),
                  "verdict": verdict(base, new)}
    return out


def study(res: dict[str, dict[str, list]], rt: Any, cap: int = 8) -> dict[str, Any]:
    from .research_ideas import _cap
    tune, test = _cap(res["base"]["tune"], cap, False), _cap(res["base"]["test"], cap, False)
    market_features(rt, tune + test)
    lt = sorted([t for t in tune if t["side"] > 0 and "g" in t], key=lambda t: t["ts"])
    le = [t for t in test if t["side"] > 0 and "g" in t]
    out: dict[str, Any] = {"basis": "base calls after the same-side cap, net R after costs and funding; the model only "
                                    "vetoes longs; label = long ended positive after costs", "features": NAMES,
                           "tune_longs": len(lt), "test_longs": len(le),
                           "tune_long_win_rate": round(float(np.mean([t["r"] > 0 for t in lt])), 3) if lt else None}
    # tune: out-of-fold, expanding window
    scored: dict[int, dict[str, bool]] = {}
    ys, ss = [], []
    edges = [int(len(lt) * q / 5) for q in range(6)]
    for f in range(1, 5):
        ev = lt[edges[f]:edges[f + 1]]
        if not ev:
            continue
        start = int(ev[0]["ts"])
        r = fit_scores([t for t in lt[:edges[f]] if int(t["ts"]) < start - EMBARGO_MS], ev, KEEPS)
        if r is None:
            continue
        for t, s in zip(ev, r["scores"]):
            scored[id(t)] = {k: bool(s >= r["thr"][k]) for k in KEEPS}
        ys += [1 if t["r"] > 0 else 0 for t in ev]
        ss += list(r["scores"])
    out["tune"] = window(tune, scored, {"auc": _auc(np.array(ys), np.array(ss)) if ys else None})
    # test: fitted on every tune long (embargo before the first test call)
    scored = {}
    first = min((int(t["ts"]) for t in le), default=0)
    r = fit_scores([t for t in lt if int(t["ts"]) < first - EMBARGO_MS], le, KEEPS) if le else None
    auc = {"auc": None}
    if r is not None:
        for t, s in zip(le, r["scores"]):
            scored[id(t)] = {k: bool(s >= r["thr"][k]) for k in KEEPS}
        auc = {"auc": _auc(np.array([1 if t["r"] > 0 else 0 for t in le]), r["scores"]), "fit_n": r["fit_n"], "calib_n": r["calib_n"]}
    out["test"] = window(test, scored, auc)
    for t in tune + test:
        t.pop("g", None)
    return out


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    from .research_verdict import register
    register("long-model", [f"{k}/{w}" for k in KEEPS for w in ("tune", "test")])
    old = RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK
    RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK = {"base": {}}, None, study, row_hook
    try:
        out = RX.replay(db_url, budget_s)
    finally:
        RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK = old
    out["notes"] = [__doc__.split("\n\n")[0].replace("\n", " ")]
    return {"replay": out}
