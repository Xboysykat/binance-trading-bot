"""Tests for the reward-ratio curve / lift study features (synthetic data)."""

from __future__ import annotations

from array import array
from datetime import datetime, timezone

import pytest

from futures_bot.exchange import SymbolRules
from futures_bot.portfolio_sim import PairData, Variant, simulate_portfolio
from tools.reward_curve import (
    breakeven_win_rate,
    compound_month_pct,
    expectancy_r,
    study_guard,
)

TF_MS = 3_600_000
GRID_START = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=0.0, min_notional=5.0,
)


def make_pair(n=40, signal_at=None, ema20=None):
    price = 100.0
    o = array("d", [price] * n)
    h = array("d", [price] * n)
    l = array("d", [price] * n)
    c = array("d", [price] * n)
    at = array("d", [1.0] * n)
    rmax = array("d", [price * 1.001] * n)
    rmin = array("d", [price * 0.999] * n)
    sig = bytearray(n)
    if signal_at:
        for r, d in signal_at.items():
            sig[r] = 1 if d == "LONG" else 2
    extra = {}
    if ema20 is not None:
        extra["ema20"] = array("d", [ema20] * n)
    return PairData(
        symbol="TESTUSDT", offset=0, o=o, h=h, l=l, c=c, atr=at, rmax14=rmax, rmin14=rmin,
        signals={"don20": sig}, rules=RULES, extra=extra,
    )


def set_bar(pair, i, open_=None, high=None, low=None, close=None):
    if open_ is not None:
        pair.o[i] = open_
    if high is not None:
        pair.h[i] = high
    if low is not None:
        pair.l[i] = low
    if close is not None:
        pair.c[i] = close


def run(pairs, variant, n=40):
    return simulate_portfolio(
        pairs, variant, TF_MS, GRID_START, GRID_START, GRID_START + n * TF_MS,
        start_balance=1000.0, max_positions=5,
    )


def test_take_multiplier_half_r_and_three_r():
    # stop = 2 x ATR = 2.0 -> stop 98, half-R take 101, 3R take 106
    v_short = Variant("T05", "0.5R", "1h", "don20", 2.0, take_mult=0.5)
    pair = make_pair(signal_at={5: "LONG"})
    set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
    set_bar(pair, 7, open_=100.0, high=101.2, low=99.8, close=101.0)
    res = run([pair], v_short)
    assert len(res.trades) == 1
    tr = res.trades[0]
    assert tr.exit_reason == "TAKE"
    assert tr.take_price == pytest.approx(101.0, abs=0.011)
    assert tr.reward_distance == pytest.approx(0.5 * tr.stop_distance, rel=0.01)
    assert 0.4 < tr.r_multiple < 0.5

    v_long = Variant("T30", "3R", "1h", "don20", 2.0, take_mult=3.0)
    pair2 = make_pair(signal_at={5: "LONG"})
    set_bar(pair2, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
    set_bar(pair2, 7, open_=100.0, high=105.0, low=99.8, close=104.0)  # not 3R yet
    set_bar(pair2, 8, open_=104.0, high=106.5, low=103.0, close=106.0)
    res2 = run([pair2], v_long)
    tr2 = res2.trades[0]
    assert tr2.exit_reason == "TAKE"
    assert tr2.take_price == pytest.approx(106.0, abs=0.011)
    assert study_guard(res2.trades, 3.0)["ratio_failures"] == 0
    assert study_guard(res2.trades, 3.0)["risk_failures"] == 0


def test_partial_exit_blends_green_after_half_and_red_if_remainder_stops():
    v = Variant("PB", "partial", "1h", "don20", 2.0, take_mult=2.0, partial_at=0.5)
    # half at +0.5R (101), rest reaches 2R (104): blended exit 102.5 -> green
    pair = make_pair(signal_at={5: "LONG"})
    set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
    set_bar(pair, 7, open_=100.0, high=101.1, low=99.8, close=101.0)  # partial at 101
    set_bar(pair, 8, open_=101.0, high=104.5, low=100.5, close=104.0)  # rest at take 104
    res = run([pair], v)
    tr = res.trades[0]
    assert tr.exit_reason == "TAKE"
    assert tr.exit_price == pytest.approx(102.5, abs=0.02)
    assert tr.net_pnl > 0
    assert 1.1 < tr.r_multiple < 1.3

    # half at +0.5R (101), rest stops at 98: blended 99.5 -> still red
    pair2 = make_pair(signal_at={5: "LONG"})
    set_bar(pair2, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
    set_bar(pair2, 7, open_=100.0, high=101.1, low=99.8, close=101.0)
    set_bar(pair2, 8, open_=101.0, high=101.2, low=97.0, close=98.0)
    res2 = run([pair2], v)
    tr2 = res2.trades[0]
    assert tr2.exit_reason == "STOP"
    assert tr2.exit_price == pytest.approx(99.5, abs=0.02)
    assert tr2.net_pnl < 0  # not green: remainder stopped out


def test_limit_entry_fills_at_pullback_level_and_skips_missed_fill():
    v = Variant("LIM", "limit", "1h", "don20", 1.0, entry_mode="limit")
    # signal bar 5, limit at EMA20 = 100.0 on bar 6
    pair = make_pair(signal_at={5: "LONG"}, ema20=100.0)
    set_bar(pair, 6, open_=101.0, high=101.5, low=99.5, close=100.5)  # low <= 100 -> fill at 100
    set_bar(pair, 7, open_=100.5, high=102.5, low=100.0, close=102.0)  # take = 100 + 2*1 = 102
    res = run([pair], v)
    assert len(res.trades) == 1
    tr = res.trades[0]
    assert tr.entry_price == pytest.approx(100.0)
    assert tr.stop_price == pytest.approx(99.0)
    assert tr.take_price == pytest.approx(102.0)
    assert tr.exit_reason == "TAKE"

    # no fill when the bar never trades down to the level
    pair2 = make_pair(signal_at={5: "LONG"}, ema20=100.0)
    set_bar(pair2, 6, open_=101.0, high=102.0, low=100.5, close=101.5)
    res2 = run([pair2], v)
    assert res2.trades == []
    assert res2.skipped >= 1

    # open below the limit -> fill at the better open price
    pair3 = make_pair(signal_at={5: "LONG"}, ema20=100.0)
    set_bar(pair3, 6, open_=99.0, high=99.5, low=98.8, close=99.2)
    set_bar(pair3, 7, open_=99.2, high=101.5, low=99.0, close=101.0)
    res3 = run([pair3], v)
    assert res3.trades[0].entry_price == pytest.approx(99.0)


def test_break_even_and_compounding_math():
    assert breakeven_win_rate(0.5, 0.0) == pytest.approx(66.67, abs=0.01)
    assert breakeven_win_rate(0.5, 0.035) == pytest.approx(69.0, abs=0.05)
    assert breakeven_win_rate(2.0, 0.035) == pytest.approx(34.5, abs=0.05)
    # 70% at 1:0.5 with 0.035R fee is only just above break-even
    assert expectancy_r(70.0, 0.5, 0.035) == pytest.approx(0.015, abs=0.001)
    assert expectancy_r(70.0, 0.5, 0.071) < 0  # 15m fee makes it lose money
    m = compound_month_pct(70.0, 0.5, 0.035, 20)
    assert m > 0
    assert compound_month_pct(70.0, 0.5, 0.071, 20) < 0


def _trend_4h_candles(n_days=230):
    from futures_bot.indicators import Candle
    base = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    four_h = 14_400_000
    n = n_days * 6
    candles = []
    price = 100.0
    for i in range(n):
        open_ = price
        close = price + 0.02
        high = max(open_, close) + 0.02
        low = min(open_, close) - 0.02
        t = base + i * four_h
        candles.append(Candle(t, round(open_, 4), round(high, 4), round(low, 4),
                              round(close, 4), 100.0, t + four_h - 1, True))
        price = close
    # pull back below EMA20 for 5 bars (chained closes), then reclaim it on the last bar
    dip_price = price
    for j in range(5):
        idx = n - 6 + j
        c = candles[idx]
        o = dip_price
        cl = dip_price - 0.5
        h = o + 0.02
        l = cl - 0.02
        candles[idx] = Candle(c.open_time, round(o, 4), round(h, 4), round(l, 4),
                              round(cl, 4), 100.0, c.close_time, True)
        dip_price = cl
    last = candles[-1]
    o = dip_price
    cl = dip_price + 4.0
    candles[-1] = Candle(last.open_time, round(o, 4), round(cl + 0.02, 4),
                         round(o - 0.02, 4), round(cl, 4), 100.0, last.close_time, True)
    return candles


def test_ema20_pullback_daily_strategy_and_preset_config():
    from futures_bot.config import ConfigError, load_config
    from futures_bot.strategy import Ema20PullbackDailyStrategy, STRATEGY_NAMES, build_strategy
    from types import SimpleNamespace

    assert "ema20_pullback_daily" in STRATEGY_NAMES
    cfg = SimpleNamespace(
        timeframe="4h", risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=2.0,
        strategy="ema20_pullback_daily", htf_timeframe="1d", htf_ema_period=200,
        adx_period=14, adx_min=20.0, ema_fast=9, ema_slow=21, atr_period=14, fee_rate=0.0005,
    )
    strat = build_strategy(cfg)
    assert isinstance(strat, Ema20PullbackDailyStrategy)
    assert strat.candles_needed(cfg) == 202 * 6
    candles = _trend_4h_candles()
    assert strat.evaluate(candles, cfg) == "LONG"
    # a short cross against the daily uptrend is blocked by the HTF filter
    from futures_bot.indicators import Candle
    down = list(candles)
    last = down[-1]
    prev = down[-2].close
    down[-1] = Candle(last.open_time, round(prev, 4), round(prev + 0.02, 4),
                      round(prev - 2.02, 4), round(prev - 2.0, 4), 100.0, last.close_time, True)
    assert strat.evaluate(down, cfg) is None

    env = {
        "STRATEGY": "ema20_pullback_daily", "TIMEFRAME": "4h", "HTF_TIMEFRAME": "1d",
        "HTF_EMA_PERIOD": "200", "STOP_ATR_MULTIPLIER": "2.0", "MAX_OPEN_POSITIONS": "5",
        "SYMBOLS": "BTCUSDT,ETHUSDT",
    }
    loaded = load_config(env=env, require_keys=False)
    assert loaded.strategy == "ema20_pullback_daily"
    assert loaded.stop_atr_multiplier == 2.0 and loaded.max_open_positions == 5
    with pytest.raises(ConfigError):
        load_config(env={**env, "TIMEFRAME": "15m"}, require_keys=False)
