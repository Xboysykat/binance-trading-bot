"""Tests for round-4 features: strict fill pad, deeper limit, vol floor, hour block, slope gate."""

from __future__ import annotations

from array import array
from datetime import datetime, timezone

import pytest

from futures_bot.exchange import SymbolRules
from futures_bot.portfolio_sim import (
    DAY_MS,
    PairData,
    Variant,
    build_pair_data,
    build_signals,
    daily_ema_slope_gate_array,
    simulate_portfolio,
)

TF_MS = 14_400_000
GRID_START = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=0.0, min_notional=5.0,
)


def make_pair(n=40, signal_at=None, ema20=None, atr_val=1.0, signal_key="don20"):
    price = 100.0
    o = array("d", [price] * n)
    h = array("d", [price] * n)
    l = array("d", [price] * n)
    c = array("d", [price] * n)
    at = array("d", [atr_val] * n)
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
        signals={signal_key: sig}, rules=RULES, extra=extra,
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


def maker_variant(**kw):
    base = dict(take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20")
    base.update(kw)
    return Variant("T", "test", "4h", "don20", 2.0, **base)


def test_strict_fill_pad_fills_deeper_and_misses_shallow():
    # limit at 100, ATR = 1: bar 6 low 99.90 is 0.10 ATR past the level
    for pad, expect_fill in ((0.0, True), (0.05, True), (0.10, True), (0.25, False)):
        pair = make_pair(signal_at={5: "LONG"}, ema20=100.0, atr_val=1.0)
        set_bar(pair, 6, open_=100.5, high=100.8, low=99.90, close=100.2)
        set_bar(pair, 7, open_=100.2, high=101.5, low=100.0, close=101.2)
        set_bar(pair, 8, open_=101.2, high=101.5, low=100.0, close=101.0)
        v = maker_variant(fill_pad_atr=pad)
        res = run([pair], v)
        if expect_fill:
            assert len(res.trades) == 1, f"pad {pad} should fill"
            assert res.trades[0].entry_price == pytest.approx(100.0)
            assert res.trades[0].take_price == pytest.approx(101.0)  # 0.5R of 2*ATR
            assert res.limit_misses == 0
        else:
            assert res.trades == [], f"pad {pad} should miss"
            assert res.limit_misses == 1
            assert res.skipped >= 1


def test_deeper_limit_offset_lowers_entry_and_take():
    pair = make_pair(signal_at={5: "LONG"}, ema20=100.0, atr_val=1.0)
    set_bar(pair, 6, open_=100.0, high=100.2, low=99.6, close=99.8)  # low <= 99.75 -> fill
    set_bar(pair, 7, open_=99.8, high=101.0, low=99.5, close=100.9)
    v = maker_variant(limit_offset_atr=0.25)
    res = run([pair], v)
    tr = res.trades[0]
    assert tr.entry_price == pytest.approx(99.75)
    assert tr.stop_price == pytest.approx(97.75)
    assert tr.take_price == pytest.approx(100.75)
    # the limit at 99.75 is not reached when the bar only dips to 99.8
    pair2 = make_pair(signal_at={5: "LONG"}, ema20=100.0, atr_val=1.0)
    set_bar(pair2, 6, open_=100.0, high=100.2, low=99.8, close=99.9)
    res2 = run([pair2], v)
    assert res2.trades == []
    assert res2.limit_misses == 1


def test_volatility_floor_skips_narrow_stop():
    # ATR 1 at price 100 -> stop 2% of price < 7.0% -> skipped
    pair = make_pair(signal_at={5: "LONG"}, ema20=100.0, atr_val=1.0)
    set_bar(pair, 6, open_=100.5, high=100.8, low=99.9, close=100.2)
    set_bar(pair, 7, open_=100.2, high=101.5, low=100.0, close=101.2)
    v = maker_variant(min_stop_pct=7.0)
    res = run([pair], v)
    assert res.trades == []
    assert res.skipped >= 1
    assert res.limit_misses == 0  # the fill happened, the trade was rejected by the floor
    # ATR 4 at price 100 -> stop 8% of price >= 7.0% -> taken
    pair2 = make_pair(signal_at={5: "LONG"}, ema20=100.0, atr_val=4.0)
    set_bar(pair2, 6, open_=100.5, high=100.8, low=99.9, close=100.2)
    set_bar(pair2, 7, open_=100.2, high=105.0, low=100.0, close=104.0)
    res2 = run([pair2], v)
    assert len(res2.trades) == 1
    assert res2.trades[0].stop_price == pytest.approx(92.0)


def test_block_entry_hours_skips_entry_bar_at_blocked_utc_hour():
    # grid starts 2024-01-01 00:00 UTC; signal at r=5 -> entry bar r=6 = day 2? 6*4h=24h -> 00:00 UTC
    pair = make_pair(signal_at={5: "LONG"}, ema20=100.0, atr_val=1.0)
    set_bar(pair, 6, open_=100.5, high=100.8, low=99.9, close=100.2)
    set_bar(pair, 7, open_=100.2, high=101.5, low=100.0, close=101.2)
    v = maker_variant(block_entry_hours=(0, 20))
    res = run([pair], v)
    assert res.trades == []
    assert res.skipped >= 1
    # signal at r=6 -> entry bar r=7 = 04:00 UTC, not blocked -> trade is taken
    pair2 = make_pair(signal_at={6: "LONG"}, ema20=100.0, atr_val=1.0)
    set_bar(pair2, 7, open_=100.5, high=100.8, low=99.9, close=100.2)
    set_bar(pair2, 8, open_=100.2, high=101.5, low=100.0, close=101.2)
    res2 = run([pair2], v)
    assert len(res2.trades) == 1


def test_daily_ema_slope_gate_and_slope_signal():
    # 260 daily bars rising by 0.2: close > EMA200 and EMA200 slope positive -> 1
    n = 260
    t = array("q", [GRID_START + i * DAY_MS for i in range(n)])
    up = array("d", [100.0 + 0.2 * i for i in range(n)])
    gate_up = daily_ema_slope_gate_array(t, up, DAY_MS, 200, 10)
    assert gate_up[n - 1] == 1
    assert gate_up[190] == 0  # before EMA200 has a slope
    down = array("d", [200.0 - 0.2 * i for i in range(n)])
    gate_dn = daily_ema_slope_gate_array(t, down, DAY_MS, 200, 10)
    assert gate_dn[n - 1] == 2

    # 4h rising trend (ADX high), 5-bar dip under EMA20, then reclaim on the last bar
    n4 = 230 * 6
    base = GRID_START
    times = array("q", [base + i * TF_MS for i in range(n4)])
    e = TF_MS
    closes = [100.0 + 0.02 * i for i in range(n4)]
    price = closes[-1]
    dip = price
    for j in range(5):
        idx = n4 - 6 + j
        dip = dip - 0.5
        closes[idx] = dip
    closes[-1] = dip + 4.0
    opens = [closes[0]] + closes[:-1]
    highs = [max(o, c) + 0.02 for o, c in zip(opens, closes)]
    lows = [min(o, c) - 0.02 for o, c in zip(opens, closes)]
    sig = build_signals(
        "4h", times, highs, lows, closes, TF_MS, 0, n4, ["pa20_daily200_slope"]
    )["pa20_daily200_slope"]
    assert sig[n4 - 1] == 1

    # build_pair_data also prepares the ema20 level for the limit entry
    pd = build_pair_data(
        "TESTUSDT", "4h", TF_MS, RULES, times, highs, lows, closes, opens,
        base, n4, ["pa20_daily200_slope"], volumes=[1.0] * n4,
    )
    assert "ema20" in pd.extra
    assert pd.signals["pa20_daily200_slope"][n4 - 1] == 1
