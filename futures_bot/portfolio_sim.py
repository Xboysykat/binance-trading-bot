"""Fast portfolio walk-forward simulator for the wide-stop / high-frequency study.

Plain arrays (``array`` module) + pure Python so 40 pairs x 5 years of 5m candles
fit in memory and run in minutes. Every entry still goes through the same risk
code as the live bot:

  * ``risk.calculate_stop_take``  -> 1:2 stop/take, stop wins if a bar touches both
  * ``risk.select_leverage``      -> volatility check, at most 5x
  * ``risk.calculate_position_size`` -> risk budget from the current balance,
    never more than 2% of the balance at entry, margin from the free balance,
    so the whole portfolio shares one account

One account, several pairs:
  * entry at the OPEN of the bar after the signal bar (no slippage)
  * fees on entry and exit notional (default 0.0005 per side)
  * at most ``max_positions`` open trades at once (signals beyond the cap are skipped)
  * one open trade per pair
  * last open trade is closed at the last bar close (reason "END")

Optional stop management (variants W5, W6 only):
  * "be"    after price reaches +1R (bar high/low), move the stop to the entry price
  * "trail" after price reaches +1R, trail the stop at ``trail_atr`` x ATR(entry)
    behind the best close since entry
The 2R take profit never moves. Stop changes apply from the NEXT bar (no look-ahead).
"""

from __future__ import annotations

import math
from array import array
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Dict, List, Optional, Sequence, Tuple

from .backtest import BacktestTrade, guard_failures
from .exchange import SymbolRules
from .risk import (
    HARD_MAX_RISK_PCT,
    StopTake,
    calculate_position_size,
    calculate_stop_take,
    select_leverage,
)

DAY_MS = 86_400_000
NAN = float("nan")

SIGNAL_KEYS = (
    "don20", "don20_ema200", "don55", "don55_daily200", "macd_ema200",
    "pa20_daily200", "pa20_daily200_sess", "sq_bo_daily200",
    "vol_bo_sess", "range_mr_daily200",
    "pa20_daily200_limit", "pa20_daily200_regime", "don20_limit",
    "pa20_daily200_slope",
    "pa50_daily200_slope", "bb_touch_daily200", "don20_pb_daily200",
    "ib2_daily200", "ens_all",
    "combo_20_50", "combo_20_50_don", "combo_20_50_ib",
    "en1", "en1_a20", "en1_a30", "en1_ib3", "en1_a35",
)

# Maker / taker fee rates for the fee-wall study (round 3):
#   resting limit entry and limit take-profit pay the maker fee (0.02% per side);
#   market entry, market stop and end-of-period close pay the taker fee (0.05%).
MAKER_FEE_RATE = 0.0002
TAKER_FEE_RATE = 0.0005

# Strong-session filter (signal candle open time, UTC): 07:00 <= hour < 16:00.
# Chosen before the run: covers the London open and the London/New York overlap;
# excludes the thin late-Asia and overnight hours.
SESSION_START_HOUR = 7
SESSION_END_HOUR = 16


# ---------------------------------------------------------------------------
# Indicator helpers (compact arrays, NaN before warm-up)
# ---------------------------------------------------------------------------


def _nan_array(n: int) -> array:
    return array("d", [NAN]) * n


def ema_array(values: Sequence[float], period: int) -> array:
    """EMA with SMA seed; same definition as indicators.ema (NaN before warm-up)."""
    n = len(values)
    out = _nan_array(n)
    if period < 1 or n < period:
        return out
    seed = 0.0
    for i in range(period):
        seed += values[i]
    prev = seed / period
    out[period - 1] = prev
    k = 2.0 / (period + 1.0)
    rest = 1.0 - k
    for i in range(period, n):
        prev = values[i] * k + prev * rest
        out[i] = prev
    return out


def atr_array(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14) -> array:
    """Wilder ATR; first value at index ``period`` (same as indicators.atr)."""
    n = len(closes)
    out = _nan_array(n)
    if n < period + 1:
        return out
    trs = array("d", [0.0]) * n
    trs[0] = highs[0] - lows[0]
    for i in range(1, n):
        hl = highs[i] - lows[i]
        hc = highs[i] - closes[i - 1]
        if hc < 0.0:
            hc = -hc
        lc = lows[i] - closes[i - 1]
        if lc < 0.0:
            lc = -lc
        tr = hl
        if hc > tr:
            tr = hc
        if lc > tr:
            tr = lc
        trs[i] = tr
    total = 0.0
    for i in range(1, period + 1):
        total += trs[i]
    prev = total / period
    out[period] = prev
    pm1 = period - 1
    for i in range(period + 1, n):
        prev = (prev * pm1 + trs[i]) / period
        out[i] = prev
    return out


def rolling_max_prev(values: Sequence[float], n: int) -> array:
    """out[k] = max(values[k-n .. k-1]); NaN before enough history."""
    length = len(values)
    out = _nan_array(length)
    dq: deque = deque()
    for k in range(length):
        j = k - 1
        if j >= 0:
            v = values[j]
            while dq and values[dq[-1]] <= v:
                dq.pop()
            dq.append(j)
        cutoff = k - n
        while dq and dq[0] < cutoff:
            dq.popleft()
        if dq and k >= n:
            out[k] = values[dq[0]]
    return out


def rolling_min_prev(values: Sequence[float], n: int) -> array:
    length = len(values)
    out = _nan_array(length)
    dq: deque = deque()
    for k in range(length):
        j = k - 1
        if j >= 0:
            v = values[j]
            while dq and values[dq[-1]] >= v:
                dq.pop()
            dq.append(j)
        cutoff = k - n
        while dq and dq[0] < cutoff:
            dq.popleft()
        if dq and k >= n:
            out[k] = values[dq[0]]
    return out


def rolling_max_incl(values: Sequence[float], n: int) -> array:
    """out[k] = max(values[k-n+1 .. k]); NaN before enough history."""
    length = len(values)
    out = _nan_array(length)
    dq: deque = deque()
    for k in range(length):
        v = values[k]
        while dq and values[dq[-1]] <= v:
            dq.pop()
        dq.append(k)
        cutoff = k - n + 1
        while dq and dq[0] < cutoff:
            dq.popleft()
        if k >= n - 1:
            out[k] = values[dq[0]]
    return out


def rolling_min_incl(values: Sequence[float], n: int) -> array:
    length = len(values)
    out = _nan_array(length)
    dq: deque = deque()
    for k in range(length):
        v = values[k]
        while dq and values[dq[-1]] >= v:
            dq.pop()
        dq.append(k)
        cutoff = k - n + 1
        while dq and dq[0] < cutoff:
            dq.popleft()
        if k >= n - 1:
            out[k] = values[dq[0]]
    return out


def rsi_array(closes: Sequence[float], period: int = 14) -> array:
    """Wilder RSI; same definition as indicators.rsi (NaN before warm-up)."""
    n = len(closes)
    out = _nan_array(n)
    if n < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        if ch > 0:
            gains += ch
        else:
            losses -= ch
    ag = gains / period
    al = losses / period
    out[period] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    pm1 = period - 1
    for i in range(period + 1, n):
        ch = closes[i] - closes[i - 1]
        g = ch if ch > 0 else 0.0
        lo = -ch if ch < 0 else 0.0
        ag = (ag * pm1 + g) / period
        al = (al * pm1 + lo) / period
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def adx_array(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> array:
    """Wilder ADX; same definition as indicators.adx (NaN before warm-up)."""
    n = len(closes)
    out = _nan_array(n)
    if n < 2 * period:
        return out
    tr = array("d", [0.0]) * n
    plus_dm = array("d", [0.0]) * n
    minus_dm = array("d", [0.0]) * n
    for i in range(1, n):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        if up_move > down_move and up_move > 0:
            plus_dm[i] = up_move
        if down_move > up_move and down_move > 0:
            minus_dm[i] = down_move
        hl = highs[i] - lows[i]
        hc = highs[i] - closes[i - 1]
        if hc < 0:
            hc = -hc
        lc = lows[i] - closes[i - 1]
        if lc < 0:
            lc = -lc
        m = hl if hl >= hc else hc
        tr[i] = m if m >= lc else lc
    tr_s = 0.0
    p_s = 0.0
    m_s = 0.0
    for i in range(1, period + 1):
        tr_s += tr[i]
        p_s += plus_dm[i]
        m_s += minus_dm[i]
    dx = _nan_array(n)

    def _dx(p: float, m: float, a: float) -> float:
        if a <= 0:
            return 0.0
        pdi = 100.0 * p / a
        mdi = 100.0 * m / a
        if pdi + mdi <= 0:
            return 0.0
        return 100.0 * abs(pdi - mdi) / (pdi + mdi)

    dx[period] = _dx(p_s, m_s, tr_s)
    for i in range(period + 1, n):
        tr_s = tr_s - tr_s / period + tr[i]
        p_s = p_s - p_s / period + plus_dm[i]
        m_s = m_s - m_s / period + minus_dm[i]
        dx[i] = _dx(p_s, m_s, tr_s)
    first = 2 * period - 1
    total = 0.0
    for i in range(period, first + 1):
        total += dx[i]
    prev = total / period
    out[first] = prev
    pm1 = period - 1
    for i in range(2 * period, n):
        prev = (prev * pm1 + dx[i]) / period
        out[i] = prev
    return out


def bollinger_arrays(closes: Sequence[float], period: int = 20, num_std: float = 2.0) -> Tuple[array, array, array]:
    """Bollinger middle/upper/lower with a rolling sum (NaN before warm-up)."""
    n = len(closes)
    mid = _nan_array(n)
    up = _nan_array(n)
    lo = _nan_array(n)
    if n < period:
        return mid, up, lo
    s = 0.0
    ss = 0.0
    for i in range(n):
        v = closes[i]
        s += v
        ss += v * v
        if i >= period:
            old = closes[i - period]
            s -= old
            ss -= old * old
        if i >= period - 1:
            mean = s / period
            var = ss / period - mean * mean
            if var < 0.0:
                var = 0.0
            sd = math.sqrt(var)
            mid[i] = mean
            up[i] = mean + num_std * sd
            lo[i] = mean - num_std * sd
    return mid, up, lo


def rolling_mean_prev(values: Sequence[float], n: int) -> array:
    """out[k] = mean(values[k-n .. k-1]); NaN before warm-up or if the window has NaN."""
    length = len(values)
    out = _nan_array(length)
    dq: deque = deque()
    s = 0.0
    nans = 0
    for i in range(length):
        if i >= n and nans == 0:
            out[i] = s / n
        v = values[i]
        dq.append(v)
        if v != v:
            nans += 1
        else:
            s += v
        if len(dq) > n:
            old = dq.popleft()
            if old != old:
                nans -= 1
            else:
                s -= old
    return out


def macd_arrays(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[array, array]:
    n = len(closes)
    line = _nan_array(n)
    sig = _nan_array(n)
    ef = ema_array(closes, fast)
    es = ema_array(closes, slow)
    start = slow - 1
    for i in range(start, n):
        line[i] = ef[i] - es[i]
    first_sig = start + signal - 1
    if n > first_sig:
        total = 0.0
        for i in range(start, first_sig + 1):
            total += line[i]
        prev = total / signal
        sig[first_sig] = prev
        k = 2.0 / (signal + 1.0)
        rest = 1.0 - k
        for i in range(first_sig + 1, n):
            prev = line[i] * k + prev * rest
            sig[i] = prev
    return line, sig


# ---------------------------------------------------------------------------
# Signal builders (bytearray: 0 none, 1 LONG, 2 SHORT)
# ---------------------------------------------------------------------------


def _breakout_signal(c: Sequence[float], hi_prior: array, lo_prior: array) -> bytearray:
    """Donchian breakout EVENT: close crosses from at/below the prior high to above it.

    One signal per crossing, not one signal on every bar spent above the channel.
    """
    n = len(c)
    out = bytearray(n)
    for i in range(1, n):
        h = hi_prior[i]
        if h != h:
            continue
        v = c[i]
        prev_c = c[i - 1]
        prev_h = hi_prior[i - 1]
        if v > h and prev_h == prev_h and prev_c <= prev_h:
            out[i] = 1
            continue
        l = lo_prior[i]
        prev_l = lo_prior[i - 1]
        if l == l and prev_l == prev_l and v < l and prev_c >= prev_l:
            out[i] = 2
    return out


def _trend_from_ema(c: Sequence[float], ema_vals: array) -> bytearray:
    n = len(c)
    out = bytearray(n)
    for i in range(n):
        e = ema_vals[i]
        if e != e:
            continue
        v = c[i]
        if v > e:
            out[i] = 1
        elif v < e:
            out[i] = 2
    return out


def _apply_trend(sig: bytearray, trend: bytearray) -> bytearray:
    n = len(sig)
    out = bytearray(n)
    for i in range(n):
        s = sig[i]
        if s == 1 and trend[i] == 1:
            out[i] = 1
        elif s == 2 and trend[i] == 2:
            out[i] = 2
    return out


def _macd_cross_signal(line: array, sig: array, trend: bytearray) -> bytearray:
    n = len(line)
    out = bytearray(n)
    for i in range(1, n):
        l0 = line[i - 1]
        l1 = line[i]
        s0 = sig[i - 1]
        s1 = sig[i]
        if not (l0 == l0 and l1 == l1 and s0 == s0 and s1 == s1):
            continue
        if l0 <= s0 and l1 > s1:
            if trend[i] == 1:
                out[i] = 1
        elif l0 >= s0 and l1 < s1:
            if trend[i] == 2:
                out[i] = 2
    return out


def daily_trend_array(times: Sequence[int], closes: Sequence[float], tf_ms: int, period: int = 200) -> bytearray:
    """Higher-timeframe filter: daily close vs daily EMA(period), mapped to intraday bars.

    A 4h/15m/5m bar may use the daily value of its own day only when it is the last
    bar of that day (then the daily candle is complete at this bar's close). Other
    bars use the previous completed day. No look-ahead.
    """
    n = len(closes)
    day_ids: List[int] = []
    d_close: List[float] = []
    cur_day = -1
    last_close = 0.0
    for i in range(n):
        day = times[i] // DAY_MS
        if day != cur_day:
            if cur_day != -1:
                d_close.append(last_close)
            day_ids.append(day)
            cur_day = day
        last_close = closes[i]
    if cur_day != -1:
        d_close.append(last_close)
    dema = ema_array(array("d", d_close), period)
    dt = bytearray(len(day_ids))
    for j in range(len(day_ids)):
        e = dema[j]
        if e == e:
            if d_close[j] > e:
                dt[j] = 1
            elif d_close[j] < e:
                dt[j] = 2
    out = bytearray(n)
    nd = len(day_ids)
    j = 0
    for i in range(n):
        day = times[i] // DAY_MS
        while j + 1 < nd and day_ids[j + 1] <= day:
            j += 1
        last_bar_of_day = (times[i] + tf_ms) % DAY_MS == 0
        jj = j if last_bar_of_day else j - 1
        if jj >= 0 and jj < nd:
            out[i] = dt[jj]
    return out


def _round_tick(value: float, tick: float, mode=ROUND_HALF_UP) -> float:
    t = Decimal(str(tick))
    return float((Decimal(str(value)) / t).to_integral_value(rounding=mode) * t)


def daily_ema_strength_array(
    times: Sequence[int], closes: Sequence[float], tf_ms: int, fast: int = 50, slow: int = 200
) -> bytearray:
    """Strong higher-timeframe trend: close and fast EMA both on the same side of slow EMA.

    1 = close > slow EMA and fast EMA > slow EMA (strong up);
    2 = close < slow EMA and fast EMA < slow EMA (strong down); 0 otherwise.
    Uses completed daily candles only (same no-look-ahead rule as daily_trend_array).
    """
    n = len(closes)
    day_ids: List[int] = []
    d_close: List[float] = []
    cur_day = -1
    last_close = 0.0
    for i in range(n):
        day = times[i] // DAY_MS
        if day != cur_day:
            if cur_day != -1:
                d_close.append(last_close)
            day_ids.append(day)
            cur_day = day
        last_close = closes[i]
    if cur_day != -1:
        d_close.append(last_close)
    dema_fast = ema_array(array("d", d_close), fast)
    dema_slow = ema_array(array("d", d_close), slow)
    ds = bytearray(len(day_ids))
    for j in range(len(day_ids)):
        f = dema_fast[j]
        s = dema_slow[j]
        if f != f or s != s:
            continue
        c = d_close[j]
        if c > s and f > s:
            ds[j] = 1
        elif c < s and f < s:
            ds[j] = 2
    out = bytearray(n)
    nd = len(day_ids)
    j = 0
    for i in range(n):
        day = times[i] // DAY_MS
        while j + 1 < nd and day_ids[j + 1] <= day:
            j += 1
        last_bar_of_day = (times[i] + tf_ms) % DAY_MS == 0
        jj = j if last_bar_of_day else j - 1
        if 0 <= jj < nd:
            out[i] = ds[jj]
    return out


def daily_ema_slope_gate_array(
    times: Sequence[int], closes: Sequence[float], tf_ms: int, period: int = 200, lookback: int = 10
) -> bytearray:
    """Strong higher-timeframe trend with a positive/negative EMA slope (no look-ahead).

    1 = daily close > daily EMA(period) AND EMA(period) today > EMA(period) `lookback`
        daily bars ago (up trend with positive slope);
    2 = daily close < daily EMA(period) AND EMA(period) today < EMA(period) `lookback`
        daily bars ago (down trend with negative slope); 0 otherwise.
    Uses completed daily candles only (same mapping rule as daily_trend_array).
    """
    n = len(closes)
    day_ids: List[int] = []
    d_close: List[float] = []
    cur_day = -1
    last_close = 0.0
    for i in range(n):
        day = times[i] // DAY_MS
        if day != cur_day:
            if cur_day != -1:
                d_close.append(last_close)
            day_ids.append(day)
            cur_day = day
        last_close = closes[i]
    if cur_day != -1:
        d_close.append(last_close)
    dema = ema_array(array("d", d_close), period)
    nd = len(day_ids)
    ds = bytearray(nd)
    for j in range(nd):
        e = dema[j]
        e_prev = dema[j - lookback] if j >= lookback else NAN
        if e != e or e_prev != e_prev:
            continue
        c = d_close[j]
        if c > e and e > e_prev:
            ds[j] = 1
        elif c < e and e < e_prev:
            ds[j] = 2
    out = bytearray(n)
    j = 0
    for i in range(n):
        day = times[i] // DAY_MS
        while j + 1 < nd and day_ids[j + 1] <= day:
            j += 1
        last_bar_of_day = (times[i] + tf_ms) % DAY_MS == 0
        jj = j if last_bar_of_day else j - 1
        if 0 <= jj < nd:
            out[i] = ds[jj]
    return out


def daily_adx_array(
    times: Sequence[int],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    tf_ms: int,
    period: int = 14,
) -> array:
    """Daily ADX(period) mapped to intraday bars with the same no-look-ahead rule."""
    n = len(closes)
    day_ids: List[int] = []
    d_h: List[float] = []
    d_l: List[float] = []
    d_c: List[float] = []
    cur_day = -1
    for i in range(n):
        day = times[i] // DAY_MS
        if day != cur_day:
            if cur_day != -1:
                d_h.append(hi)
                d_l.append(lo)
                d_c.append(cl)
            day_ids.append(day)
            cur_day = day
            hi = highs[i]
            lo = lows[i]
        else:
            if highs[i] > hi:
                hi = highs[i]
            if lows[i] < lo:
                lo = lows[i]
        cl = closes[i]
    if cur_day != -1:
        d_h.append(hi)
        d_l.append(lo)
        d_c.append(cl)
    dadx = adx_array(array("d", d_h), array("d", d_l), array("d", d_c), period)
    out = _nan_array(n)
    nd = len(day_ids)
    j = 0
    for i in range(n):
        day = times[i] // DAY_MS
        while j + 1 < nd and day_ids[j + 1] <= day:
            j += 1
        last_bar_of_day = (times[i] + tf_ms) % DAY_MS == 0
        jj = j if last_bar_of_day else j - 1
        if 0 <= jj < nd:
            out[i] = dadx[jj]
    return out


def build_signals(
    timeframe: str,
    times: Sequence[int],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    tf_ms: int,
    offset: int,
    n_rel: int,
    keys: Sequence[str],
    volumes: Optional[Sequence[float]] = None,
) -> Dict[str, bytearray]:
    """Build full-history signals and slice them to the common relative grid.

    ``offset`` is the index in the full arrays of relative bar 0; result bytearrays
    have length ``n_rel`` (one byte per relative bar).
    """
    keys = set(keys)
    unknown = keys - set(SIGNAL_KEYS)
    if unknown:
        raise ValueError(f"unknown signal key(s): {sorted(unknown)}")
    full: Dict[str, bytearray] = {}
    ema200 = None
    if "don20_ema200" in keys or "macd_ema200" in keys:
        ema200 = ema_array(closes, 200)
    trend = None
    if ema200 is not None:
        trend = _trend_from_ema(closes, ema200)
    if "don20" in keys or "don20_ema200" in keys or "don20_limit" in keys:
        hi20 = rolling_max_prev(highs, 20)
        lo20 = rolling_min_prev(lows, 20)
        br20 = _breakout_signal(closes, hi20, lo20)
        if "don20" in keys:
            full["don20"] = br20
        if "don20_ema200" in keys:
            full["don20_ema200"] = _apply_trend(br20, trend)
        if "don20_limit" in keys:
            # Same breakout event; the simulator places a resting limit at the
            # broken Donchian level (prior 20-bar high/low) for the next bar.
            full["don20_limit"] = br20
    if "don55" in keys or "don55_daily200" in keys:
        hi55 = rolling_max_prev(highs, 55)
        lo55 = rolling_min_prev(lows, 55)
        br55 = _breakout_signal(closes, hi55, lo55)
        if "don55" in keys:
            full["don55"] = br55
        if "don55_daily200" in keys:
            dtrend = daily_trend_array(times, closes, tf_ms, 200)
            full["don55_daily200"] = _apply_trend(br55, dtrend)
    if "macd_ema200" in keys:
        line, sig = macd_arrays(closes, 12, 26, 9)
        full["macd_ema200"] = _macd_cross_signal(line, sig, trend)

    # ---- short-timeframe win-rate study signals (added 2026-12) ----
    n = len(closes)
    need_daily = any(
        k in keys for k in (
            "pa20_daily200", "pa20_daily200_sess", "sq_bo_daily200", "range_mr_daily200",
            "pa20_daily200_limit", "pa20_daily200_regime", "pa20_daily200_slope",
            "pa50_daily200_slope", "bb_touch_daily200", "don20_pb_daily200",
            "ib2_daily200", "ens_all", "combo_20_50", "combo_20_50_don",
            "combo_20_50_ib", "en1", "en1_a20", "en1_a30", "en1_ib3", "en1_a35",
        )
    )
    dtrend = daily_trend_array(times, closes, tf_ms, 200) if need_daily else None

    if "pa20_daily200" in keys or "pa20_daily200_sess" in keys:
        ema20 = ema_array(closes, 20)
        pa = bytearray(n)
        for i in range(1, n):
            e0 = ema20[i - 1]
            e1 = ema20[i]
            if e0 != e0 or e1 != e1:
                continue
            v0 = closes[i - 1]
            v1 = closes[i]
            if v1 > e1 and v0 <= e0:
                if dtrend[i] == 1:
                    pa[i] = 1
            elif v1 < e1 and v0 >= e0:
                if dtrend[i] == 2:
                    pa[i] = 2
        if "pa20_daily200" in keys:
            full["pa20_daily200"] = pa
        if "pa20_daily200_sess" in keys:
            out = bytearray(n)
            for i in range(n):
                s = pa[i]
                if s:
                    hour = (times[i] % DAY_MS) // 3_600_000
                    if SESSION_START_HOUR <= hour < SESSION_END_HOUR:
                        out[i] = s
            full["pa20_daily200_sess"] = out

    if "sq_bo_daily200" in keys:
        hi20 = rolling_max_prev(highs, 20)
        lo20 = rolling_min_prev(lows, 20)
        br = _breakout_signal(closes, hi20, lo20)
        bb_mid, bb_up, bb_lo = bollinger_arrays(closes, 20, 2.0)
        bw = _nan_array(n)
        for j in range(19, n):
            cj = closes[j]
            u = bb_up[j]
            lo_v = bb_lo[j]
            if cj > 0.0 and u == u and lo_v == lo_v:
                bw[j] = (u - lo_v) / cj
        contract = bytearray(n)
        dq: deque = deque()
        for j in range(19, n):
            v = bw[j]
            if v != v:
                continue
            while dq and bw[dq[-1]] >= v:
                dq.pop()
            dq.append(j)
            cut = j - 19
            while dq and dq[0] < cut:
                dq.popleft()
            # bandwidth is at (or tied for) its 20-bar low -> contraction bar
            if j >= 38 and dq and bw[j] <= bw[dq[0]]:
                contract[j] = 1
        out = bytearray(n)
        for i in range(1, n):
            s = br[i]
            if not s:
                continue
            squeezed = False
            for j in range(i - 5 if i >= 5 else 0, i):
                if contract[j]:
                    squeezed = True
                    break
            if not squeezed:
                continue
            if s == 1 and dtrend[i] == 1:
                out[i] = 1
            elif s == 2 and dtrend[i] == 2:
                out[i] = 2
        full["sq_bo_daily200"] = out

    if "vol_bo_sess" in keys:
        if volumes is None:
            raise ValueError("vol_bo_sess needs volume data")
        hi20 = rolling_max_prev(highs, 20)
        lo20 = rolling_min_prev(lows, 20)
        br = _breakout_signal(closes, hi20, lo20)
        avg_v = rolling_mean_prev(volumes, 20)
        out = bytearray(n)
        for i in range(1, n):
            s = br[i]
            if not s:
                continue
            a = avg_v[i]
            if a != a or a <= 0.0:
                continue
            if volumes[i] <= 1.5 * a:
                continue
            hour = (times[i] % DAY_MS) // 3_600_000
            if not (SESSION_START_HOUR <= hour < SESSION_END_HOUR):
                continue
            out[i] = s
        full["vol_bo_sess"] = out

    if "range_mr_daily200" in keys:
        adx_vals = adx_array(highs, lows, closes, 14)
        rsi_vals = rsi_array(closes, 14)
        _, bb_up, bb_lo = bollinger_arrays(closes, 20, 2.0)
        out = bytearray(n)
        for i in range(1, n):
            a = adx_vals[i]
            r = rsi_vals[i]
            c = closes[i]
            if a != a or r != r or c <= 0.0:
                continue
            if a >= 20.0:
                continue
            if dtrend[i] == 1 and c < bb_lo[i] and r < 30.0:
                out[i] = 1
            elif dtrend[i] == 2 and c > bb_up[i] and r > 70.0:
                out[i] = 2
        full["range_mr_daily200"] = out

    # ---- reward-ratio / lift study signals (added 2026-12, round 2) ----
    if "pa20_daily200_limit" in keys:
        # Pullback setup: price is on the trend side of EMA20 in the daily EMA200
        # trend. A limit order is placed at the EMA20 value of this bar for the
        # next bar (filled in the simulator, not here).
        ema20 = ema_array(closes, 20)
        out = bytearray(n)
        for i in range(n):
            e = ema20[i]
            c = closes[i]
            if e != e:
                continue
            if dtrend[i] == 1 and c > e:
                out[i] = 1
            elif dtrend[i] == 2 and c < e:
                out[i] = 2
        full["pa20_daily200_limit"] = out

    if "pa20_daily200_slope" in keys:
        # Pullback setup on the trend side of EMA(20), but only when the daily
        # EMA(200) slope is in the trade direction and 4h ADX(14) >= 25.
        ema20 = ema_array(closes, 20)
        gate = daily_ema_slope_gate_array(times, closes, tf_ms, 200, 10)
        adx4 = adx_array(highs, lows, closes, 14)
        out = bytearray(n)
        for i in range(n):
            e = ema20[i]
            a = adx4[i]
            if e != e or a != a or a < 25.0:
                continue
            c = closes[i]
            if gate[i] == 1 and c > e:
                out[i] = 1
            elif gate[i] == 2 and c < e:
                out[i] = 2
        full["pa20_daily200_slope"] = out

    if "pa20_daily200_regime" in keys:
        ema20 = ema_array(closes, 20)
        strength = daily_ema_strength_array(times, closes, tf_ms, 50, 200)
        dadx = daily_adx_array(times, highs, lows, closes, tf_ms, 14)
        atr_vals = atr_array(highs, lows, closes, 14)
        atr_avg = rolling_mean_prev(atr_vals, 50)
        out = bytearray(n)
        for i in range(1, n):
            e0 = ema20[i - 1]
            e1 = ema20[i]
            if e0 != e0 or e1 != e1:
                continue
            d = dadx[i]
            a = atr_vals[i]
            av = atr_avg[i]
            if d != d or a != a or av != av:
                continue
            if d < 25.0 or a <= av:
                continue
            if dtrend[i] == 0 or strength[i] != dtrend[i]:
                continue
            if closes[i] > e1 and closes[i - 1] <= e0 and dtrend[i] == 1:
                out[i] = 1
            elif closes[i] < e1 and closes[i - 1] >= e0 and dtrend[i] == 2:
                out[i] = 2
        full["pa20_daily200_regime"] = out

    # ---- round 6 ensemble signals (defined in advance, same family) ----
    adx4 = adx_array(highs, lows, closes, 14) if need_daily else None
    gate = daily_ema_slope_gate_array(times, closes, tf_ms, 200, 10) if need_daily else None

    if "pa50_daily200_slope" in keys or "ens_all" in keys:
        ema50 = ema_array(closes, 50)
        out = bytearray(n)
        for i in range(n):
            e = ema50[i]
            a = adx4[i] if adx4 is not None else float("nan")
            if e != e or a != a or a < 25.0:
                continue
            c = closes[i]
            if gate is not None and gate[i] == 1 and c > e:
                out[i] = 1
            elif gate is not None and gate[i] == 2 and c < e:
                out[i] = 2
        full["pa50_daily200_slope"] = out

    if "bb_touch_daily200" in keys or "ens_all" in keys:
        bb_mid, bb_up, bb_lo = bollinger_arrays(closes, 20, 2.0)
        out = bytearray(n)
        for i in range(n):
            if dtrend is None or dtrend[i] == 0:
                continue
            lo_v = bb_lo[i]
            if lo_v != lo_v:
                continue
            c = closes[i]
            if dtrend[i] == 1 and c <= lo_v * 1.005:
                out[i] = 1
            elif dtrend[i] == 2 and c >= bb_up[i] * 0.995:
                out[i] = 2
        full["bb_touch_daily200"] = out

    if "don20_pb_daily200" in keys or "ens_all" in keys:
        hi20 = rolling_max_prev(highs, 20)
        lo20 = rolling_min_prev(lows, 20)
        out = bytearray(n)
        for i in range(1, n):
            if dtrend is None or dtrend[i] == 0:
                continue
            l = lo20[i]
            h = hi20[i]
            if l != l or h != h:
                continue
            c = closes[i]
            if dtrend[i] == 1 and c <= h and c >= l:
                out[i] = 1
            elif dtrend[i] == 2 and c >= l and c <= h:
                out[i] = 2
        full["don20_pb_daily200"] = out

    if "ib2_daily200" in keys or "ens_all" in keys:
        out = bytearray(n)
        for i in range(2, n):
            if dtrend is None or dtrend[i] == 0:
                continue
            # previous bar is an inside bar relative to two bars ago
            if not (highs[i-1] < highs[i-2] and lows[i-1] > lows[i-2]):
                continue
            # breakout this bar
            if dtrend[i] == 1 and closes[i] > highs[i-1]:
                out[i] = 1
            elif dtrend[i] == 2 and closes[i] < lows[i-1]:
                out[i] = 2
        full["ib2_daily200"] = out

    if "ens_all" in keys:
        out = bytearray(n)
        for i in range(n):
            if ("pa20_daily200_slope" in full and full["pa20_daily200_slope"][i]) or \
               full.get("pa50_daily200_slope", bytearray(n))[i] or \
               full.get("bb_touch_daily200", bytearray(n))[i] or \
               full.get("don20_pb_daily200", bytearray(n))[i] or \
               full.get("ib2_daily200", bytearray(n))[i]:
                # preserve direction: take first non-zero
                d = 0
                for key in ("pa20_daily200_slope","pa50_daily200_slope","bb_touch_daily200","don20_pb_daily200","ib2_daily200"):
                    if key in full and full[key][i]:
                        d = full[key][i]; break
                out[i] = d
        full["ens_all"] = out


    # ---- round 6 combos (selective ensembles) ----
    def _or(keys_list):
        out = bytearray(n)
        for i in range(n):
            d = 0
            for key in keys_list:
                if key in full and full[key][i]:
                    d = full[key][i]; break
            out[i] = d
        return out
    if "combo_20_50" in keys or "combo_20_50_don" in keys or "combo_20_50_ib" in keys:
        # ensure components built
        if "pa20_daily200_slope" not in full:
            ema20 = ema_array(closes, 20)
            gate2 = daily_ema_slope_gate_array(times, closes, tf_ms, 200, 10)
            adx4v = adx_array(highs, lows, closes, 14)
            out = bytearray(n)
            for i in range(n):
                e = ema20[i]; a = adx4v[i]
                if e != e or a != a or a < 25.0: continue
                c = closes[i]
                if gate2[i] == 1 and c > e: out[i] = 1
                elif gate2[i] == 2 and c < e: out[i] = 2
            full["pa20_daily200_slope"] = out
        if "pa50_daily200_slope" not in full:
            ema50 = ema_array(closes, 50)
            gate2 = daily_ema_slope_gate_array(times, closes, tf_ms, 200, 10)
            adx4v = adx_array(highs, lows, closes, 14)
            out = bytearray(n)
            for i in range(n):
                e = ema50[i]; a = adx4v[i]
                if e != e or a != a or a < 25.0: continue
                c = closes[i]
                if gate2[i] == 1 and c > e: out[i] = 1
                elif gate2[i] == 2 and c < e: out[i] = 2
            full["pa50_daily200_slope"] = out
        if "combo_20_50" in keys:
            full["combo_20_50"] = _or(["pa20_daily200_slope", "pa50_daily200_slope"])
        if "combo_20_50_don" in keys:
            if "don20_pb_daily200" not in full:
                hi20 = rolling_max_prev(highs, 20); lo20 = rolling_min_prev(lows, 20)
                out = bytearray(n)
                for i in range(1, n):
                    if dtrend is None or dtrend[i] == 0: continue
                    l = lo20[i]; h = hi20[i]
                    if l != l or h != h: continue
                    c = closes[i]
                    if dtrend[i] == 1 and c <= h and c >= l: out[i] = 1
                    elif dtrend[i] == 2 and c >= l and c <= h: out[i] = 2
                full["don20_pb_daily200"] = out
            full["combo_20_50_don"] = _or(["pa20_daily200_slope", "pa50_daily200_slope", "don20_pb_daily200"])
        if "combo_20_50_ib" in keys:
            if "ib2_daily200" not in full:
                out = bytearray(n)
                for i in range(2, n):
                    if dtrend is None or dtrend[i] == 0: continue
                    if not (highs[i-1] < highs[i-2] and lows[i-1] > lows[i-2]): continue
                    if dtrend[i] == 1 and closes[i] > highs[i-1]: out[i] = 1
                    elif dtrend[i] == 2 and closes[i] < lows[i-1]: out[i] = 2
                full["ib2_daily200"] = out
            full["combo_20_50_ib"] = _or(["pa20_daily200_slope", "pa50_daily200_slope", "ib2_daily200"])


    # ---- round 7 EN1 variants ----
    def _slope_signal(ema_period, adx_floor):
        ema = ema_array(closes, ema_period)
        out = bytearray(n)
        for i in range(n):
            e = ema[i]
            a = adx4[i] if adx4 is not None else float("nan")
            if e != e or a != a or a < adx_floor:
                continue
            c = closes[i]
            if gate is not None and gate[i] == 1 and c > e:
                out[i] = 1
            elif gate is not None and gate[i] == 2 and c < e:
                out[i] = 2
        return out
    def _ib_signal(bars):
        out = bytearray(n)
        for i in range(bars, n):
            if dtrend is None or dtrend[i] == 0:
                continue
            # previous (bars-1) consecutive inside bars? simplified: last bar before i is inside relative to bar before it
            ok = True
            for b in range(1, bars):
                if not (highs[i-b] < highs[i-b-1] and lows[i-b] > lows[i-b-1]):
                    ok = False; break
            if not ok:
                continue
            if dtrend[i] == 1 and closes[i] > highs[i-1]:
                out[i] = 1
            elif dtrend[i] == 2 and closes[i] < lows[i-1]:
                out[i] = 2
        return out

    en1_specs = {
        "en1": (25, 2),
        "en1_a20": (20, 2),
        "en1_a30": (30, 2),
        "en1_ib3": (25, 3),
        "en1_a35": (35, 2),
    }
    for key, (adx_floor, ib_bars) in en1_specs.items():
        if key not in keys:
            continue
        pa20 = _slope_signal(20, adx_floor)
        pa50 = _slope_signal(50, adx_floor)
        ib = _ib_signal(ib_bars)
        out = bytearray(n)
        for i in range(n):
            d = 0
            if pa20[i]: d = pa20[i]
            elif pa50[i]: d = pa50[i]
            elif ib[i]: d = ib[i]
            out[i] = d
        full[key] = out

    return {k: bytearray(v[offset:offset + n_rel]) for k, v in full.items()}


# ---------------------------------------------------------------------------
# Variant + pair data
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Variant:
    vid: str
    label: str
    timeframe: str
    signal_key: str
    stop_atr: float
    manage: str = "none"       # "none" | "be" | "trail"
    trail_atr: float = 1.5
    take_mult: float = 2.0     # reward distance in R (1:2 default; study curve 0.5..3.0)
    entry_mode: str = "market"  # "market" | "limit" (resting limit at the pullback level)
    partial_at: float = 0.0    # >0: close half at this many R, rest to the take/stop
    trigger_r: float = 1.0      # R at which stop management (be/trail) activates
    maker_fees: bool = False   # limit entry + limit take pay 0.02% (maker); stop pays 0.05%
    limit_level: str = "ema20"  # "ema20" (pullback) | "don20" (broken Donchian level)
    fill_pad_atr: float = 0.0   # strict fill: price must trade this many ATR past the limit level
    limit_offset_atr: float = 0.0  # deeper limit: place the limit this many ATR beyond EMA20
    min_stop_pct: float = 0.0   # volatility floor: skip if stop distance < this % of price
    block_entry_hours: Tuple[int, ...] = ()  # UTC entry-bar hours to skip (4h bars 0,4,..,20)


@dataclass
class PairData:
    symbol: str
    offset: int
    o: array
    h: array
    l: array
    c: array
    atr: array
    rmax14: array
    rmin14: array
    signals: Dict[str, bytearray]
    rules: SymbolRules
    volume: Optional[array] = None
    extra: Dict[str, array] = field(default_factory=dict)


def tick_size_for_price(median_price: float) -> float:
    """A realistic tick size: about 5 significant digits of the usual price."""
    if median_price <= 0:
        return 0.01
    exp = int(math.floor(math.log10(median_price))) - 5
    tick = 10.0 ** exp
    return max(tick, 1e-8)


def build_pair_data(
    symbol: str,
    timeframe: str,
    tf_ms: int,
    rules: SymbolRules,
    times: Sequence[int],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    opens: Sequence[float],
    grid_start_ms: int,
    n_rel: int,
    signal_keys: Sequence[str],
    volumes: Optional[Sequence[float]] = None,
) -> PairData:
    offset = bisect_left(times, grid_start_ms)
    atr = atr_array(highs, lows, closes, 14)
    rmax14 = rolling_max_incl(highs, 14)
    rmin14 = rolling_min_incl(lows, 14)
    sigs = build_signals(
        timeframe, times, highs, lows, closes, tf_ms, offset, n_rel, signal_keys, volumes=volumes
    )
    extra: Dict[str, array] = {}
    if "pa20_daily200_limit" in signal_keys or "pa20_daily200_slope" in signal_keys or "ens_all" in signal_keys or "combo_20_50" in signal_keys or "combo_20_50_don" in signal_keys or "combo_20_50_ib" in signal_keys or "en1" in signal_keys or "en1_a20" in signal_keys or "en1_a30" in signal_keys or "en1_ib3" in signal_keys or "en1_a35" in signal_keys:
        extra["ema20"] = ema_array(closes, 20)
    if "pa50_daily200_slope" in signal_keys or "ens_all" in signal_keys or "combo_20_50" in signal_keys or "combo_20_50_don" in signal_keys or "combo_20_50_ib" in signal_keys:
        extra["ema50"] = ema_array(closes, 50)
    if "bb_touch_daily200" in signal_keys or "ens_all" in signal_keys:
        _, _, bb_lo = bollinger_arrays(closes, 20, 2.0)
        extra["bb_lo"] = bb_lo
    if "don20_limit" in signal_keys or "don20_pb_daily200" in signal_keys or "ens_all" in signal_keys:
        extra["don20_hi"] = rolling_max_prev(highs, 20)
        extra["don20_lo"] = rolling_min_prev(lows, 20)
    return PairData(
        symbol=symbol, offset=offset, o=opens, h=highs, l=lows, c=closes,
        atr=atr, rmax14=rmax14, rmin14=rmin14, signals=sigs, rules=rules,
        volume=volumes, extra=extra,
    )


# ---------------------------------------------------------------------------
# Portfolio simulation
# ---------------------------------------------------------------------------


@dataclass
class PortfolioRun:
    vid: str
    timeframe: str
    period: str
    start_balance: float
    end_balance: float
    trades: List[BacktestTrade]
    monthly: List[Tuple[int, float]]      # (year*12+month-1, return %)
    max_drawdown_pct: float
    max_consecutive_losses: int
    signals: int
    skipped: int
    days: float
    window_start_ms: int
    window_end_ms: int
    candles: int
    settings: dict = field(default_factory=dict)
    limit_misses: int = 0
    peak_open_positions: int = 0
    peak_open_risk_pct: float = 0.0

    def metrics(self) -> dict:
        trades = sorted(self.trades, key=lambda t: t.exit_time_ms)
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        total_r = sum(t.r_multiple for t in trades)
        months = self.days / 30.4375
        ret_pct = (self.end_balance / self.start_balance - 1.0) * 100.0
        monthly_geom = 0.0
        if self.end_balance > 0 and self.days > 0:
            monthly_geom = ((self.end_balance / self.start_balance) ** (30.4375 / self.days) - 1.0) * 100.0
        mret = [pct for _, pct in self.monthly]
        losing_months = [p for p in mret if p < 0]
        pairs: Dict[str, float] = {}
        for t in trades:
            pairs[t.symbol] = pairs.get(t.symbol, 0.0) + t.net_pnl
        return {
            "variant": self.vid,
            "timeframe": self.timeframe,
            "period": self.period,
            "days": round(self.days, 2),
            "months": round(months, 2),
            "start_balance": round(self.start_balance, 2),
            "end_balance": round(self.end_balance, 2),
            "return_pct": round(ret_pct, 3),
            "monthly_pct": round(monthly_geom, 3),
            "trades": len(trades),
            "trades_per_month": round(len(trades) / months, 2) if months > 0 else 0.0,
            "win_rate_pct": round(len(wins) / len(trades) * 100.0, 2) if trades else 0.0,
            "total_r": round(total_r, 3),
            "avg_win_r": round(sum(t.r_multiple for t in wins) / len(wins), 3) if wins else 0.0,
            "avg_loss_r": round(sum(t.r_multiple for t in losses) / len(losses), 3) if losses else 0.0,
            "expectancy_r": round(total_r / len(trades), 4) if trades else 0.0,
            "max_drawdown_pct": round(self.max_drawdown_pct, 2),
            "max_consecutive_losses": self.max_consecutive_losses,
            "avg_leverage": round(sum(t.leverage for t in trades) / len(trades), 2) if trades else 0.0,
            "max_risk_pct_of_balance": round(max((t.risk_pct_of_balance for t in trades), default=0.0), 4),
            "total_fees_usdt": round(sum(t.fees for t in trades), 2),
            "fee_in_r": round(sum(t.fees for t in trades) / sum(t.risk_at_stop for t in trades), 4)
            if trades and sum(t.risk_at_stop for t in trades) > 0 else 0.0,
            "pairs_traded": len(pairs),
            "pairs_positive": sum(1 for v in pairs.values() if v > 0),
            "pairs_positive_pct": round(sum(1 for v in pairs.values() if v > 0) / len(pairs) * 100.0, 1) if pairs else 0.0,
            "signals": self.signals,
            "skipped": self.skipped,
            "limit_misses": self.limit_misses,
            "losing_months": len(losing_months),
            "month_buckets": len(mret),
            "worst_month_pct": round(min(mret), 2) if mret else 0.0,
            "best_month_pct": round(max(mret), 2) if mret else 0.0,
            "median_month_pct": round(sorted(mret)[len(mret) // 2], 2) if mret else 0.0,
            "result_end_date": datetime.fromtimestamp(self.window_end_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d"),
        }


def _month_bounds(grid_start_ms: int, tf_ms: int, S: int, E: int) -> List[Tuple[int, int]]:
    """[(first relative bar of each month, year*12+month-1)] inside [S, E]."""
    first_ms = grid_start_ms + S * tf_ms
    dt = datetime.fromtimestamp(first_ms / 1000.0, tz=timezone.utc)
    y, m = dt.year, dt.month
    out: List[Tuple[int, int]] = [(S, y * 12 + m - 1)]
    while True:
        if m == 12:
            ny, nm = y + 1, 1
        else:
            ny, nm = y, m + 1
        ms = int(datetime(ny, nm, 1, tzinfo=timezone.utc).timestamp() * 1000)
        r = (ms - grid_start_ms) // tf_ms
        if r > E:
            break
        if r > S:
            out.append((r, ny * 12 + nm - 1))
        y, m = ny, nm
    return out


def _close_position(
    pos: dict,
    exit_price: float,
    reason: str,
    exit_time_ms: int,
    fee_rate: float,
    start_balance: float,
) -> BacktestTrade:
    qty = pos["qty"]
    entry = pos["entry"]
    if pos["direction"] == "LONG":
        gross = (exit_price - entry) * qty
    else:
        gross = (entry - exit_price) * qty
    entry_fee_rate = pos.get("entry_fee_rate", fee_rate)
    fees = qty * (entry_fee_rate * entry + fee_rate * exit_price)
    net = gross - fees
    r_multiple = net / pos["risk_at_stop"] if pos["risk_at_stop"] > 0 else 0.0
    return BacktestTrade(
        symbol=pos["symbol"],
        direction=pos["direction"],
        signal_time_ms=pos["signal_time_ms"],
        entry_time_ms=pos["entry_time_ms"],
        exit_time_ms=exit_time_ms,
        entry_price=entry,
        stop_price=pos["initial_stop"],
        take_price=pos["take"],
        qty=qty,
        leverage=pos["leverage"],
        balance_before=pos["balance_before"],
        balance_after=pos["balance_before"] + net,
        risk_budget=pos["risk_budget"],
        risk_at_stop=pos["risk_at_stop"],
        risk_pct_of_balance=pos["risk_pct_of_balance"],
        risk_pct_of_start_balance=pos["risk_at_stop"] / start_balance * 100.0,
        stop_distance=pos["stop_distance"],
        reward_distance=pos["reward_distance"],
        risk_reward=pos["risk_reward"],
        exit_reason=reason,
        exit_price=exit_price,
        gross_pnl=gross,
        fees=fees,
        net_pnl=net,
        r_multiple=r_multiple,
        atr=pos["atr"],
        atr_pct=pos["atr_pct"],
        swing_pct=pos["swing_pct"],
    )


def simulate_portfolio(
    pairs: Sequence[PairData],
    variant: Variant,
    tf_ms: int,
    grid_start_ms: int,
    period_start_ms: int,
    period_end_excl_ms: int,
    period: str = "",
    start_balance: float = 1000.0,
    risk_pct: float = HARD_MAX_RISK_PCT,
    max_leverage: int = 5,
    fee_rate: float = 0.0005,
    max_positions: int = 5,
    max_open_risk_pct: float = 0.0,
    equity_stop_pct: float = 0.0,
    monthly_stop_pct: float = 0.0,
    weekly_stop_pct: float = 0.0,
    loss_streak_halve_after: int = 0,
    drawdown_risk_scale: bool = False,
) -> PortfolioRun:
    """Simulate one variant on one period for the whole portfolio on one account."""
    npairs = len(pairs)
    if npairs == 0:
        raise ValueError("no pairs")
    if not (0 < risk_pct <= HARD_MAX_RISK_PCT):
        raise ValueError("risk_pct must be at most 2%")
    S = (period_start_ms - grid_start_ms) // tf_ms
    E = (period_end_excl_ms - grid_start_ms) // tf_ms - 1
    if S < 0 or E <= S:
        raise ValueError("period outside the data grid")
    stride = npairs * 2

    # Entry events: signal on relative bar r -> entry at open of bar r+1.
    events: List[int] = []
    for pi, pd in enumerate(pairs):
        sig = pd.signals[variant.signal_key]
        r0 = S - 1 if S > 0 else 0
        for r in range(r0, E):
            d = sig[r]
            if d:
                events.append((r + 1) * stride + pi * 2 + (0 if d == 1 else 1))
    events.sort()
    n_events = len(events)

    bounds = _month_bounds(grid_start_ms, tf_ms, S, E)
    bptr = 1
    monthly: List[Tuple[int, float]] = []

    positions: Dict[int, dict] = {}
    used_margin = 0.0
    used_risk = 0.0
    peak_open_positions = 0
    peak_open_risk_pct = 0.0
    equity_stop_armed = True
    equity_cooldown_until = None
    month_start_balance = float(start_balance)
    week_start_balance = float(start_balance)
    week_index = 0
    balance = float(start_balance)
    start_bal = float(start_balance)
    peak = balance
    max_dd = 0.0
    max_streak = 0
    cur_streak = 0
    trades: List[BacktestTrade] = []
    skipped = 0
    limit_misses = 0
    ptr = 0
    block_hours = variant.block_entry_hours
    manage = variant.manage
    trail_atr = variant.trail_atr
    stop_mult = variant.stop_atr
    take_mult = variant.take_mult
    entry_mode = variant.entry_mode
    partial_at = variant.partial_at

    def _exit_avg(pos: dict, final_price: float) -> float:
        """Weighted exit price when half the position was closed at partial_at."""
        if pos.get("partial_done") and pos.get("partial_price", 0.0) > 0.0:
            return 0.5 * pos["partial_price"] + 0.5 * final_price
        return final_price

    for r in range(S, E + 1):
        if bptr < len(bounds) and r == bounds[bptr][0]:
            monthly.append((bounds[bptr - 1][1], balance))
            bptr += 1

        # ---- account-level equity stop (research): one 4h candle pause on a new drawdown episode ----
        if equity_stop_pct > 0.0 and peak > 0.0:
            dd_now = (peak - balance) / peak * 100.0
            if dd_now < equity_stop_pct:
                equity_stop_armed = True
            if equity_cooldown_until is not None and r >= equity_cooldown_until:
                equity_cooldown_until = None
            if equity_stop_armed and dd_now >= equity_stop_pct:
                equity_stop_armed = False
                equity_cooldown_until = r + 1
        # month/week boundaries for portfolio-level guards
        if bptr > 1 and bptr-1 < len(bounds) and r == bounds[bptr-1][0]:
            month_start_balance = balance
        # weekly boundary every 42 bars (7 days at 4h)
        wi = (r - S) // 42
        if wi != week_index:
            week_index = wi
            week_start_balance = balance

        skip_entries_this_bar = (
            equity_stop_pct > 0.0 and equity_cooldown_until is not None and r < equity_cooldown_until
        )
        # monthly stop
        if monthly_stop_pct > 0.0 and month_start_balance > 0.0:
            dd_m = (month_start_balance - balance) / month_start_balance * 100.0
            if dd_m >= monthly_stop_pct:
                skip_entries_this_bar = True
        # weekly stop
        if weekly_stop_pct > 0.0 and week_start_balance > 0.0:
            dd_w = (week_start_balance - balance) / week_start_balance * 100.0
            if dd_w >= weekly_stop_pct:
                skip_entries_this_bar = True


        # ---- entries at the open of bar r (signals from bar r-1) ----
        while ptr < n_events:
            code = events[ptr]
            if code // stride != r:
                break
            ptr += 1
            if skip_entries_this_bar:
                skipped += 1
                continue
            rem = code - r * stride
            pi = rem >> 1
            direction = "SHORT" if (rem & 1) else "LONG"
            if block_hours:
                eh = ((grid_start_ms + r * tf_ms) % DAY_MS) // 3_600_000
                if eh in block_hours:
                    skipped += 1
                    continue
            if pi in positions or len(positions) >= max_positions:
                skipped += 1
                continue
            pair = pairs[pi]
            k = pair.offset + r
            sb = k - 1
            atr = pair.atr[sb]
            c_sig = pair.c[sb]
            if not (atr > 0.0) or not (c_sig > 0.0):
                skipped += 1
                continue
            atr_pct = atr / c_sig * 100.0
            swing_pct = (pair.rmax14[sb] - pair.rmin14[sb]) / c_sig * 100.0
            if not (swing_pct > 0.0):
                skipped += 1
                continue
            lev = select_leverage(atr_pct, swing_pct, max_leverage).leverage
            rules = pair.rules
            if entry_mode == "limit":
                if variant.limit_level == "don20":
                    lvl_arr = pair.extra.get("don20_hi" if direction == "LONG" else "don20_lo")
                elif variant.limit_level == "ema50":
                    lvl_arr = pair.extra.get("ema50")
                elif variant.limit_level == "bb_lower":
                    lvl_arr = pair.extra.get("bb_lo")
                elif variant.limit_level == "don20_lo":
                    lvl_arr = pair.extra.get("don20_lo" if direction == "LONG" else "don20_hi")
                else:
                    lvl_arr = pair.extra.get("ema20")
                if lvl_arr is None:
                    skipped += 1
                    continue
                lvl = lvl_arr[sb]
                if lvl != lvl or lvl <= 0.0:
                    skipped += 1
                    continue
                if variant.limit_offset_atr:
                    if direction == "LONG":
                        lvl = lvl - variant.limit_offset_atr * atr
                    else:
                        lvl = lvl + variant.limit_offset_atr * atr
                pad = variant.fill_pad_atr * atr
                if direction == "LONG":
                    if pair.l[k] > lvl - pad:
                        skipped += 1
                        limit_misses += 1
                        continue
                    raw_entry = pair.o[k] if pair.o[k] < lvl else lvl
                else:
                    if pair.h[k] < lvl + pad:
                        skipped += 1
                        limit_misses += 1
                        continue
                    raw_entry = pair.o[k] if pair.o[k] > lvl else lvl
                raw_entry = _round_tick(raw_entry, rules.tick_size, ROUND_HALF_UP)
            else:
                raw_entry = pair.o[k]
            try:
                st = calculate_stop_take(raw_entry, direction, atr * stop_mult, rules.tick_size)
            except ValueError:
                skipped += 1
                continue
            if abs(take_mult - 2.0) > 1e-12:
                sd = st.stop_distance
                if direction == "LONG":
                    take_p = _round_tick(st.entry_price + take_mult * sd, rules.tick_size, ROUND_CEILING)
                else:
                    take_p = _round_tick(st.entry_price - take_mult * sd, rules.tick_size, ROUND_FLOOR)
                rd = abs(take_p - st.entry_price)
                st = StopTake(st.entry_price, st.stop_price, take_p, sd, rd, rd / sd)
            if variant.min_stop_pct > 0.0:
                if st.stop_distance / st.entry_price * 100.0 < variant.min_stop_pct - 1e-12:
                    skipped += 1
                    continue
            avail = balance - used_margin
            if avail <= 0.0:
                skipped += 1
                continue
            risk_pct_eff = float(risk_pct)
            if loss_streak_halve_after > 0 and cur_streak >= loss_streak_halve_after:
                risk_pct_eff *= 0.5
            if drawdown_risk_scale and peak > 0.0:
                dd_now = (peak - balance) / peak * 100.0
                scale = max(0.5, 1.0 - dd_now / 20.0)
                risk_pct_eff *= scale
            if risk_pct_eff > HARD_MAX_RISK_PCT:
                risk_pct_eff = HARD_MAX_RISK_PCT
            if risk_pct_eff <= 0:
                risk_pct_eff = 0.1
            size = calculate_position_size(
                balance=balance,
                risk_pct=risk_pct_eff,
                entry_price=st.entry_price,
                stop_price=st.stop_price,
                leverage=lev,
                fee_rate=fee_rate,
                min_qty=rules.min_qty,
                qty_step=rules.step_size,
                available_balance=avail,
                max_qty=(rules.max_qty or None),
            )
            if size.quantity <= 0.0 or size.quantity * st.entry_price < rules.min_notional - 1e-9:
                skipped += 1
                continue
            risk_dist = st.stop_distance
            trigger = (st.entry_price + variant.trigger_r * risk_dist if direction == "LONG"
                       else st.entry_price - variant.trigger_r * risk_dist)
            if max_open_risk_pct > 0.0:
                if (used_risk + size.risk_at_stop) / balance * 100.0 > max_open_risk_pct + 1e-9:
                    skipped += 1
                    continue
            positions[pi] = {
                "symbol": pair.symbol,
                "direction": direction,
                "entry": st.entry_price,
                "stop": st.stop_price,
                "take": st.take_price,
                "initial_stop": st.stop_price,
                "qty": size.quantity,
                "leverage": lev,
                "balance_before": balance,
                "risk_budget": size.risk_budget,
                "risk_at_stop": size.risk_at_stop,
                "risk_pct_of_balance": size.risk_pct_actual,
                "stop_distance": st.stop_distance,
                "reward_distance": st.reward_distance,
                "risk_reward": st.risk_reward,
                "atr": atr,
                "atr_pct": atr_pct,
                "swing_pct": swing_pct,
                "signal_time_ms": grid_start_ms + (r - 1) * tf_ms,
                "entry_time_ms": grid_start_ms + r * tf_ms,
                "margin": size.margin_required,
                "trigger": trigger,
                "active": False,
                "ext": 0.0,
                "partial_done": False,
                "partial_price": 0.0,
                "entry_bar": r,
                "limit_entry": entry_mode == "limit",
                "entry_fee_rate": MAKER_FEE_RATE if (variant.maker_fees and entry_mode == "limit") else fee_rate,
            }
            used_margin += size.margin_required
            used_risk += size.risk_at_stop
            if len(positions) > peak_open_positions:
                peak_open_positions = len(positions)
            if balance > 0:
                por = used_risk / balance * 100.0
                if por > peak_open_risk_pct:
                    peak_open_risk_pct = por

        # ---- exits (stop/take) and stop management on bar r ----
        if positions:
            for pi in list(positions.keys()):
                pos = positions[pi]
                if pos.get("limit_entry") and r == pos["entry_bar"]:
                    continue  # intrabar limit fill: exits start on the next bar
                pair = pairs[pi]
                k = pair.offset + r
                high = pair.h[k]
                low = pair.l[k]
                close = pair.c[k]
                stop = pos["stop"]
                take = pos["take"]
                exit_price = None
                if pos["direction"] == "LONG":
                    if low <= stop:
                        exit_price = stop
                    elif high >= take:
                        exit_price = take
                else:
                    if high >= stop:
                        exit_price = stop
                    elif low <= take:
                        exit_price = take
                if exit_price is not None:
                    reason = "STOP" if exit_price == stop else "TAKE"
                    if reason == "TAKE" and partial_at > 0.0 and not pos["partial_done"]:
                        pt = (
                            pos["entry"] + partial_at * pos["stop_distance"]
                            if pos["direction"] == "LONG"
                            else pos["entry"] - partial_at * pos["stop_distance"]
                        )
                        hit = high >= pt if pos["direction"] == "LONG" else low <= pt
                        if hit:
                            pos["partial_done"] = True
                            pos["partial_price"] = pt
                    fill_exit = _exit_avg(pos, exit_price)
                    exit_fee_rate = (
                        MAKER_FEE_RATE if (variant.maker_fees and reason == "TAKE") else fee_rate
                    )
                    trade = _close_position(
                        pos, fill_exit, reason, grid_start_ms + r * tf_ms, exit_fee_rate, start_bal
                    )
                    balance += trade.net_pnl
                    used_margin -= pos["margin"]
                    used_risk -= pos["risk_at_stop"]
                    if used_risk < 0:
                        used_risk = 0.0
                    if used_margin < 0.0 and used_margin > -1e-6:
                        used_margin = 0.0
                    del positions[pi]
                    trades.append(trade)
                    if trade.net_pnl <= 0:
                        cur_streak += 1
                        if cur_streak > max_streak:
                            max_streak = cur_streak
                    else:
                        cur_streak = 0
                    if balance > peak:
                        peak = balance
                    dd = (peak - balance) / peak * 100.0
                    if dd > max_dd:
                        max_dd = dd
                    continue

                if partial_at > 0.0 and not pos["partial_done"]:
                    pt = (
                        pos["entry"] + partial_at * pos["stop_distance"]
                        if pos["direction"] == "LONG"
                        else pos["entry"] - partial_at * pos["stop_distance"]
                    )
                    hit = high >= pt if pos["direction"] == "LONG" else low <= pt
                    if hit:
                        pos["partial_done"] = True
                        pos["partial_price"] = pt

                if manage == "none":
                    continue
                if pos["direction"] == "LONG":
                    if not pos["active"] and high >= pos["trigger"]:
                        pos["active"] = True
                        pos["ext"] = close
                        if manage == "be" and pos["entry"] > pos["stop"]:
                            pos["stop"] = pos["entry"]
                    if pos["active"]:
                        if close > pos["ext"]:
                            pos["ext"] = close
                        if manage == "trail":
                            ns = pos["ext"] - trail_atr * pos["atr"]
                            if ns > pos["stop"] and ns < take:
                                pos["stop"] = ns
                else:
                    if not pos["active"] and low <= pos["trigger"]:
                        pos["active"] = True
                        pos["ext"] = close
                        if manage == "be" and pos["entry"] < pos["stop"]:
                            pos["stop"] = pos["entry"]
                    if pos["active"]:
                        if close < pos["ext"]:
                            pos["ext"] = close
                        if manage == "trail":
                            ns = pos["ext"] + trail_atr * pos["atr"]
                            if ns < pos["stop"] and ns > take:
                                pos["stop"] = ns

    # ---- close what is left at the last bar close ----
    if positions:
        k_last = E
        for pi in list(positions.keys()):
            pos = positions[pi]
            pair = pairs[pi]
            exit_price = _exit_avg(pos, pair.c[pair.offset + k_last])
            trade = _close_position(
                pos, exit_price, "END", grid_start_ms + k_last * tf_ms, fee_rate, start_bal
            )
            balance += trade.net_pnl
            used_margin -= pos["margin"]
            del positions[pi]
            trades.append(trade)
            if trade.net_pnl <= 0:
                cur_streak += 1
                if cur_streak > max_streak:
                    max_streak = cur_streak
            else:
                cur_streak = 0
            if balance > peak:
                peak = balance
            dd = (peak - balance) / peak * 100.0
            if dd > max_dd:
                max_dd = dd

    last_key = bounds[-1][1] if bounds else 0
    # If a new month could not start inside the period, the final partial month
    # is still attributed to the last month key.
    monthly.append((last_key, balance))
    monthly_pct: List[Tuple[int, float]] = []
    prev = start_bal
    for key, bal in monthly:
        if prev > 0:
            monthly_pct.append((key, (bal / prev - 1.0) * 100.0))
        prev = bal

    window_end_ms = period_end_excl_ms - 1
    return PortfolioRun(
        vid=variant.vid,
        timeframe=variant.timeframe,
        period=period,
        start_balance=start_bal,
        end_balance=balance,
        trades=trades,
        monthly=monthly_pct,
        max_drawdown_pct=max_dd,
        max_consecutive_losses=max_streak,
        signals=n_events,
        skipped=skipped,
        limit_misses=limit_misses,
        peak_open_positions=peak_open_positions,
        peak_open_risk_pct=round(peak_open_risk_pct, 3),
        days=(period_end_excl_ms - period_start_ms) / DAY_MS,
        window_start_ms=period_start_ms,
        window_end_ms=window_end_ms,
        candles=E - S + 1,
        settings={
            "variant": variant.vid,
            "label": variant.label,
            "signal_key": variant.signal_key,
            "stop_atr": variant.stop_atr,
            "manage": variant.manage,
            "trail_atr": variant.trail_atr,
            "take_mult": variant.take_mult,
            "entry_mode": variant.entry_mode,
            "partial_at": variant.partial_at,
            "maker_fees": variant.maker_fees,
            "limit_level": variant.limit_level,
            "fill_pad_atr": variant.fill_pad_atr,
            "limit_offset_atr": variant.limit_offset_atr,
            "min_stop_pct": variant.min_stop_pct,
            "block_entry_hours": list(variant.block_entry_hours),
            "risk_pct": risk_pct,
            "max_leverage": max_leverage,
            "fee_rate": fee_rate,
            "maker_fee_rate": MAKER_FEE_RATE,
            "taker_fee_rate": TAKER_FEE_RATE,
            "max_positions": max_positions,
            "pairs": [p.symbol for p in pairs],
        },
    )


# ---------------------------------------------------------------------------
# Live-bot limit statistics (for the "best effort" preset note)
# ---------------------------------------------------------------------------


def halt_stats(
    trades: Sequence[BacktestTrade],
    daily_loss_limit_pct: float = 5.0,
    max_consecutive_losses: int = 3,
) -> dict:
    """How the live bot's daily loss limit and kill switch would cut this trade list.

    Closed-trade approximation (the live bot also checks unrealized PnL):
      * kill switch: the first run of ``max_consecutive_losses`` losing trades ends
        the run; also count every time such a run happens.
      * daily loss limit: UTC day closed PnL <= -daily_loss_limit_pct of the day's
        starting balance; trades after the limit is crossed that day are blocked.
    """
    ordered = sorted(trades, key=lambda t: t.exit_time_ms)
    streak = 0
    kill_hits = 0
    first_kill_exit_ms: Optional[int] = None
    for t in ordered:
        if t.net_pnl <= 0:
            streak += 1
            if streak >= max_consecutive_losses:
                kill_hits += 1
                streak = 0
                if first_kill_exit_ms is None:
                    first_kill_exit_ms = t.exit_time_ms
        else:
            streak = 0

    by_day: Dict[int, List[BacktestTrade]] = {}
    for t in ordered:
        day = int(t.exit_time_ms // DAY_MS)
        by_day.setdefault(day, []).append(t)
    balance = 1000.0
    # Reconstruct a day-start equity curve from trade balance_before values is
    # unreliable across periods, so use the net PnL of each day against the
    # balance at the start of the day from the first trade's balance_before.
    halt_days = 0
    blocked_trades = 0
    day_keys = sorted(by_day)
    for day in day_keys:
        day_trades = by_day[day]
        day_start = day_trades[0].balance_before
        if day_start <= 0:
            continue
        total = 0.0
        halted = False
        for t in day_trades:
            if halted:
                blocked_trades += 1
                continue
            total += t.net_pnl
            if total <= -daily_loss_limit_pct / 100.0 * day_start - 1e-9:
                halted = True
                halt_days += 1
    return {
        "kill_switch_hits": kill_hits,
        "first_kill_switch_date": (
            datetime.fromtimestamp(first_kill_exit_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
            if first_kill_exit_ms else None
        ),
        "daily_limit_days": halt_days,
        "blocked_trades_after_daily_limit": blocked_trades,
    }


def guard_summary(trades: Sequence[BacktestTrade]) -> dict:
    failures = guard_failures(list(trades))
    return {
        "checked": len(trades),
        "failures": len(failures),
        "first_failure": failures[0] if failures else None,
    }
