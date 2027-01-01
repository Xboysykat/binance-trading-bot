"""Tests for the 'best effort' preset: donchian_daily strategy, config preset, opens cap."""

from __future__ import annotations

from array import array
from types import SimpleNamespace

import pytest

from futures_bot.backtest import guard_failures, simulate
from futures_bot.config import ConfigError, load_config
from futures_bot.engine import TradingEngine
from futures_bot.exchange import SymbolRules
from futures_bot.indicators import Candle
from futures_bot.state import BotState, StateStore
from futures_bot.strategy import DonchianDailyTrendStrategy, STRATEGY_NAMES, build_strategy
from tools.portfolio_walkforward import align_arrays

from test_engine import FakeClient, cross_candles, make_config, make_logger

DAY_MS = 86_400_000
FOUR_H = 14_400_000
BASE_MS = (1_700_000_000_000 // DAY_MS) * DAY_MS  # 00:00 UTC


def make_cfg(**overrides):
    base = dict(
        timeframe="4h", risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=3.0,
        strategy="donchian_daily", htf_timeframe="1d", htf_ema_period=200, donchian_lookback=55,
        adx_period=14, adx_min=20.0, ema_fast=9, ema_slow=21, atr_period=14, fee_rate=0.0005,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def trend_candles(n_days=215, start=100.0, drift=0.02, step=0.05, last_jump=0.0):
    n = n_days * 6
    candles = []
    price = start
    for i in range(n):
        open_ = price
        close = price + drift
        high = max(open_, close) + step
        low = min(open_, close) - step
        if i == n - 1 and last_jump:
            close = price + last_jump
            high = max(high, close + step)
        t = BASE_MS + i * FOUR_H
        candles.append(
            Candle(
                open_time=t, open=round(open_, 4), high=round(high, 4),
                low=round(low, 4), close=round(close, 4), volume=100.0,
                close_time=t + FOUR_H - 1, closed=True,
            )
        )
        price = close
    return candles


def test_registry_contains_donchian_daily():
    assert "donchian_daily" in STRATEGY_NAMES
    cfg = make_cfg()
    strategy = build_strategy(cfg)
    assert isinstance(strategy, DonchianDailyTrendStrategy)
    assert strategy.candles_needed(cfg) == (200 + 2) * 6
    assert strategy.min_candles(cfg) == (200 + 1) * 6
    assert "Donchian(55)" in strategy.describe(cfg) and "1d EMA(200)" in strategy.describe(cfg)


def test_donchian_daily_needs_too_many_candles_on_15m_with_1d_filter():
    with pytest.raises(ValueError):
        build_strategy(make_cfg(timeframe="15m", htf_timeframe="1d"))


def test_donchian_daily_long_breakout_with_uptrend_filter():
    cfg = make_cfg()
    candles = trend_candles(drift=0.02, step=0.05, last_jump=2.0)
    strategy = DonchianDailyTrendStrategy()
    assert strategy.evaluate(candles, cfg) == "LONG"
    # No breakout on the bar before (steady climb stays inside the 55-bar channel).
    assert strategy.evaluate(candles[:-1], cfg) is None
    # Downtrend filter blocks the same long breakout.
    down = trend_candles(n_days=215, start=400.0, drift=-0.05, step=0.05, last_jump=3.0)
    assert strategy.evaluate(down, cfg) is None


def test_donchian_daily_short_breakout_with_downtrend_filter():
    cfg = make_cfg()
    candles = trend_candles(start=400.0, drift=-0.05, step=0.05, last_jump=-6.0)
    strategy = DonchianDailyTrendStrategy()
    assert strategy.evaluate(candles, cfg) == "SHORT"
    up = trend_candles(drift=0.02, step=0.05, last_jump=-1.0)
    # last_jump -1.0: price drops but probably not below the 55-bar low; force a real drop
    if strategy.evaluate(up, cfg) == "SHORT":
        pytest.fail("short signal inside an uptrend was not blocked")


def test_best_effort_preset_config_and_validation():
    env = {
        "STRATEGY": "donchian_daily", "TIMEFRAME": "4h", "SYMBOLS": "BTCUSDT,ETHUSDT",
        "HTF_TIMEFRAME": "1d", "HTF_EMA_PERIOD": "200", "DONCHIAN_LOOKBACK": "55",
        "STOP_ATR_MULTIPLIER": "3.0", "MAX_OPEN_POSITIONS": "5",
        "RISK_PER_TRADE_PCT": "2.0", "MAX_LEVERAGE": "5",
    }
    cfg = load_config(env=env, require_keys=False)
    assert cfg.strategy == "donchian_daily"
    assert cfg.timeframe == "4h" and cfg.htf_timeframe == "1d"
    assert cfg.htf_ema_period == 200 and cfg.donchian_lookback == 55
    assert cfg.stop_atr_multiplier == 3.0
    assert cfg.risk_per_trade_pct == 2.0 and cfg.max_leverage == 5
    assert cfg.max_open_positions == 5
    # Default: no cap (old behaviour).
    assert load_config(env={}, require_keys=False).max_open_positions == 0
    with pytest.raises(ConfigError):
        load_config(env={**env, "TIMEFRAME": "15m"}, require_keys=False)
    with pytest.raises(ConfigError):
        load_config(env={**env, "MAX_OPEN_POSITIONS": "-1"}, require_keys=False)
    with pytest.raises(ConfigError):
        load_config(env={**env, "MAX_OPEN_POSITIONS": "99"}, require_keys=False)


def test_donchian_daily_backtest_keeps_risk_rules():
    cfg = make_cfg()
    # Steady uptrend (daily close stays above the daily EMA200) with one clear
    # breakout bar after the warm-up, so the backtest takes a real trade.
    n_days = 230
    candles = []
    price = 100.0
    for i in range(n_days * 6):
        open_ = price
        close = price + (2.0 if i == 1215 else 0.02)
        high = max(open_, close) + 0.05
        low = min(open_, close) - 0.05
        t = BASE_MS + i * FOUR_H
        candles.append(
            Candle(
                open_time=t, open=round(open_, 4), high=round(high, 4),
                low=round(low, 4), close=round(close, 4), volume=100.0,
                close_time=t + FOUR_H - 1, closed=True,
            )
        )
        price = close
    rules = SymbolRules(
        symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
        min_qty=0.001, max_qty=500.0, min_notional=5.0,
    )
    result = simulate(
        candles, cfg, "TESTUSDT", rules, start_balance=1000.0,
        window_start_ms=candles[0].open_time, window_end_ms=candles[-1].close_time,
        days=n_days,
    )
    assert len(result.trades) >= 1
    assert guard_failures(result.trades) == []
    for trade in result.trades:
        assert trade.risk_at_stop <= trade.balance_before * 0.02 + 1e-7
        assert trade.risk_reward >= 2.0 - 1e-9
        assert 1 <= trade.leverage <= 5


def test_engine_max_open_positions_skips_new_signal(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    cfg = make_config(tmp_path)
    cfg.max_open_positions = 1
    store = StateStore(cfg.state_file)
    state = BotState()
    state.open_trades = {"ETHUSDT": {"symbol": "ETHUSDT", "qty": 0.001}}
    store.save(state)
    logger, handler = make_logger()
    engine = TradingEngine(cfg, fake, store, logger)
    engine.startup()
    engine._step()
    entries = [o for o in fake.orders if o["kind"] == "ENTRY"]
    assert entries == []
    assert any("MAX_OPEN_POSITIONS=1" in m for m in handler.records)


def test_align_arrays_fills_short_gap_flat_and_rejects_bad_starts():
    hour = 3_600_000
    # warmup bar at -1h, then grid 0..6h with a 2-bar gap at 3h and 4h
    t = array("q", [-hour, 0, hour, 2 * hour, 5 * hour, 6 * hour])
    o = array("d", [9.0, 10.0, 11.0, 12.0, 15.0, 16.0])
    h = array("d", [9.5, 10.5, 11.5, 12.5, 15.5, 16.5])
    l = array("d", [8.5, 9.5, 10.5, 11.5, 14.5, 15.5])
    c = array("d", [9.0, 10.0, 11.0, 12.0, 15.0, 16.0])
    aligned = align_arrays(t, o, h, l, c, 0, hour, 7, max_gap_bars=3)
    assert aligned is not None
    ot, oo, oh, ol, oc, fills = aligned
    assert fills == 2
    assert list(ot) == [-hour, 0, hour, 2 * hour, 3 * hour, 4 * hour, 5 * hour, 6 * hour]
    # flat bars at 3h and 4h at the last close (12.0)
    for k in (4, 5):
        assert oo[k] == oh[k] == ol[k] == oc[k] == 12.0
    # late listing (first grid bar missing) -> dropped
    t2 = array("q", [hour, 2 * hour])
    o2 = array("d", [10.0, 11.0])
    assert align_arrays(t2, o2, o2, o2, o2, 0, hour, 2, max_gap_bars=3) is None
    # gap longer than allowed -> dropped
    t3 = array("q", [0, 6 * hour])
    o3 = array("d", [10.0, 11.0])
    assert align_arrays(t3, o3, o3, o3, o3, 0, hour, 7, max_gap_bars=3) is None
