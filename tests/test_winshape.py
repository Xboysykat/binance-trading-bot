"""Tests for the short-timeframe win-rate study: new signals and the shape math."""

from __future__ import annotations

from array import array
from datetime import datetime, timezone

import pytest

from futures_bot.portfolio_sim import build_signals
from tools.winshape_walkforward import required_winrate, shape_math

TF_MS = 900_000  # 15m
DAY_MS = 86_400_000
BASE_MS = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


def daily_uptrend_bars(n_days=230):
    """15m bars that form a steady daily uptrend, then a dip and EMA20 reclaim."""
    bars_per_day = DAY_MS // TF_MS
    n = n_days * bars_per_day
    t = array("q", [BASE_MS + i * TF_MS for i in range(n)])
    o = array("d", [0.0]) * n
    h = array("d", [0.0]) * n
    l = array("d", [0.0]) * n
    c = array("d", [0.0]) * n
    v = array("d", [100.0]) * n
    price = 100.0
    for i in range(n):
        drift = 0.03
        o[i] = price
        c[i] = price + drift
        h[i] = c[i] + 0.05
        l[i] = o[i] - 0.05
        price = c[i]
    # Last day: sharp dip below EMA20, then a reclaim candle inside session hours (10:00 UTC).
    last = n - 1
    for j in range(10):
        idx = last - 20 + j
        o[idx] = price
        c[idx] = price - 3.0
        h[idx] = price + 0.05
        l[idx] = c[idx] - 0.05
    reclaim = last - 10  # late evening UTC -> session filter must reject it
    o[reclaim] = c[reclaim - 1]
    c[reclaim] = o[reclaim] + 6.0
    h[reclaim] = c[reclaim] + 0.05
    l[reclaim] = o[reclaim] - 0.05
    return t, o, h, l, c, v, reclaim


def test_pa20_daily200_long_signal_and_session_filter():
    t, o, h, l, c, v, reclaim = daily_uptrend_bars()
    sigs = build_signals(
        "15m", t, h, l, c, TF_MS, 0, len(c),
        ["pa20_daily200", "pa20_daily200_sess"], volumes=v,
    )
    assert sigs["pa20_daily200"][reclaim] == 1
    # reclaim candle is late evening UTC -> outside 07:00-16:00 UTC
    reclaim_hour = (t[reclaim] % DAY_MS) // 3_600_000
    assert not (7 <= reclaim_hour < 16)
    assert sigs["pa20_daily200_sess"][reclaim] == 0


def test_vol_bo_sess_needs_volume_and_session_hours():
    n = 80
    t = array("q", [BASE_MS + 10 * 3_600_000 + i * TF_MS for i in range(n)])
    # start at 10:00 UTC: bar 40 is 20:00? compute: 40*15m = 10h -> 20:00 UTC, outside session
    h = array("d", [10.0] * n)
    l = array("d", [9.0] * n)
    c = array("d", [9.5] * n)
    v = array("d", [100.0] * n)
    # inside session: bar 21 -> 15:15 UTC (bar 20 is the first with a complete prior channel)
    c[21] = 10.5
    h[21] = 10.6
    v[21] = 1000.0
    sig_ok = build_signals("15m", t, h, l, c, TF_MS, 0, n, ["vol_bo_sess"], volumes=v)["vol_bo_sess"]
    assert sig_ok[21] == 1
    # remove the volume expansion -> no signal
    v2 = array("d", [100.0] * n)
    sig_novol = build_signals("15m", t, h, l, c, TF_MS, 0, n, ["vol_bo_sess"], volumes=v2)["vol_bo_sess"]
    assert sig_novol[21] == 0
    # same breakout at 20:00 UTC (bar 40) -> session filter rejects it
    c[40] = 10.5
    h[40] = 10.6
    v[40] = 1000.0
    assert (t[40] % DAY_MS) // 3_600_000 == 20
    sig_late = build_signals("15m", t, h, l, c, TF_MS, 0, n, ["vol_bo_sess"], volumes=v)["vol_bo_sess"]
    assert sig_late[40] == 0


def test_vol_bo_sess_requires_volume_data():
    n = 30
    t = array("q", [BASE_MS + i * TF_MS for i in range(n)])
    h = array("d", [10.0] * n)
    l = array("d", [9.0] * n)
    c = array("d", [9.5] * n)
    with pytest.raises(ValueError):
        build_signals("15m", t, h, l, c, TF_MS, 0, n, ["vol_bo_sess"], volumes=None)


def test_shape_math_and_required_win_rate():
    s0 = shape_math(0.0)
    assert s0["arith_month_pct"] == pytest.approx(60.0, abs=0.01)
    assert s0["compound_month_pct"] == pytest.approx(79.03, abs=0.05)
    # 20 wins +4%, 10 losses -2% on a growing balance
    assert s0["end_1000_after_12m"] == pytest.approx(1000.0 * (1.04 ** 20 * 0.98 ** 10) ** 12, rel=1e-6)
    # 15-20% per month at 30 trades, 1:2, 2% risk, no fees
    assert required_winrate(15.0, 0.0, 30) == pytest.approx(41.8, abs=0.1)
    assert required_winrate(20.0, 0.0, 30) == pytest.approx(44.2, abs=0.1)
    # fees raise the needed win rate
    assert required_winrate(15.0, 0.07, 30) > required_winrate(15.0, 0.0, 30)
    # the user's 66.7% shape clears even a high fee
    assert required_winrate(60.0, 0.14, 30) < 66.7
