"""v3.6: the record's quality figures are computed by the engine on the whole record (deterministic, R-based)."""
from app import views


def _row(i, status, net, entry=100.0, stop=98.0, **k):
    return {"id": f"s{i}", "status": status, "return_pct": net, "entry": entry, "stop": stop, "created_at": i * 1000,
            "closed_at": i * 1000 + 3_600_000, **k}


def test_every_call_has_exactly_one_outcome_class_and_tp1_alone_is_not_a_full_win():
    rows = [_row(1, "TP3", 3.3), _row(2, "TP1", 0.85, tp1_hit=1), _row(3, "TP1", -0.05, tp1_hit=1),
            _row(4, "STOPPED", -2.15), _row(5, "EXPIRED", 0.4), _row(6, "EXPIRED", -0.6), _row(7, "TP2", 1.9)]
    q = views.record_quality(rows, {"open": 2, "waiting_entry": 1, "not_filled": 3, "void": 0})
    assert q["outcomes"] == {"full_win": 1, "partial_win": 2, "partial_flat": 1, "time_win": 1, "time_loss": 1, "stopped": 1}
    assert sum(q["outcomes"].values()) == q["closed"] == 7
    assert q["wins"] == 4 and q["losses"] == 3 and abs(q["win_rate"] - 4 / 7) < 1e-12        # the flat TP1 is a loss
    assert abs(q["tp1_rate"] - 4 / 7) < 1e-12 and abs(q["tp2_rate"] - 2 / 7) < 1e-12 and abs(q["tp3_rate"] - 1 / 7) < 1e-12
    assert q["unresolved"] == {"open": 2, "waiting_entry": 1, "not_filled": 3, "void": 0}
    assert q["verdict"] == "too_early" and q["sample_note"]


def test_r_figures_use_each_calls_own_risk_and_drawdown_follows_closing_order():
    rows = [_row(1, "STOPPED", -2.0), _row(2, "STOPPED", -1.0, stop=99.0), _row(3, "TP3", 4.0), _row(4, "STOPPED", -2.0)]
    q = views.record_quality(rows)
    assert abs(q["total_r"] - (-1 - 1 + 2 - 1)) < 1e-9 and abs(q["expectancy_r"] + 0.25) < 1e-9
    assert abs(q["max_drawdown_r"] - 2.0) < 1e-9 and abs(q["max_drawdown_pct"] - 3.0) < 1e-9
    assert abs(q["profit_factor"] - 4.0 / 5.0) < 1e-9 and abs(q["payoff_ratio"] - 4.0 / (5.0 / 3)) < 1e-9
    assert q["streak"]["best_loss"] == 2 and abs(q["avg_hold_h"] - 1.0) < 1e-9


def test_verdict_needs_a_sample_and_an_interval():
    pos = [_row(i, "TP1", 1.0 + (i % 3) * 0.1, tp1_hit=1) for i in range(40)]
    assert views.record_quality(pos)["verdict"] == "positive"
    mixed = [_row(i, "TP1" if i % 2 else "STOPPED", 2.0 if i % 2 else -2.0) for i in range(40)]
    assert views.record_quality(mixed)["verdict"] == "not_proven"
    assert views.record_quality([])["closed"] == 0
