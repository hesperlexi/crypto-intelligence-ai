"""v3.7 diagnosis: WHY do the long calls lose? (owner, 29 Nov 2026: "proceed for next"). Research only, descriptive.

The long-side study showed longs losing in every market condition. This asks where the loss comes from, comparing long
and short calls of the same out-of-sample replay (15m / 1h / 4h, live rules, honest entry, costs + funding) on both parts:

  skill      next-candle direction hit rate of the calls against the base rate of that direction over ALL out-of-sample
             candles of the same series and part (hit - base = skill; a falling market alone makes shorts look good)
  model      the model's own probability of the called direction, the technical tilt, share of grade A
  entry      how stretched the entry is: (close - EMA21) / ATR in the call's direction; results by stretch bucket
  stop       stop distance in % of price
  outcome    how the calls ended (stopped before any target, target 1 / 2 / 3, time limit) and the average result
  period     longs and shorts per calendar quarter beside BTC's move in that quarter

Two registered checks follow from the one asymmetry in the rules (only longs can wait for a pullback): every call at
the market (longs_market), and no pullback longs at all (skip_pullback_longs). Nothing changes live."""
from __future__ import annotations

from typing import Any

import numpy as np

from . import research_exits as RX

BASE: dict[tuple, dict[str, float]] = {}        # (sym, tf, part) -> {"up": share, "down": share, "n": rows}
LEAN: dict[tuple, dict[str, float]] = {}        # (tf, part) -> the model's own lean over ALL rows: n / hits per side
COMPS = ("sc_trend", "sc_momentum", "sc_volume", "sc_structure", "sc_volatility")
STRETCH = (("against", -99, 0.0), ("near", 0.0, 1.0), ("stretched", 1.0, 2.0), ("very_stretched", 2.0, 99))


def row_hook(ctx: Any, dd: dict, part: str, mask: Any, trades: list[dict[str, Any]]) -> None:
    fs = getattr(ctx, "fwd_sign", None)
    if fs is not None:
        v = np.asarray(fs, float)[np.asarray(mask, bool)]
        v = v[np.isfinite(v)]
        if len(v):
            BASE[(ctx.symbol, ctx.tf, part)] = {"up": float((v > 0).mean()), "down": float((v < 0).mean()), "n": int(len(v))}
    if fs is not None:                 # the ensemble on its own, every out-of-sample candle of the part (no call rules)
        mk = np.asarray(mask, bool)
        f, up = np.asarray(fs, float)[mk], (ctx.P[mk, 2] >= ctx.P[mk, 0])
        ok = np.isfinite(f)
        a = LEAN.setdefault((ctx.tf, part), {"up_n": 0, "up_hit": 0, "down_n": 0, "down_hit": 0, "up_base": 0, "rows": 0})
        a["up_n"] += int((up & ok).sum()); a["up_hit"] += int((up & ok & (f > 0)).sum())
        a["down_n"] += int((~up & ok).sum()); a["down_hit"] += int((~up & ok & (f < 0)).sum())
        a["up_base"] += int((ok & (f > 0)).sum()); a["rows"] += int(ok.sum())
    for t in trades:
        j, sd = int(t["j"]), int(t["side"])
        prev = None
        if j > 0 and int(ctx.rows[j]) - int(ctx.rows[j - 1]) == 1 and ctx.close[j - 1] > 0:
            prev = float(np.sign(ctx.close[j] - ctx.close[j - 1]) * sd)
        t["y"] = {"comps": {c: (float(ctx.comps[c][j]) * sd if np.isfinite(ctx.comps[c][j]) else None) for c in COMPS},
                  "margin": float(abs(ctx.P[j, 2] - ctx.P[j, 0])), "prev": prev,
                  "btc": float(ctx.btc_regime[j]) * sd if np.isfinite(ctx.btc_regime[j]) else None}
        atr = float(ctx.atr[j])
        nxt = float(fs[j]) if fs is not None and np.isfinite(fs[j]) else None
        t["x"] = {"p_dir": float(ctx.P[j, 2] if sd > 0 else ctx.P[j, 0]),
                  "tech_dir": float(ctx.tech[j]) * sd if np.isfinite(ctx.tech[j]) else None,
                  "grade": str(dd["grade"][j]),
                  "stretch": float(sd * (ctx.close[j] - ctx.ema21[j]) / atr) if atr > 0 else None,
                  "hit": None if nxt is None else bool(nxt * sd > 0)}


def _mean(v: list) -> float | None:
    v = [float(x) for x in v if x is not None and np.isfinite(x)]
    return round(float(np.mean(v)), 4) if v else None


def side_block(tr: list[dict[str, Any]], part: str, side: int) -> dict[str, Any]:
    from .research_tpsl_v36 import _cell
    tr = [t for t in tr if t["side"] == side]
    key = "up" if side > 0 else "down"
    hits = [t["x"]["hit"] for t in tr if t["x"]["hit"] is not None]
    base = [BASE[(t["sym"], t["tf"], part)][key] for t in tr
            if t["x"]["hit"] is not None and (t["sym"], t["tf"], part) in BASE]
    hit, b = (float(np.mean(hits)) if hits else None), (float(np.mean(base)) if base else None)
    out: dict[str, Any] = {
        "result": _cell(tr),
        "skill": {"n": len(hits), "hit_rate": None if hit is None else round(hit, 4),
                  "base_rate": None if b is None else round(b, 4),
                  "skill": None if hit is None or b is None else round(hit - b, 4)},
        "model": {"p_dir": _mean([t["x"]["p_dir"] for t in tr]), "tech_dir": _mean([t["x"]["tech_dir"] for t in tr]),
                  "grade_a_share": round(float(np.mean([t["x"]["grade"] == "A" for t in tr])), 3) if tr else None},
        "stop_pct": _mean([t.get("risk_pct") for t in tr]),
        "entry_stretch_atr": _mean([t["x"]["stretch"] for t in tr]),
        "by_stretch": {n: _cell([t for t in tr if t["x"]["stretch"] is not None and a <= t["x"]["stretch"] < b_])
                       for n, a, b_ in STRETCH},
        "by_grade": {g: _cell([t for t in tr if t["x"]["grade"] == g]) for g in ("A", "B")},
        "by_hit": {"next_candle_right": _cell([t for t in tr if t["x"]["hit"] is True]),
                   "next_candle_wrong": _cell([t for t in tr if t["x"]["hit"] is False])},
        "outcome": {},
    }
    for st in sorted({str(t.get("status")) for t in tr}):
        g = [t for t in tr if str(t.get("status")) == st]
        out["outcome"][st] = {"n": len(g), "share": round(len(g) / len(tr), 3), "avg_r": _mean([t["r"] for t in g])}
    return out


def _hr(tr: list[dict[str, Any]]) -> dict[str, Any]:
    h = [t["x"]["hit"] for t in tr if t["x"]["hit"] is not None]
    return {"n": len(tr), "hit_rate": round(float(np.mean(h)), 3) if h else None, "avg_r": _mean([t["r"] for t in tr])}


def detail(tr: list[dict[str, Any]], part: str, side: int) -> dict[str, Any]:
    """Where inside the calls of one side the direction goes wrong: by timeframe, by each tilt component (agreeing with
    the call or not), after an up / down candle, by the model's margin, by BTC's regime sign."""
    tr = [t for t in tr if t["side"] == side]
    out: dict[str, Any] = {"by_tf": {}, "by_component": {}}
    key = "up" if side > 0 else "down"
    for tf in RX.TFS:
        g = [t for t in tr if t["tf"] == tf]
        a = LEAN.get((tf, part)) or {}
        out["by_tf"][tf] = {**_hr(g),
                            "model_alone_hit": round(a[f"{key}_hit"] / a[f"{key}_n"], 3) if a.get(f"{key}_n") else None,
                            "model_alone_n": a.get(f"{key}_n"),
                            "base_rate": (round((a["up_base"] if side > 0 else a["rows"] - a["up_base"]) / a["rows"], 3)
                                          if a.get("rows") else None)}
    for c in COMPS:
        out["by_component"][c] = {"agrees": _hr([t for t in tr if (t["y"]["comps"][c] or 0) > 0.1]),
                                  "neutral": _hr([t for t in tr if t["y"]["comps"][c] is not None and abs(t["y"]["comps"][c]) <= 0.1]),
                                  "against": _hr([t for t in tr if (t["y"]["comps"][c] or 0) < -0.1])}
    out["by_decision"] = {k: _hr([t for t in tr if t.get("dec") == k]) for k in sorted({str(t.get("dec")) for t in tr})}
    out["after_candle"] = {"same_way": _hr([t for t in tr if t["y"]["prev"] == 1]),
                           "other_way": _hr([t for t in tr if t["y"]["prev"] == -1])}
    out["by_margin"] = {n: _hr([t for t in tr if a <= t["y"]["margin"] < b]) for n, a, b in
                        (("under_0.05", 0, 0.05), ("0.05-0.15", 0.05, 0.15), ("0.15-0.30", 0.15, 0.30), ("over_0.30", 0.30, 9))}
    out["by_btc"] = {"with": _hr([t for t in tr if (t["y"]["btc"] or 0) > 0]), "against": _hr([t for t in tr if (t["y"]["btc"] or 0) < 0]),
                     "flat": _hr([t for t in tr if t["y"]["btc"] == 0])}
    return out


def quarters(rt: Any, tr: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import datetime as dt
    d = rt.candles("BTC/USDT", "1d")
    ts, c = d["ts"].to_numpy(np.int64), d["close"].to_numpy(float)

    def q(ms: int) -> str:
        t = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
        return f"{t.year}-Q{(t.month - 1) // 3 + 1}"
    btc: dict[str, list[float]] = {}
    for t_, c_ in zip(ts, c):
        btc.setdefault(q(int(t_)), []).append(float(c_))
    rows = []
    for k in sorted({q(int(t["ts"])) for t in tr}):
        g = [t for t in tr if q(int(t["ts"])) == k]
        lg, sh = [t["r"] for t in g if t["side"] > 0], [t["r"] for t in g if t["side"] < 0]
        b = btc.get(k)
        rows.append({"quarter": k, "btc_pct": round((b[-1] / b[0] - 1) * 100, 1) if b and b[0] > 0 else None,
                     "longs": len(lg), "longs_avg_r": _mean(lg), "longs_total_r": round(float(sum(lg)), 2),
                     "shorts": len(sh), "shorts_avg_r": _mean(sh), "shorts_total_r": round(float(sum(sh)), 2)})
    return rows


def study(res: dict[str, dict[str, list]], rt: Any, cap: int = 8) -> dict[str, Any]:
    from .research_ideas import _cap
    out: dict[str, Any] = {"basis": "base calls after the same-side cap, net R after costs and funding; descriptive only"}
    both: list = []
    for part in ("tune", "test"):
        tr = _cap(res["base"][part], cap, False)
        both += tr
        out[part] = {"long": side_block(tr, part, 1), "short": side_block(tr, part, -1),
                     "long_detail": detail(tr, part, 1), "short_detail": detail(tr, part, -1)}
    out["quarters"] = quarters(rt, both)
    # the one asymmetry in the rules: only longs can be "BUY ON PULLBACK" (a limit below the price that fills only when the
    # price falls back); shorts always enter at the market. Two registered checks on the test part:
    from .research_verdict import verdict
    test = _cap(res["base"]["test"], cap, False)
    out["rules"] = {"skip_pullback_longs": {"all": verdict(test, [t for t in test if t.get("dec") != "BUY ON PULLBACK"])}}
    for part in ("tune", "test"):
        for t in res["base"][part]:
            t.pop("x", None)
            t.pop("y", None)
    return out


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    BASE.clear()
    LEAN.clear()
    old = RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK
    from .research_verdict import register
    register("longs-why", [f"longs_market/{tf}" for tf in ("all",) + RX.TFS] + ["skip_pullback_longs/all"])
    # longs_market: every call enters at the market like the shorts do (no pullback limit)
    RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK = {"base": {}, "longs_market": {"entry_mode": "market"}}, None, study, row_hook
    try:
        out = RX.replay(db_url, budget_s)
    finally:
        RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK = old
    out["notes"] = [__doc__.split("\n\n")[0].replace("\n", " ")]
    return {"replay": out}
