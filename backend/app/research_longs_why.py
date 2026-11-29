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

No rule is tested and no verdict is issued here: this only says where to look. Nothing changes live."""
from __future__ import annotations

from typing import Any

import numpy as np

from . import research_exits as RX

BASE: dict[tuple, dict[str, float]] = {}        # (sym, tf, part) -> {"up": share, "down": share, "n": rows}
STRETCH = (("against", -99, 0.0), ("near", 0.0, 1.0), ("stretched", 1.0, 2.0), ("very_stretched", 2.0, 99))


def row_hook(ctx: Any, dd: dict, part: str, mask: Any, trades: list[dict[str, Any]]) -> None:
    fs = getattr(ctx, "fwd_sign", None)
    if fs is not None:
        v = np.asarray(fs, float)[np.asarray(mask, bool)]
        v = v[np.isfinite(v)]
        if len(v):
            BASE[(ctx.symbol, ctx.tf, part)] = {"up": float((v > 0).mean()), "down": float((v < 0).mean()), "n": int(len(v))}
    for t in trades:
        j, sd = int(t["j"]), int(t["side"])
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
        out[part] = {"long": side_block(tr, part, 1), "short": side_block(tr, part, -1)}
    out["quarters"] = quarters(rt, both)
    for part in ("tune", "test"):
        for t in res["base"][part]:
            t.pop("x", None)
    return out


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    BASE.clear()
    old = RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK
    RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK = {"base": {}}, None, study, row_hook
    try:
        out = RX.replay(db_url, budget_s)
    finally:
        RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT, RX.ROW_HOOK = old
    out["notes"] = [__doc__.split("\n\n")[0].replace("\n", " ")]
    return {"replay": out}
