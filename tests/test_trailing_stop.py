"""Tests for the opt-in live trailing stop."""

import pytest

from futures_bot.engine import TradingEngine
from futures_bot.exchange import BinanceAPIError
from futures_bot.state import StateStore
from tests.test_engine import make_config, make_engine, cross_candles, FakeClient


def _enable_trail(cfg):
    cfg.trail_stop_enabled = True
    cfg.trail_trigger_r = 0.3
    cfg.trail_atr_mult = 1.0


def _open_long(tmp_path):
    candles = cross_candles("LONG")
    mark = candles[-2].close
    fake = FakeClient(candles, mark=mark, balance=1000.0)
    engine, handler, store = make_engine(tmp_path, fake)
    engine._step()
    return engine, fake, store, mark


def test_trail_moves_stop_only_in_favorable_direction(tmp_path):
    engine, fake, store, mark = _open_long(tmp_path)
    _enable_trail(engine.cfg)
    trade = engine.state.open_trades["BTCUSDT"]
    entry = float(trade["entry_price"])
    old_stop = float(trade["stop_price"])
    sd = float(trade["stop_distance"])
    trade["atr"] = sd / 1.5
    trade["trail_best_price"] = entry

    # Move price one full stop distance in favor.
    fake.mark = entry + sd
    before = len([o for o in fake.orders if o["kind"] == "STOP"])
    engine._trail_open_positions()
    after_orders = [o for o in fake.orders if o["kind"] == "STOP"]
    assert len(after_orders) == before + 1
    new_stop = float(after_orders[-1]["stopPrice"])
    assert new_stop > old_stop

    # A lower mark must not move the stop again.
    fake.mark = entry + 0.5 * sd
    engine._trail_open_positions()
    stops_now = [o for o in fake.orders if o["kind"] == "STOP"]
    assert len(stops_now) == len(after_orders)
    assert float(stops_now[-1]["stopPrice"]) == new_stop


def test_trail_never_widens_stop(tmp_path):
    engine, fake, store, mark = _open_long(tmp_path)
    _enable_trail(engine.cfg)
    trade = engine.state.open_trades["BTCUSDT"]
    entry = float(trade["entry_price"])
    old_stop = float(trade["stop_price"])
    sd = float(trade["stop_distance"])
    trade["atr"] = sd / 1.5
    trade["trail_best_price"] = entry

    # Price has not moved enough to trigger.
    fake.mark = entry + 0.1 * sd
    before = len([o for o in fake.orders if o["kind"] == "STOP"])
    engine._trail_open_positions()
    after = len([o for o in fake.orders if o["kind"] == "STOP"])
    assert after == before
    assert float(trade["stop_price"]) == old_stop


def test_trail_replacement_failure_keeps_a_stop(tmp_path):
    engine, fake, store, mark = _open_long(tmp_path)
    _enable_trail(engine.cfg)
    trade = engine.state.open_trades["BTCUSDT"]
    entry = float(trade["entry_price"])
    sd = float(trade["stop_distance"])
    trade["atr"] = sd / 1.5
    trade["trail_best_price"] = entry
    fake.mark = entry + sd

    original_place = fake.place_stop_market
    calls = {"n": 0}

    def flaky(symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        calls["n"] += 1
        if calls["n"] == 1:
            raise BinanceAPIError("simulated failure", -2021, 400)
        return original_place(symbol, side, stop_price, new_client_order_id, working_type=working_type)

    fake.place_stop_market = flaky

    engine._trail_open_positions()

    stops = [o for o in fake.protective if o["type"] == "STOP_MARKET"]
    assert len(stops) >= 1


def test_trail_restart_recovery_uses_stored_high_water_mark(tmp_path):
    candles = cross_candles("LONG")
    mark = candles[-2].close
    fake = FakeClient(candles, mark=mark, balance=1000.0)
    cfg = make_config(tmp_path)
    _enable_trail(cfg)
    store = StateStore(cfg.state_file)
    # Simulate a stored open trade from a previous run.
    sd = 10.0
    entry = 100.0
    old_stop = 90.0
    fake.position = 0.01
    fake.protective = [
        {"type": "STOP_MARKET", "newClientOrderId": "old-sl", "side": "SELL", "stopPrice": str(old_stop),
         "closePosition": "true", "orderId": 200},
        {"type": "TAKE_PROFIT_MARKET", "newClientOrderId": "old-tp", "side": "SELL", "stopPrice": "120.0",
         "closePosition": "true", "orderId": 201},
    ]
    state = store.load()
    state.open_trades["BTCUSDT"] = {
        "direction": "LONG",
        "qty": 0.01,
        "entry_price": entry,
        "stop_price": old_stop,
        "take_price": 120.0,
        "leverage": 3,
        "entry_time_ms": 1,
        "sl_order_id": 200,
        "tp_order_id": 201,
        "entry_fee_rate": 0.0005,
        "take_fee_rate": 0.0005,
        "stop_fee_rate": 0.0005,
        "risk_at_stop_usdt": 1.0,
        "atr": sd / 1.5,
        "stop_distance": sd,
        "trail_best_price": entry + sd,  # high-water mark from previous run
    }
    store.save(state)

    logger, handler = __import__("tests.test_engine", fromlist=["make_logger"]).make_logger()
    engine = TradingEngine(cfg, fake, store, logger)
    engine.startup()
    fake.mark = entry + 0.5 * sd
    engine._trail_open_positions()

    stops = [o for o in fake.orders if o["kind"] == "STOP"]
    assert len(stops) >= 1
    assert float(stops[-1]["stopPrice"]) > old_stop


def test_trail_disabled_by_default_does_not_touch_orders(tmp_path):
    engine, fake, store, mark = _open_long(tmp_path)
    # default disabled
    assert engine.cfg.trail_stop_enabled is False
    trade = engine.state.open_trades["BTCUSDT"]
    sd = float(trade["stop_distance"])
    trade["trail_best_price"] = float(trade["entry_price"]) + sd
    fake.mark = float(trade["entry_price"]) + sd
    before = len(fake.orders)
    engine._trail_open_positions()
    assert len(fake.orders) == before


def test_two_percent_risk_cap_unchanged(tmp_path):
    engine, fake, store, mark = _open_long(tmp_path)
    trade = engine.state.open_trades["BTCUSDT"]
    assert engine.cfg.risk_per_trade_pct == 2.0
    assert float(trade["risk_at_stop_usdt"]) <= 1000.0 * 0.02 + 1e-6
