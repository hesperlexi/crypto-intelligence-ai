"""Members' own Last Stand (2 Dec 2026): one reference book, each member's run a share of its positions. A member's run
must match what a real Last Stand with the same start would have made, to the cent."""
import pytest

from app.engine import futures as F
from app.services import analysis
from app.services import hesper as H
from app.services import mystand as M

from .test_hesper import NOW, STEP, _call, _put, _rt, quiet  # noqa: F401  (fixture)


@pytest.fixture
def real(monkeypatch):
    """Real fees and slippage; flat analysis (no reversals); the admin's Last Stand with its live settings."""
    monkeypatch.setattr(analysis, "analyze", lambda *a, **k: {"status": "OK", "decision": "HOLD"})
    monkeypatch.setattr(F, "DEFAULT_FUNDING_RATE", 0.0)
    monkeypatch.setattr(H.LastStand, "SLOTS", 5)
    monkeypatch.setattr(H.LastStand, "RISK_PCT", 15.0)


def _tick(rt, now, users=None):
    return M.tick(rt, None, now, users)


def test_member_run_equals_a_real_last_stand(real):
    rt = _rt()
    _put(rt, "BTC/USDT", NOW - 8 * STEP, [100.0] * 8)
    _tick(rt, NOW - STEP)                                   # the book exists, nothing open
    M.start_run(rt.db, "u1", 100, NOW - STEP)
    H.LastStand(rt).start_new(100, NOW - STEP)
    _call(rt.db, "a", stop=98.0, tps=(102.0, 103.5, 105.0))
    H.LastStand(rt).run(NOW)
    r = _tick(rt, NOW)
    assert r["runs"] == 1 and r["events"] == 1 and r["book_open"] == 1
    ls = rt.db.get_setting(H.LastStand.STATE_KEY)
    st = M.load(rt.db, "u1")
    lp, q = ls["positions"][0], st["positions"][0]
    assert q["qty"] == pytest.approx(lp["qty"], rel=1e-9) and q["margin"] == pytest.approx(lp["margin"], rel=1e-9)
    assert M.free_cash(st) == pytest.approx(ls["cash"], rel=1e-9)
    # TP1 (half closes), then the break-even stop
    _put(rt, "BTC/USDT", NOW, [(100, 102.2, 99.9, 102)])
    H.LastStand(rt).run(NOW + 2 * STEP)
    _tick(rt, NOW + 2 * STEP)
    ls, st = rt.db.get_setting(H.LastStand.STATE_KEY), M.load(rt.db, "u1")
    assert ls["positions"][0]["tp_hit"] == 1 and M.free_cash(st) == pytest.approx(ls["cash"], rel=1e-9)
    v = M.member_view(rt.db, "u1", rt.db.get_setting(M.CallBook.STATE_KEY), NOW)
    assert v["current"]["positions"][0]["tp_hit"] == 1
    assert v["current"]["positions"][0]["qty_open"] == pytest.approx(ls["positions"][0]["qty_open"], rel=1e-9)
    _put(rt, "BTC/USDT", NOW + STEP, [(102, 102.1, 99.0, 99.5)])
    H.LastStand(rt).run(NOW + 3 * STEP)
    _tick(rt, NOW + 3 * STEP)
    ls, st = rt.db.get_setting(H.LastStand.STATE_KEY), M.load(rt.db, "u1")
    assert not ls["positions"] and not st["positions"]
    t, lt = rt.db.one("SELECT * FROM member_stand_trades"), rt.db.one("SELECT * FROM laststand_trades")
    assert t["pnl"] == pytest.approx(lt["pnl"], rel=1e-9) and t["roi_pct"] == pytest.approx(lt["roi_pct"], rel=1e-9)
    assert t["exit_reason"] == lt["exit_reason"] and t["tp_hit"] == 1
    assert M.free_cash(st) == pytest.approx(ls["cash"], rel=1e-9) and t["balance_after"] == pytest.approx(ls["cash"], rel=1e-9)
    assert rt.db.one("SELECT trades, wins FROM member_stand_runs WHERE uid = 'u1'") == {"trades": 1, "wins": 1 if t["pnl"] > 0 else 0}


def test_start_rules_one_run_and_three_starts_a_day(quiet):
    rt = _rt()
    with pytest.raises(ValueError):
        M.start_run(rt.db, "u1", 1, NOW)
    with pytest.raises(ValueError):
        M.start_run(rt.db, "u1", 10_000_000, NOW)
    assert M.start_run(rt.db, "u1", 50, NOW)["run"] == 1
    with pytest.raises(ValueError, match="one run at a time"):
        M.start_run(rt.db, "u1", 50, NOW)
    for i in (2, 3):
        assert "stopped_run" in M.close_now(rt, "u1", None, NOW + i, stop=True)
        assert M.start_run(rt.db, "u1", 50, NOW + i)["run"] == i
    M.close_now(rt, "u1", None, NOW + 9, stop=True)
    with pytest.raises(ValueError, match="at most 3 starts"):
        M.start_run(rt.db, "u1", 50, NOW + 10)
    assert M.start_run(rt.db, "u1", 50, NOW + M.DAY)["run"] == 4          # a new UTC day
    assert M.start_run(rt.db, "u2", 50, NOW)["run"] == 1                  # another member is independent


def test_only_calls_after_the_start_one_per_coin_five_slots(quiet):
    rt = _rt()
    coins = ["BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA"]
    for c in coins:
        _put(rt, f"{c}/USDT", NOW - 8 * STEP, [100.0] * 8)
    _call(rt.db, "old", symbol="ADA/USDT")
    _tick(rt, NOW)                                          # the book takes ADA before the member starts
    M.start_run(rt.db, "u1", 100, NOW)
    for i, c in enumerate(coins[:6]):
        _call(rt.db, f"c{i}", symbol=f"{c}/USDT", created=NOW + STEP - 60_000, side=1 if i % 2 else -1,
              stop=98.0 if i % 2 else 102.0, tps=(102.0, 103.5, 105.0) if i % 2 else (98.0, 96.5, 95.0))
    r = _tick(rt, NOW + STEP)
    st = M.load(rt.db, "u1")
    assert r["book_open"] == 7 and len(st["positions"]) == M.SLOTS
    assert "ADA/USDT" not in {q["symbol"] for q in st["positions"]}
    assert len({q["symbol"] for q in st["positions"]}) == M.SLOTS
    assert M.free_cash(st) > 0 and sum(q["margin"] for q in st["positions"]) <= 100


def test_stop_run_closes_at_the_engine_price_and_book_is_untouched(quiet, monkeypatch):
    rt = _rt()
    _put(rt, "BTC/USDT", NOW - 8 * STEP, [100.0] * 8)
    M.start_run(rt.db, "u1", 100, NOW - STEP)
    _call(rt.db, "a", stop=98.0, tps=(102.0, 103.5, 105.0))
    _tick(rt, NOW)
    q = M.load(rt.db, "u1")["positions"][0]
    monkeypatch.setattr(M.CallBook, "_price", lambda self, s: 101.0)
    out = M.close_now(rt, "u1", None, NOW + STEP, stop=True)
    assert out["stopped_run"] == 1 and out["pnl"] == pytest.approx(q["qty"] * 1.0, abs=1e-6)
    assert out["final_balance"] == pytest.approx(100 + q["qty"], abs=0.01)
    st = M.load(rt.db, "u1")
    assert st["idle"] and st["last"]["result"] == "STOPPED"
    assert rt.db.one("SELECT exit_reason FROM member_stand_trades")["exit_reason"] == "closed by you"
    assert len(rt.db.get_setting(M.CallBook.STATE_KEY)["positions"]) == 1          # the book keeps following the call
    with pytest.raises(ValueError):
        M.close_now(rt, "u1", None, NOW + 2 * STEP, stop=True)


def test_liquidation_two_losses_rest_and_bust(quiet):
    rt = _rt()
    _put(rt, "BTC/USDT", NOW - 8 * STEP, [100.0] * 8)
    _put(rt, "ETH/USDT", NOW - 8 * STEP, [100.0] * 12)
    _put(rt, "SOL/USDT", NOW - 8 * STEP, [100.0] * 12)
    M.start_run(rt.db, "u1", 10, NOW - STEP)
    _call(rt.db, "liq", stop=99.5, tps=(100.5, 101.0, 101.5))
    _tick(rt, NOW)
    q = M.load(rt.db, "u1")["positions"][0]
    assert q["margin"] == pytest.approx(10 * 0.15 / 0.5 * 100 / q["lev"], rel=1e-6)   # the stop costs 15 % of the balance
    liq = rt.db.get_setting(M.CallBook.STATE_KEY)["positions"][0]["liq"]
    _put(rt, "BTC/USDT", NOW, [(liq - 1, liq - 0.5, liq - 2, liq - 1)])
    _call(rt.db, "e", symbol="ETH/USDT", stop=99.0, tps=(101.0, 102.0, 103.0), created=NOW + 2 * STEP - 60_000)
    r = _tick(rt, NOW + 2 * STEP)
    st = M.load(rt.db, "u1")
    # one liquidation loses only that trade's margin: the run goes on and takes the next call
    assert not st.get("idle") and st["liquidations"] == 1 and M.free_cash(st) < 10 - q["margin"] + 1e-9
    assert [x["symbol"] for x in st["positions"]] == ["ETH/USDT"] and r["events"] == 2
    _put(rt, "ETH/USDT", NOW + 4 * STEP, [(100, 100.1, 98.5, 98.8)])
    _call(rt.db, "s", symbol="SOL/USDT", stop=99.0, tps=(101.0, 102.0, 103.0), created=NOW + 6 * STEP - 60_000)
    _tick(rt, NOW + 6 * STEP)
    st = M.load(rt.db, "u1")
    assert not st["positions"] and st["pause_until"] > NOW + 6 * STEP + M.PAUSE_MS // 2      # 2 losses in a row: a 4 h rest
    assert len(rt.db.get_setting(M.CallBook.STATE_KEY)["positions"]) == 1                # the book took SOL, the member rests
    st["cash"] = 0.4
    M.save(rt.db, "u1", st, NOW)
    r = _tick(rt, NOW + 7 * STEP)
    st = M.load(rt.db, "u1")
    assert st["idle"] and st["last"]["result"] == "FAIL" and st["last"]["reason"] == "busted"
    assert rt.db.one("SELECT result, reason FROM member_stand_runs") == {"result": "FAIL", "reason": "busted"}
    msgs = M.push_messages([{"uid": "u1", "type": "run_end", "reason": "busted", "balance": 0.4, "run": 1}])
    assert msgs[0]["uid"] == "u1" and msgs[0]["url"] == "/laststand"


def test_view_board_and_job_checks(quiet):
    rt = _rt()
    _put(rt, "BTC/USDT", NOW - 8 * STEP, [100.0] * 8)
    with pytest.raises(PermissionError):
        M.job(rt, None, "stand_start", None, {"amount": 100}, None, False, NOW)
    with pytest.raises(PermissionError):
        M.job(rt, None, "stand_start", "u9", {"amount": 100}, {"status": "pending"}, True, NOW)
    assert M.job(rt, None, "stand_start", "u1", {"amount": 100}, {"status": "approved"}, True, NOW - STEP)["run"] == 1
    _call(rt.db, "a", stop=98.0, tps=(102.0, 103.5, 105.0))
    # an expired member's run takes nothing new
    M.start_run(rt.db, "u2", 100, NOW - STEP)
    _tick(rt, NOW, {"u1": {"status": "approved"}, "u2": {"status": "approved", "expires_at": NOW - 1}})
    assert len(M.load(rt.db, "u1")["positions"]) == 1 and not M.load(rt.db, "u2")["positions"]
    v = M.member_view(rt.db, "u1", rt.db.get_setting(M.CallBook.STATE_KEY), NOW)
    p = v["current"]["positions"][0]
    assert p["stop"] == 98.0 and p["targets"] == [102.0, 103.5, 105.0] and p["liq"] and v["rules"]["slots"] == 5
    assert "'uid'" not in str(v) and v["warning"]
    _put(rt, "BTC/USDT", NOW, [(100, 105.5, 99.9, 105.2)])
    _tick(rt, NOW + 2 * STEP)
    b = M.board(rt.db, {"u1": "sara_k"})
    assert b["rows"] == [{"username": "sara_k", "best_x": b["rows"][0]["best_x"], "runs": 1, "failed": 0, "running": True,
                          "trades": 1, "rank": 1}] and b["rows"][0]["best_x"] > 1
    assert M.board(rt.db, {})["rows"] == []                 # no username = never shown
    with pytest.raises(ValueError):
        M.job(rt, None, "stand_close", "u1", {}, {"status": "approved"}, True, NOW)
