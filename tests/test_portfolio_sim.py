"""Unit tests for the fast portfolio simulator (synthetic data, no network)."""

from __future__ import annotations

import unittest
from array import array
from datetime import datetime, timezone

from futures_bot.exchange import SymbolRules
from futures_bot.portfolio_sim import (
    DAY_MS,
    PairData,
    Variant,
    atr_array,
    build_signals,
    ema_array,
    guard_summary,
    halt_stats,
    rolling_max_incl,
    rolling_max_prev,
    rolling_min_incl,
    rolling_min_prev,
    simulate_portfolio,
)

TF_MS = 3_600_000  # 1h grid for the synthetic tests
GRID_START = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=0.0, min_notional=5.0,
)


def make_pair(symbol="TESTUSDT", n=40, price=100.0, atr=1.0, signal_at=None, rules=RULES):
    o = array("d", [price] * n)
    h = array("d", [price] * n)
    l = array("d", [price] * n)
    c = array("d", [price] * n)
    at = array("d", [atr] * n)
    rmax = array("d", [price * 1.001] * n)
    rmin = array("d", [price * 0.999] * n)
    sig = bytearray(n)
    if signal_at:
        for r, d in signal_at.items():
            sig[r] = 1 if d == "LONG" else 2
    return PairData(
        symbol=symbol, offset=0, o=o, h=h, l=l, c=c, atr=at, rmax14=rmax, rmin14=rmin,
        signals={"don20": sig}, rules=rules,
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


def run(pairs, variant, n=40, max_positions=5, start_balance=1000.0):
    period_end = GRID_START + n * TF_MS
    return simulate_portfolio(
        pairs, variant, TF_MS, GRID_START, GRID_START, period_end,
        start_balance=start_balance, max_positions=max_positions,
    )


V = Variant("T1", "test", "1h", "don20", 2.0)  # stop = 2 x ATR = 2.0 -> 2% stop at price 100


class IndicatorTests(unittest.TestCase):
    def test_ema_seed_and_values(self):
        vals = array("d", [1, 2, 3, 4, 5, 6])
        out = ema_array(vals, 3)
        self.assertTrue(out[0] != out[0])
        self.assertAlmostEqual(out[2], 2.0)
        self.assertAlmostEqual(out[3], 3.0)
        self.assertAlmostEqual(out[4], 4.0)

    def test_atr_first_value_matches_wilder_seed(self):
        h = array("d", [2, 3, 4, 5])
        l = array("d", [1, 2, 3, 4])
        c = array("d", [1.5, 2.5, 3.5, 4.5])
        out = atr_array(h, l, c, 2)
        self.assertTrue(out[1] != out[1])
        self.assertAlmostEqual(out[2], 1.5)
        self.assertAlmostEqual(out[3], 1.5)

    def test_rolling_window_bounds(self):
        vals = array("d", [3, 1, 4, 1, 5, 9, 2])
        self.assertEqual(rolling_max_prev(vals, 3)[3], 4)
        self.assertEqual(rolling_min_prev(vals, 3)[3], 1)
        self.assertEqual(rolling_max_incl(vals, 3)[2], 4)
        self.assertEqual(rolling_min_incl(vals, 3)[2], 1)
        self.assertTrue(rolling_max_prev(vals, 3)[2] != rolling_max_prev(vals, 3)[2])

    def test_donchian_breakout_signal_and_filter(self):
        n = 60
        t = array("q", [GRID_START + i * TF_MS for i in range(n)])
        h = array("d", [10.0] * n)
        l = array("d", [9.0] * n)
        c = array("d", [9.5] * n)
        c[40] = 10.5  # closes above the prior 20-bar high -> LONG
        sig = build_signals("1h", t, h, l, c, TF_MS, 0, n, ["don20"])["don20"]
        self.assertEqual(list(sig).count(0), n - 1)
        self.assertEqual(sig[40], 1)
        c[41] = 8.5  # closes below the prior 20-bar low -> SHORT
        sig = build_signals("1h", t, h, l, c, TF_MS, 0, n, ["don20"])["don20"]
        self.assertEqual(sig[41], 2)


class PortfolioRuleTests(unittest.TestCase):
    def test_long_take_profit_one_to_two_and_guard_passes(self):
        pair = make_pair(n=40, signal_at={5: "LONG"})
        # entry at bar 6 open = 100, stop 98, take 104
        set_bar(pair, 6, open_=100.0, high=101.0, low=99.0, close=100.5)
        set_bar(pair, 7, open_=100.5, high=104.5, low=100.0, close=104.0)
        res = run([pair], V)
        self.assertEqual(len(res.trades), 1)
        tr = res.trades[0]
        self.assertEqual(tr.direction, "LONG")
        self.assertEqual(tr.entry_time_ms, GRID_START + 6 * TF_MS)
        self.assertEqual(tr.exit_reason, "TAKE")
        self.assertAlmostEqual(tr.exit_price, 104.0)
        self.assertLessEqual(tr.risk_at_stop, tr.balance_before * 0.02 + 1e-9)
        self.assertGreaterEqual(tr.risk_reward, 2.0)
        # net is below +2R because the risk basis includes the fee at the stop
        self.assertGreater(tr.r_multiple, 1.8)
        self.assertLess(tr.r_multiple, 2.0)
        self.assertEqual(guard_summary(res.trades)["failures"], 0)

    def test_stop_loss_and_stop_wins_when_both_touched(self):
        pair = make_pair(n=40, signal_at={5: "LONG"})
        set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
        set_bar(pair, 7, high=105.0, low=97.0, close=100.0)  # touches stop and take
        res = run([pair], V)
        tr = res.trades[0]
        self.assertEqual(tr.exit_reason, "STOP")
        self.assertAlmostEqual(tr.exit_price, 98.0)
        self.assertLess(tr.r_multiple, -0.9)
        self.assertGreater(tr.r_multiple, -1.05)

    def test_short_trade_mirror(self):
        pair = make_pair(n=40, signal_at={5: "SHORT"})
        set_bar(pair, 6, open_=100.0, high=101.0, low=99.5, close=100.0)
        set_bar(pair, 7, high=100.0, low=95.5, close=96.0)
        res = run([pair], V)
        tr = res.trades[0]
        self.assertEqual(tr.direction, "SHORT")
        self.assertEqual(tr.exit_reason, "TAKE")
        self.assertAlmostEqual(tr.exit_price, 96.0)

    def test_max_positions_cap_skips_extra_signals(self):
        p1 = make_pair("AAAUSDT", 40, signal_at={5: "LONG"})
        p2 = make_pair("BBBUSDT", 40, signal_at={5: "LONG"})
        for p in (p1, p2):
            set_bar(p, 6, open_=100.0, high=101.0, low=99.0, close=100.0)
            set_bar(p, 7, high=104.5, low=100.0, close=104.0)
        res = run([p1, p2], V, max_positions=1)
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.skipped, 1)
        self.assertEqual(res.signals, 2)

    def test_volatility_leverage_is_capped_at_five(self):
        pair = make_pair(n=40, signal_at={5: "LONG"}, atr=0.1)  # tiny ATR -> low vol -> 5x
        set_bar(pair, 6, open_=100.0, high=101.0, low=99.9, close=100.0)
        set_bar(pair, 7, high=110.0, low=99.9, close=100.0)
        res = run([pair], V)
        self.assertEqual(len(res.trades), 1)
        self.assertLessEqual(res.trades[0].leverage, 5)
        # wide ATR% -> higher volatility -> lower leverage
        pair2 = make_pair(n=40, signal_at={5: "LONG"}, atr=4.0)
        set_bar(pair2, 6, open_=100.0, high=101.0, low=60.0, close=100.0)
        res2 = run([pair2], V)
        self.assertLess(res2.trades[0].leverage, res.trades[0].leverage)

    def test_breakeven_stop_after_one_r(self):
        var = Variant("BE", "be", "1h", "don20", 2.0, "be")
        pair = make_pair(n=40, signal_at={5: "LONG"})
        set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
        # bar 7 reaches +1R (high 102) but not 2R; stop moves to entry for bar 8+
        set_bar(pair, 7, high=102.0, low=100.0, close=101.0)
        # bar 8 falls back to entry -> out at entry (small fee loss), not at -1R
        set_bar(pair, 8, high=101.0, low=99.0, close=99.5)
        res = run([pair], var)
        tr = res.trades[0]
        self.assertEqual(tr.exit_reason, "STOP")
        self.assertAlmostEqual(tr.exit_price, 100.0)
        self.assertGreater(tr.r_multiple, -0.1)
        self.assertLess(tr.r_multiple, 0.0)

    def test_trailing_stop_locks_profit_and_keeps_two_r_target(self):
        var = Variant("TR", "trail", "1h", "don20", 2.0, "trail", 1.5)
        pair = make_pair(n=40, signal_at={5: "LONG"})
        set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
        # reach +1R: high 102, close 101.8 -> trail stop = 101.8 - 1.5*1.0 = 100.3
        set_bar(pair, 7, high=102.0, low=100.0, close=101.8)
        # take must still be 104 (not moved)
        set_bar(pair, 8, high=103.5, low=100.2, close=100.2)  # low <= 100.3 -> stop out
        res = run([pair], var)
        tr = res.trades[0]
        self.assertEqual(tr.exit_reason, "STOP")
        self.assertAlmostEqual(tr.take_price, 104.0)
        self.assertGreater(tr.exit_price, 100.29)
        self.assertLess(tr.exit_price, 100.5)
        self.assertGreater(tr.r_multiple, 0.0)

    def test_end_of_period_closes_open_trade_at_close(self):
        pair = make_pair(n=20, signal_at={5: "LONG"})
        set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.2)
        for i in range(7, 20):
            set_bar(pair, i, open_=100.2, high=100.4, low=99.8, close=100.3)
        res = run([pair], V, n=20)
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.trades[0].exit_reason, "END")
        self.assertAlmostEqual(res.trades[0].exit_price, 100.3)

    def test_second_trade_sizes_from_updated_balance(self):
        pair = make_pair(n=40, signal_at={5: "LONG", 15: "LONG"})
        set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
        set_bar(pair, 7, high=104.5, low=100.0, close=104.0)   # +2R win, balance grows
        set_bar(pair, 15, open_=100.0, high=100.5, low=99.5, close=100.0)  # signal bar
        set_bar(pair, 16, open_=100.0, high=100.5, low=99.5, close=100.0)
        set_bar(pair, 17, high=104.5, low=100.0, close=104.0)
        res = run([pair], V)
        self.assertEqual(len(res.trades), 2)
        t1, t2 = res.trades
        self.assertGreater(t2.balance_before, t1.balance_before)
        self.assertLessEqual(t2.risk_at_stop, t2.balance_before * 0.02 + 1e-9)
        self.assertAlmostEqual(t2.risk_pct_of_balance, 2.0, places=2)

    def test_fee_in_r_and_monthly_metrics(self):
        pair = make_pair(n=40, signal_at={5: "LONG"})
        set_bar(pair, 6, open_=100.0, high=100.5, low=99.5, close=100.0)
        set_bar(pair, 7, high=104.5, low=100.0, close=104.0)
        res = run([pair], V)
        m = res.metrics()
        self.assertGreater(m["fee_in_r"], 0.0)
        # 2% stop distance -> round-trip fee 0.1% / 2% = 0.05R
        self.assertAlmostEqual(m["fee_in_r"], 0.05, delta=0.01)
        self.assertGreater(m["return_pct"], 3.0)
        self.assertEqual(m["trades"], 1)
        self.assertEqual(m["win_rate_pct"], 100.0)
        self.assertTrue(res.monthly)

    def test_halt_stats_counts_three_loss_streak_and_daily_limit(self):
        # signals at bars 0,2,4,6 -> entries 1,3,5,7, stop exits in the same UTC day
        pair = make_pair(n=20, signal_at={0: "LONG", 2: "LONG", 4: "LONG", 6: "LONG"})
        for entry in (1, 3, 5, 7):
            set_bar(pair, entry, open_=100.0, high=100.5, low=99.5, close=100.0)
            set_bar(pair, entry + 1, high=100.5, low=97.0, close=98.0)  # stop loss
        res = run([pair], V, n=20)
        self.assertEqual(len(res.trades), 4)
        stats = halt_stats(res.trades)
        self.assertEqual(stats["kill_switch_hits"], 1)
        self.assertIsNotNone(stats["first_kill_switch_date"])
        # 3 losses x 2% = 6% in one UTC day -> daily limit day counted
        self.assertGreaterEqual(stats["daily_limit_days"], 1)


if __name__ == "__main__":
    unittest.main()
