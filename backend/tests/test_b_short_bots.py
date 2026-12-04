"""Stage 4 follow-up (owner, 2 Dec 2026, option 3): grade-B shorts run on labelled test bots only - never public, never
in the record. The bots see ONLY the held-back test call; the offer needs every later public check to pass."""
import inspect

from app import worker
from app.db import Database
from app.services import analysis, bots
from app.services.runtime import Runtime
from app.sinks import LocalSink


class _P:
    name = "test"


def _rt():
    return Runtime(Database("sqlite:///:memory:"), _P())


def test_flag_listed_config_kept_and_policy_leaves_grade_b():
    assert "test_b_short_v32" in worker.MIGRATION_FLAGS and "test" in analysis.PRIVATE_FIELDS
    for b in bots.TEST_B_SHORT_BOTS:
        c = bots.clean_config(dict(b))
        assert c["grades"] == "B" and c["test_only"] is True and c["demo_only"] is True and c["market"] == "futures"
        assert worker._policy_bot(dict(b))["grades"] == "B"          # the grade-A policy does not rewrite a test bot
        assert not worker._off_bot(b)
    assert [b["timeframe"] for b in bots.TEST_B_SHORT_BOTS] == ["1h", "15m"]


def test_bot_sees_only_the_test_call():
    cfg = bots.TEST_B_SHORT_BOTS[0]
    public_a = {"decision": "SELL", "grade": "A", "test": None, "demo": None}
    assert bots.demo_view(public_a, cfg)["decision"] == "NO TRADE"                       # never a public call
    assert bots.demo_view({"decision": "NO TRADE", "grade": None, "demo": {"decision": "BUY", "grade": "A"}}, cfg)["decision"] == "NO TRADE"
    held = {"decision": "NO TRADE", "grade": None, "test": {"decision": "SELL", "grade": "B", "kind": "b_short"}}
    v = bots.demo_view(held, cfg)
    assert v["decision"] == "SELL" and v["grade"] == "B"
    # other bots never see it: a signal bot keeps the public decision, a demo bot its own demo call
    assert bots.demo_view(held, {"grades": "A"})["decision"] == "NO TRADE"
    assert bots.demo_view(held, {"demo_only": True})["decision"] == "NO TRADE"
    assert "test" not in analysis.public_view(held)                                       # members never receive it


def test_offer_needs_every_later_check(monkeypatch):
    rt = _rt()
    monkeypatch.setattr(analysis, "_risk_shadow", lambda *a, **k: {"would_block": False})
    monkeypatch.setattr(analysis, "entry_guards", lambda rt, s, tf, d, g, why, flags, rc: (d, g, why))
    ok = lambda **k: analysis.test_offer(rt, "SOL/USDT", "15m", **{"held": "SELL", "stale": False, "news_risk": None,   # noqa: E731
                                                                   "news_down": None, "safety_state": {"paused": False}, **k})
    assert ok() == {"decision": "SELL", "grade": "B", "kind": "b_short"}
    assert ok(held=None) is None and ok(stale=True) is None and ok(news_risk={"title": "CPI"}) is None
    assert ok(news_down="calendar unavailable") is None
    assert ok(safety_state={"paused": True}) is None and ok(safety_state={"paused": False, "error": "x"}) is None
    # an entry guard says no (sweep / BTC shock / capital protection)
    monkeypatch.setattr(analysis, "entry_guards", lambda rt, s, tf, d, g, why, flags, rc: ("NO TRADE", None, "blocked"))
    assert ok() is None
    monkeypatch.setattr(analysis, "entry_guards", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert ok() is None                                                                    # an error is never an offer
    # one call per coin on 15m: a running long stands in the way, a running short does not
    monkeypatch.setattr(analysis, "entry_guards", lambda rt, s, tf, d, g, why, flags, rc: (d, g, why))
    rt.db.execute("INSERT INTO signals (id, created_at, symbol, timeframe, bar_ts, signal, decision, price, side, status) "
                  "VALUES ('s1', 1, 'SOL/USDT', '15m', 0, 'BUY', 'BUY', 100, 1, 'OPEN')")
    assert ok() is None
    rt.db.execute("UPDATE signals SET side = -1")
    assert ok() is not None


def test_public_decision_is_untouched_by_the_test_path():
    src = inspect.getsource(analysis.analyze)
    gate = src[src.index("test_b = None"):src.index("# one call at a time on quick timeframes")]
    assert 'decision, grade = "NO TRADE", None' in gate and 'flags.append("GRADE A ONLY")' in gate
    assert "TEST_B_SHORT_TFS" in gate and 'decision == "SELL" and grade == "B"' in gate   # shorts only, grade B only
    assert analysis.TEST_B_SHORT_TFS and set(analysis.TEST_B_SHORT_TFS) <= set(analysis.A_ONLY_TFS)


def test_added_once(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_BOT_B_SHORT", "1")
    rt = _rt()
    sink = LocalSink(tmp_path)
    base = {"id": "futures-signal-ab-1h", "mode": "decision", "timeframe": "1h", "grades": "A", "market": "futures", "leverage": 20.0}
    sink.set("config/bots", {"bots": [base]})
    for f in worker.MIGRATION_FLAGS:
        rt.db.set_setting(f, f != "test_b_short_v32")
    worker.sync_config(rt, sink)
    ids = [b["id"] for b in sink.get("config/bots")["bots"]]
    assert ids.count("futures-test-bshort-1h") == 1 and ids.count("futures-test-bshort-15m") == 1
    sink.set("config/bots", {"bots": [base]})          # removed by the admin -> stays removed
    worker.sync_config(rt, sink)
    assert not [b for b in sink.get("config/bots")["bots"] if "bshort" in b["id"]]
