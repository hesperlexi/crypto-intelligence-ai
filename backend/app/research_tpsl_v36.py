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


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    from .research_verdict import register
    register("tpsl-v36", [f"{k}/{tf}" for k in VARIANTS if k != "base" for tf in ("all",) + RX.TFS])
    old = RX.VARIANTS
    RX.VARIANTS = VARIANTS
    try:
        out = RX.replay(db_url, budget_s)
    finally:
        RX.VARIANTS = old
    out["notes"] = [__doc__.split("\n\n")[0].replace("\n", " ")]
    return {"replay": out}
