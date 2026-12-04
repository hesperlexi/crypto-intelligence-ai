"""Stage 4 study (2 Dec 2026): the mechanics that decide what a variant is allowed to see and keep."""
import numpy as np

from app import research_stage4 as S
from app import research_verdict as RV

T0 = 1_700_000_000_000
H = 3_600_000
DAY = 86_400_000


def _t(i, ts, r, tf="1h", side=-1, sym="BTC/USDT", hours=6, **kw):
    return {"sym": f"{sym}{i % 7}", "tf": tf, "ts": ts, "closed_ts": ts + hours * H, "r": r, "side": side, "j": i,
            "fx": [float(ts + hours * H), float(i % 5)], "fr": [float(i % 3)], **kw}


def test_quota_counts_running_calls_per_timeframe_and_side():
    calls = [_t(i, T0 + i * H, 1.0, hours=24) for i in range(6)] + [_t(9, T0 + H, 1.0, tf="4h", hours=24),
                                                                      _t(10, T0 + 2 * H, 1.0, side=1, hours=24)]
    kept = S.quota(calls, 3)
    assert sum(1 for t in kept if t["tf"] == "1h" and t["side"] == -1) == 3
    assert any(t["tf"] == "4h" for t in kept) and any(t["side"] == 1 for t in kept)       # other timeframe / side: own quota
    assert len(S.quota(calls, 5)) == 7
    later = calls + [_t(20, T0 + 30 * H, 1.0, hours=24)]                                  # the first ones have closed
    assert any(t["j"] == 20 for t in S.quota(later, 3))


def test_pipeline_drops_drift_and_volatile_then_loss_stop():
    d0 = T0 // DAY * DAY                                                                  # one UTC day
    calls = [_t(0, d0, -1.0), _t(1, d0 + H, 1.0, drift_block=True), _t(2, d0 + 2 * H, 1.0, volatile=True)]
    calls += [_t(10 + i, d0 + 7 * H + i * 7 * H, -1.2, tf="4h", hours=6) for i in range(2)] + [_t(12, d0 + 21 * H, -1.2, tf="4h", hours=2)]
    kept = S.pipeline(calls)
    assert [t["j"] for t in kept] == [0, 10, 11]                                          # -3.4R that day: the next call is not taken


def test_entry_guards_sweep_and_btc_shock():
    sweeps = {("BTC/USDT0", 1): np.array([T0 - H], np.int64)}                              # a bull sweep on the coin
    against = lambda sym, side: sweeps.get((sym, -side), np.array([], np.int64))           # noqa: E731
    up = np.array([T0 + 20 * H], np.int64)
    short_after_bull_sweep = _t(0, T0, 1.0, side=-1)
    long_after_bull_sweep = _t(7, T0, 1.0, side=1)
    short_after_up_shock = _t(1, T0 + 22 * H, 1.0, side=-1)
    long_after_up_shock = _t(2, T0 + 22 * H, 1.0, side=1)
    late_short = _t(3, T0 + 40 * H, 1.0, side=-1)
    kept = S.entry_guards([short_after_bull_sweep, long_after_bull_sweep, short_after_up_shock, long_after_up_shock, late_short],
                          against, up, np.array([], np.int64))
    assert [t["j"] for t in kept] == [7, 2, 3]


class _Spy:
    """Stands in for the model: remembers what it was fitted on; scores = the second feature."""
    seen: list = []

    def fit(self, X, y):
        _Spy.seen.append(float(X[:, 0].max()))
        return self

    def predict_proba(self, X):
        p = X[:, 1] / 4.0
        return np.c_[1 - p, p]


def test_walk_forward_never_sees_a_call_that_had_not_closed():
    rng = np.random.default_rng(3)
    pool = [_t(i, T0 - 200 * DAY + i * 6 * H, float(rng.normal())) for i in range(800)]
    test = [_t(1000 + i, T0 + i * 8 * H, float(rng.normal())) for i in range(300)]
    _Spy.seen = []
    wf = S.walk_forward(pool + test, test, "x", False, make=lambda kind: _Spy())
    assert wf["blocks"] >= 3 and wf["scored"] == len(test)
    starts = sorted({T0 + ((t["ts"] - T0) // S.BLOCK_MS) * S.BLOCK_MS for t in test})
    for mx, start in zip(_Spy.seen, starts):
        assert mx < start                                       # the newest closing time in the fit is before the block
    share = len(wf["kept"]) / len(test)
    assert 0.4 < share < 0.95 and all(k in {S.key(t) for t in test} for k in wf["kept"])
    # too little history: the block is left untouched (every call kept, nothing scored)
    few = S.walk_forward(pool[:50], test[:20], "x", False, make=lambda kind: _Spy())
    assert few["scored"] == 0 and len(few["kept"]) == 20


def test_judge_gives_exactly_the_registered_verdicts(monkeypatch):
    rng = np.random.default_rng(5)
    mk = lambda n, off, tf: [_t(off + i, T0 + i * 5 * H, float(rng.normal(0.05, 1.0)), tf=tf) for i in range(n)]   # noqa: E731
    live = mk(260, 0, "1h") + mk(200, 1000, "15m") + mk(120, 2000, "4h")
    extra = mk(90, 5000, "15m")
    variants = {"live": live, "b_short_15m": live + extra, "b_short_1h": live + mk(60, 6000, "1h"),
                "b_short_15m_1h": live + extra, "no_vp": live + mk(80, 7000, "4h")}
    tune = [_t(9000 + i, T0 - 300 * DAY + i * 8 * H, float(rng.normal())) for i in range(700)]
    RV.reset_count()
    RV.register("stage4", S.REGISTERED)
    out = S.judge(variants, tune, lambda trades: trades, make=lambda kind: _Spy())
    res = RV.finalize({"variants": out}, "stage4")
    found = RV._verdicts(res)
    assert len(found) == len(S.REGISTERED) == 15
    assert res["multiple_testing"]["variants_registered_before_outcomes"] and res["multiple_testing"]["n_variants"] >= 15
    assert all(v["promotable"] is False for _, v in found)
    assert out["b_short_15m"]["calls_added"]["n"] > 0 and "15m" in out["b_short_15m"]["calls_added_by_tf"]
    assert out["tf5"]["calls"] >= out["tf4"]["calls"] >= out["base"]["n"]
    # a missing library is reported, never a crash
    def boom(kind):
        raise ImportError(name="catboost")
    RV.reset_count()
    out2 = S.judge(variants, tune, lambda trades: trades, make=boom, meta={"catboost": ("catboost", False)})
    assert out2["catboost"]["all"]["verdict"] == "INCONCLUSIVE" and "not installed" in out2["catboost"]["all"]["reason"]
