"""Risk rules: 1:2 stop/take, position sizing, and volatility-based leverage.

This module is pure math (no network, no files) so it can be tested easily.

Hard rules:
  * Risk per trade is never more than 2% of the account balance.
  * Take profit is exactly twice the stop-loss distance from entry (1:2).
  * Leverage is at most 5x, and it drops when volatility is high.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP
from typing import Optional, Tuple

HARD_MAX_RISK_PCT = 2.0
HARD_MAX_LEVERAGE = 5

# Part of the margin that stays free for fees, so a margin-capped order is not
# rejected for "insufficient margin" when the fee is charged after the order.
MARGIN_BUFFER = 0.95

# Leverage ladder: thresholds are volatility in % of price.
LOW_VOL_MAX_PCT = 0.75
NORMAL_VOL_MAX_PCT = 1.5
HIGH_VOL_MAX_PCT = 3.0


def _dec(value) -> Decimal:
    return Decimal(str(value))


def round_to_step(value, step, rounding=ROUND_DOWN) -> float:
    """Round ``value`` to a multiple of ``step`` with the given rounding mode."""
    step_d = _dec(step)
    if step_d <= 0:
        raise ValueError("step must be positive")
    return float((_dec(value) / step_d).to_integral_value(rounding=rounding) * step_d)


# ---------------------------------------------------------------------------
# 1:2 stop loss and take profit
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StopTake:
    entry_price: float
    stop_price: float
    take_price: float
    stop_distance: float
    reward_distance: float
    risk_reward: float


def _normalise_direction(direction: str) -> str:
    d = str(direction).strip().upper()
    if d == "BUY":
        d = "LONG"
    elif d == "SELL":
        d = "SHORT"
    if d not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    return d


def calculate_stop_take(
    entry_price: float,
    direction: str,
    stop_distance: float,
    tick_size: float = 0.01,
    take_mult: float = 2.0,
) -> StopTake:
    """Build stop loss and take profit prices for a risk-to-reward trade.

    Default ``take_mult`` is 2.0 (1:2 reward), which keeps the old rule exact.
    A high-win-rate preset can set a closer target such as 0.5 (1:0.5); the
    risk per trade (the stop distance) does not change.

    * Long:  stop = entry - distance, take = entry + take_mult * distance
    * Short: stop = entry + distance, take = entry - take_mult * distance

    The stop is rounded toward the entry (never wider than the requested
    distance) and the take profit is rounded away from the entry, so the
    reward is always at least ``take_mult`` x the real stop distance. Prices
    are rounded to the exchange ``tick_size``.
    """
    d = _normalise_direction(direction)
    entry = _dec(entry_price)
    dist = _dec(stop_distance)
    tick = _dec(tick_size)
    take_m = _dec(take_mult)
    if entry <= 0 or dist <= 0 or tick <= 0:
        raise ValueError("entry price, stop distance and tick size must be positive")
    if take_m <= 0:
        raise ValueError("take_mult must be positive")

    entry_r = (entry / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick
    if d == "LONG":
        stop_r = ((entry_r - dist) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
        if stop_r >= entry_r:
            raise ValueError("stop distance is smaller than one tick")
        risk_d = entry_r - stop_r
        if take_m == 2:
            take_r = ((entry_r + 2 * risk_d) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
        else:
            take_r = ((entry_r + take_m * risk_d) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    else:
        stop_r = ((entry_r + dist) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        if stop_r <= entry_r:
            raise ValueError("stop distance is smaller than one tick")
        risk_d = stop_r - entry_r
        if take_m == 2:
            take_r = ((entry_r - 2 * risk_d) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        else:
            take_r = ((entry_r - take_m * risk_d) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick

    reward_d = abs(take_r - entry_r)
    return StopTake(
        entry_price=float(entry_r),
        stop_price=float(stop_r),
        take_price=float(take_r),
        stop_distance=float(risk_d),
        reward_distance=float(reward_d),
        risk_reward=float(reward_d / risk_d),
    )


# ---------------------------------------------------------------------------
# Position sizing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PositionSize:
    quantity: float
    notional: float
    margin_required: float
    risk_budget: float
    risk_at_stop: float
    risk_pct_actual: float
    stop_distance: float
    loss_per_unit: float
    leverage: int
    capped_by_margin: bool
    capped_by_max_qty: bool = False


def calculate_position_size(
    balance: float,
    risk_pct: float,
    entry_price: float,
    stop_price: float,
    leverage: int,
    fee_rate: float = 0.0005,
    min_qty: float = 0.0,
    qty_step: float = 0.0,
    available_balance: Optional[float] = None,
    max_qty: Optional[float] = None,
) -> PositionSize:
    """Calculate the order quantity from the risk budget and stop distance.

    The total loss at the stop (price loss plus round-trip fees) is never
    more than ``risk_pct`` of ``balance``. ``risk_pct`` above 2% is rejected.
    If the leverage does not allow the full quantity (not enough margin), the
    quantity is reduced, so risk goes down, never up. A 5% margin buffer is
    kept free for fees (``MARGIN_BUFFER``). ``max_qty`` is the exchange lot
    limit; a larger size is cut down to it.
    """
    if balance <= 0:
        raise ValueError("balance must be positive")
    if not (0 < risk_pct <= HARD_MAX_RISK_PCT):
        raise ValueError(f"risk_pct must be more than 0 and at most {HARD_MAX_RISK_PCT:g}")
    if entry_price <= 0 or stop_price <= 0:
        raise ValueError("entry price and stop price must be positive")
    if entry_price == stop_price:
        raise ValueError("stop price must be different from entry price")
    if not (1 <= int(leverage) <= HARD_MAX_LEVERAGE):
        raise ValueError(f"leverage must be between 1 and {HARD_MAX_LEVERAGE}")
    if fee_rate < 0:
        raise ValueError("fee_rate cannot be negative")
    if available_balance is not None and available_balance < 0:
        raise ValueError("available_balance cannot be negative")
    if max_qty is not None and max_qty <= 0:
        raise ValueError("max_qty must be positive when given")

    leverage = int(leverage)
    stop_distance = abs(entry_price - stop_price)
    loss_per_unit = stop_distance + fee_rate * (entry_price + stop_price)
    risk_budget = balance * risk_pct / 100.0

    # 1) Size from the risk budget and the stop distance.
    qty = risk_budget / loss_per_unit

    # 2) Margin cap: notional may not exceed balance * leverage * buffer.
    margin_base = balance if available_balance is None else min(balance, available_balance)
    max_qty_margin = (margin_base * leverage * MARGIN_BUFFER) / entry_price
    capped_by_margin = False
    if qty > max_qty_margin:
        qty = max_qty_margin
        capped_by_margin = True

    # 3) Exchange lot cap.
    capped_by_max_qty = False
    if max_qty is not None and qty > max_qty:
        qty = float(max_qty)
        capped_by_max_qty = True

    # 4) Round down to the exchange lot step; below minimum lot means no trade.
    if qty_step and qty_step > 0:
        qty = round_to_step(qty, qty_step, ROUND_DOWN)
    if min_qty and qty < min_qty:
        qty = 0.0

    notional = qty * entry_price
    margin = notional / leverage
    risk_at_stop = qty * loss_per_unit
    actual_pct = (risk_at_stop / balance * 100.0) if qty > 0 else 0.0

    return PositionSize(
        quantity=qty,
        notional=notional,
        margin_required=margin,
        risk_budget=risk_budget,
        risk_at_stop=risk_at_stop,
        risk_pct_actual=actual_pct,
        stop_distance=stop_distance,
        loss_per_unit=loss_per_unit,
        leverage=leverage,
        capped_by_margin=capped_by_margin,
        capped_by_max_qty=capped_by_max_qty,
    )


# ---------------------------------------------------------------------------
# Volatility-based leverage
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LeverageChoice:
    leverage: int
    volatility_pct: float
    regime: str
    reason: str


def select_leverage(
    atr_pct: float,
    swing_pct: float,
    max_leverage: int = HARD_MAX_LEVERAGE,
) -> LeverageChoice:
    """Pick a conservative leverage from the current volatility.

    ``atr_pct`` and ``swing_pct`` are volatility in % of price
    (see ``indicators.market_volatility``). The higher of the two is used.

        volatility < 0.75%            -> max_leverage        (low)
        0.75% <= volatility < 1.50%   -> 60% of max_leverage (normal)
        1.50% <= volatility < 3.00%   -> 40% of max_leverage (high)
        volatility >= 3.00%           -> 1x                  (very high)

    The result is always between 1x and ``max_leverage``, and
    ``max_leverage`` itself can never be more than 5x.
    """
    if atr_pct <= 0:
        raise ValueError("atr_pct must be positive")
    if swing_pct < 0:
        raise ValueError("swing_pct cannot be negative")
    max_leverage = int(max_leverage)
    if not (1 <= max_leverage <= HARD_MAX_LEVERAGE):
        raise ValueError(f"max_leverage must be between 1 and {HARD_MAX_LEVERAGE}")

    normal_lev = max(1, int(round(max_leverage * 0.6)))
    high_lev = max(1, int(round(max_leverage * 0.4)))

    vol = max(atr_pct, swing_pct)
    if vol < LOW_VOL_MAX_PCT:
        regime, leverage = "low", max_leverage
    elif vol < NORMAL_VOL_MAX_PCT:
        regime, leverage = "normal", normal_lev
    elif vol < HIGH_VOL_MAX_PCT:
        regime, leverage = "high", high_lev
    else:
        regime, leverage = "very high", 1
    leverage = max(1, min(leverage, max_leverage))

    reason = (
        f"Volatility is {vol:.2f}% of price ({regime}). "
        f"ATR is {atr_pct:.2f}% of price and the recent swing is {swing_pct:.2f}% of price; "
        f"the higher value ({vol:.2f}%) is used. "
        f"Ladder for a {max_leverage}x cap: under {LOW_VOL_MAX_PCT:.2f}% -> {max_leverage}x, "
        f"under {NORMAL_VOL_MAX_PCT:.2f}% -> {normal_lev}x, "
        f"under {HIGH_VOL_MAX_PCT:.2f}% -> {high_lev}x, "
        f"{HIGH_VOL_MAX_PCT:.2f}% or more -> 1x. "
        f"Chosen leverage: {leverage}x."
    )
    return LeverageChoice(
        leverage=leverage,
        volatility_pct=vol,
        regime=regime,
        reason=reason,
    )


def describe_plan(
    direction: str,
    entry: float,
    stop: float,
    take: float,
    tick_size: float = 0.01,
) -> Tuple[float, float, float]:
    """Helper for logs/tests: return (stop_pct, take_pct, risk_reward) from prices."""
    d = _normalise_direction(direction)
    risk = abs(entry - stop)
    reward = abs(take - entry)
    if risk <= 0 or entry <= 0:
        raise ValueError("stop must differ from entry and entry must be positive")
    sign = 1 if d == "LONG" else -1
    if (stop - entry) * sign >= 0 or (take - entry) * sign <= 0:
        raise ValueError("stop and take are on the wrong side of entry for this direction")
    return risk / entry * 100.0, reward / entry * 100.0, reward / risk
