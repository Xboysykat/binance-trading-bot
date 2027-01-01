"""Unit tests for the safety guards: daily loss limit, consecutive losses, drawdown."""

from types import SimpleNamespace

import pytest

from futures_bot.state import (
    BotState,
    StateStore,
    evaluate_guards,
    record_trade_result,
    reset_kill_switch,
)


def make_cfg(daily=5.0, streak=3, drawdown=10.0):
    return SimpleNamespace(
        daily_loss_limit_pct=daily,
        max_consecutive_losses=streak,
        max_drawdown_pct=drawdown,
    )


def test_new_day_sets_day_start_balance():
    state = BotState()
    guard = evaluate_guards(state, make_cfg(), balance=1000.0, realized_pnl_today=0.0, today="2026-01-01")
    assert guard.allowed is True
    assert state.day == "2026-01-01"
    assert state.day_start_balance == 1000.0
    assert state.peak_balance == 1000.0
    assert guard.events  # "New UTC day ..." is reported once


def test_daily_loss_limit_halts_only_for_the_same_utc_day():
    cfg = make_cfg(daily=5.0)
    state = BotState()
    evaluate_guards(state, cfg, 1000.0, 0.0, "2026-01-01")

    # Loss of 50 USDT = 5% of the 1000 USDT day-start balance.
    guard = evaluate_guards(state, cfg, 950.0, -50.0, "2026-01-01")
    assert guard.allowed is False
    assert state.killed is False
    assert state.daily_halted_day == "2026-01-01"
    assert any("DAILY LOSS LIMIT" in e for e in guard.events)
    assert "daily loss limit" in guard.reason

    # Same day again: still blocked, but the event is not repeated.
    guard_again = evaluate_guards(state, cfg, 940.0, -60.0, "2026-01-01")
    assert guard_again.allowed is False
    assert guard_again.events == []

    # Slight loss above the limit: not blocked.
    other = BotState()
    guard_ok = evaluate_guards(other, cfg, 1000.0, 0.0, "2026-01-01")
    assert guard_ok.allowed is True
    guard_ok = evaluate_guards(other, cfg, 960.0, -40.0, "2026-01-01")
    assert guard_ok.allowed is True
    assert other.daily_halted_day == ""

    # Next UTC day: the daily halt is gone, day-start balance is reset.
    guard_next = evaluate_guards(state, cfg, 950.0, -40.0, "2026-01-02")
    assert guard_next.allowed is True
    assert state.day_start_balance == 950.0
    assert state.trades_today == 0
    assert state.daily_halted_day == "2026-01-01"  # kept for history, no longer blocks


def test_consecutive_losses_turn_on_the_kill_switch():
    cfg = make_cfg(streak=3)
    state = BotState()
    evaluate_guards(state, cfg, 1000.0, 0.0, "2026-01-01")

    record_trade_result(state, -4.0)
    assert state.consecutive_losses == 1
    assert evaluate_guards(state, cfg, 996.0, -4.0, "2026-01-01").allowed is True

    record_trade_result(state, -3.0)
    record_trade_result(state, -5.0)
    assert state.consecutive_losses == 3

    guard = evaluate_guards(state, cfg, 988.0, -12.0, "2026-01-01")
    assert guard.allowed is False
    assert state.killed is True
    assert "3 consecutive losses" in state.kill_reason
    assert any("KILL SWITCH ON" in e for e in guard.events)
    assert guard.reason.startswith("kill switch")

    # It stays on the next day too.
    guard_next = evaluate_guards(state, cfg, 988.0, 0.0, "2026-01-02")
    assert guard_next.allowed is False
    assert state.killed is True


def test_a_win_resets_the_loss_streak():
    state = BotState()
    record_trade_result(state, -1.0)
    record_trade_result(state, -1.0)
    assert state.consecutive_losses == 2
    record_trade_result(state, 0.5)
    assert state.consecutive_losses == 0


def test_drawdown_from_peak_turns_on_the_kill_switch():
    cfg = make_cfg(daily=50.0, streak=99, drawdown=10.0)
    state = BotState()
    evaluate_guards(state, cfg, 1000.0, 0.0, "2026-01-01")
    evaluate_guards(state, cfg, 1200.0, 0.0, "2026-01-01")
    assert state.peak_balance == 1200.0

    # 1200 -> 1081 is a 9.9% drawdown: still allowed.
    guard = evaluate_guards(state, cfg, 1081.0, -100.0, "2026-01-01")
    assert guard.allowed is True
    assert guard.drawdown_pct == pytest.approx(9.9167, abs=0.01)

    # 1200 -> 1080 is exactly 10%: kill switch.
    guard = evaluate_guards(state, cfg, 1080.0, -120.0, "2026-01-01")
    assert guard.allowed is False
    assert state.killed is True
    assert "Drawdown 10.00%" in state.kill_reason


def test_reset_kill_switch_clears_the_guards():
    cfg = make_cfg(streak=2, drawdown=10.0)
    state = BotState()
    evaluate_guards(state, cfg, 1000.0, 0.0, "2026-01-01")
    record_trade_result(state, -10.0)
    record_trade_result(state, -10.0)
    assert evaluate_guards(state, cfg, 980.0, -20.0, "2026-01-01").allowed is False

    reset_kill_switch(state, 980.0)
    assert state.killed is False and state.kill_reason == ""
    assert state.consecutive_losses == 0
    assert state.peak_balance == 980.0
    assert evaluate_guards(state, cfg, 980.0, -20.0, "2026-01-01").allowed is True


def test_state_store_round_trip_and_corrupt_file(tmp_path):
    store = StateStore(str(tmp_path / "state" / "state.json"))
    assert store.load().killed is False

    state = BotState(day="2026-01-01", peak_balance=1000.0, consecutive_losses=2, killed=True, kill_reason="test")
    state.open_trades["BTCUSDT"] = {"direction": "LONG", "qty": 0.01}
    store.save(state)
    loaded = store.load()
    assert loaded.killed is True and loaded.kill_reason == "test"
    assert loaded.consecutive_losses == 2
    assert loaded.open_trades["BTCUSDT"]["qty"] == 0.01

    # A broken file must fail safe: the kill switch reads as ON.
    with open(store.path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    broken = store.load()
    assert broken.killed is True
    assert "unreadable" in broken.kill_reason
