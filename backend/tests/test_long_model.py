"""v3.7 long specialist: thresholds come from calls the model was not fitted on; shorts are never vetoed."""
import numpy as np
from app import research_long_model as LM


def _calls(n, seed, signal=True):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        x = rng.normal()
        r = (0.6 if rng.random() < 1 / (1 + np.exp(-2 * x)) else -0.6) if signal else float(rng.normal())
        g = {k: float(rng.normal()) for k in LM.NAMES}
        g["btc_24h"] = x
        out.append({"ts": 1_700_000_000_000 + i * 3_600_000, "side": 1, "r": r + rng.normal() * 0.05, "g": g,
                    "sym": "BTC/USDT", "tf": "1h"})
    return out


def test_model_separates_a_real_signal_and_keeps_the_asked_share():
    tr, ev = _calls(600, 1), _calls(300, 2)
    for t in ev:
        t["ts"] += 10**10
    r = LM.fit_scores(tr, ev, LM.KEEPS)
    assert r["fit_n"] == 450 and r["calib_n"] == 150
    kept = [t for t, s in zip(ev, r["scores"]) if s >= r["thr"]["keep50"]]
    assert 0.2 < len(kept) / len(ev) < 0.8
    assert np.mean([t["r"] for t in kept]) > 0.15 > np.mean([t["r"] for t in ev])


def test_too_few_calls_returns_none_so_every_long_is_kept():
    assert LM.fit_scores(_calls(60, 3), _calls(20, 4), LM.KEEPS) is None


def test_a_feature_with_no_values_is_left_out():
    tr, ev = _calls(600, 5), _calls(100, 6)
    for t in tr + ev:
        t["g"]["breadth24"] = float("nan")
    for t in ev:
        t["ts"] += 10**10
    r = LM.fit_scores(tr, ev, LM.KEEPS)
    assert r["features_used"] == len(LM.NAMES) - 1 and len(r["scores"]) == 100
