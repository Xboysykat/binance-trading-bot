"""Pluggable entry-signal layer.

Every strategy answers one question on CLOSED candles only:
"LONG, SHORT or no trade?"  It never decides size, leverage, stop distance or
take profit.  Those come from the same risk code for every strategy, so the
live bot and the backtest always share one risk engine.

The exit rule is the same for all strategies: stop = STOP_ATR_MULTIPLIER x ATR,
take profit = 2 x stop distance (1:2), set by risk.calculate_stop_take.

Available strategies (pick one with STRATEGY in .env or --strategy on the CLI):

  ema_cross  EMA(fast) crosses EMA(slow).  (default, current behaviour)
  ema_htf    ema_cross, but only in the direction of the higher-timeframe trend
             (last closed HTF candle above/below EMA(HTF_EMA_PERIOD)).
  ema_adx    ema_cross, but only when ADX(ADX_PERIOD) is at or above ADX_MIN
             (skips flat / choppy markets).
  donchian   Close breaks above the highest high (LONG) or below the lowest low
             (SHORT) of the previous DONCHIAN_LOOKBACK candles.
  ema_pullback   Trend-following pullback: EMA(50) above/below EMA(200) sets the
             trend; RSI(14) dips to 40/60 and price closes back over/under
             EMA(20) -> entry in the trend direction.
  breakout_vol   Donchian(20) close breakout, but only when the breakout candle's
             volume is more than 1.5 x the average volume of the prior 20 candles.
  range_reversion   Mean reversion with a trend filter: ADX(14) below 20 (range),
             price closes outside the Bollinger(20, 2) band while RSI(14) is below
             30 / above 70, in the direction of the EMA(200) trend.
  donchian_daily  "Best effort" preset from the portfolio walk-forward study:
             close crosses above/below the previous DONCHIAN_LOOKBACK-candle high/low
             (one signal per crossing), only in the direction of the higher-timeframe
             trend (last closed HTF candle above/below EMA(HTF_EMA_PERIOD)).
             Preset: TIMEFRAME=4h, HTF_TIMEFRAME=1d, HTF_EMA_PERIOD=200,
             DONCHIAN_LOOKBACK=55, STOP_ATR_MULTIPLIER=3.0, MAX_OPEN_POSITIONS=5.
             Small edge in the test (+0.8% per month out of sample on 1000 USDT,
             46% drawdown). It is NOT a 15-20% per month strategy. Paper/testnet only.
  ema20_pullback_daily  Reward-ratio study preset (2026-12): close crosses back
             above/below EMA(20) (pullback reclaim), only in the direction of the
             higher-timeframe trend (last closed HTF candle above/below its
             EMA(HTF_EMA_PERIOD)). Preset: TIMEFRAME=4h, HTF_TIMEFRAME=1d,
             HTF_EMA_PERIOD=200, STOP_ATR_MULTIPLIER=2.0, MAX_OPEN_POSITIONS=5.
             Out-of-sample 2024-2026 walk-forward: +2.37% per month (126.7% over
             35 months), win rate 38.4%, 36.5% worst-year drawdown. NOT a 70% win
             rate and NOT a 15-20% per month strategy. Paper/testnet only.
  high_win_rate  HIGH WIN RATE PRESET (R4_ALL50, 2026-12 study): close on the trend
             side of EMA(20) (a pullback setup for the resting limit entry),
             daily EMA(200) slope over 10 daily bars in the trade direction and
             daily close beyond that EMA, plus ADX(ADX_PERIOD) >= ADX_MIN on the
             execution timeframe. Use with the limit/maker, volatility-floor,
             hour-block and 0.5R take settings in .env.example. Out-of-sample
             2024-2026 walk-forward: 74.25% wins, +2.55% per month, 18.65% max
             drawdown, 3/3 years positive. NOT validated live, paper/testnet only.

The new strategies use fixed, standard indicator lengths (no per-strategy
settings in .env) and the same configurable stop distance (STOP_ATR_MULTIPLIER).
Cross-sectional momentum (momentum_rs) needs every pair at once, so it lives in
futures_bot/portfolio_backtest.py and in tools/walkforward.py.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

from .indicators import Candle, adx, bollinger_bands, ema, resample_candles, rsi, timeframe_ms

STRATEGY_NAMES = (
    "ema_cross", "ema_htf", "ema_adx", "donchian",
    "ema_pullback", "breakout_vol", "range_reversion",
    "donchian_daily", "ema20_pullback_daily", "high_win_rate",
    "high_win_rate_ensemble",
)

HIGH_WIN_ENTRY_EMA = 20
HIGH_WIN_SLOPE_LOOKBACK = 10  # daily bars used to measure the daily EMA200 slope

# Fixed, standard lengths for the newer strategies (no tuning grid).
PULLBACK_TREND_FAST = 50
PULLBACK_TREND_SLOW = 200
PULLBACK_RSI_PERIOD = 14
PULLBACK_RSI_LONG = 40.0   # RSI must have dipped to this level (pullback)
PULLBACK_RSI_SHORT = 60.0
PULLBACK_RSI_LOOKBACK = 3  # ... within this many closed candles before the trigger
PULLBACK_ENTRY_EMA = 20    # trigger: close crosses back over/under EMA(20)
BREAKOUT_LOOKBACK = 20
BREAKOUT_VOLUME_LOOKBACK = 20
BREAKOUT_VOLUME_MULT = 1.5
RANGE_TREND_EMA = 200
RANGE_BB_PERIOD = 20
RANGE_BB_STD = 2.0
RANGE_ADX_PERIOD = 14
RANGE_ADX_MAX = 20.0
RANGE_RSI_PERIOD = 14
RANGE_RSI_LOW = 30.0
RANGE_RSI_HIGH = 70.0
MAX_KLINES = 1500  # Binance USDⓈ-M /fapi/v1/klines limit


def ema_cross_signal(
    candles: Sequence[Candle],
    fast: int = 9,
    slow: int = 21,
) -> Optional[str]:
    """Return "LONG", "SHORT" or None.

    LONG  when EMA(fast) crosses from at/below EMA(slow) to above it.
    SHORT when EMA(fast) crosses from at/above EMA(slow) to below it.

    The caller must pass CLOSED candles only. The signal is checked on the
    last two candles (previous candle vs newest closed candle).
    """
    if fast < 2 or slow <= fast:
        raise ValueError("fast must be 2 or more and slow must be larger than fast")
    closes = [float(c.close) for c in candles]
    if len(closes) < slow + 2:
        return None
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    prev_fast, prev_slow = fast_ema[-2], slow_ema[-2]
    curr_fast, curr_slow = fast_ema[-1], slow_ema[-1]
    if None in (prev_fast, prev_slow, curr_fast, curr_slow):
        return None
    if prev_fast <= prev_slow and curr_fast > curr_slow:
        return "LONG"
    if prev_fast >= prev_slow and curr_fast < curr_slow:
        return "SHORT"
    return None


class Strategy:
    """Base class for entry strategies."""

    name: str = ""

    def candles_needed(self, cfg) -> int:
        """How many closed execution candles the strategy wants (its history window)."""
        raise NotImplementedError

    def min_candles(self, cfg) -> int:
        """The smallest number of closed candles that can give a valid answer."""
        return self.candles_needed(cfg)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        """Return "LONG", "SHORT" or None for the newest closed candle."""
        raise NotImplementedError

    def describe(self, cfg) -> str:
        """Short text for logs."""
        return self.name

    def entry_level(self, candles: Sequence[Candle], cfg, direction: str) -> Optional[float]:
        """Price level for a resting limit entry; None = use the market price."""
        return None


class EmaCrossStrategy(Strategy):
    """EMA(fast) crosses EMA(slow). Same rule as the original bot."""

    name = "ema_cross"

    def candles_needed(self, cfg) -> int:
        return max(cfg.ema_slow + 60, 120)

    def min_candles(self, cfg) -> int:
        return max(cfg.ema_slow + 2, cfg.atr_period + 1)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        return ema_cross_signal(candles, cfg.ema_fast, cfg.ema_slow)

    def describe(self, cfg) -> str:
        return f"EMA({cfg.ema_fast}) cross EMA({cfg.ema_slow})"


class EmaHtfTrendStrategy(Strategy):
    """EMA cross on the execution timeframe, filtered by the higher-timeframe trend.

    Trend is measured on closed HTF candles: LONG only when the last closed HTF
    candle closed above its EMA(HTF_EMA_PERIOD); SHORT only when it closed below.
    """

    name = "ema_htf"

    def _bars_per_htf(self, cfg) -> int:
        exec_ms = timeframe_ms(cfg.timeframe)
        htf_ms = timeframe_ms(cfg.htf_timeframe)
        if htf_ms <= exec_ms or htf_ms % exec_ms != 0:
            raise ValueError(
                f"HTF timeframe {cfg.htf_timeframe!r} must be larger than {cfg.timeframe!r} "
                "and a whole multiple of it"
            )
        return htf_ms // exec_ms

    def candles_needed(self, cfg) -> int:
        return (cfg.htf_ema_period + 2) * self._bars_per_htf(cfg)

    def min_candles(self, cfg) -> int:
        return (cfg.htf_ema_period + 1) * self._bars_per_htf(cfg)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        signal = ema_cross_signal(candles, cfg.ema_fast, cfg.ema_slow)
        if signal is None:
            return None
        htf = resample_candles(candles, cfg.timeframe, cfg.htf_timeframe)
        if len(htf) < cfg.htf_ema_period:
            return None
        htf_closes = [c.close for c in htf]
        htf_ema = ema(htf_closes, cfg.htf_ema_period)[-1]
        if htf_ema is None:
            return None
        last_close = htf_closes[-1]
        if signal == "LONG" and last_close > htf_ema:
            return "LONG"
        if signal == "SHORT" and last_close < htf_ema:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return (
            f"EMA({cfg.ema_fast}) cross EMA({cfg.ema_slow}) + "
            f"{cfg.htf_timeframe} EMA({cfg.htf_ema_period}) trend filter"
        )


class EmaAdxStrategy(Strategy):
    """EMA cross, skipped when ADX is below ADX_MIN (no trend / chop filter)."""

    name = "ema_adx"

    def candles_needed(self, cfg) -> int:
        return max(cfg.ema_slow + 60, 120, 2 * cfg.adx_period + 30)

    def min_candles(self, cfg) -> int:
        return max(cfg.ema_slow + 2, cfg.atr_period + 1, 2 * cfg.adx_period)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        signal = ema_cross_signal(candles, cfg.ema_fast, cfg.ema_slow)
        if signal is None:
            return None
        highs = [c.high for c in candles]
        lows = [c.low for c in candles]
        closes = [c.close for c in candles]
        adx_value = adx(highs, lows, closes, cfg.adx_period)[-1]
        if adx_value is None or adx_value < cfg.adx_min:
            return None
        return signal

    def describe(self, cfg) -> str:
        return (
            f"EMA({cfg.ema_fast}) cross EMA({cfg.ema_slow}) + "
            f"ADX({cfg.adx_period}) >= {cfg.adx_min:g}"
        )


class DonchianBreakoutStrategy(Strategy):
    """Close breaks out of the previous DONCHIAN_LOOKBACK-candle high/low range."""

    name = "donchian"

    def candles_needed(self, cfg) -> int:
        return max(cfg.donchian_lookback + 5, 120)

    def min_candles(self, cfg) -> int:
        return max(cfg.donchian_lookback + 1, cfg.atr_period + 1)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        lookback = int(cfg.donchian_lookback)
        if len(candles) < lookback + 1:
            return None
        window = candles[-(lookback + 1):-1]  # the previous lookback candles, newest candle excluded
        prior_high = max(c.high for c in window)
        prior_low = min(c.low for c in window)
        last_close = candles[-1].close
        if last_close > prior_high:
            return "LONG"
        if last_close < prior_low:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return f"Donchian({cfg.donchian_lookback}) breakout"


class EmaPullbackStrategy(Strategy):
    """Trend-following pullback entry (fixed lengths, see module constants).

    LONG:  EMA(50) > EMA(200), RSI(14) was at or below 40 in the previous 3
           closed candles, and the newest close crosses back above EMA(20).
    SHORT: EMA(50) < EMA(200), RSI(14) was at or above 60, and the newest close
           crosses back below EMA(20).
    """

    name = "ema_pullback"

    def candles_needed(self, cfg) -> int:
        return max(PULLBACK_TREND_SLOW + 60, 120)

    def min_candles(self, cfg) -> int:
        return max(PULLBACK_TREND_SLOW, PULLBACK_RSI_PERIOD + PULLBACK_RSI_LOOKBACK + 2)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        closes = [float(c.close) for c in candles]
        if len(closes) < self.min_candles(cfg):
            return None
        fast = ema(closes, PULLBACK_TREND_FAST)
        slow = ema(closes, PULLBACK_TREND_SLOW)
        entry_ema = ema(closes, PULLBACK_ENTRY_EMA)
        rsi_values = rsi(closes, PULLBACK_RSI_PERIOD)
        if fast[-1] is None or slow[-1] is None or entry_ema[-1] is None or entry_ema[-2] is None:
            return None
        prior_rsi = [v for v in rsi_values[-(PULLBACK_RSI_LOOKBACK + 1):-1] if v is not None]
        if not prior_rsi:
            return None
        reclaim_up = closes[-2] <= entry_ema[-2] and closes[-1] > entry_ema[-1]
        reclaim_down = closes[-2] >= entry_ema[-2] and closes[-1] < entry_ema[-1]
        if fast[-1] > slow[-1] and reclaim_up and min(prior_rsi) <= PULLBACK_RSI_LONG:
            return "LONG"
        if fast[-1] < slow[-1] and reclaim_down and max(prior_rsi) >= PULLBACK_RSI_SHORT:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return (
            f"EMA({PULLBACK_TREND_FAST}/{PULLBACK_TREND_SLOW}) trend + RSI({PULLBACK_RSI_PERIOD}) pullback "
            f"+ EMA({PULLBACK_ENTRY_EMA}) reclaim"
        )


class BreakoutVolumeStrategy(Strategy):
    """Donchian(20) close breakout with a volume expansion filter (1.5x the 20-bar average)."""

    name = "breakout_vol"

    def candles_needed(self, cfg) -> int:
        return max(BREAKOUT_LOOKBACK + BREAKOUT_VOLUME_LOOKBACK + 10, 120)

    def min_candles(self, cfg) -> int:
        return max(BREAKOUT_LOOKBACK, BREAKOUT_VOLUME_LOOKBACK, cfg.atr_period) + 1

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        need = max(BREAKOUT_LOOKBACK, BREAKOUT_VOLUME_LOOKBACK) + 1
        if len(candles) < need:
            return None
        price_window = candles[-(BREAKOUT_LOOKBACK + 1):-1]
        prior_high = max(c.high for c in price_window)
        prior_low = min(c.low for c in price_window)
        volume_window = candles[-(BREAKOUT_VOLUME_LOOKBACK + 1):-1]
        avg_volume = sum(c.volume for c in volume_window) / len(volume_window)
        last = candles[-1]
        if avg_volume <= 0 or last.volume <= BREAKOUT_VOLUME_MULT * avg_volume:
            return None
        if last.close > prior_high:
            return "LONG"
        if last.close < prior_low:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return (
            f"Donchian({BREAKOUT_LOOKBACK}) breakout + volume > "
            f"{BREAKOUT_VOLUME_MULT:g} x {BREAKOUT_VOLUME_LOOKBACK}-bar average"
        )


class RangeReversionStrategy(Strategy):
    """Mean reversion inside a range, only in the direction of the EMA(200) trend.

    LONG:  close above EMA(200) (uptrend), ADX(14) < 20 (range), close below the
           lower Bollinger(20, 2) band and RSI(14) < 30.
    SHORT: mirror image in a downtrend (close below EMA(200), upper band, RSI > 70).
    """

    name = "range_reversion"

    def candles_needed(self, cfg) -> int:
        return max(RANGE_TREND_EMA + 60, 2 * RANGE_ADX_PERIOD + 30, 120)

    def min_candles(self, cfg) -> int:
        return max(RANGE_TREND_EMA, RANGE_BB_PERIOD, 2 * RANGE_ADX_PERIOD) + 1

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        closes = [float(c.close) for c in candles]
        if len(closes) < self.min_candles(cfg):
            return None
        trend = ema(closes, RANGE_TREND_EMA)[-1]
        if trend is None:
            return None
        _, upper, lower = bollinger_bands(closes, RANGE_BB_PERIOD, RANGE_BB_STD)
        if upper[-1] is None or lower[-1] is None:
            return None
        adx_value = adx(
            [c.high for c in candles], [c.low for c in candles], closes, RANGE_ADX_PERIOD
        )[-1]
        rsi_value = rsi(closes, RANGE_RSI_PERIOD)[-1]
        if adx_value is None or adx_value >= RANGE_ADX_MAX or rsi_value is None:
            return None
        last = closes[-1]
        if last > trend and last < lower[-1] and rsi_value < RANGE_RSI_LOW:
            return "LONG"
        if last < trend and last > upper[-1] and rsi_value > RANGE_RSI_HIGH:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return (
            f"Bollinger({RANGE_BB_PERIOD}, {RANGE_BB_STD:g}) + RSI({RANGE_RSI_PERIOD}) reversion, "
            f"ADX({RANGE_ADX_PERIOD}) < {RANGE_ADX_MAX:g}, EMA({RANGE_TREND_EMA}) trend filter"
        )


class DonchianDailyTrendStrategy(Strategy):
    """Wide-stop trend preset from the portfolio walk-forward study (2026-12).

    LONG:  close crosses from at/below the prior DONCHIAN_LOOKBACK-bar high to above it,
           and the last completed higher-timeframe candle closed above its EMA(HTF_EMA_PERIOD).
    SHORT: mirror image (cross below the prior low, HTF close below its EMA).
    One signal per crossing (not one signal on every bar spent outside the channel).
    Exit stays the common rule: stop = STOP_ATR_MULTIPLIER x ATR, take = 2 x stop.
    """

    name = "donchian_daily"

    def _bars_per_htf(self, cfg) -> int:
        exec_ms = timeframe_ms(cfg.timeframe)
        htf_ms = timeframe_ms(cfg.htf_timeframe)
        if htf_ms <= exec_ms or htf_ms % exec_ms != 0:
            raise ValueError(
                f"HTF timeframe {cfg.htf_timeframe!r} must be larger than {cfg.timeframe!r} "
                "and a whole multiple of it"
            )
        return htf_ms // exec_ms

    def candles_needed(self, cfg) -> int:
        return (cfg.htf_ema_period + 2) * self._bars_per_htf(cfg)

    def min_candles(self, cfg) -> int:
        return (cfg.htf_ema_period + 1) * self._bars_per_htf(cfg)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        lookback = int(cfg.donchian_lookback)
        if len(candles) < lookback + 2:
            return None
        prior = candles[-(lookback + 1):-1]
        prev_prior = candles[-(lookback + 2):-2]
        prior_high = max(c.high for c in prior)
        prior_low = min(c.low for c in prior)
        prev_high = max(c.high for c in prev_prior)
        prev_low = min(c.low for c in prev_prior)
        last = candles[-1]
        prev = candles[-2]
        long_break = last.close > prior_high and prev.close <= prev_high
        short_break = last.close < prior_low and prev.close >= prev_low
        if not long_break and not short_break:
            return None
        htf = resample_candles(candles, cfg.timeframe, cfg.htf_timeframe)
        if len(htf) < cfg.htf_ema_period:
            return None
        htf_closes = [c.close for c in htf]
        htf_ema = ema(htf_closes, cfg.htf_ema_period)[-1]
        if htf_ema is None:
            return None
        htf_close = htf_closes[-1]
        if long_break and htf_close > htf_ema:
            return "LONG"
        if short_break and htf_close < htf_ema:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return (
            f"Donchian({cfg.donchian_lookback}) breakout + "
            f"{cfg.htf_timeframe} EMA({cfg.htf_ema_period}) trend filter"
        )


class Ema20PullbackDailyStrategy(Strategy):
    """EMA(20) pullback reclaim with a higher-timeframe EMA trend filter (2026-12 study).

    LONG:  close crosses from at/below EMA(20) to above it, and the last completed
           higher-timeframe candle closed above its EMA(HTF_EMA_PERIOD).
    SHORT: mirror image. Same exit rule as every strategy: stop = STOP_ATR_MULTIPLIER
    x ATR, take = 2 x stop distance (1:2).
    Preset: TIMEFRAME=4h, HTF_TIMEFRAME=1d, HTF_EMA_PERIOD=200, STOP_ATR_MULTIPLIER=2.0,
    MAX_OPEN_POSITIONS=5.
    """

    name = "ema20_pullback_daily"

    def _bars_per_htf(self, cfg) -> int:
        exec_ms = timeframe_ms(cfg.timeframe)
        htf_ms = timeframe_ms(cfg.htf_timeframe)
        if htf_ms <= exec_ms or htf_ms % exec_ms != 0:
            raise ValueError(
                f"HTF timeframe {cfg.htf_timeframe!r} must be larger than {cfg.timeframe!r} "
                "and a whole multiple of it"
            )
        return htf_ms // exec_ms

    def candles_needed(self, cfg) -> int:
        return max((cfg.htf_ema_period + 2) * self._bars_per_htf(cfg), 40)

    def min_candles(self, cfg) -> int:
        return max((cfg.htf_ema_period + 1) * self._bars_per_htf(cfg), 21)

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        closes = [float(c.close) for c in candles]
        if len(closes) < self.min_candles(cfg):
            return None
        ema20 = ema(closes, 20)
        if ema20[-1] is None or ema20[-2] is None:
            return None
        long_cross = closes[-2] <= ema20[-2] and closes[-1] > ema20[-1]
        short_cross = closes[-2] >= ema20[-2] and closes[-1] < ema20[-1]
        if not long_cross and not short_cross:
            return None
        htf = resample_candles(candles, cfg.timeframe, cfg.htf_timeframe)
        if len(htf) < cfg.htf_ema_period:
            return None
        htf_closes = [c.close for c in htf]
        htf_ema = ema(htf_closes, cfg.htf_ema_period)[-1]
        if htf_ema is None:
            return None
        last_htf = htf_closes[-1]
        if long_cross and last_htf > htf_ema:
            return "LONG"
        if short_cross and last_htf < htf_ema:
            return "SHORT"
        return None

    def describe(self, cfg) -> str:
        return (
            f"EMA(20) pullback reclaim + {cfg.htf_timeframe} EMA({cfg.htf_ema_period}) trend filter"
        )


class HighWinRateStrategy(Strategy):
    """High win rate preset (R4_ALL50): EMA20 pullback setup in a strong daily trend.

    LONG:  close > EMA(20); daily close > daily EMA(HTF_EMA_PERIOD); daily EMA
           rose over the last HIGH_WIN_SLOPE_LOOKBACK daily bars; ADX >= ADX_MIN
           on the execution timeframe.
    SHORT: mirror image. The entry is a resting limit order handled by the engine
    (see LIMIT_ENTRY_ENABLED / LIMIT_OFFSET_ATR / LIMIT_PAD_ATR); the take target
    and stop come from risk.calculate_stop_take with TAKE_R_MULTIPLIER.
    """

    name = "high_win_rate"

    def _bars_per_htf(self, cfg) -> int:
        exec_ms = timeframe_ms(cfg.timeframe)
        htf_ms = timeframe_ms(cfg.htf_timeframe)
        if htf_ms <= exec_ms or htf_ms % exec_ms != 0:
            raise ValueError(
                f"HTF timeframe {cfg.htf_timeframe!r} must be larger than {cfg.timeframe!r} "
                "and a whole multiple of it"
            )
        return htf_ms // exec_ms

    def candles_needed(self, cfg) -> int:
        return max((cfg.htf_ema_period + HIGH_WIN_SLOPE_LOOKBACK + 2) * self._bars_per_htf(cfg), 40)

    def min_candles(self, cfg) -> int:
        return max(
            (cfg.htf_ema_period + HIGH_WIN_SLOPE_LOOKBACK + 1) * self._bars_per_htf(cfg),
            HIGH_WIN_ENTRY_EMA + 1,
            2 * cfg.adx_period,
        )

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        closes = [float(c.close) for c in candles]
        if len(closes) < self.min_candles(cfg):
            return None
        ema20 = ema(closes, HIGH_WIN_ENTRY_EMA)[-1]
        if ema20 is None:
            return None
        adx_value = adx(
            [c.high for c in candles], [c.low for c in candles], closes, cfg.adx_period
        )[-1]
        if adx_value is None or adx_value < cfg.adx_min:
            return None
        htf = resample_candles(candles, cfg.timeframe, cfg.htf_timeframe)
        need = cfg.htf_ema_period + HIGH_WIN_SLOPE_LOOKBACK
        if len(htf) < need:
            return None
        htf_closes = [float(c.close) for c in htf]
        htf_ema = ema(htf_closes, cfg.htf_ema_period)
        ema_now = htf_ema[-1]
        ema_prev = htf_ema[-1 - HIGH_WIN_SLOPE_LOOKBACK]
        if ema_now is None or ema_prev is None:
            return None
        last_htf_close = htf_closes[-1]
        if last_htf_close > ema_now and ema_now > ema_prev and closes[-1] > ema20:
            return "LONG"
        if last_htf_close < ema_now and ema_now < ema_prev and closes[-1] < ema20:
            return "SHORT"
        return None

    def entry_level(self, candles: Sequence[Candle], cfg, direction: str) -> Optional[float]:
        closes = [float(c.close) for c in candles]
        if len(closes) < HIGH_WIN_ENTRY_EMA:
            return None
        return ema(closes, HIGH_WIN_ENTRY_EMA)[-1]

    def describe(self, cfg) -> str:
        return (
            f"High win rate preset: EMA({HIGH_WIN_ENTRY_EMA}) pullback setup + "
            f"{cfg.htf_timeframe} EMA({cfg.htf_ema_period}) slope ({HIGH_WIN_SLOPE_LOOKBACK} bars) "
            f"+ ADX({cfg.adx_period}) >= {cfg.adx_min:g}"
        )



class HighWinRateEnsembleStrategy(Strategy):
    """High win rate ensemble (round 7): pa20 slope OR pa50 slope OR 2-bar inside bar.

    LONG if any of:
      a) close > EMA(20); daily close > daily EMA(HTF_EMA_PERIOD); daily EMA rose
         over the last HIGH_WIN_SLOPE_LOOKBACK daily bars; ADX >= ADX_MIN.
      b) close > EMA(50); same daily conditions; ADX >= ADX_MIN.
      c) the previous bar is an inside bar (high < prior high, low > prior low) and
         the newest close breaks above that inside bar's high; daily close above
         daily EMA(HTF_EMA_PERIOD). No ADX gate for the inside bar.
    SHORT: mirror image. Entry is a resting limit order at EMA(20) (handled by the
    engine via LIMIT_ENTRY_ENABLED / LIMIT_OFFSET_ATR). Stop/target from risk.
    """
    name = "high_win_rate_ensemble"

    def _bars_per_htf(self, cfg) -> int:
        exec_ms = timeframe_ms(cfg.timeframe)
        htf_ms = timeframe_ms(cfg.htf_timeframe)
        if htf_ms <= exec_ms or htf_ms % exec_ms != 0:
            raise ValueError(
                f"HTF timeframe {cfg.htf_timeframe!r} must be larger than {cfg.timeframe!r} "
                "and a whole multiple of it"
            )
        return htf_ms // exec_ms

    def candles_needed(self, cfg) -> int:
        return max((cfg.htf_ema_period + HIGH_WIN_SLOPE_LOOKBACK + 2) * self._bars_per_htf(cfg), 40)

    def min_candles(self, cfg) -> int:
        return max(
            (cfg.htf_ema_period + HIGH_WIN_SLOPE_LOOKBACK + 1) * self._bars_per_htf(cfg),
            HIGH_WIN_ENTRY_EMA + 1,
            2 * cfg.adx_period,
        )

    def _daily_uptrend(self, candles, cfg):
        htf = resample_candles(candles, cfg.timeframe, cfg.htf_timeframe)
        need = cfg.htf_ema_period + HIGH_WIN_SLOPE_LOOKBACK
        if len(htf) < need:
            return None  # None = unknown
        htf_closes = [float(c.close) for c in htf]
        htf_ema = ema(htf_closes, cfg.htf_ema_period)
        ema_now = htf_ema[-1]
        ema_prev = htf_ema[-1 - HIGH_WIN_SLOPE_LOOKBACK]
        if ema_now is None or ema_prev is None:
            return None
        last = htf_closes[-1]
        if last > ema_now and ema_now > ema_prev:
            return "LONG"
        if last < ema_now and ema_now < ema_prev:
            return "SHORT"
        return None

    def evaluate(self, candles: Sequence[Candle], cfg) -> Optional[str]:
        closes = [float(c.close) for c in candles]
        if len(closes) < self.min_candles(cfg):
            return None
        trend = self._daily_uptrend(candles, cfg)
        if trend is None:
            return None
        if trend == "LONG":
            ema20 = ema(closes, HIGH_WIN_ENTRY_EMA)[-1]
            ema50 = ema(closes, 50)[-1]
            adx_value = adx([c.high for c in candles], [c.low for c in candles], closes, cfg.adx_period)[-1]
            adx_ok = adx_value is not None and adx_value >= cfg.adx_min
            # pa20 slope
            if ema20 is not None and closes[-1] > ema20 and adx_ok:
                return "LONG"
            # pa50 slope
            if ema50 is not None and closes[-1] > ema50 and adx_ok:
                return "LONG"
            # 2-bar inside bar
            if len(candles) >= 3:
                prev = candles[-2]
                prior = candles[-3]
                if prev.high < prior.high and prev.low > prior.low and closes[-1] > prev.high:
                    return "LONG"
            return None
        # SHORT
        ema20 = ema(closes, HIGH_WIN_ENTRY_EMA)[-1]
        ema50 = ema(closes, 50)[-1]
        adx_value = adx([c.high for c in candles], [c.low for c in candles], closes, cfg.adx_period)[-1]
        adx_ok = adx_value is not None and adx_value >= cfg.adx_min
        if ema20 is not None and closes[-1] < ema20 and adx_ok:
            return "SHORT"
        if ema50 is not None and closes[-1] < ema50 and adx_ok:
            return "SHORT"
        if len(candles) >= 3:
            prev = candles[-2]
            prior = candles[-3]
            if prev.high < prior.high and prev.low > prior.low and closes[-1] < prev.low:
                return "SHORT"
        return None

    def entry_level(self, candles: Sequence[Candle], cfg, direction: str) -> Optional[float]:
        closes = [float(c.close) for c in candles]
        if len(closes) < HIGH_WIN_ENTRY_EMA:
            return None
        return ema(closes, HIGH_WIN_ENTRY_EMA)[-1]

    def describe(self, cfg) -> str:
        return (
            "High win rate ensemble: pa20 slope OR pa50 slope OR 2-bar inside bar, "
            f"{cfg.htf_timeframe} EMA({cfg.htf_ema_period}) slope + ADX({cfg.adx_period}) >= {cfg.adx_min:g} (inside bar: daily trend only)"
        )


_REGISTRY = {
    "ema_cross": EmaCrossStrategy,
    "ema_htf": EmaHtfTrendStrategy,
    "ema_adx": EmaAdxStrategy,
    "donchian": DonchianBreakoutStrategy,
    "ema_pullback": EmaPullbackStrategy,
    "breakout_vol": BreakoutVolumeStrategy,
    "range_reversion": RangeReversionStrategy,
    "donchian_daily": DonchianDailyTrendStrategy,
    "ema20_pullback_daily": Ema20PullbackDailyStrategy,
    "high_win_rate": HighWinRateStrategy,
    "high_win_rate_ensemble": HighWinRateEnsembleStrategy,
}


def build_strategy(cfg) -> Strategy:
    """Create the strategy selected by ``cfg.strategy``."""
    name = str(getattr(cfg, "strategy", "ema_cross") or "ema_cross").lower()
    if name not in _REGISTRY:
        raise ValueError(f"unknown strategy {name!r}. Choose one of: {', '.join(STRATEGY_NAMES)}")
    strategy = _REGISTRY[name]()
    needed = strategy.candles_needed(cfg)
    if needed > MAX_KLINES - 2:
        raise ValueError(
            f"strategy {name} needs {needed} closed candles of {cfg.timeframe}, but Binance returns "
            f"at most {MAX_KLINES - 2} usable candles per request. Use a higher TIMEFRAME or lower "
            "the lookback/EMA settings."
        )
    return strategy
