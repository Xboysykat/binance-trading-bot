"""Tests for the account-level universe backtest (--universe-backtest)."""

from __future__ import annotations

import time

import pytest

from futures_bot.portfolio_sim import Variant, simulate_portfolio
from tools.portfolio_walkforward import PERIODS, prepare_timeframe, combine_oos, GRID_START_MS, TF_MS


R4_BASE = dict(
    take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
    fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
    block_entry_hours=(0, 20),
)


def test_universe_backtest_enforces_caps_and_runs_fast():
    tf = "4h"
    tf_ms = TF_MS[tf]
    pairs, dropped, med_atr, gaps = prepare_timeframe(tf, ["en1_a30"], limit_pairs=3)
    assert len(pairs) >= 1
    variant = Variant("high_win_rate_ensemble", "high_win_rate_ensemble", tf, "en1_a30", 2.0, **R4_BASE)
    oos_periods = [p for p in PERIODS if p[0].startswith("OOS_")]
    t0 = time.time()
    runs = []
    for name, ps, pe in oos_periods:
        run = simulate_portfolio(
            pairs, variant, tf_ms, GRID_START_MS, ps, pe, period=name,
            max_positions=5, max_open_risk_pct=10.0,
        )
        runs.append(run)
        assert run.peak_open_positions <= 5
        assert run.peak_open_risk_pct <= 10.0 + 1e-6
    elapsed = time.time() - t0
    assert elapsed < 60.0, f"universe backtest took {elapsed:.1f}s"
    combined = combine_oos(runs, 1000.0)
    assert combined["trades"] >= 0
    assert combined["win_rate_pct"] >= 0.0
