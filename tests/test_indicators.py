"""Unit tests for indicators and the EMA cross signal."""

import pytest

from futures_bot.indicators import Candle, atr, ema, market_volatility
from futures_bot.strategy import ema_cross_signal


def test_ema_seed_and_update():
    out = ema([1, 2, 3, 4, 5], 3)
    assert out[0] is None and out[1] is None
    assert out[2] == pytest.approx(2.0)             # SMA seed of 1,2,3
    assert out[3] == pytest.approx(3.0)             # 4*0.5 + 2*0.5
    assert out[4] == pytest.approx(4.0)             # 5*0.5 + 3*0.5
    assert ema([1, 2], 3) == [None, None]


def test_atr_wilder_smoothing():
    highs = [10.0, 11.0, 12.0, 13.0]
    lows = [9.0, 10.0, 11.0, 12.0]
    closes = [9.5, 10.5, 11.5, 12.5]
    out = atr(highs, lows, closes, 2)
    assert out[0] is None and out[1] is None
    assert out[2] == pytest.approx(1.5)             # mean of TR[1], TR[2] = 1.5, 1.5
    assert out[3] == pytest.approx(1.5)             # (1.5 * 1 + 1.5) / 2


def test_atr_reacts_to_a_big_candle():
    highs = [10.0, 10.0, 10.0, 15.0]
    lows = [9.0, 9.0, 9.0, 9.0]
    closes = [9.5, 9.5, 9.5, 14.0]
    out = atr(highs, lows, closes, 2)
    assert out[2] == pytest.approx(1.0)
    tr_last = 15.0 - 9.0  # = 6
    assert out[3] == pytest.approx((1.0 + tr_last) / 2)


def _candles(closes, spread=0.2):
    out = []
    for i, close in enumerate(closes):
        open_ = closes[i - 1] if i > 0 else close
        out.append(
            Candle(
                open_time=i * 900_000,
                open=open_,
                high=max(open_, close) + spread,
                low=min(open_, close) - spread,
                close=close,
                volume=100.0,
                close_time=i * 900_000 + 899_999,
                closed=True,
            )
        )
    return out


def test_market_volatility_percentages():
    candles = [
        Candle(0, 9.5, 10.0, 9.0, 9.5, 1, 1),
        Candle(1, 9.5, 11.0, 10.0, 10.5, 1, 2),
        Candle(2, 10.5, 12.0, 11.0, 11.5, 1, 3),
    ]
    vol = market_volatility(candles, period=2)
    assert vol.atr == pytest.approx(1.5)
    assert vol.atr_pct == pytest.approx(1.5 / 11.5 * 100.0)
    assert vol.swing_high == 12.0 and vol.swing_low == 10.0
    assert vol.swing_pct == pytest.approx(2.0 / 11.5 * 100.0)
    with pytest.raises(ValueError):
        market_volatility(candles[:2], period=2)


def _series_with_cross(direction):
    if direction == "LONG":
        closes = [130.0 - 0.5 * i for i in range(30)] + [115.0 + 2.0 * i for i in range(25)]
    else:
        closes = [70.0 + 0.5 * i for i in range(30)] + [85.0 - 2.0 * i for i in range(25)]
    candles = _candles(closes)
    for i in range(len(candles)):
        if ema_cross_signal(candles[: i + 1], 9, 21) == direction:
            return candles[: i + 1]
    raise AssertionError("test data has no cross")


def test_ema_cross_signal_long_and_short():
    long_candles = _series_with_cross("LONG")
    assert ema_cross_signal(long_candles, 9, 21) == "LONG"
    short_candles = _series_with_cross("SHORT")
    assert ema_cross_signal(short_candles, 9, 21) == "SHORT"


def test_ema_cross_signal_flat_market_and_short_history():
    flat = _candles([100.0] * 40)
    assert ema_cross_signal(flat, 9, 21) is None
    assert ema_cross_signal(flat[:10], 9, 21) is None
    with pytest.raises(ValueError):
        ema_cross_signal(flat, 21, 9)
    with pytest.raises(ValueError):
        ema_cross_signal(flat, 1, 21)
