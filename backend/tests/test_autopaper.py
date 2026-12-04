"""Signals are placed automatically in members' paper futures accounts, once per signal, with their settings."""
from app.services import autopaper
from app.sinks import LocalSink


def row(sym="BTC/USDT", side=1, price=100.0, zone=(99.0, 101.0), grade="A"):
    return {"symbol": sym, "side": side, "price": price, "grade": grade,
            "plan": {"valid": True, "entry": 100.0, "entry_zone": list(zone), "stop": 96.0 if side > 0 else 104.0,
                     "targets": [{"price": 104.0 if side > 0 else 96.0}, {"price": 108.0 if side > 0 else 92.0}, {"price": 112.0 if side > 0 else 88.0}],
                     "suggested_leverage": 5},
            "call": {"status": "OPEN", "fill_status": "FILLED", "side": "LONG" if side > 0 else "SHORT"}}


def test_auto_paper_opens_once_respects_settings_and_balance(tmp_path):
    sink = LocalSink(tmp_path)
    now = 1_793_000_000_000
    sink.set("users/m1", {"status": "approved", "expires_at": now + 86_400_000})
    sink.set("users/gone", {"status": "approved", "expires_at": now - 1})
    sink.set("auto_paper/m1", {"enabled": True, "margin": 250, "leverage": "signal", "timeframes": ["1h"], "grades": "AB", "take": "tp2"})
    sink.set("auto_paper/gone", {"enabled": True})
    sink.set("auto_paper/off", {"enabled": False})
    rows = {"1h": [row(), row("ETH/USDT", -1, price=103.0, zone=(99, 101), grade="B")], "4h": [row("SOL/USDT")]}
    r = autopaper.run(sink, rows, now)
    assert r["members"] == 1 and r["opened"] == 1 and r["orders"] == 1
    acc = sink.get("paper/m1_futures")
    pos = acc["positions"]["BTCUSDT"]
    assert pos["auto"] and pos["margin"] == 300 and pos["leverage"] == 5          # grade A: 1.2x the chosen $250 and pos["stop"] == 96 and pos["take"] == 108
    assert pos["signal"]["timeframe"] == "1h" and pos["signal"]["grade"] == "A" and pos["signal"]["side"] == "LONG"
    od = next(iter(acc["orders"].values()))
    assert od["signal"]["symbol"] == "ETH/USDT" and od["signal"]["side"] == "SHORT"
    assert od["symbol"] == "ETH/USDT" and od["price"] == 100.0 and od["side"] == -1      # outside the zone: limit at the ideal entry
    assert abs(acc["wallet"] - (autopaper.START_BALANCE - pos["margin"] - pos["fees"] - od["reserve"])) < 1e-6
    assert sink.get("paper/gone_futures") is None and sink.get("paper/off_futures") is None
    assert len([1 for _ in sink.list("paper_futures_trades")]) == 1
    # next run: the same signals are not entered again
    r2 = autopaper.run(sink, rows, now + 900_000)
    assert r2["opened"] == 0 and r2["orders"] == 0
    st = sink.get("auto_paper_state/m1")
    assert len(st["log"]) == 2 and st["log"][0]["action"] in ("opened", "limit order")


def test_leverage_is_capped_so_liquidation_never_comes_before_the_stop(tmp_path):
    s = autopaper.settings_of({"leverage": 50, "margin": 100})
    acc, res = autopaper.place(None, {**row(), "timeframe": "1h"}, s, 1)
    p = acc["positions"]["BTCUSDT"]
    assert p["leverage"] < 50 and p["liq"] < p["stop"]
    poor = autopaper.new_account(1, balance=10)
    _, res = autopaper.place(poor, {**row(), "timeframe": "1h"}, autopaper.settings_of({"margin": 100}), 1)
    assert res["action"] == "skipped" and ("balance" in res["reason"] or "exposure" in res["reason"])


def test_reversal_closes_the_auto_trade_and_opens_the_other_way(tmp_path):
    sink = LocalSink(tmp_path)
    now = 1_793_000_000_000
    sink.set("users/m1", {"status": "approved", "expires_at": now + 86_400_000})
    sink.set("auto_paper/m1", {"enabled": True, "margin": 100, "timeframes": ["1h"]})
    autopaper.run(sink, {"1h": [row()]}, now)
    flip = row(side=-1, price=101.0, zone=(100.5, 101.5))
    flip["plan"].update({"entry": 101.0, "stop": 104.0, "targets": [{"price": 98.0}, {"price": 95.0}, {"price": 92.0}]})
    r = autopaper.run(sink, {"1h": [flip]}, now + 3_600_000)
    acc = sink.get("paper/m1_futures")
    assert r["reversed"] == 1 and r["opened"] == 1
    assert list(acc["positions"].values())[0]["side"] == -1 and acc["totals"]["count"] == 1 and acc["totals"]["wins"] == 1
    closes = [d for _, d in sink.list("paper_futures_trades") if d.get("type") == "CLOSE"]
    assert len(closes) == 1 and closes[0]["reason"] == "signal reversed" and closes[0]["realized_pnl"] > 0


def test_manual_positions_are_never_closed_by_a_reversal(tmp_path):
    acc = autopaper.new_account(1)
    acc["positions"] = {"BTCUSDT": {"key": "BTCUSDT", "symbol": "BTC/USDT", "side": 1, "qty": 1, "entry": 100, "margin": 20,
                                    "leverage": 5, "fees": 0}}
    flip = {**row(side=-1), "timeframe": "1h"}
    new, res = autopaper.place(acc, flip, autopaper.settings_of({}), 2)
    assert new is None and res["action"] == "skipped" and "reversed" not in res


def test_same_direction_cap_and_strength_sizing(tmp_path):
    from app.services.bots import size_multiplier

    assert size_multiplier("A") == 1.2 and size_multiplier("B") == 0.8 and size_multiplier(None) == 1.0
    assert size_multiplier("A", 0.70, 0.50) == 1.5 and size_multiplier("B", 0.40, 0.50) == 0.8      # capped, never below
    acc = autopaper.new_account(1)
    s = autopaper.settings_of({"max_same_side": 2, "margin": 100})
    for sym in ("BTC/USDT", "ETH/USDT", "SOL/USDT"):
        new, res = autopaper.place(acc, {**row(sym, grade="B"), "timeframe": "1h"}, s, 1)
        acc = new or acc
    assert len(acc["positions"]) == 2 and "same-direction" in res["reason"]
    assert all(abs(p["margin"] - 80) < 1e-9 for p in acc["positions"].values())                   # grade B: 0.8x
    new, res = autopaper.place(acc, {**row("XRP/USDT", side=-1), "timeframe": "1h"}, s, 1)
    assert res["action"] == "opened"                                                               # the other side is fine


def test_auto_trade_waits_until_the_record_entry_is_reached(tmp_path):
    # v3.7 (owner, 3 Dec 2026): a call still "waiting for entry" is never auto-traded; it is taken once it fills
    sink = LocalSink(tmp_path)
    now = 1_793_000_000_000
    sink.set("auto_paper/u1", {"enabled": True, "timeframes": ["1h"]})
    users = {"u1": {"status": "approved", "expires_at": now + 86_400_000}}
    waiting = row()
    waiting["call"]["fill_status"] = "PENDING"
    assert autopaper.run(sink, {"1h": [waiting]}, now, users=users)["opened"] == 0
    assert autopaper.run(sink, {"1h": [{**row(), "call": None}]}, now, users=users)["opened"] == 0
    assert autopaper.run(sink, {"1h": [row()]}, now + 60_000, users=users)["opened"] == 1
