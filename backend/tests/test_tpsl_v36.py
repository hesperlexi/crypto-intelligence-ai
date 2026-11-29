"""v3.6 TP/SL study options: off by default, each changes only its own rule (research only - live exits untouched)."""
import numpy as np

from app import research_exits as RX
from app import research_tpsl_v36 as T
from app.ml import series_sim as S


def _f(hi, lo, cl, **k):
    e, st = 100.0, 99.0
    return RX.follow_x(1, e, st, S.ladder(1, e, st), np.array(hi), np.array(lo), np.array(cl), **k)


def test_stop_scale_rebuilds_the_targets_in_r():
    # price dips to 98.9 (beyond the 1R stop, inside a 1.5x stop), then runs to +1.5 = 1R of the wider stop
    hi, lo, cl = [100.2, 100.3, 101.6, 101.0], [99.9, 98.9, 100.2, 99.9], [100.1, 100.2, 101.5, 100.0]
    base = _f(hi, lo, cl)
    wide = _f(hi, lo, cl, stop_scale=1.5)
    assert base.status == "STOPPED" and abs(base.risk_pct - 1.0) < 1e-9
    assert wide.status == "TP1" and abs(wide.risk_pct - 1.5) < 1e-9          # TP1 at 101.5, then break-even
    tight = _f([100.2, 100.9], [99.9, 99.2], [100.1, 100.8], stop_scale=0.75)
    assert tight.status == "STOPPED" and abs(tight.risk_pct - 0.75) < 1e-9 and abs(tight.return_pct + 0.75) < 1e-9


def test_single_target_exit_closes_everything_at_once():
    o = _f([100.5, 101.2, 103.0], [99.8, 100.4, 100.9], [100.4, 101.1, 102.9], split=(1.0, 0.0, 0.0))
    assert o.exit_reason == "target" and o.exit_idx == 1 and abs(o.return_pct - 1.0) < 1e-9


def test_same_bar_rules():
    # candle 1 reaches TP1 (101) and closes back under the entry: the break-even stop was certainly hit in that candle
    hi, lo, cl = [100.4, 101.1, 100.2, 100.1], [99.9, 99.6, 99.2, 99.5], [100.3, 99.8, 99.5, 99.9]
    base = _f(hi, lo, cl)
    close = _f(hi, lo, cl, same_bar="close")
    assert base.exit_idx == 2 and close.exit_idx == 1 and abs(close.return_pct - 0.5) < 1e-9
    # candle 1 reaches TP1, dips under the entry but closes above it: only the worst-case reading exits
    hi2, lo2, cl2 = [100.4, 101.1, 101.8, 102.6], [99.9, 99.7, 100.6, 101.5], [100.3, 100.6, 101.7, 102.5]
    assert _f(hi2, lo2, cl2, same_bar="close").status == "TP3"
    touch = _f(hi2, lo2, cl2, same_bar="touch")
    assert touch.status == "TP1" and touch.exit_idx == 1 and abs(touch.return_pct - 0.5) < 1e-9


def test_variants_are_registered_and_defaults_untouched():
    assert "base" in T.VARIANTS and T.VARIANTS["base"] == {}
    assert all(set(v) <= set(RX.OPT_KEYS) | {"ladder", "hmult"} for v in T.VARIANTS.values())
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, 3000)))
    o = np.r_[c[0], c[:-1]]
    chk = RX._selfcheck(np.maximum(o, c) * 1.002, np.minimum(o, c) * 0.998, c, o)
    assert chk["diff"] == 0 and chk["same"] >= 250
