"""Owner, 4 Dec 2026: the 15M SUI short lost in the restart is put back from the Telegram post, replayed on candles."""
import pytest

from app.services import hesper as H
from app.services import owner_removals as R
from app.services.bots import BotEngine

from .test_hesper import STEP, _put, _rt


def test_levels_match_the_post():
    lv = R.sui_levels()
    r = lv["stop"] - lv["entry"]
    assert lv["entry"] - lv["tp1"] == pytest.approx(r, rel=1e-3)
    assert 1.25 <= (lv["entry"] - lv["tp2"]) / r <= 2.0               # TP2 inside the target rule


def test_restore_replays_the_call_and_books_it(monkeypatch):
    rt = _rt()
    start = R.SUI_FROM - 4 * STEP
    lv = R.sui_levels()
    e = R.SUI_ENTRY
    # flat at 0.6470, then a bar closing at the entry, then the drop through TP1 and TP2, then back to TP1
    cs = [(0.6470, 0.6475, 0.6465, 0.6470)] * 6 + [(0.6468, 0.6470, 0.6452, e)] + \
         [(e, e + 0.0005, lv["tp1"] - 0.0002, 0.6380), (0.6380, 0.6385, 0.6340, 0.6350), (0.6350, 0.6390, 0.6348, 0.6385)] + \
         [(0.6385, 0.6390, 0.6380, 0.6385)] * 6
    _put(rt, "SUI/USDT", start, cs)
    H.Hesper(rt).start(start)
    out = R.restore_sui_4dec(rt)
    assert out.get("signal"), out
    row = rt.db.one("SELECT * FROM signals WHERE id = ?", (out["signal"],))
    assert row["status"] in ("TP2", "TP3") and out["net_pct"] > 0
    ch = {c["who"]: c for c in out["challenges"]}
    assert "hesper" in ch and ch["hesper"]["pnl"] > 0
    st = rt.db.get_setting(H.Hesper.STATE_KEY)
    assert st["wins"] == 1
    assert R.restore_sui_4dec(rt)["skipped"]                          # never twice
