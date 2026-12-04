"""Owner, 3 Dec 2026: the challenges' SOL entry taken while the record call still waited for its entry is removed from
every challenge (Hesper, Last Stand, the members' book and member runs); balances set back as if never taken."""
import pytest

from app.services import hesper as H
from app.services import mystand as M
from app.services import owner_removals as R

from .test_hesper import NOW, STEP, _call, _put, _rt
from .test_mystand import real  # noqa: F401  (fixture)


def test_unfilled_sol_entry_removed_everywhere(real, monkeypatch):
    monkeypatch.setattr(R, "SOL_FROM_MS", 0)
    rt = _rt()
    _put(rt, "SOL/USDT", NOW - 8 * STEP, [100.0] * 8)
    M.tick(rt, None, NOW - STEP, None)
    M.start_run(rt.db, "u1", 100, NOW - STEP)
    H.LastStand(rt).start_new(100, NOW - STEP)
    H.Hesper(rt).start(NOW - STEP)
    before = {c: rt.db.get_setting(c.STATE_KEY)["cash"] for c in (H.Hesper, H.LastStand)}
    # as the old bug did: entered while the record had the call (then put back to "waiting for entry")
    _call(rt.db, "sol", symbol="SOL/USDT", side=-1, entry=100.0, stop=102.0, tps=(98.0, 97.0, 96.0))
    H.Hesper(rt).run(NOW)
    H.LastStand(rt).run(NOW)
    M.tick(rt, None, NOW, None)
    assert M.load(rt.db, "u1")["positions"]
    rt.db.execute("UPDATE signals SET fill_status = 'PENDING' WHERE id = 'sol'")
    out = R.remove_unfilled_sol_3dec(rt)
    assert len(out["open"]) == 3 and out["members"] == [{"open": True}]
    for c in (H.Hesper, H.LastStand):
        st = rt.db.get_setting(c.STATE_KEY)
        assert not st["positions"] and st["cash"] == pytest.approx(before[c], rel=1e-9) and "sol" not in st["taken"]
    st = M.load(rt.db, "u1")
    assert not st["positions"] and M.free_cash(st) == pytest.approx(100.0, rel=1e-9)
    assert rt.db.one("SELECT COUNT(*) AS n FROM removed_challenge_trades")["n"] == 4
    assert rt.db.one("SELECT fill_status FROM signals WHERE id = 'sol'")["fill_status"] == "PENDING"   # the call stays


def test_every_round_check_removes_unfilled_positions_and_keeps_filled_ones(real):
    rt = _rt()
    _put(rt, "SOL/USDT", NOW - 8 * STEP, [100.0] * 8)
    _put(rt, "ETH/USDT", NOW - 8 * STEP, [100.0] * 8)
    M.tick(rt, None, NOW - STEP, None)
    M.start_run(rt.db, "u1", 100, NOW - STEP)
    H.LastStand(rt).start_new(100, NOW - STEP)
    H.Hesper(rt).start(NOW - STEP)
    before = {c: rt.db.get_setting(c.STATE_KEY)["cash"] for c in (H.Hesper, H.LastStand)}
    _call(rt.db, "sol", symbol="SOL/USDT", side=-1, entry=100.0, stop=102.0, tps=(98.0, 97.0, 96.0))
    H.Hesper(rt).run(NOW)
    H.LastStand(rt).run(NOW)
    M.tick(rt, None, NOW, None)
    rt.db.execute("UPDATE signals SET fill_status = 'PENDING' WHERE id = 'sol'")    # a leftover from before the fix
    out = R.heal_unfilled(rt)
    assert len(out["open"]) == 3 and out["members"] == [{"open": True}]
    for c in (H.Hesper, H.LastStand):
        st = rt.db.get_setting(c.STATE_KEY)
        assert not st["positions"] and st["cash"] == pytest.approx(before[c], rel=1e-9)
    assert M.free_cash(M.load(rt.db, "u1")) == pytest.approx(100.0, rel=1e-9)
    assert R.heal_unfilled(rt) == {"open": [], "closed": [], "members": []}              # idempotent
    # a position on a FILLED call is never touched
    _call(rt.db, "eth", symbol="ETH/USDT", side=-1, entry=100.0, stop=102.0, tps=(98.0, 97.0, 96.0))
    H.Hesper(rt).run(NOW + STEP)
    assert rt.db.get_setting(H.Hesper.STATE_KEY)["positions"]
    assert R.heal_unfilled(rt)["open"] == []
    assert rt.db.get_setting(H.Hesper.STATE_KEY)["positions"]
