"""Live monitor (weekly check-up): read-only snapshot, record calls + held-back calls + bots, source untouched."""
import json

from app import live_monitor as LM
from app.db import Database

H = 3_600_000
NOW = 1_796_000_000_000


def _sig(db, table, i, tf, side, status, ret, flag=None, at=NOW - 2 * H):
    cols = "id, created_at, symbol, timeframe, bar_ts, signal, decision, price, side, entry, stop, status, closed_at, return_pct, payload"
    vals = [f"{table}{i}", at, f"C{i}/USDT", tf, at + i, "x", "x", 100.0, side, 100.0, 98.0, status,
            None if status == "OPEN" else at + H, ret, json.dumps({"grade": "A"})]
    if flag:
        cols += ", reject_flag, reject_reason"
        vals += [flag, flag]
    db.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(vals))})", vals)


def test_live_monitor_counts_record_held_back_and_bots(tmp_path):
    src = tmp_path / "s.db"
    db = Database(f"sqlite:///{src}")
    db.set_setting("record_since", NOW - 10 * 24 * H)
    _sig(db, "signals", 1, "15m", -1, "TP1", 3.0)
    _sig(db, "signals", 2, "15m", 1, "OPEN", None)
    _sig(db, "signals", 3, "4h", -1, "STOPPED", -2.0)
    _sig(db, "signals", 4, "4h", -1, "TP1", 2.0, at=NOW - 30 * 24 * H)       # before the record start: not counted
    _sig(db, "rejected_signals", 5, "15m", 1, "TP2", 4.0, flag="GRADE A ONLY")
    db.execute("INSERT INTO bot_trades (id, bot_id, symbol, side, opened_at, closed_at, entry, exit, qty, pnl, fees, "
               "return_pct, r_multiple, exit_reason) VALUES ('b1', 'futures-signal-ab-15m', 'C1/USDT', -1, ?, ?, 1, 1, 1, "
               "12.5, 0.1, 1, 0.8, 'tp')", (NOW - 3 * H, NOW - H))
    before = src.read_bytes()
    out = LM.run(Database(LM._copy(f"sqlite:///{src}")), now=NOW)
    assert src.read_bytes() == before
    tf = out["since_record_start"]["by_tf"]
    assert tf["15m"]["published"]["calls"] == 2 and tf["15m"]["published"]["open"] == 1
    assert tf["15m"]["published"]["long"] == 1 and tf["15m"]["published"]["n"] == 1
    assert tf["4h"]["published"]["calls"] == 1 and tf["4h"]["published"]["win_rate"] == 0.0
    assert tf["15m"]["held_back_by_filter"]["GRADE A ONLY"]["held_back"] == 1
    assert out["bots_last_7_days"]["futures-signal-ab-15m"] == {"trades": 1, "won": 1, "pnl": 12.5, "avg_r": 0.8}
    assert "Monitoring only" in out["note"]
