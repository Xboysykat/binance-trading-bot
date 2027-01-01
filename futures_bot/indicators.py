"""Price indicators: candles, EMA, ATR and a simple volatility measure."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

_TIMEFRAME_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000, "3d": 259_200_000,
    "1w": 604_800_000, "1M": 2_592_000_000,
}


def timeframe_ms(timeframe: str) -> int:
    """Length of one candle in milliseconds."""
    if timeframe not in _TIMEFRAME_MS:
        raise ValueError(f"unknown timeframe {timeframe!r}")
    return _TIMEFRAME_MS[timeframe]


@dataclass(frozen=True)
class Candle:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int
    closed: bool = True


@dataclass(frozen=True)
class Volatility:
    atr: float
    atr_pct: float
    swing_pct: float
    swing_high: float
    swing_low: float
    close: float
    period: int


def ema(values: Sequence[float], period: int) -> List[Optional[float]]:
    """Exponential moving average. First value is an SMA seed.

    Returns a list of the same length as ``values``. Values before the
    warm-up period are ``None``.
    """
    if period < 1:
        raise ValueError("period must be 1 or more")
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1)
    prev = seed
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> List[Optional[float]]:
    """Wilder's Average True Range.

    Returns a list of the same length as ``closes``. Values before the
    warm-up period are ``None``. The first ATR value sits at index ``period``.
    """
    n = len(closes)
    if len(highs) != n or len(lows) != n:
        raise ValueError("highs, lows and closes must have the same length")
    if period < 1:
        raise ValueError("period must be 1 or more")
    out: List[Optional[float]] = [None] * n
    if n < period + 1:
        return out
    trs = [highs[0] - lows[0]]
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    prev = sum(trs[1: period + 1]) / period
    out[period] = prev
    for i in range(period + 1, n):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


def market_volatility(candles: Sequence[Candle], period: int = 14) -> Volatility:
    """Measure volatility from the last ``period`` candles.

    * ``atr_pct``   = ATR / close * 100  (how far one candle usually travels)
    * ``swing_pct`` = (highest high - lowest low) / close * 100 over the window
    """
    if len(candles) < period + 1:
        raise ValueError(f"need at least {period + 1} candles to measure volatility")
    highs = [c.high for c in candles]
    lows = [c.low for c in candles]
    closes = [c.close for c in candles]
    atr_value = atr(highs, lows, closes, period)[-1]
    close = closes[-1]
    if atr_value is None or close <= 0:
        raise ValueError("could not compute ATR from these candles")
    window = candles[-period:]
    swing_high = max(c.high for c in window)
    swing_low = min(c.low for c in window)
    return Volatility(
        atr=atr_value,
        atr_pct=atr_value / close * 100.0,
        swing_pct=(swing_high - swing_low) / close * 100.0,
        swing_high=swing_high,
        swing_low=swing_low,
        close=close,
        period=period,
    )


def adx(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> List[Optional[float]]:
    """Wilder's Average Directional Index (ADX).

    A high value (usually 25 or more) means a trending market; a low value
    (usually under 20) means a flat or choppy market. Values before the
    warm-up (index 2 * period - 1) are ``None``.
    """
    n = len(closes)
    if len(highs) != n or len(lows) != n:
        raise ValueError("highs, lows and closes must have the same length")
    if period < 1:
        raise ValueError("period must be 1 or more")
    out: List[Optional[float]] = [None] * n
    if n < 2 * period:
        return out

    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        plus_dm[i] = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0) else 0.0
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )

    def dx_of(p: float, m: float, a: float) -> float:
        if a <= 0:
            return 0.0
        pdi = 100.0 * p / a
        mdi = 100.0 * m / a
        if pdi + mdi <= 0:
            return 0.0
        return 100.0 * abs(pdi - mdi) / (pdi + mdi)

    tr_s = sum(tr[1: period + 1])
    p_s = sum(plus_dm[1: period + 1])
    m_s = sum(minus_dm[1: period + 1])
    dx_values: List[Optional[float]] = [None] * n
    dx_values[period] = dx_of(p_s, m_s, tr_s)
    for i in range(period + 1, n):
        tr_s = tr_s - tr_s / period + tr[i]
        p_s = p_s - p_s / period + plus_dm[i]
        m_s = m_s - m_s / period + minus_dm[i]
        dx_values[i] = dx_of(p_s, m_s, tr_s)

    first_index = 2 * period - 1
    prev = sum(dx_values[period: first_index + 1]) / period
    out[first_index] = prev
    for i in range(2 * period, n):
        prev = (prev * (period - 1) + dx_values[i]) / period
        out[i] = prev
    return out


def sma(values: Sequence[float], period: int) -> List[Optional[float]]:
    """Simple moving average. Values before index ``period - 1`` are ``None``."""
    if period < 1:
        raise ValueError("period must be 1 or more")
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    running = sum(values[:period])
    out[period - 1] = running / period
    for i in range(period, len(values)):
        running += values[i] - values[i - period]
        out[i] = running / period
    return out


def rsi(closes: Sequence[float], period: int = 14) -> List[Optional[float]]:
    """Wilder's Relative Strength Index (0..100).

    Values before index ``period`` are ``None``. A value above 70 is usually
    called overbought, below 30 oversold. If there is no loss in the window
    the value is 100.
    """
    n = len(closes)
    if period < 1:
        raise ValueError("period must be 1 or more")
    out: List[Optional[float]] = [None] * n
    if n < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        change = closes[i] - closes[i - 1]
        if change > 0:
            gains += change
        else:
            losses -= change
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        change = closes[i] - closes[i - 1]
        gain = change if change > 0 else 0.0
        loss = -change if change < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def bollinger_bands(
    closes: Sequence[float], period: int = 20, num_std: float = 2.0
) -> tuple:
    """Bollinger bands: (middle, upper, lower), each a list with ``None`` warm-up."""
    if period < 2:
        raise ValueError("period must be 2 or more")
    if num_std <= 0:
        raise ValueError("num_std must be positive")
    n = len(closes)
    middle: List[Optional[float]] = [None] * n
    upper: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    if n < period:
        return middle, upper, lower
    for i in range(period - 1, n):
        window = closes[i - period + 1: i + 1]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        std = var ** 0.5
        middle[i] = mean
        upper[i] = mean + num_std * std
        lower[i] = mean - num_std * std
    return middle, upper, lower


def resample_candles(
    candles: Sequence[Candle],
    exec_timeframe: str,
    htf_timeframe: str,
) -> List[Candle]:
    """Build higher-timeframe candles from closed execution-timeframe candles.

    Only complete higher-timeframe candles are returned. The forming candle is
    left out, so there is no look-ahead and the result matches what the live
    bot can know at that moment.
    """
    exec_ms = timeframe_ms(exec_timeframe)
    htf_ms = timeframe_ms(htf_timeframe)
    if htf_ms <= exec_ms or htf_ms % exec_ms != 0:
        raise ValueError(
            f"higher timeframe {htf_timeframe!r} must be larger than {exec_timeframe!r} "
            "and a whole multiple of it"
        )
    buckets = {}
    last_close = None
    for candle in candles:
        if not candle.closed:
            continue
        last_close = candle.close_time
        start = candle.open_time - (candle.open_time % htf_ms)
        bucket = buckets.get(start)
        if bucket is None:
            buckets[start] = [candle.open, candle.high, candle.low, candle.close, candle.volume]
        else:
            bucket[1] = max(bucket[1], candle.high)
            bucket[2] = min(bucket[2], candle.low)
            bucket[3] = candle.close
            bucket[4] += candle.volume
    if last_close is None:
        return []
    out: List[Candle] = []
    for start in sorted(buckets):
        end = start + htf_ms - 1
        if end > last_close:
            continue  # still forming
        o, h, l, c, v = buckets[start]
        out.append(
            Candle(
                open_time=start, open=o, high=h, low=l, close=c, volume=v,
                close_time=end, closed=True,
            )
        )
    return out
