"""Backtest tests, including the main guard: no simulated trade may ever risk
more than 2% of the balance at entry or have a reward smaller than 2x the stop."""

import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from futures_bot.backtest import (
    BacktestTrade,
    _check_exit,
    guard_failures,
    simulate,
    trade_rule_problems,
)
from futures_bot.backtest_data import default_rules, parse_kline_csv
from futures_bot.exchange import SymbolRules
from futures_bot.indicators import Candle
from futures_bot.risk import calculate_position_size, calculate_stop_take, select_leverage

TEST_RULES = SymbolRules(
    symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=500.0, min_notional=5.0,
)


def make_cfg(**overrides):
    base = dict(
        timeframe="15m", risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=1.5,
        strategy="ema_cross", htf_timeframe="4h", htf_ema_period=50, adx_period=14,
        adx_min=20.0, donchian_lookback=20,
        ema_fast=9, ema_slow=21, atr_period=14, fee_rate=0.0005,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def random_walk_candles(seed, n=1500, start=100.0, vol=0.004, step_seconds=900):
    """Deterministic synthetic market with up and down regimes, so EMA crosses happen."""
    rng = random.Random(seed)
    candles = []
    price = start
    t0 = 1_700_000_000_000
    for i in range(n):
        phase = (i // 120) % 3
        drift = 0.0015 if phase == 0 else (-0.0012 if phase == 1 else 0.0)
        open_ = price
        close = max(0.01, open_ * (1.0 + drift + rng.gauss(0.0, vol)))
        high = max(open_, close) * (1.0 + abs(rng.gauss(0.0, vol * 0.6)))
        low = min(open_, close) * (1.0 - abs(rng.gauss(0.0, vol * 0.6)))
        open_time = t0 + i * step_seconds * 1000
        candles.append(
            Candle(
                open_time=open_time,
                open=round(open_, 4),
                high=round(high, 4),
                low=round(low, 4),
                close=round(close, 4),
                volume=100.0,
                close_time=open_time + step_seconds * 1000 - 1,
                closed=True,
            )
        )
        price = round(close, 4)
    return candles


def _valid_trade(**overrides):
    base = dict(
        symbol="TESTUSDT", direction="LONG", signal_time_ms=0, entry_time_ms=1, exit_time_ms=2,
        entry_price=100.0, stop_price=99.0, take_price=102.0, qty=1.0, leverage=5,
        balance_before=1000.0, balance_after=1019.0, risk_budget=20.0, risk_at_stop=20.0,
        risk_pct_of_balance=2.0, risk_pct_of_start_balance=2.0, stop_distance=1.0,
        reward_distance=2.0, risk_reward=2.0, exit_reason="TAKE", exit_price=102.0,
        gross_pnl=2.0, fees=1.0, net_pnl=1.0, r_multiple=0.05, atr=0.66, atr_pct=0.66, swing_pct=1.0,
    )
    base.update(overrides)
    return BacktestTrade(**base)


# ---------------------------------------------------------------------------
# THE GUARD: 2% risk cap and 1:2 reward for every simulated trade
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2])
@pytest.mark.parametrize("risk_pct, max_lev", [(0.5, 5), (1.0, 3), (2.0, 5), (2.0, 1)])
@pytest.mark.parametrize("stop_mult, fee", [(1.0, 0.0), (1.5, 0.0005), (2.5, 0.001)])
@pytest.mark.parametrize("start_balance", [150.0, 1000.0])
def test_no_simulated_trade_breaks_the_2pct_or_1to2_rule(seed, risk_pct, max_lev, stop_mult, fee, start_balance):
    cfg = make_cfg(
        risk_per_trade_pct=risk_pct, max_leverage=max_lev, stop_atr_multiplier=stop_mult, fee_rate=fee
    )
    candles = random_walk_candles(seed, n=650)
    result = simulate(candles, cfg, "TESTUSDT", TEST_RULES, start_balance=start_balance)

    assert len(result.trades) > 0, "test data must produce trades for the guard to check"
    for index, trade in enumerate(result.trades):
        allowed = trade.balance_before * 0.02
        assert trade.risk_at_stop <= allowed + 1e-9, (
            f"trade {index}: risk {trade.risk_at_stop} is above 2% of balance at entry ({allowed})"
        )
        assert trade.risk_pct_of_balance <= 2.0 + 1e-9, f"trade {index}: risk % above 2"
        assert trade.reward_distance >= 2.0 * trade.stop_distance - 1e-9, (
            f"trade {index}: reward {trade.reward_distance} < 2 x stop {trade.stop_distance}"
        )
        assert trade.risk_reward >= 2.0 - 1e-9, f"trade {index}: R:R below 1:2"
        assert trade_rule_problems(trade) == []

    failures = guard_failures(result.trades)
    assert failures == []
    metrics = result.metrics()
    assert metrics["risk_breaches"] == 0
    assert metrics["ratio_breaches"] == 0
    assert metrics["max_risk_pct_of_balance_at_entry"] <= 2.0


def test_guard_flags_risk_above_two_percent():
    bad = _valid_trade(risk_at_stop=20.01, risk_pct_of_balance=2.001, balance_before=1000.0)
    problems = trade_rule_problems(bad)
    assert any("above 2% of the balance at entry" in p for p in problems)
    assert any("2.001000% of the balance at entry (limit 2%)" in p for p in problems)

    valid = _valid_trade()
    failures = guard_failures([valid, bad])
    assert [index for index, _ in failures] == [1]


def test_guard_flags_reward_smaller_than_twice_the_stop():
    bad = _valid_trade(take_price=101.99, reward_distance=1.99, risk_reward=1.99)
    problems = trade_rule_problems(bad)
    assert any("smaller than 2 x stop distance" in p for p in problems)
    assert any("1:2" in p for p in problems)
    assert guard_failures([bad])[0][0] == 0

    # A risk breach with a bad ratio gives both problems.
    both = _valid_trade(risk_at_stop=25.0, risk_pct_of_balance=2.5, reward_distance=1.5, risk_reward=1.5)
    assert len(trade_rule_problems(both)) == 4


def test_guard_accepts_valid_trades_on_the_boundary():
    assert trade_rule_problems(_valid_trade()) == []
    assert trade_rule_problems(_valid_trade(risk_at_stop=20.0, risk_pct_of_balance=2.0)) == []
    assert guard_failures([_valid_trade(), _valid_trade(direction="SHORT")]) == []


# ---------------------------------------------------------------------------
# Simulation behaviour
# ---------------------------------------------------------------------------


def test_entry_is_next_candle_open_and_uses_the_same_formulas_as_the_live_bot():
    candles = random_walk_candles(7, n=800)
    cfg = make_cfg()
    result = simulate(candles, cfg, "TESTUSDT", TEST_RULES, start_balance=1000.0)
    assert result.trades

    index_by_time = {c.open_time: i for i, c in enumerate(candles)}
    for trade in result.trades:
        # signal on one closed candle -> entry at the open of the next candle (no look-ahead)
        assert index_by_time[trade.entry_time_ms] == index_by_time[trade.signal_time_ms] + 1
        entry_candle_open = candles[index_by_time[trade.entry_time_ms]].open
        assert trade.entry_price == pytest.approx(
            calculate_stop_take(entry_candle_open, trade.direction, 1.0, TEST_RULES.tick_size).entry_price
        )

        expected_st = calculate_stop_take(
            trade.entry_price, trade.direction, trade.atr * cfg.stop_atr_multiplier, TEST_RULES.tick_size
        )
        assert trade.stop_price == pytest.approx(expected_st.stop_price)
        assert trade.take_price == pytest.approx(expected_st.take_price)
        assert trade.risk_reward == pytest.approx(expected_st.risk_reward)

        expected_lev = select_leverage(trade.atr_pct, trade.swing_pct, cfg.max_leverage)
        assert trade.leverage == expected_lev.leverage

        expected_size = calculate_position_size(
            balance=trade.balance_before,
            risk_pct=cfg.risk_per_trade_pct,
            entry_price=trade.entry_price,
            stop_price=trade.stop_price,
            leverage=expected_lev.leverage,
            fee_rate=cfg.fee_rate,
            min_qty=TEST_RULES.min_qty,
            qty_step=TEST_RULES.step_size,
            available_balance=trade.balance_before,
            max_qty=TEST_RULES.max_qty,
        )
        assert trade.qty == pytest.approx(expected_size.quantity)
        assert trade.risk_at_stop == pytest.approx(expected_size.risk_at_stop)

    balance = 1000.0
    for trade in result.trades:
        assert trade.balance_before == pytest.approx(balance)
        assert trade.balance_after == pytest.approx(balance + trade.net_pnl)
        balance = trade.balance_after
    assert result.end_balance == pytest.approx(balance)


def test_stop_exit_loses_one_r_and_take_exit_wins_less_than_two_r_after_fees():
    candles = random_walk_candles(3, n=800)
    cfg = make_cfg(fee_rate=0.0005)
    result = simulate(candles, cfg, "TESTUSDT", TEST_RULES, start_balance=1000.0)

    stops = [t for t in result.trades if t.exit_reason == "STOP"]
    takes = [t for t in result.trades if t.exit_reason == "TAKE"]
    assert stops and takes, "test data must produce both stop-outs and take-profits"

    for trade in stops:
        assert trade.exit_price == trade.stop_price
        assert trade.net_pnl < 0
        assert trade.r_multiple == pytest.approx(-1.0, abs=1e-6)   # risk_at_stop includes the fees
        assert trade.r_multiple == pytest.approx(trade.net_pnl / trade.risk_at_stop)
    for trade in takes:
        assert trade.exit_price == trade.take_price
        assert trade.net_pnl > 0
        assert trade.r_multiple == pytest.approx(trade.net_pnl / trade.risk_at_stop)
        assert 0.0 < trade.r_multiple < 2.0   # fees on the bigger take-profit notional cost a little R


def test_stop_wins_when_one_candle_touches_both_stop_and_take():
    both = Candle(0, 100.0, 103.0, 98.0, 101.0, 1.0, 1)
    long_pos = {"direction": "LONG", "stop_price": 99.0, "take_price": 102.0}
    short_pos = {"direction": "SHORT", "stop_price": 101.0, "take_price": 98.0}
    assert _check_exit(long_pos, both) == (99.0, "STOP")
    assert _check_exit(short_pos, both) == (101.0, "STOP")

    take_only = Candle(0, 100.0, 102.5, 99.5, 101.0, 1.0, 1)
    assert _check_exit(long_pos, take_only) == (102.0, "TAKE")
    stop_only = Candle(0, 100.0, 100.2, 98.5, 99.0, 1.0, 1)
    assert _check_exit(short_pos, stop_only) is None   # short: low 98.5 <= take 98.0? no -> check
    shortest = {"direction": "SHORT", "stop_price": 101.0, "take_price": 97.0}
    assert _check_exit(shortest, stop_only) is None


def test_tiny_balance_skips_trades_below_exchange_minimum():
    candles = random_walk_candles(5, n=650)
    rules = SymbolRules(
        symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
        min_qty=0.001, max_qty=500.0, min_notional=1000.0,
    )
    result = simulate(candles, make_cfg(), "TESTUSDT", rules, start_balance=100.0)
    assert result.trades == []
    assert result.skipped_signals >= 1
    assert result.end_balance == pytest.approx(100.0)


def test_simulation_respects_the_window_and_reports_drawdown():
    candles = random_walk_candles(9, n=900)
    cfg = make_cfg()
    full = simulate(candles, cfg, "TESTUSDT", TEST_RULES, start_balance=1000.0)
    assert full.trades

    # Restrict the window to the last third of the data: fewer trades, same formulas.
    start_i = 600
    part = simulate(
        candles, cfg, "TESTUSDT", TEST_RULES, start_balance=1000.0,
        window_start_ms=candles[start_i].open_time, window_end_ms=candles[-1].close_time, days=5,
    )
    assert 0 < len(part.trades) < len(full.trades)
    for trade in part.trades:
        assert trade.entry_time_ms >= candles[start_i].open_time
    assert part.max_drawdown_pct >= 0.0
    assert part.metrics()["max_drawdown_pct"] == round(part.max_drawdown_pct, 3)
    if part.trades:
        peak = part.start_balance
        worst = 0.0
        for trade in sorted(part.trades, key=lambda t: t.exit_time_ms):
            peak = max(peak, trade.balance_after)
            worst = max(worst, (peak - trade.balance_after) / peak * 100.0)
        assert part.max_drawdown_pct == pytest.approx(worst, abs=1e-9)


# ---------------------------------------------------------------------------
# Data parsing and default rules
# ---------------------------------------------------------------------------


def test_default_rules_cover_the_default_symbols():
    btc = default_rules("BTCUSDT")
    eth = default_rules("ETHUSDT")
    assert btc.tick_size == 0.10 and btc.step_size == 0.001 and btc.min_notional > 0
    assert eth.tick_size == 0.01 and eth.step_size == 0.001 and eth.min_notional > 0
    other = default_rules("SOLUSDT")
    assert other.symbol == "SOLUSDT" and other.tick_size > 0


def test_parse_kline_csv_with_header_and_milliseconds():
    raw = (
        b"open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
        b"1798416000000,49252.20,49252.20,49000.00,49042.00,2288.312,1798416899999,112390843.78,57928,1076.371,52872727.87,0\n"
        b"1798416900000,49042.00,49100.00,48900.00,49050.00,100.0,1798417799999,1000,10,10,10,0\n"
    )
    candles = parse_kline_csv(raw)
    assert len(candles) == 2
    first = candles[0]
    assert first.open_time == 1798416000000
    assert first.close_time == 1798416899999
    assert (first.open, first.high, first.low, first.close, first.volume) == (
        49252.20, 49252.20, 49000.0, 49042.0, 2288.312
    )
    assert first.closed is True
    assert candles[1].open_time > candles[0].open_time


def test_parse_kline_csv_normalises_microseconds_and_skips_bad_rows():
    raw = (
        b"open_time,open,high,low,close,volume,close_time\n"
        b"1798416000000000,1,2,0.5,1.5,10,1798416899999000\n"
        b"broken,row\n"
    )
    candles = parse_kline_csv(raw)
    assert len(candles) == 1
    assert candles[0].open_time == 1798416000000
    assert candles[0].close_time == 1798416899999


def test_saved_real_backtest_trades_pass_the_guard():
    """Every trade saved by the real-data backtest runs must pass the 2% / 1:2 guard."""
    files = sorted(Path("logs/backtest").rglob("*.json"))
    if not files:
        pytest.skip("no saved backtest results yet; run: python run_bot.py --backtest --days 30 --symbol BTCUSDT")
    total = 0
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "trades" not in data:
            continue  # summary files
        trades = [BacktestTrade(**row) for row in data["trades"]]
        take_mult = float((data.get("settings") or {}).get("take_r_multiplier", 2.0) or 2.0)
        failures = guard_failures(trades, take_mult=take_mult)
        assert failures == [], f"{path.name}: {failures[:3]}"
        total += len(trades)
    assert total > 0
