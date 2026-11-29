"""v3.7 long-call diagnosis: the per-side block compares hit rate with the base rate of that direction (descriptive)."""
import numpy as np

from app import research_longs_why as W


class _Ctx:
    symbol, tf = "X/USDT", "1h"
    P = np.array([[0.2, 0.2, 0.6], [0.6, 0.2, 0.2], [0.1, 0.2, 0.7]])
    tech = np.array([0.5, -0.4, np.nan])
    close = np.array([102.0, 98.0, 100.0])
    ema21 = np.array([100.0, 100.0, 100.0])
    atr = np.array([1.0, 1.0, 0.0])
    fwd_sign = np.array([1.0, 1.0, -1.0])
    rows = np.array([10, 11, 13])
    btc_regime = np.array([1.0, 1.0, np.nan])
    comps = {c: np.array([0.5, 0.5, np.nan]) for c in W.COMPS}


def _trades():
    return [{"j": 0, "side": 1, "ts": 1, "r": 1.0, "sym": "X/USDT", "tf": "1h", "status": "TP1", "risk_pct": 1.0},
            {"j": 1, "side": -1, "ts": 2, "r": -1.0, "sym": "X/USDT", "tf": "1h", "status": "STOPPED", "risk_pct": 2.0},
            {"j": 2, "side": 1, "ts": 3, "r": -1.0, "sym": "X/USDT", "tf": "1h", "status": "STOPPED", "risk_pct": 1.0}]


def test_row_hook_and_side_block():
    W.BASE.clear()
    W.LEAN.clear()
    tr = _trades()
    W.row_hook(_Ctx, {"grade": np.array(["A", "B", "A"])}, "test", np.array([True, True, True]), tr)
    assert abs(W.BASE[("X/USDT", "1h", "test")]["up"] - 2 / 3) < 1e-9
    assert tr[0]["x"]["stretch"] == 2.0 and tr[0]["x"]["hit"] is True and abs(tr[0]["x"]["p_dir"] - 0.6) < 1e-9
    assert tr[1]["x"]["stretch"] == 2.0 and tr[1]["x"]["hit"] is False        # short below the EMA = stretched its way
    assert tr[2]["x"]["stretch"] is None and tr[2]["x"]["tech_dir"] is None   # no ATR / no tilt: unknown, not zero
    lg = W.side_block(tr, "test", 1)
    assert lg["result"]["n"] == 2 and lg["skill"]["hit_rate"] == 0.5 and abs(lg["skill"]["skill"] - (0.5 - 2 / 3)) < 1e-3
    assert lg["outcome"]["STOPPED"]["n"] == 1 and lg["by_stretch"]["very_stretched"]["n"] == 1
    sh = W.side_block(tr, "test", -1)
    assert sh["skill"]["hit_rate"] == 0.0 and abs(sh["skill"]["base_rate"] - 1 / 3) < 1e-3 and sh["stop_pct"] == 2.0
    d = W.detail(tr, "test", 1)
    assert W.LEAN[("1h", "test")]["up_n"] == 2 and W.LEAN[("1h", "test")]["up_hit"] == 1      # model alone, all rows
    assert d["by_tf"]["1h"]["n"] == 2 and d["by_tf"]["1h"]["model_alone_hit"] == 0.5
    assert d["by_component"]["sc_trend"]["agrees"]["n"] == 1 and d["by_btc"]["with"]["n"] == 1
    assert tr[1]["y"]["prev"] == 1.0 and tr[2]["y"]["prev"] is None                           # gap in rows: unknown
