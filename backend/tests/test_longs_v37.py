"""v3.7 long-side study rules: every rule keeps all shorts, unknown data never counts as favourable (research only)."""
from app import research_longs_v37 as L


def _t(side, **f):
    return {"side": side, "ts": 1, "r": 0.1, "f": {"btc": "range", "coin": "range", "btc_24h": 0.01, "tf": "1h", **f}}


def test_every_rule_keeps_all_shorts():
    shorts = [_t(-1, btc="unknown", coin="unknown", btc_24h=None), _t(-1, btc="trend_down_volatile")]
    for r in L.RULES:
        assert L.apply(r, shorts) == shorts


def test_long_conditions():
    assert L.keep_long("longs_btc_up", _t(1, btc="trend_up_volatile")["f"])
    assert not L.keep_long("longs_btc_up", _t(1, btc="range")["f"])
    assert L.keep_long("longs_btc_not_down", _t(1, btc="range")["f"])
    assert not L.keep_long("longs_btc_not_down", _t(1, btc="trend_down")["f"])
    assert L.keep_long("longs_both_up", _t(1, btc="trend_up", coin="trend_up")["f"])
    assert not L.keep_long("longs_both_up", _t(1, btc="trend_up", coin="range")["f"])
    assert not L.keep_long("longs_btc_24h_up", _t(1, btc_24h=-0.01)["f"])
    assert not L.keep_long("longs_calm", _t(1, btc="range_volatile")["f"])
    assert L.keep_long("longs_4h_only", _t(1, tf="4h")["f"]) and not L.keep_long("longs_4h_only", _t(1, tf="15m")["f"])
    assert L.apply("no_longs", [_t(1), _t(-1)]) == [_t(-1)]


def test_unknown_is_never_favourable():
    f = _t(1, btc="unknown", coin="unknown", btc_24h=None)["f"]
    for r in ("longs_btc_up", "longs_btc_not_down", "longs_coin_up", "longs_both_up", "longs_btc_24h_up", "longs_calm"):
        assert not L.keep_long(r, f)


def test_rules_are_registered_names():
    assert len(set(L.RULES)) == 8
