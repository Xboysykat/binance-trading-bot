"""Tests for the pluggable strategy layer.

Strategies only choose LONG / SHORT / None on closed candles. They never touch
sizing, leverage, stop or take profit. Every strategy is checked against the
same 2% risk cap and 1:2 reward guard.
"""

import dataclasses
import random
from types import SimpleNamespace

import pytest

from futures_bot.backtest import guard_failures, simulate
from futures_bot.exchange import SymbolRules
from futures_bot.indicators import Candle, adx, bollinger_bands, ema, resample_candles, rsi, sma
from futures_bot.strategy import (
    STRATEGY_NAMES,
    build_strategy,
    ema_cross_signal,
)

TEST_RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=500.0, min_notional=5.0,
)
BASE_MS = (1_700_000_000_000 // 14_400_000) * 14_400_000  # aligned to a 4h boundary


def make_cfg(**overrides):
    base = dict(
        timeframe="15m", risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=1.5,
        strategy="ema_cross", htf_timeframe="4h", htf_ema_period=50, adx_period=14,
        adx_min=20.0, donchian_lookback=20, ema_fast=9, ema_slow=21, atr_period=14,
        fee_rate=0.0005,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def random_walk_candles(seed, n=2000, start=100.0, vol=0.004, step_seconds=900):
    rng = random.Random(seed)
    candles = []
    price = start
    for i in range(n):
        phase = (i // 120) % 3
        drift = 0.0015 if phase == 0 else (-0.0012 if phase == 1 else 0.0)
        open_ = price
        close = max(0.01, open_ * (1.0 + drift + rng.gauss(0.0, vol)))
        high = max(open_, close) * (1.0 + abs(rng.gauss(0.0, vol * 0.6)))
        low = min(open_, close) * (1.0 - abs(rng.gauss(0.0, vol * 0.6)))
        open_time = BASE_MS + i * step_seconds * 1000
        candles.append(
            Candle(
                open_time=open_time, open=round(open_, 4), high=round(high, 4),
                low=round(low, 4), close=round(close, 4), volume=100.0,
                close_time=open_time + step_seconds * 1000 - 1, closed=True,
            )
        )
        price = round(close, 4)
    return candles


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_registry_builds_every_strategy_and_rejects_unknown():
    assert set(STRATEGY_NAMES) == {
        "ema_cross", "ema_htf", "ema_adx", "donchian",
        "ema_pullback", "breakout_vol", "range_reversion", "donchian_daily",
        "ema20_pullback_daily",
        "high_win_rate",
        "high_win_rate_ensemble",
    }
    for name in STRATEGY_NAMES:
        cfg = make_cfg(strategy=name)
        strategy = build_strategy(cfg)
        assert strategy.name == name
        assert strategy.describe(cfg)
        assert strategy.candles_needed(cfg) > 0
        assert 0 < strategy.min_candles(cfg) <= strategy.candles_needed(cfg)
    with pytest.raises(ValueError):
        build_strategy(make_cfg(strategy="magic"))


def test_default_strategy_is_ema_cross():
    assert build_strategy(make_cfg()).name == "ema_cross"


def test_ema_htf_rejects_bad_timeframe_combinations():
    with pytest.raises(ValueError):
        build_strategy(make_cfg(strategy="ema_htf", timeframe="4h", htf_timeframe="4h"))
    with pytest.raises(ValueError):
        build_strategy(make_cfg(strategy="ema_htf", timeframe="1h", htf_timeframe="90m"))
    with pytest.raises(ValueError):
        build_strategy(make_cfg(strategy="ema_htf", timeframe="2h", htf_timeframe="1h"))
    # 4h and 6h are not whole multiples
    with pytest.raises(ValueError):
        build_strategy(make_cfg(strategy="ema_htf", timeframe="4h", htf_timeframe="6h"))


def test_strategy_that_needs_too_many_candles_is_rejected():
    # 5m candles with a 4h EMA(50) filter need 52 x 48 = 2496 candles (> 1498 allowed).
    with pytest.raises(ValueError):
        build_strategy(make_cfg(strategy="ema_htf", timeframe="5m", htf_timeframe="4h"))


# ---------------------------------------------------------------------------
# Higher-timeframe resampling
# ---------------------------------------------------------------------------


def _flat_candles(count, start_time=BASE_MS, step_ms=900_000, price=100.0):
    return [
        Candle(
            open_time=start_time + i * step_ms,
            open=price + i, high=price + i + 1.0, low=price + i - 1.0,
            close=price + i + 0.5, volume=2.0,
            close_time=start_time + i * step_ms + step_ms - 1, closed=True,
        )
        for i in range(count)
    ]


def test_resample_returns_only_complete_htf_candles():
    # 31 closed 15m candles: 7h45m -> one complete 4h bar, the second bar is still forming.
    candles = _flat_candles(31)
    htf = resample_candles(candles, "15m", "4h")
    assert len(htf) == 1
    bar = htf[0]
    first16 = candles[:16]
    assert bar.open_time == BASE_MS
    assert bar.close_time == BASE_MS + 14_400_000 - 1
    assert bar.open == first16[0].open
    assert bar.close == first16[-1].close
    assert bar.high == max(c.high for c in first16)
    assert bar.low == min(c.low for c in first16)
    assert bar.volume == pytest.approx(32.0)
    assert bar.closed is True

    # One more candle completes the second 4h bar.
    candles32 = _flat_candles(32)
    htf2 = resample_candles(candles32, "15m", "4h")
    assert len(htf2) == 2
    assert htf2[1].open_time == BASE_MS + 14_400_000
    assert htf2[1].close == candles32[31].close

    # An unclosed execution candle does not complete a bar and adds no data.
    partial = _flat_candles(32)
    partial[-1] = Candle(
        open_time=partial[-1].open_time, open=999.0, high=999.0, low=999.0, close=999.0,
        volume=1.0, close_time=partial[-1].close_time, closed=False,
    )
    htf_partial = resample_candles(partial, "15m", "4h")
    assert len(htf_partial) == 1
    assert htf_partial[0].high == max(c.high for c in candles[:16])


def test_resample_rejects_invalid_timeframes():
    with pytest.raises(ValueError):
        resample_candles(_flat_candles(5), "15m", "10m")
    with pytest.raises(ValueError):
        resample_candles(_flat_candles(5), "1h", "30m")


# ---------------------------------------------------------------------------
# Individual strategies
# ---------------------------------------------------------------------------


def test_adx_flags_trend_and_flat_markets():
    # Steady uptrend: every bar makes a higher high and higher low -> ADX near 100.
    highs = [100.0 + i for i in range(60)]
    lows = [99.0 + i for i in range(60)]
    closes = [99.5 + i for i in range(60)]
    trend_adx = adx(highs, lows, closes, 14)
    assert all(v is None for v in trend_adx[:27])
    assert trend_adx[-1] > 25.0

    # Alternating chop around one price -> ADX low.
    chop_closes = [100.0 + (0.05 if i % 2 else -0.05) for i in range(80)]
    chop_highs = [c + 0.06 for c in chop_closes]
    chop_lows = [c - 0.06 for c in chop_closes]
    chop_adx = adx(chop_highs, chop_lows, chop_closes, 14)
    assert chop_adx[-1] < 20.0

    # Not enough candles: all None.
    assert all(v is None for v in adx([1, 2, 3], [0, 1, 2], [0.5, 1.5, 2.5], 14))
    with pytest.raises(ValueError):
        adx([1.0, 2.0], [1.0], [1.0, 2.0], 14)
    with pytest.raises(ValueError):
        adx(highs, lows, closes, 0)


def test_ema_htf_only_signals_in_the_htf_trend_direction():
    candles = random_walk_candles(11, n=2000)
    cfg = make_cfg(strategy="ema_htf")
    strategy = build_strategy(cfg)
    history_len = strategy.candles_needed(cfg)  # 52 * 16 = 832
    assert history_len == 832

    raw_crosses = 0
    filtered = {"LONG": 0, "SHORT": 0}
    for i in range(history_len - 1, len(candles)):
        history = candles[i + 1 - history_len: i + 1]
        cross = ema_cross_signal(history, cfg.ema_fast, cfg.ema_slow)
        if cross is not None:
            raw_crosses += 1
        signal = strategy.evaluate(history, cfg)
        if signal is None:
            continue
        assert signal == cross, "ema_htf must be an EMA cross signal, filtered"
        htf = resample_candles(history, cfg.timeframe, cfg.htf_timeframe)
        htf_ema = ema([c.close for c in htf], cfg.htf_ema_period)[-1]
        if signal == "LONG":
            assert htf[-1].close > htf_ema
        else:
            assert htf[-1].close < htf_ema
        filtered[signal] += 1
    assert raw_crosses > 0
    assert sum(filtered.values()) > 0, "test data should give at least one filtered signal"
    assert sum(filtered.values()) < raw_crosses, "the trend filter must remove some crosses"


def test_ema_adx_is_a_subset_of_ema_cross_and_respects_the_threshold():
    candles = random_walk_candles(13, n=1200)
    cfg = make_cfg(strategy="ema_adx")
    strategy = build_strategy(cfg)
    history_len = strategy.candles_needed(cfg)

    raw_crosses = 0
    signals = 0
    for i in range(history_len - 1, len(candles)):
        history = candles[i + 1 - history_len: i + 1]
        cross = ema_cross_signal(history, cfg.ema_fast, cfg.ema_slow)
        if cross is not None:
            raw_crosses += 1
        signal = strategy.evaluate(history, cfg)
        if signal is None:
            continue
        assert signal == cross
        adx_value = adx(
            [c.high for c in history], [c.low for c in history], [c.close for c in history], cfg.adx_period
        )[-1]
        assert adx_value is not None and adx_value >= cfg.adx_min
        signals += 1
    assert raw_crosses > 0 and 0 < signals < raw_crosses

    # With ADX_MIN = 0 the filter never blocks a cross.
    loose = make_cfg(strategy="ema_adx", adx_min=0.0)
    assert strategy.evaluate(candles[-history_len:], loose) == ema_cross_signal(
        candles[-history_len:], loose.ema_fast, loose.ema_slow
    )


def test_donchian_breakout_uses_previous_candles_only():
    cfg = make_cfg(strategy="donchian", donchian_lookback=20)
    strategy = build_strategy(cfg)

    def make(last_close, last_high=None, last_low=None):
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
            close=last_close, volume=1.0, close_time=candles[-1].close_time,
        )
        return candles

    assert strategy.evaluate(make(101.5), cfg) == "LONG"    # close above the prior 20-bar high (100.5)
    assert strategy.evaluate(make(98.5), cfg) == "SHORT"    # close below the prior 20-bar low (99.5)
    assert strategy.evaluate(make(100.2, last_high=100.6), cfg) is None  # inside the channel
    # Not enough candles.
    assert strategy.evaluate(make(101.5)[-20:], cfg) is None


# ---------------------------------------------------------------------------
# Every strategy keeps the 2% cap and the 1:2 reward
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "strategy, timeframe, n_candles",
    [
        ("ema_cross", "15m", 900),
        ("ema_htf", "15m", 2200),
        ("ema_adx", "15m", 900),
        ("donchian", "15m", 900),
        ("ema_cross", "1h", 900),
        ("ema_pullback", "15m", 1600),
        ("breakout_vol", "15m", 900),
        ("range_reversion", "15m", 1600),
    ],
)
def test_every_strategy_keeps_the_risk_rules(strategy, timeframe, n_candles):
    cfg = make_cfg(strategy=strategy, timeframe=timeframe)
    candles = random_walk_candles(21, n=n_candles, step_seconds=3600 if timeframe == "1h" else 900)
    if strategy == "breakout_vol":
        # The random walk has constant volume; give it a varied volume series.
        rng = random.Random(5)
        candles = [
            dataclasses.replace(c, volume=round(100.0 * (0.4 + rng.random() * 2.2), 2)) for c in candles
        ]
    result = simulate(candles, cfg, "TESTUSDT", TEST_RULES, start_balance=1000.0)

    assert len(result.trades) > 0, f"{strategy} {timeframe} should trade on this data"
    for index, trade in enumerate(result.trades):
        allowed = trade.balance_before * 0.02
        assert trade.risk_at_stop <= allowed + 1e-9, f"trade {index}: risk above 2% of balance at entry"
        assert trade.risk_pct_of_balance <= 2.0 + 1e-9
        assert trade.reward_distance >= 2.0 * trade.stop_distance - 1e-9, f"trade {index}: reward < 2 x stop"
        assert trade.risk_reward >= 2.0 - 1e-9
    assert guard_failures(result.trades) == []
    assert result.settings["strategy"] == strategy
    assert result.settings["strategy_description"]
    metrics = result.metrics()
    assert metrics["risk_breaches"] == 0 and metrics["ratio_breaches"] == 0
