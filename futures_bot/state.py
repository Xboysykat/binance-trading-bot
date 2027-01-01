"""Persistent bot state and safety guards (daily loss limit, kill switch)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Dict, List


@dataclass
class BotState:
    day: str = ""                      # UTC day the daily figures belong to
    day_start_balance: float = 0.0     # balance at the start of that UTC day
    peak_balance: float = 0.0          # highest balance seen (for drawdown)
    consecutive_losses: int = 0
    daily_halted_day: str = ""         # UTC day on which the daily loss limit hit
    killed: bool = False               # permanent kill switch until manual reset
    kill_reason: str = ""
    trades_today: int = 0
    open_trades: Dict[str, dict] = field(default_factory=dict)
    pending_entries: Dict[str, dict] = field(default_factory=dict)  # resting limit entries
    last_processed: Dict[str, int] = field(default_factory=dict)  # last closed candle open_time per symbol
    consecutive_rejects: int = 0
    last_reject_reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "BotState":
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        clean = {k: v for k, v in (data or {}).items() if k in allowed}
        state = cls(**clean)
        state.open_trades = dict(state.open_trades or {})
        state.pending_entries = dict(state.pending_entries or {})
        state.consecutive_rejects = int(state.consecutive_rejects or 0)
        state.last_reject_reason = str(state.last_reject_reason or "")
        return state


class StateStore:
    """Small JSON file store. Writes atomically (temp file + replace)."""

    def __init__(self, path: str):
        self.path = path

    def load(self) -> BotState:
        if not os.path.exists(self.path):
            return BotState()
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            # A broken state file must not look like a fresh start for the kill switch.
            return BotState(killed=True, kill_reason="State file was unreadable; manual check needed.")
        return BotState.from_dict(data)

    def save(self, state: BotState) -> None:
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state.to_dict(), fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)


@dataclass(frozen=True)
class GuardResult:
    allowed: bool
    events: List[str]
    daily_pnl: float
    drawdown_pct: float
    daily_loss_limit_amount: float
    balance: float
    reason: str


def evaluate_guards(state: BotState, cfg, balance: float, realized_pnl_today: float, today: str) -> GuardResult:
    """Update the state with today's figures and check all safety guards.

    * Daily loss limit: if today's realized PnL is at or below
      -DAILY_LOSS_LIMIT_PCT of the day-start balance, trading stops for
      the rest of that UTC day. It resets on the next UTC day.
    * Consecutive losses: after MAX_CONSECUTIVE_LOSSES losses in a row,
      the kill switch turns on.
    * Drawdown: if the balance falls MAX_DRAWDOWN_PCT below its peak,
      the kill switch turns on.

    The kill switch stays on until it is reset by hand.
    """
    events: List[str] = []
    if state.day != today:
        state.day = today
        state.day_start_balance = balance
        state.trades_today = 0
        events.append(f"New UTC day {today}: day-start balance set to {balance:.2f} USDT.")
    if state.day_start_balance <= 0:
        state.day_start_balance = balance
    if balance > state.peak_balance:
        state.peak_balance = balance

    if state.peak_balance > 0:
        drawdown_pct = max(0.0, (state.peak_balance - balance) / state.peak_balance * 100.0)
    else:
        drawdown_pct = 0.0

    limit_amount = state.day_start_balance * cfg.daily_loss_limit_pct / 100.0

    if not state.killed:
        if realized_pnl_today <= -limit_amount and state.daily_halted_day != today:
            state.daily_halted_day = today
            events.append(
                f"DAILY LOSS LIMIT hit: today's realised PnL is {realized_pnl_today:.2f} USDT "
                f"(limit -{limit_amount:.2f} USDT = {cfg.daily_loss_limit_pct:.2f}% of the day-start balance). "
                f"No new trades for the rest of {today} (UTC)."
            )
        if state.consecutive_losses >= cfg.max_consecutive_losses:
            state.killed = True
            state.kill_reason = (
                f"{state.consecutive_losses} consecutive losses (limit {cfg.max_consecutive_losses})."
            )
            events.append(
                f"KILL SWITCH ON: {state.kill_reason} "
                "Fix the cause, then restart with: python run_bot.py --reset-kill"
            )
        elif drawdown_pct >= cfg.max_drawdown_pct:
            state.killed = True
            state.kill_reason = (
                f"Drawdown {drawdown_pct:.2f}% reached the limit of {cfg.max_drawdown_pct:.2f}%."
            )
            events.append(
                f"KILL SWITCH ON: {state.kill_reason} "
                "Restart with: python run_bot.py --reset-kill"
            )

    daily_blocked = state.daily_halted_day == today
    allowed = (not state.killed) and (not daily_blocked)
    if state.killed:
        reason = f"kill switch: {state.kill_reason}"
    elif daily_blocked:
        reason = f"daily loss limit reached for {today} (UTC)"
    else:
        reason = ""
    return GuardResult(
        allowed=allowed,
        events=events,
        daily_pnl=realized_pnl_today,
        drawdown_pct=drawdown_pct,
        daily_loss_limit_amount=limit_amount,
        balance=balance,
        reason=reason,
    )


def record_trade_result(state: BotState, net_pnl: float) -> None:
    """Update the consecutive-loss counter after a trade closes."""
    if net_pnl < 0:
        state.consecutive_losses += 1
    else:
        state.consecutive_losses = 0


def reset_kill_switch(state: BotState, balance: float) -> None:
    """Manual reset: clear the kill switch, loss streak, daily halt and drawdown peak."""
    state.killed = False
    state.kill_reason = ""
    state.consecutive_losses = 0
    state.daily_halted_day = ""
    state.peak_balance = balance
