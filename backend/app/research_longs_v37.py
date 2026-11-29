"""v3.7 long-side study (owner, 29 Nov 2026: approved after the v3.6 TP/SL study). Research only.

The v3.6 study found the out-of-sample LONG calls losing on both parts (first 70 % -0.106R, last 30 % -0.216R per call,
both 95 % intervals below 0) while shorts were about flat to positive. "Never go long" passed raw but failed after the
multiple-testing correction. This study asks the narrower question: in WHICH market conditions, if any, are longs worth
taking? Same out-of-sample calls as research_exits (15m / 1h / 4h, live decision rules, honest entry, costs + funding),
live exits unchanged. Every rule keeps all shorts and takes a long only when its condition held at the call time
(closed candles only):

  longs_btc_up        BTC 4h regime is an up-trend (close above EMA50 + 0.5 ATR, EMA rising)
  longs_btc_not_down  BTC 4h regime is not a down-trend
  longs_coin_up       the coin's own 4h regime is an up-trend
  longs_both_up       BTC and the coin are both in a 4h up-trend
  longs_btc_24h_up    BTC closed higher than 24 hours before
  longs_calm          BTC 4h volatility is not abnormal (ATR14 <= 1.5 x ATR100)
  longs_4h_only       longs only on the 4h timeframe
  no_longs            no longs at all (the v3.6 rule, repeated here so the correction counts it)

The rules and thresholds are fixed here before any outcome is seen (registered). The breakdown tables (longs by BTC
regime, coin regime, BTC 24 h direction, timeframe; on the choosing part and the test part) are descriptive. A historical
PASS is at most PROVISIONAL: nothing changes live without an owner-approved forward-holdout confirmation."""
from __future__ import annotations

from typing import Any

import numpy as np

from . import research_exits as RX

H = 3_600_000
BTC = "BTC/USDT"
RULES = ("longs_btc_up", "longs_btc_not_down", "longs_coin_up", "longs_both_up", "longs_btc_24h_up", "longs_calm",
         "longs_4h_only", "no_longs")


def keep_long(rule: str, f: dict[str, Any]) -> bool:
    """Is a LONG with features f {btc, coin (regime words), btc_24h (return or None), tf} taken under `rule`?
    Unknown data never counts as a favourable condition."""
    btc, coin = str(f.get("btc") or "unknown"), str(f.get("coin") or "unknown")
    if rule == "longs_btc_up":
        return btc.startswith("trend_up")
    if rule == "longs_btc_not_down":
        return btc != "unknown" and not btc.startswith("trend_down")
    if rule == "longs_coin_up":
        return coin.startswith("trend_up")
    if rule == "longs_both_up":
        return btc.startswith("trend_up") and coin.startswith("trend_up")
    if rule == "longs_btc_24h_up":
        return f.get("btc_24h") is not None and f["btc_24h"] > 0
    if rule == "longs_calm":
        return btc != "unknown" and not btc.endswith("_volatile")
    if rule == "longs_4h_only":
        return f.get("tf") == "4h"
    if rule == "no_longs":
        return False
    raise ValueError(rule)


def apply(rule: str, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in trades if t["side"] < 0 or keep_long(rule, t["f"])]


def features(rt: Any, trades: list[dict[str, Any]]) -> None:
    """Adds t['f'] to every trade, from candles closed by the call time."""
    from .research_risk import regime_of
    cache: dict = {}
    d = rt.candles(BTC, "1h")
    bts, bc = d["ts"].to_numpy(np.int64) + H, d["close"].to_numpy(float)
    for t in trades:
        ts = int(t["ts"])
        i = int(np.searchsorted(bts, ts, side="right")) - 1
        r24 = float(bc[i] / bc[i - 24] - 1) if i >= 24 and ts - bts[i] <= 2 * H else None
        try:
            coin = regime_of(rt, t["sym"], ts, cache)
        except Exception:
            coin = "unknown"
        t["f"] = {"btc": regime_of(rt, BTC, ts, cache), "coin": coin, "btc_24h": r24, "tf": t["tf"]}


def _base(word: str) -> str:
    return word.replace("_volatile", "")


def study(res: dict[str, dict[str, list]], rt: Any, cap: int = 8) -> dict[str, Any]:
    from .research_ideas import _cap
    from .research_tpsl_v36 import _cell
    from .research_verdict import verdict
    tune, test = _cap(res["base"]["tune"], cap, False), _cap(res["base"]["test"], cap, False)
    features(rt, tune + test)
    out: dict[str, Any] = {"basis": "base calls after the same-side cap, net R after costs and funding; conditions from "
                                    "candles closed by the call time; every rule keeps all shorts"}
    for name, part in (("tune", tune), ("test", test)):
        lg = [t for t in part if t["side"] > 0]
        out[name] = {
            "longs": _cell(lg), "shorts": _cell([t for t in part if t["side"] < 0]),
            "longs_by_btc_regime": {k: _cell([t for t in lg if _base(t["f"]["btc"]) == k])
                                    for k in ("trend_up", "range", "trend_down", "unknown")},
            "longs_by_coin_regime": {k: _cell([t for t in lg if _base(t["f"]["coin"]) == k])
                                     for k in ("trend_up", "range", "trend_down", "unknown")},
            "longs_by_btc_24h": {"up": _cell([t for t in lg if (t["f"]["btc_24h"] or 0) > 0]),
                                 "down": _cell([t for t in lg if t["f"]["btc_24h"] is not None and t["f"]["btc_24h"] <= 0])},
            "longs_by_btc_volatility": {"calm": _cell([t for t in lg if not t["f"]["btc"].endswith("_volatile")]),
                                        "volatile": _cell([t for t in lg if t["f"]["btc"].endswith("_volatile")])},
            "longs_by_tf": {tf: _cell([t for t in lg if t["tf"] == tf]) for tf in RX.TFS},
            "rules": {r: {"longs_kept": sum(1 for t in lg if keep_long(r, t["f"])),
                          "kept_longs": _cell([t for t in lg if keep_long(r, t["f"])])} for r in RULES},
        }
    out["rules"] = {r: {"all": verdict(test, apply(r, test))} for r in RULES}
    for part in (tune, test):
        for t in part:
            t.pop("f", None)
    return out


def run(db_url: str, budget_s: float) -> dict[str, Any]:
    from .research_verdict import register
    register("longs-v37", [f"{r}/all" for r in RULES])
    old = RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT
    RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT = {"base": {}}, None, study
    try:
        out = RX.replay(db_url, budget_s)
    finally:
        RX.VARIANTS, RX.EXTRA, RX.EXTRA_RT = old
    out["notes"] = [__doc__.split("\n\n")[0].replace("\n", " ")]
    return {"replay": out}
