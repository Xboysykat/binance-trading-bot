"""Signal rules for the alert bot. Pure functions: no network, no files.

Indicators (same numbers as the user's original script unless noted):
  * RSI(14)  - Wilder RSI from futures_bot.indicators
  * MACD(12, 26, 9) - EMA(12) - EMA(26), signal line = EMA(9) of MACD
  * EMA(50)  - trend filter

The user's original rule:
  BUY : position is NONE and RSI(14) < 14 and MACD > signal and close > EMA(50)
  SELL: position is LONG and RSI(14) > 60 and MACD < signal and close < EMA(50)

That BUY rule is kept here unchanged as ``rsi14_macd_ema`` (candidate O0). The
other rules are fixed, standard variations that fire more often (see
ALERT_STRATEGIES). Every rule returns "BUY", "SELL" or None for the newest
CLOSED candle. The position state machine (which signal is an entry and which
is an exit) lives in engine.py and backtest.py; a rule only answers "what does
the indicator say now".

A rule with ``allow_short = True`` uses SELL as a short entry when flat as well
as a long exit, and BUY as a short exit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from futures_bot.indicators import Candle, ema, rsi

RSI_PERIOD = 14
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
TREND_EMA = 50
HISTORY_CANDLES = 150  # same history length as the user's script
MIN_CANDLES = 60       # EMA(50) needs 50 candles; MACD needs 26 + 9


def macd(
    closes: Sequence[float],
    fast: int = MACD_FAST,
    slow: int = MACD_SLOW,
    signal: int = MACD_SIGNAL,
) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    """MACD line and signal line. Values before warm-up are None."""
    if fast < 2 or slow <= fast or signal < 1:
        raise ValueError("MACD needs fast >= 2, slow > fast and signal >= 1")
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    n = len(closes)
    line: List[Optional[float]] = [None] * n
    first = slow - 1
    for i in range(first, n):
        f, s = fast_ema[i], slow_ema[i]
        if f is not None and s is not None:
            line[i] = f - s
    sig: List[Optional[float]] = [None] * n
    values = line[first:]
    if values and all(v is not None for v in values) and len(values) >= signal:
        sema = ema([v for v in values if v is not None], signal)
        for j, v in enumerate(sema):
            sig[first + j] = v
    return line, sig


@dataclass(frozen=True)
class SignalContext:
    close: float
    ema_trend: Optional[float]
    rsi: Optional[float]
    rsi_prev: Optional[float]
    macd: Optional[float]
    macd_signal: Optional[float]
    macd_prev: Optional[float]
    macd_signal_prev: Optional[float]

    @property
    def macd_cross_up(self) -> bool:
        return (
            self.macd is not None and self.macd_signal is not None
            and self.macd_prev is not None and self.macd_signal_prev is not None
            and self.macd_prev <= self.macd_signal_prev and self.macd > self.macd_signal
        )

    @property
    def macd_cross_down(self) -> bool:
        return (
            self.macd is not None and self.macd_signal is not None
            and self.macd_prev is not None and self.macd_signal_prev is not None
            and self.macd_prev >= self.macd_signal_prev and self.macd < self.macd_signal
        )

    def ready(self) -> bool:
        return (
            self.ema_trend is not None and self.rsi is not None
            and self.macd is not None and self.macd_signal is not None
            and self.macd_prev is not None and self.macd_signal_prev is not None
        )


def compute_context(candles: Sequence[Candle]) -> Optional[SignalContext]:
    """Indicator values on the newest closed candle, or None when not enough data."""
    closes = [float(c.close) for c in candles]
    if len(closes) < MIN_CANDLES:
        return None
    ema_values = ema(closes, TREND_EMA)
    rsi_values = rsi(closes, RSI_PERIOD)
    macd_line, macd_sig = macd(closes)
    if len(closes) < 2:
        return None
    ctx = SignalContext(
        close=closes[-1],
        ema_trend=ema_values[-1],
        rsi=rsi_values[-1],
        rsi_prev=rsi_values[-2],
        macd=macd_line[-1],
        macd_signal=macd_sig[-1],
        macd_prev=macd_line[-2],
        macd_signal_prev=macd_sig[-2],
    )
    if not ctx.ready():
        return None
    return ctx


def _fmt(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.4f}"


class AlertStrategy:
    """Base class for an alert rule."""

    name: str = ""
    description: str = ""
    allow_short: bool = False

    def candles_needed(self) -> int:
        return HISTORY_CANDLES

    def min_candles(self) -> int:
        return MIN_CANDLES

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        raise NotImplementedError

    def reason_text(self, side: str, candles: Sequence[Candle]) -> str:
        """Reason text for one signal on the newest closed candle."""
        ctx = compute_context(candles)
        if ctx is None:
            return "not enough candles for indicators"
        return self.reason_for(side, ctx)

    def explain(self, candles: Sequence[Candle]) -> str:
        """Short reason text for a Telegram message."""
        ctx = compute_context(candles)
        if ctx is None:
            return "not enough candles for indicators"
        side = self.evaluate(candles)
        if side is None:
            return "no signal"
        return f"{side}: {self.reason_for(side, ctx)}"

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        raise NotImplementedError


class OriginalRsiMacdEma(AlertStrategy):
    """The user's original rule, unchanged."""

    name = "rsi14_macd_ema"
    description = (
        "ORIGINAL: RSI(14) < 14 + MACD > signal + close > EMA(50) -> BUY; "
        "RSI(14) > 60 + MACD < signal + close < EMA(50) -> SELL"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.rsi < 14 and ctx.macd > ctx.macd_signal and ctx.close > ctx.ema_trend:
            return "BUY"
        if ctx.rsi > 60 and ctx.macd < ctx.macd_signal and ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"RSI(14) {ctx.rsi:.1f} < 14, MACD {ctx.macd:.4f} > signal {ctx.macd_signal:.4f}, "
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)}"
            )
        return (
            f"RSI(14) {ctx.rsi:.1f} > 60, MACD {ctx.macd:.4f} < signal {ctx.macd_signal:.4f}, "
            f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)}"
        )


class Rsi45MacdEma(AlertStrategy):
    """F1: same rule as the original, but RSI pullback threshold 45 instead of 14."""

    name = "rsi45_macd_ema"
    description = (
        "RSI(14) < 45 + MACD > signal + close > EMA(50) -> BUY; "
        "RSI(14) > 60 + MACD < signal + close < EMA(50) -> SELL"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.rsi < 45 and ctx.macd > ctx.macd_signal and ctx.close > ctx.ema_trend:
            return "BUY"
        if ctx.rsi > 60 and ctx.macd < ctx.macd_signal and ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"RSI(14) {ctx.rsi:.1f} < 45, MACD {ctx.macd:.4f} > signal {ctx.macd_signal:.4f}, "
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)}"
            )
        return (
            f"RSI(14) {ctx.rsi:.1f} > 60, MACD {ctx.macd:.4f} < signal {ctx.macd_signal:.4f}, "
            f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)}"
        )


class Rsi40Trend(AlertStrategy):
    """F2: simple uptrend pullback. BUY when close > EMA(50) and RSI(14) < 40.
    Exit (SELL) when RSI(14) > 60 or the close falls below EMA(50)."""

    name = "rsi40_trend"
    description = (
        "BUY: close > EMA(50) + RSI(14) < 40 (uptrend pullback); "
        "SELL: RSI(14) > 60 or close < EMA(50)"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.close > ctx.ema_trend and ctx.rsi < 40:
            return "BUY"
        if ctx.rsi > 60 or ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)} and RSI(14) {ctx.rsi:.1f} < 40 "
                "(pullback inside an uptrend)"
            )
        if ctx.close < ctx.ema_trend:
            return f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)} (trend broken)"
        return f"RSI(14) {ctx.rsi:.1f} > 60 (overbought)"


class MacdCrossTrend(AlertStrategy):
    """F3: MACD(12,26,9) crosses above its signal line above EMA(50) -> BUY.
    Exit when MACD crosses below its signal line or close < EMA(50)."""

    name = "macd_cross_trend"
    description = (
        "BUY: MACD crosses above signal + close > EMA(50); "
        "SELL: MACD crosses below signal or close < EMA(50)"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.macd_cross_up and ctx.close > ctx.ema_trend:
            return "BUY"
        if ctx.macd_cross_down or ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"MACD {ctx.macd:.4f} crossed above signal {ctx.macd_signal:.4f} and "
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)}"
            )
        if ctx.macd_cross_down:
            return f"MACD {ctx.macd:.4f} crossed below signal {ctx.macd_signal:.4f}"
        return f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)} (trend broken)"


class RsiMacdBoth(AlertStrategy):
    """F4: the RSI+MACD+EMA rule in both directions (RSI 40 / 60)."""

    name = "rsi_macd_both"
    allow_short = True
    description = (
        "BUY: RSI(14) < 40 + MACD > signal + close > EMA(50); "
        "SELL: RSI(14) > 60 + MACD < signal + close < EMA(50); long and short"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.rsi < 40 and ctx.macd > ctx.macd_signal and ctx.close > ctx.ema_trend:
            return "BUY"
        if ctx.rsi > 60 and ctx.macd < ctx.macd_signal and ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"RSI(14) {ctx.rsi:.1f} < 40, MACD {ctx.macd:.4f} > signal {ctx.macd_signal:.4f}, "
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)}"
            )
        return (
            f"RSI(14) {ctx.rsi:.1f} > 60, MACD {ctx.macd:.4f} < signal {ctx.macd_signal:.4f}, "
            f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)}"
        )


class MacdCrossBoth(AlertStrategy):
    """F5: MACD cross + EMA(50) trend in both directions."""

    name = "macd_cross_both"
    allow_short = True
    description = (
        "BUY: MACD crosses above signal + close > EMA(50); "
        "SELL: MACD crosses below signal + close < EMA(50); long and short"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.macd_cross_up and ctx.close > ctx.ema_trend:
            return "BUY"
        if ctx.macd_cross_down and ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"MACD {ctx.macd:.4f} crossed above signal {ctx.macd_signal:.4f} and "
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)}"
            )
        return (
            f"MACD {ctx.macd:.4f} crossed below signal {ctx.macd_signal:.4f} and "
            f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)}"
        )


class Rsi50Trend(AlertStrategy):
    """F6: uptrend pullback with RSI < 50 (the upper end of the 40-50 range).
    BUY when close > EMA(50) and RSI(14) < 50. Exit when RSI(14) > 60 or close < EMA(50)."""

    name = "rsi50_trend"
    description = (
        "BUY: close > EMA(50) + RSI(14) < 50 (uptrend pullback); "
        "SELL: RSI(14) > 60 or close < EMA(50)"
    )

    def evaluate(self, candles: Sequence[Candle]) -> Optional[str]:
        ctx = compute_context(candles)
        if ctx is None:
            return None
        if ctx.close > ctx.ema_trend and ctx.rsi < 50:
            return "BUY"
        if ctx.rsi > 60 or ctx.close < ctx.ema_trend:
            return "SELL"
        return None

    def reason_for(self, side: str, ctx: SignalContext) -> str:
        if side == "BUY":
            return (
                f"close {ctx.close:.4f} > EMA(50) {_fmt(ctx.ema_trend)} and RSI(14) {ctx.rsi:.1f} < 50 "
                "(pullback inside an uptrend)"
            )
        if ctx.close < ctx.ema_trend:
            return f"close {ctx.close:.4f} < EMA(50) {_fmt(ctx.ema_trend)} (trend broken)"
        return f"RSI(14) {ctx.rsi:.1f} > 60 (overbought)"


_STRATEGIES: Dict[str, type] = {
    "rsi14_macd_ema": OriginalRsiMacdEma,
    "rsi45_macd_ema": Rsi45MacdEma,
    "rsi40_trend": Rsi40Trend,
    "rsi50_trend": Rsi50Trend,
    "macd_cross_trend": MacdCrossTrend,
    "rsi_macd_both": RsiMacdBoth,
    "macd_cross_both": MacdCrossBoth,
}

ALERT_STRATEGY_NAMES = tuple(_STRATEGIES)

# Default for the alert bot: the only simple rule that fired often and was not
# negative on the 1d out-of-sample test (it was flat: +0.45% over 3 years).
# On 4h it lost out of sample. No rule here was shown to be profitable (TESTING.md).
DEFAULT_ALERT_STRATEGY = "macd_cross_trend"


def build_alert_strategy(name: str) -> AlertStrategy:
    key = str(name or "").strip().lower()
    if key not in _STRATEGIES:
        raise ValueError(
            f"unknown alert strategy {name!r}. Choose one of: {', '.join(ALERT_STRATEGY_NAMES)}"
        )
    return _STRATEGIES[key]()
