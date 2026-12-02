"""Stage 2 (2 Dec 2026): monthly records - Dubai calendar months, closed calls only, after fees; a finished month is
frozen once and never recalculated; per-day buckets add up to the same totals."""
import json
from datetime import datetime, timedelta, timezone

from app import views
from app.db import Database
from app.services import monthly_records as M
from app.services.runtime import Runtime

DUBAI = timezone(timedelta(hours=4))


def ms(y, mo, d, h=12):
    return int(datetime(y, mo, d, h, tzinfo=DUBAI).timestamp() * 1000)


def _rt():
    class _P:
        name = "test"
    rt = Runtime(Database("sqlite:///:memory:"), _P())
    rt.db.set_setting("record_since", ms(2026, 11, 24, 0))
    return rt


def _sig(rt, i, closed, net, tf="1h", side=-1, status=None, lev=5, opened=None):
    opened = opened or closed - 3 * 3_600_000
    rt.db.execute("INSERT INTO signals (id, symbol, timeframe, side, decision, entry, stop, tp1, tp2, tp3, status, "
                  "created_at, closed_at, return_pct, return_net_pct, cost_pct, funding_pct, payload, bar_ts, signal, price, "
                  "tp1_hit, tp2_hit, tp3_hit, stop_hit) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,0)",
                  (i, "BTC/USDT", tf, side, "SELL", 100, 101, 99, 98, 97, status or ("STOPPED" if net is not None and net < 0 else "TP1"),
                   opened, closed, None if net is None else net + 0.15, net, 0.15, 0.0, json.dumps({"grade": "A", "leverage": lev}),
                   opened, "SELL", 100))


def _seed(rt):
    _sig(rt, "a", ms(2026, 11, 25), 1.0)
    _sig(rt, "b", ms(2026, 11, 26), -2.0, tf="15m")
    _sig(rt, "c", ms(2026, 11, 30, 23), 0.5, side=1)          # last hour of November, Dubai
    _sig(rt, "d", ms(2026, 12, 1, 0), 2.0)                    # first hour of December, Dubai
    _sig(rt, "old", ms(2026, 11, 20), 9.0, opened=ms(2026, 11, 19))   # before the record start: never counted
    _sig(rt, "open", None, None, status="OPEN", opened=ms(2026, 12, 1))


def test_month_figures_and_dubai_boundaries():
    rt = _rt()
    _seed(rt)
    out = M.months(rt, now=ms(2026, 12, 2))
    assert [m["month"] for m in out] == ["2026-12", "2026-11"]
    dec, nov = out
    assert nov["closed"] == 3 and nov["wins"] == 2 and nov["losses"] == 1
    assert nov["total_net_pct"] == -0.5 and nov["win_rate"] == round(2 / 3, 4)
    assert nov["best"]["net_pct"] == 1.0 and nov["worst"]["net_pct"] == -2.0
    assert nov["avg_roi_pct"] == round((5.0 - 10.0 + 2.5) / 3, 2)          # result x leverage = profit / margin
    assert nov["max_drawdown_pct"] == 2.0                                 # +1.0 -> -1.0
    assert nov["fees_total_pct"] == 0.45 and nov["total_gross_pct"] == -0.05
    assert nov["by_timeframe"]["15m"]["closed"] == 1 and nov["by_side"]["LONG"]["closed"] == 1
    assert nov["avg_hours"] == 3.0 and nov["partial_start"] is True
    assert nov["frozen"] is True and nov["method"] == M.METHOD
    assert dec["closed"] == 1 and dec["frozen"] is False and dec["in_progress"] is True
    assert nov["daily"][-1] == {"day": "2026-11-30", "cum": -0.5}


def test_finished_month_never_changes():
    rt = _rt()
    _seed(rt)
    first = M.months(rt, now=ms(2026, 12, 2))[1]
    # a later change: a November row is edited, a new one appears, even the record start moves
    rt.db.execute("UPDATE signals SET return_net_pct = 50 WHERE id = 'a'")
    _sig(rt, "late", ms(2026, 11, 27), -9.0)
    rt.db.set_setting("record_since", ms(2026, 11, 29, 0))
    again = [m for m in M.months(rt, now=ms(2026, 12, 20)) if m["month"] == "2026-11"][0]
    assert again == first
    # ...while the running month is always fresh
    _sig(rt, "e", ms(2026, 12, 5), -1.0)
    assert M.months(rt, now=ms(2026, 12, 20))[0]["closed"] == 2


def test_not_frozen_inside_the_grace_period():
    rt = _rt()
    _seed(rt)
    nov = [m for m in M.months(rt, now=ms(2026, 12, 1, 3)) if m["month"] == "2026-11"][0]
    assert nov["frozen"] is False and not rt.db.get_setting(M.SETTING, None)
    nov = [m for m in M.months(rt, now=ms(2026, 12, 1, 7)) if m["month"] == "2026-11"][0]
    assert nov["frozen"] is True and "2026-11" in rt.db.get_setting(M.SETTING, {})


def test_days_add_up_to_the_record():
    rt = _rt()
    _seed(rt)
    ds = M.days(rt)
    assert [d["d"] for d in ds] == ["2026-11-25", "2026-11-26", "2026-11-30", "2026-12-01"]
    assert sum(d["n"] for d in ds) == 4 and round(sum(d["net"] for d in ds), 3) == 1.5
    assert ds[1]["o"] == {"STOPPED": 1} and ds[1]["worst"]["return_pct"] == -2.0


def test_views_carry_it_and_nothing_private():
    rt = _rt()
    _seed(rt)
    tr = views.track_record(rt)
    assert tr["monthly"]["months"] and tr["live"]["days"]
    pub = views.public_record(tr)
    text = json.dumps(pub["monthly"])
    for banned in ('"id"', '"entry"', '"stop"', '"tp1"', '"grade"', '"uid"'):
        assert banned not in text
    assert "saved once" in pub["monthly"]["method"]
