"""v3.6 TP/SL study (owner brief 29 Nov 2026: "independently redesign and validate the TP/SL methodology"). Research only.

The same out-of-sample calls as research_exits (15m / 1h / 4h, live decision rules, honest entry, 0.15 % costs + funding),
followed with alternatives that the earlier exit studies (v2.40, v3.4) did not cover:

  sl_075 / sl_125 / sl_150   the stop at 0.75x / 1.25x / 1.5x its distance, targets rebuilt at the same R multiples (position
                             sized by risk, so R stays comparable; a wider stop is NOT allowed to pass on win rate alone -
                             the verdict is net R, both halves, drawdown)
  one_1r / one_15r / one_2r  a single exit of the whole position at 1R / 1.5R / 2R (no partials)
  half_2r                    two exits: 50 % at 1R, 50 % at 2R
  bar_close / bar_touch      conservative order inside the candle that reaches a target: the rest exits at the moved stop
                             when that candle closes beyond it (certain) / merely trades beyond it (worst case). These two
                             measure how much the live record's "moved stop counts from the next candle" assumption is worth.

Every variant is registered before any outcome is seen and judged by research_verdict (both halves, drawdown, week-block
bootstrap, Holm over all tests). A historical PASS is at most PROVISIONAL; the live exits change only after an
owner-approved forward-holdout confirmation."""
from __future__ import annotations

from typing import Any

from . import research_exits as RX

VARIANTS: dict[str, dict[str, Any]] = {
    "base": {},
    "sl_075": {"stop_scale": 0.75},
    "sl_125": {"stop_scale": 1.25},
    "sl_150": {"stop_scale": 1.5},
    "one_1r": {"split": (1.0, 0.0, 0.0)},
    "one_15r": {"ladder": (1.5, 2.0, 2.5), "split": (1.0, 0.0, 0.0)},
    "one_2r": {"ladder": (2.0, 2.5, 3.0), "split": (1.0, 0.0, 0.0)},
    "half_2r": {"ladder": (1.0, 2.0, 3.0), "split": (0.5, 0.5, 0.0)},
    "bar_close": {"same_bar": "close"},
    "bar_touch": {"same_bar": "touch"},
}


SESSIONS = (("asia", 0, 8), ("europe", 8, 14), ("us", 14, 21), ("late_us", 21, 24))     # UTC hours of the call


def session_of(ts_ms: int) -> str:
    h = (int(ts_ms) // 3_600_000) % 24
    return next(n for n, a, b in SESSIONS if a <= h < b)


def _cell(tr: list[dict[str, Any]]) -> dict[str, Any]:
    import numpy as np
    r = np.array([t["r"] for t in tr], float)
    if not len(r):
        return {"n": 0}
    se = float(r.std(ddof=1) / np.sqrt(len(r))) if len(r) > 1 else None
    return {"n": int(len(r)), "avg_r": round(float(r.mean()), 4), "total_r": round(float(r.sum()), 2),
            "win_rate": round(float((r > 0).mean()), 3),
            "ci95": [round(float(r.mean() - 1.96 * se), 4), round(float(r.mean() + 1.96 * se), 4)] if se is not None else None}


def breakdown(res: dict[str, dict[str, list]], cap: int = 8) -> dict[str, Any]:
    """Do sessions or the trade side carry information? The base calls split by session of publication (UTC) and by side,
    on the choosing part (first 70 %) and the untouched test part. Two selection rules are fixed on the choosing part and
    judged on the test part by the standard verdict: skip the worst session; skip a side whose 95 % interval is below 0."""
    from .research_ideas import _cap
    from .research_verdict import verdict
    tune, test = _cap(res["base"]["tune"], cap, False), _cap(res["base"]["test"], cap, False)
    out: dict[str, Any] = {"basis": "base calls, net R after costs and funding; session = UTC hour of the call "
                                    "(asia 0-8, europe 8-14, us 14-21, late_us 21-24)"}
    for name, part in (("tune", tune), ("test", test)):
        out[name] = {"session": {s: _cell([t for t in part if session_of(t["ts"]) == s]) for s, _, _ in SESSIONS},
                     "side": {k: _cell([t for t in part if (t["side"] > 0) == (k == "long")]) for k in ("long", "short")},
                     "tf_side": {f"{tf}|{k}": _cell([t for t in part if t["tf"] == tf and (t["side"] > 0) == (k == "long")])
                                 for tf in RX.TFS for k in ("long", "short")}}
    rules: dict[str, Any] = {}
    ses = {s: c for s, c in out["tune"]["session"].items() if c.get("n", 0) >= 30}
    if ses:
        worst = min(ses, key=lambda s: ses[s]["avg_r"])
        rules["skip_worst_session"] = {"chosen_on_tune": worst,
                                       "all": verdict(test, [t for t in test if session_of(t["ts"]) != worst])}
    for k in ("long", "short"):
        c = out["tune"]["side"][k]
        if c.get("n", 0) >= 30 and c.get("ci95") and c["ci95"][1] < 0:
            rules[f"skip_{k}s"] = {"chosen_on_tune": f"{k} interval below 0 ({c['ci95']})",
                                   "all": verdict(test, [t for t in test if (t["side"] > 0) != (k == "long")])}
    out["rules"] = rules
    return out


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    from .research_verdict import register
    register("tpsl-v36", [f"{k}/{tf}" for k in VARIANTS if k != "base" for tf in ("all",) + RX.TFS]
             + ["skip_worst_session/all", "skip_longs/all", "skip_shorts/all"])
    old, old_extra = RX.VARIANTS, RX.EXTRA
    RX.VARIANTS, RX.EXTRA = VARIANTS, breakdown
    try:
        out = RX.replay(db_url, budget_s)
    finally:
        RX.VARIANTS, RX.EXTRA = old, old_extra
    out["notes"] = [__doc__.split("\n\n")[0].replace("\n", " ")]
    return {"replay": out}
