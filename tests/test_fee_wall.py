"""Tests for the fee-wall study features: maker/taker fee mix, Donchian limit level, fee math."""

from __future__ import annotations

from array import array
from datetime import datetime, timezone

import pytest

from futures_bot.exchange import SymbolRules
from futures_bot.portfolio_sim import (
    DAY_MS,
    MAKER_FEE_RATE,
    TAKER_FEE_RATE,
    PairData,
    Variant,
    build_signals,
    simulate_portfolio,
)
from tools.fee_wall import (
    breakeven_win_rate_asym,
    expectancy_r_asym,
    fee_audit,
    fee_r_from_stop,
)

TF_MS = 3_600_000
GRID_START = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=0.0, min_notional=5.0,
)


def make_pair(n=40, signal_at=None, ema20=None, don_hi=None, don_lo=None, signal_key="don20"):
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
    if don_hi is not None:
        extra["don20_hi"] = array("d", [don_hi] * n)
    if don_lo is not None:
        extra["don20_lo"] = array("d", [don_lo] * n)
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


def test_maker_fee_mix_take_is_maker_stop_is_taker():
    # stop = 1 x ATR = 1.0 -> stop 99, 0.5R take = 100.5
    v = Variant(
        "M", "maker limit", "1h", "don20", 1.0, take_mult=0.5,
        entry_mode="limit", maker_fees=True, limit_level="ema20",
    )
    pair = make_pair(signal_at={5: "LONG"}, ema20=100.0)
    set_bar(pair, 6, open_=101.0, high=101.5, low=99.5, close=100.5)  # fill at 100
    set_bar(pair, 7, open_=100.5, high=101.0, low=100.0, close=100.8)  # take 100.5
    res = run([pair], v)
    assert len(res.trades) == 1
    tr = res.trades[0]
    assert tr.entry_price == pytest.approx(100.0)
    assert tr.exit_reason == "TAKE"
    assert tr.exit_price == pytest.approx(100.5)
    expected_fees = tr.qty * (MAKER_FEE_RATE * 100.0 + MAKER_FEE_RATE * 100.5)
    assert tr.fees == pytest.approx(expected_fees, rel=1e-9)
    assert fee_audit(res.trades, True)["fee_failures"] == 0

    # same entry but the bar hits the stop: exit fee is the taker rate
    pair2 = make_pair(signal_at={5: "LONG"}, ema20=100.0)
    set_bar(pair2, 6, open_=101.0, high=101.5, low=99.5, close=100.5)
    set_bar(pair2, 7, open_=100.5, high=100.6, low=98.0, close=98.2)  # stop 99
    res2 = run([pair2], v)
    tr2 = res2.trades[0]
    assert tr2.exit_reason == "STOP"
    assert tr2.exit_price == pytest.approx(99.0)
    expected2 = tr2.qty * (MAKER_FEE_RATE * 100.0 + TAKER_FEE_RATE * 99.0)
    assert tr2.fees == pytest.approx(expected2, rel=1e-9)
    assert fee_audit(res2.trades, True)["fee_failures"] == 0
    # fees with the maker mix are lower than the taker baseline on the same trade
    assert tr2.fees < tr2.qty * TAKER_FEE_RATE * (100.0 + 99.0)


def test_taker_baseline_fee_unchanged():
    v = Variant("T", "taker", "1h", "don20", 1.0, take_mult=0.5)
    pair = make_pair(signal_at={5: "LONG"})
    set_bar(pair, 6, open_=100.0, high=100.2, low=99.8, close=100.0)
    set_bar(pair, 7, open_=100.0, high=100.6, low=99.9, close=100.4)
    res = run([pair], v)
    tr = res.trades[0]
    assert tr.exit_reason == "TAKE"
    expected = tr.qty * TAKER_FEE_RATE * (tr.entry_price + tr.exit_price)
    assert tr.fees == pytest.approx(expected, rel=1e-9)
    assert fee_audit(res.trades, False)["fee_failures"] == 0


def test_donchian_limit_level_fills_at_broken_channel_and_skips_miss():
    v = Variant(
        "DL", "donchian retest limit", "1h", "don20_limit", 1.0, take_mult=0.5,
        entry_mode="limit", maker_fees=True, limit_level="don20",
    )
    pair = make_pair(signal_at={5: "LONG"}, don_hi=100.0, don_lo=95.0, signal_key="don20_limit")
    set_bar(pair, 6, open_=101.0, high=101.5, low=99.8, close=100.5)  # low <= 100 -> fill 100
    set_bar(pair, 7, open_=100.5, high=101.0, low=100.1, close=100.8)  # take 100.5
    res = run([pair], v)
    assert len(res.trades) == 1
    tr = res.trades[0]
    assert tr.entry_price == pytest.approx(100.0)
    assert tr.take_price == pytest.approx(100.5)
    assert tr.exit_reason == "TAKE"

    # price never comes back to the broken level -> no trade
    pair2 = make_pair(signal_at={5: "LONG"}, don_hi=100.0, don_lo=95.0, signal_key="don20_limit")
    set_bar(pair2, 6, open_=101.0, high=102.0, low=100.5, close=101.5)
    res2 = run([pair2], v)
    assert res2.trades == []
    assert res2.skipped >= 1

    # short side uses the prior 20-bar low
    pair3 = make_pair(signal_at={5: "SHORT"}, don_hi=105.0, don_lo=100.0, signal_key="don20_limit")
    set_bar(pair3, 6, open_=99.0, high=100.2, low=98.8, close=99.5)  # high >= 100 -> fill 100
    set_bar(pair3, 7, open_=99.5, high=99.9, low=99.0, close=99.2)  # take 99.5
    res3 = run([pair3], v)
    assert res3.trades[0].direction == "SHORT"
    assert res3.trades[0].entry_price == pytest.approx(100.0)
    assert res3.trades[0].take_price == pytest.approx(99.5)


def test_don20_limit_signal_and_levels_built():
    from futures_bot.portfolio_sim import build_pair_data
    # 30 bars: flat at 100, then close breaks above the prior 20-bar high at bar 25
    n = 30
    base = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    times = [base + i * TF_MS for i in range(n)]
    op = [100.0] * n
    hi = [100.5] * n
    lo = [99.5] * n
    cl = [100.0] * n
    cl[25] = 101.0
    pd = build_pair_data(
        "TESTUSDT", "1h", TF_MS, RULES, times, hi, lo, cl, op,
        times[0], n, ["don20", "don20_limit"], volumes=[1.0] * n,
    )
    assert pd.signals["don20"][25] == 1
    assert pd.signals["don20_limit"][25] == 1
    assert list(pd.signals["don20"]) == list(pd.signals["don20_limit"])
    assert pd.extra["don20_hi"][25] == pytest.approx(100.5)
    assert pd.extra["don20_lo"][25] == pytest.approx(99.5)
    assert DAY_MS == 86_400_000


def test_fee_in_r_and_breakeven_with_maker_mix():
    # stop 6% of price: taker round trip 0.10% = 0.01667R; maker win 0.04% = 0.00667R;
    # maker loss 0.04% + 0.05% = 0.07%? entry maker 0.02% + stop taker 0.05% = 0.07% -> 0.01167R
    assert fee_r_from_stop(6.0, False, True) == pytest.approx(0.016667, abs=1e-5)
    assert fee_r_from_stop(6.0, True, True) == pytest.approx(0.006667, abs=1e-5)
    assert fee_r_from_stop(6.0, True, False) == pytest.approx(0.011667, abs=1e-5)
    assert fee_r_from_stop(0.0, True, True) == 0.0
    fw = fee_r_from_stop(6.0, True, True)
    fl = fee_r_from_stop(6.0, True, False)
    be = breakeven_win_rate_asym(0.5, fw, fl)
    # symmetric formula at zero fee gives 66.67%
    assert breakeven_win_rate_asym(0.5, 0.0, 0.0) == pytest.approx(66.6667, abs=1e-3)
    assert be == pytest.approx((1.0 + fl) / (1.5 + fl - fw) * 100.0, abs=1e-9)
    assert 65.0 < be < 68.0
    assert expectancy_r_asym(be, 0.5, fw, fl) == pytest.approx(0.0, abs=1e-9)
    assert expectancy_r_asym(be + 1.0, 0.5, fw, fl) > 0.0
    assert expectancy_r_asym(be - 1.0, 0.5, fw, fl) < 0.0
