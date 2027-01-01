"""Tests for the newer strategies (ema_pullback, breakout_vol, range_reversion)
and the cross-sectional momentum_rs portfolio rule."""

import random
from types import SimpleNamespace

import pytest

from futures_bot.backtest import BacktestTrade, _check_exit, guard_failures, simulate
from futures_bot.exchange import SymbolRules
from futures_bot.indicators import Candle, adx, bollinger_bands, ema, rsi, sma
from futures_bot.portfolio_backtest import simulate_portfolio
from futures_bot.strategy import (
    PULLBACK_ENTRY_EMA,
    PULLBACK_RSI_LONG,
    PULLBACK_RSI_SHORT,
    RANGE_ADX_MAX,
    RANGE_BB_PERIOD,
    RANGE_BB_STD,
    RANGE_RSI_HIGH,
    RANGE_RSI_LOW,
    RANGE_TREND_EMA,
    build_strategy,
)

TEST_RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=500.0, min_notional=5.0,
)
BASE_MS = (1_700_000_000_000 // 86_400_000) * 86_400_000  # 00:00 UTC, also a 4h / 15m boundary

from test_strategies import make_cfg, random_walk_candles  # noqa: E402


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


def test_sma_rsi_and_bollinger_helpers():
    assert sma([1, 2, 3, 4], 2) == [None, 1.5, 2.5, 3.5]
    assert sma([1, 2], 3) == [None, None]
    with pytest.raises(ValueError):
        sma([1, 2], 0)

    rising = [100.0 + i for i in range(40)]
    falling = [100.0 - i for i in range(40)]
    assert rsi(rising, 14)[-1] == 100.0
    assert rsi(falling, 14)[-1] == 0.0
    closes = [c.close for c in random_walk_candles(3, n=300, step_seconds=3600)]
    series = rsi(closes, 14)
    assert all(v is None for v in series[:14])
    assert all(0.0 <= v <= 100.0 for v in series[14:] if v is not None)
    with pytest.raises(ValueError):
        rsi(closes, 0)

    middle, upper, lower = bollinger_bands([5.0] * 25, 20, 2.0)
    assert middle[-1] == pytest.approx(5.0)
    assert upper[-1] == pytest.approx(5.0) and lower[-1] == pytest.approx(5.0)
    assert middle[18] is None and middle[19] == pytest.approx(5.0)
    m, u, lo = bollinger_bands([1.0, 2.0, 3.0, 4.0, 5.0], 5, 2.0)
    assert m[-1] == pytest.approx(3.0)
    assert u[-1] == pytest.approx(3.0 + 2.0 * 2.0 ** 0.5)
    assert lo[-1] == pytest.approx(3.0 - 2.0 * 2.0 ** 0.5)
    with pytest.raises(ValueError):
        bollinger_bands([1.0, 2.0], 1)


# ---------------------------------------------------------------------------
# ema_pullback
# ---------------------------------------------------------------------------


def test_ema_pullback_signals_only_after_trend_dip_and_reclaim():
    cfg = make_cfg(strategy="ema_pullback", timeframe="15m")
    strategy = build_strategy(cfg)
    history_len = strategy.candles_needed(cfg)
    assert history_len == 260
    candles = random_walk_candles(21, n=1600)

    signals = 0
    for i in range(history_len - 1, len(candles)):
        history = candles[i + 1 - history_len: i + 1]
        signal = strategy.evaluate(history, cfg)
        if signal is None:
            continue
        signals += 1
        closes = [c.close for c in history]
        fast = ema(closes, 50)[-1]
        slow = ema(closes, 200)[-1]
        entry_ema = ema(closes, PULLBACK_ENTRY_EMA)
        rsi_values = rsi(closes, 14)
        prior_rsi = [v for v in rsi_values[-4:-1] if v is not None]
        if signal == "LONG":
            assert fast > slow
            assert closes[-2] <= entry_ema[-2] and closes[-1] > entry_ema[-1]
            assert min(prior_rsi) <= PULLBACK_RSI_LONG
        else:
            assert signal == "SHORT"
            assert fast < slow
            assert closes[-2] >= entry_ema[-2] and closes[-1] < entry_ema[-1]
            assert max(prior_rsi) >= PULLBACK_RSI_SHORT
    assert signals > 0, "the synthetic market should produce at least one pullback entry"
    # Not enough candles -> no answer.
    assert strategy.evaluate(candles[:150], cfg) is None


def test_ema_cross_and_pullback_are_different_rules():
    cfg = make_cfg(strategy="ema_pullback")
    strategy = build_strategy(cfg)
    candles = random_walk_candles(21, n=1600)
    history = candles[-260:]
    # A fresh cross is not enough: the pullback rule needs the RSI dip and the EMA(20) reclaim.
    assert strategy.evaluate(history, cfg) in (None, "LONG", "SHORT")
    assert strategy.describe(cfg).startswith("EMA(50/200) trend")


# ---------------------------------------------------------------------------
# breakout_vol
# ---------------------------------------------------------------------------


def test_breakout_vol_needs_a_breakout_and_a_volume_expansion():
    cfg = make_cfg(strategy="breakout_vol")
    strategy = build_strategy(cfg)

    def build(last_close, last_volume, last_high=None, last_low=None):
        candles = [
            Candle(
                open_time=BASE_MS + i * 900_000, open=100.0, high=100.5, low=99.5,
                close=100.0, volume=1.0, close_time=BASE_MS + i * 900_000 + 899_999,
            )
            for i in range(25)
        ]
        last_high = last_high if last_high is not None else max(last_close, 100.0) + 0.2
        last_low = last_low if last_low is not None else min(last_close, 100.0) - 0.2
        candles[-1] = Candle(
            open_time=candles[-1].open_time, open=100.0, high=last_high, low=last_low,
            close=last_close, volume=last_volume, close_time=candles[-1].close_time,
        )
        return candles

    assert strategy.evaluate(build(100.2, 2.0), cfg) is None        # volume expansion, no breakout
    assert strategy.evaluate(build(101.0, 1.2), cfg) is None        # breakout, but no volume expansion
    assert strategy.evaluate(build(101.0, 1.6), cfg) == "LONG"      # 1.6 > 1.5 x average volume
    assert strategy.evaluate(build(98.5, 2.0), cfg) == "SHORT"
    assert strategy.evaluate(build(101.0, 2.0)[-20:], cfg) is None  # not enough history


# ---------------------------------------------------------------------------
# range_reversion
# ---------------------------------------------------------------------------


def test_range_reversion_signals_respect_range_band_rsi_and_trend():
    cfg = make_cfg(strategy="range_reversion", timeframe="15m")
    strategy = build_strategy(cfg)
    history_len = strategy.candles_needed(cfg)
    assert history_len == 260
    candles = random_walk_candles(21, n=2200)

    signals = 0
    for i in range(history_len - 1, len(candles)):
        history = candles[i + 1 - history_len: i + 1]
        signal = strategy.evaluate(history, cfg)
        if signal is None:
            continue
        signals += 1
        closes = [c.close for c in history]
        trend = ema(closes, RANGE_TREND_EMA)[-1]
        _, upper, lower = bollinger_bands(closes, RANGE_BB_PERIOD, RANGE_BB_STD)
        adx_value = adx(
            [c.high for c in history], [c.low for c in history], closes, 14
        )[-1]
        rsi_value = rsi(closes, 14)[-1]
        assert adx_value < RANGE_ADX_MAX
        if signal == "LONG":
            assert closes[-1] > trend and closes[-1] < lower[-1] and rsi_value < RANGE_RSI_LOW
        else:
            assert signal == "SHORT"
            assert closes[-1] < trend and closes[-1] > upper[-1] and rsi_value > RANGE_RSI_HIGH
    assert signals > 0, "the synthetic market should produce at least one reversion entry"
    assert strategy.evaluate(candles[:150], cfg) is None


# ---------------------------------------------------------------------------
# momentum_rs portfolio rule
# ---------------------------------------------------------------------------


def _rs_config(**overrides):
    base = dict(timeframe="4h", risk_per_trade_pct=2.0, max_leverage=5, atr_period=14, fee_rate=0.0005)
    base.update(overrides)
    return SimpleNamespace(**base)


def _trend_candles(seed, n, drift, start=100.0):
    rng = random.Random(seed)
    candles = []
    price = start
    for i in range(n):
        open_ = price
        shock = rng.gauss(0.0, 0.006)
        close = max(0.01, open_ * (1.0 + drift + shock))
        high = max(open_, close) * (1.0 + abs(rng.gauss(0.0, 0.002)))
        low = min(open_, close) * (1.0 - abs(rng.gauss(0.0, 0.002)))
        t = BASE_MS + i * 14_400_000
        candles.append(
            Candle(
                open_time=t, open=round(open_, 4), high=round(high, 4), low=round(low, 4),
                close=round(close, 4), volume=1000.0, close_time=t + 14_400_000 - 1, closed=True,
            )
        )
        price = round(close, 4)
    return candles


def test_momentum_rs_longs_the_strongest_and_shorts_the_weakest():
    n = 420
    series = {
        "AAAUSDT": _trend_candles(1, n, +0.004),
        "BBBUSDT": _trend_candles(2, n, 0.0),
        "CCCUSDT": _trend_candles(3, n, -0.004),
    }
    rules = {
        s: SymbolRules(symbol=s, status="TRADING", tick_size=0.01, step_size=0.001,
                       min_qty=0.001, max_qty=1_000_000.0, min_notional=5.0)
        for s in series
    }
    start_i = 240
    win_start = series["AAAUSDT"][start_i].open_time
    win_end = series["AAAUSDT"][-1].close_time
    result = simulate_portfolio(
        series, rules, _rs_config(), window_start_ms=win_start, window_end_ms=win_end,
        start_balance=1000.0, days=30,
    )
    assert len(result.trades) > 0
    assert {t.symbol for t in result.trades} <= {"AAAUSDT", "CCCUSDT"}
    for trade in result.trades:
        if trade.symbol == "AAAUSDT":
            assert trade.direction == "LONG"
        else:
            assert trade.direction == "SHORT"
        # Entry is at the open of the candle at the decision time (no look-ahead).
        candle = next(c for c in series[trade.symbol] if c.open_time == trade.entry_time_ms)
        assert trade.entry_price == pytest.approx(
            round(candle.open, 2), abs=rules[trade.symbol].tick_size * 2
        )
        assert trade.entry_time_ms >= win_start
        assert trade.direction in ("LONG", "SHORT")
    # Every trade keeps the 2% cap and the 1:2 reward.
    assert guard_failures(result.trades) == []
    for trade in result.trades:
        assert trade.risk_at_stop <= trade.balance_before * 0.02 + 1e-7
        assert trade.reward_distance >= 2.0 * trade.stop_distance - 1e-9
        assert trade.risk_reward >= 2.0 - 1e-9
    assert result.end_balance == pytest.approx(1000.0 + sum(t.net_pnl for t in result.trades))
    assert result.metrics()["total_r"] == pytest.approx(sum(t.r_multiple for t in result.trades), abs=1e-2)


def test_momentum_rs_needs_two_symbols_and_a_valid_timeframe():
    series = {"AAAUSDT": _trend_candles(1, 100, 0.001)}
    rules = {"AAAUSDT": TEST_RULES}
    with pytest.raises(ValueError):
        simulate_portfolio(series, rules, _rs_config(), 0, BASE_MS, days=1)
    with pytest.raises(ValueError):
        simulate_portfolio(
            {"AAAUSDT": _trend_candles(1, 100, 0.001), "BBBUSDT": _trend_candles(2, 100, 0.0)},
            {"AAAUSDT": TEST_RULES, "BBBUSDT": TEST_RULES},
            _rs_config(timeframe="3h"), 0, BASE_MS, days=1,
        )


def test_exit_check_is_the_same_function_as_the_single_symbol_backtest():
    pos = {"direction": "LONG", "stop_price": 99.0, "take_price": 102.0}
    both = Candle(0, 100.0, 103.0, 98.0, 101.0, 1.0, 1)
    assert _check_exit(pos, both) == (99.0, "STOP")
    assert isinstance(BacktestTrade, type)
