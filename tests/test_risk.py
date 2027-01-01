"""Unit tests for the risk rules: 1:2 stop/take, position sizing, leverage selection."""

import pytest

from futures_bot.risk import (
    HARD_MAX_LEVERAGE,
    HARD_MAX_RISK_PCT,
    MARGIN_BUFFER,
    calculate_position_size,
    calculate_stop_take,
    select_leverage,
)


# ---------------------------------------------------------------------------
# 1:2 stop loss / take profit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry, direction, tick",
    [(60000.0, "LONG", 0.1), (60000.0, "SHORT", 0.1), (3200.5, "LONG", 0.01), (0.5234, "SHORT", 0.0001)],
)
def test_take_profit_is_twice_stop_distance(entry, direction, tick):
    distance = entry * 0.01  # 1% stop distance
    st = calculate_stop_take(entry, direction, distance, tick_size=tick)

    assert st.stop_distance == pytest.approx(distance, rel=0, abs=0.011)
    assert st.reward_distance == pytest.approx(2 * st.stop_distance, rel=0, abs=1e-9)
    assert st.risk_reward == pytest.approx(2.0, rel=0, abs=1e-9)

    if direction == "LONG":
        assert st.stop_price < st.entry_price < st.take_price
        assert st.entry_price - st.stop_price == pytest.approx(st.stop_distance)
    else:
        assert st.stop_price > st.entry_price > st.take_price
        assert st.stop_price - st.entry_price == pytest.approx(st.stop_distance)


def test_long_stop_take_exact_numbers():
    st = calculate_stop_take(entry_price=60000.0, direction="LONG", stop_distance=600.0, tick_size=0.1)
    assert st.stop_price == 59400.0
    assert st.take_price == 61200.0
    assert st.stop_distance == 600.0
    assert st.reward_distance == 1200.0
    assert st.risk_reward == 2.0


def test_short_stop_take_exact_numbers():
    st = calculate_stop_take(entry_price=3000.0, direction="SHORT", stop_distance=30.0, tick_size=0.01)
    assert st.stop_price == 3030.0
    assert st.take_price == 2940.0
    assert st.risk_reward == 2.0


def test_buy_sell_aliases_work():
    long_st = calculate_stop_take(60000.0, "BUY", 600.0)
    short_st = calculate_stop_take(60000.0, "SELL", 600.0)
    assert long_st.stop_price == 59400.0 and long_st.take_price == 61200.0
    assert short_st.stop_price == 60600.0 and short_st.take_price == 58800.0


def test_rounding_never_makes_stop_wider_or_reward_smaller():
    # Tick 0.1: raw stop 59666.666... is rounded toward entry, take rounded away.
    st = calculate_stop_take(60000.0, "LONG", 333.33, tick_size=0.1)
    assert st.stop_price == pytest.approx(59666.7, abs=1e-9)
    assert st.stop_distance == pytest.approx(333.3, abs=1e-9)
    assert st.take_price == pytest.approx(60666.6, abs=1e-9)
    assert st.reward_distance >= 2 * st.stop_distance - 1e-9
    for price in (st.stop_price, st.take_price):
        ticks = round(price / 0.1)
        assert price == pytest.approx(ticks * 0.1, abs=1e-9)


def test_short_rounding_is_on_the_safe_side():
    st = calculate_stop_take(60000.0, "SHORT", 333.33, tick_size=0.1)
    assert st.stop_price == pytest.approx(60333.3, abs=1e-9)   # toward entry (down)
    assert st.take_price == pytest.approx(59333.4, abs=1e-9)   # away from entry (down)
    assert st.reward_distance >= 2 * st.stop_distance - 1e-9


@pytest.mark.parametrize(
    "entry, direction, distance, tick",
    [
        (60000.0, "LONG", 0.0, 0.1),
        (60000.0, "LONG", -10.0, 0.1),
        (60000.0, "LONG", 0.01, 0.1),   # smaller than one tick
        (60000.0, "SIDEWAYS", 100.0, 0.1),
        (-1.0, "LONG", 100.0, 0.1),
    ],
)
def test_stop_take_rejects_bad_input(entry, direction, distance, tick):
    with pytest.raises(ValueError):
        calculate_stop_take(entry, direction, distance, tick)


# ---------------------------------------------------------------------------
# Position sizing
# ---------------------------------------------------------------------------


def test_size_uses_two_percent_risk_and_stop_distance():
    sizing = calculate_position_size(
        balance=1000.0, risk_pct=2.0, entry_price=60000.0, stop_price=59400.0, leverage=5, fee_rate=0.0
    )
    assert sizing.risk_budget == pytest.approx(20.0)
    assert sizing.quantity == pytest.approx(20.0 / 600.0)
    assert sizing.risk_at_stop == pytest.approx(20.0)
    assert sizing.risk_pct_actual == pytest.approx(2.0)
    assert sizing.notional == pytest.approx(2000.0)
    assert sizing.margin_required == pytest.approx(400.0)  # 2000 / 5x
    assert sizing.capped_by_margin is False


def test_size_short_trade_uses_absolute_stop_distance():
    sizing = calculate_position_size(
        balance=1000.0, risk_pct=2.0, entry_price=3000.0, stop_price=3030.0, leverage=5, fee_rate=0.0
    )
    assert sizing.quantity == pytest.approx(20.0 / 30.0)
    assert sizing.risk_at_stop == pytest.approx(20.0)


def test_fees_are_included_so_total_loss_at_stop_stays_within_budget():
    sizing = calculate_position_size(
        balance=1000.0, risk_pct=2.0, entry_price=60000.0, stop_price=59400.0, leverage=5, fee_rate=0.0005
    )
    price_loss = sizing.quantity * (60000.0 - 59400.0)
    fees = sizing.quantity * 0.0005 * (60000.0 + 59400.0)
    assert price_loss + fees == pytest.approx(20.0)
    assert sizing.risk_at_stop <= 20.0 + 1e-9
    assert sizing.quantity < 20.0 / 600.0  # smaller than the fee-free size


@pytest.mark.parametrize("risk_pct", [0.25, 0.5, 1.0, 1.5, 2.0])
@pytest.mark.parametrize("balance", [50.0, 1000.0, 25000.0])
@pytest.mark.parametrize("stop_pct", [0.001, 0.005, 0.02])
@pytest.mark.parametrize("leverage", [1, 2, 3, 5])
def test_risk_never_exceeds_the_limit(risk_pct, balance, stop_pct, leverage):
    entry = 60000.0
    stop = entry * (1 - stop_pct)
    sizing = calculate_position_size(balance, risk_pct, entry, stop, leverage, fee_rate=0.0005)
    assert sizing.risk_at_stop <= balance * risk_pct / 100.0 + 1e-9
    assert sizing.risk_pct_actual <= risk_pct + 1e-9
    assert sizing.margin_required <= balance * leverage * (1 + 1e-9)


@pytest.mark.parametrize("risk_pct", [2.0001, 2.5, 5.0, 10.0, 0.0, -1.0])
def test_risk_above_two_percent_is_rejected(risk_pct):
    with pytest.raises(ValueError):
        calculate_position_size(1000.0, risk_pct, 60000.0, 59400.0, 5)


def test_wider_stop_gives_smaller_position_same_risk():
    tight = calculate_position_size(1000.0, 2.0, 60000.0, 59700.0, 5, fee_rate=0.0)
    wide = calculate_position_size(1000.0, 2.0, 60000.0, 58800.0, 5, fee_rate=0.0)
    assert wide.quantity < tight.quantity
    assert tight.risk_at_stop == pytest.approx(20.0)
    assert wide.risk_at_stop == pytest.approx(20.0)


def test_leverage_margin_cap_reduces_size_and_risk_not_increases_it():
    # 600-point stop on 1000 balance -> full size would need 2000 USDT notional = 2x.
    # The margin cap keeps 5% of the margin free for fees (MARGIN_BUFFER = 0.95).
    at_1x = calculate_position_size(1000.0, 2.0, 60000.0, 59400.0, 1, fee_rate=0.0)
    assert at_1x.capped_by_margin is True
    assert at_1x.notional == pytest.approx(1000.0 * 1 * MARGIN_BUFFER)
    assert at_1x.risk_at_stop == pytest.approx(9.5)       # 0.95%, below the 2% cap
    assert at_1x.risk_pct_actual == pytest.approx(0.95)

    at_2x = calculate_position_size(1000.0, 2.0, 60000.0, 59400.0, 2, fee_rate=0.0)
    assert at_2x.capped_by_margin is True                 # needs 2000, allowed 1900
    assert at_2x.notional == pytest.approx(1900.0)
    assert at_2x.risk_at_stop == pytest.approx(19.0)
    assert at_2x.risk_at_stop <= 20.0

    at_3x = calculate_position_size(1000.0, 2.0, 60000.0, 59400.0, 3, fee_rate=0.0)
    assert at_3x.capped_by_margin is False
    assert at_3x.risk_at_stop == pytest.approx(20.0)
    assert at_3x.risk_pct_actual == pytest.approx(2.0)


def test_margin_cap_keeps_room_for_fees():
    # Tight stop: the risk-based size would need far more notional than the margin allows.
    sizing = calculate_position_size(1000.0, 2.0, 100.0, 99.9, 5, fee_rate=0.0005)
    assert sizing.capped_by_margin is True
    assert sizing.notional == pytest.approx(1000.0 * 5 * MARGIN_BUFFER)
    assert sizing.margin_required == pytest.approx(1000.0 * MARGIN_BUFFER)
    assert sizing.margin_required + sizing.notional * 0.0005 <= 1000.0  # fee fits in the free part
    assert sizing.risk_at_stop <= 20.0


def test_exchange_max_qty_caps_size_but_never_raises_risk():
    sizing = calculate_position_size(1000.0, 2.0, 100.0, 99.0, 5, fee_rate=0.0, max_qty=10.0)
    assert sizing.quantity == 10.0
    assert sizing.capped_by_max_qty is True
    assert sizing.capped_by_margin is False
    assert sizing.risk_at_stop == pytest.approx(10.0)     # 1%: lower than the 2% budget
    assert sizing.risk_pct_actual <= 2.0
    with pytest.raises(ValueError):
        calculate_position_size(1000.0, 2.0, 100.0, 99.0, 5, max_qty=0)


def test_leverage_does_not_change_risk_when_not_capped():
    sizes = [
        calculate_position_size(1000.0, 2.0, 60000.0, 59400.0, lev, fee_rate=0.0)
        for lev in (3, 4, 5)
    ]
    for sizing in sizes:
        assert sizing.risk_pct_actual == pytest.approx(2.0)
        assert sizing.notional == pytest.approx(2000.0)
    # Higher leverage means less margin for the same risk.
    assert [s.margin_required for s in sizes] == sorted([s.margin_required for s in sizes], reverse=True)


def test_available_balance_limits_notional():
    sizing = calculate_position_size(
        1000.0, 2.0, 60000.0, 59400.0, 5, fee_rate=0.0, available_balance=100.0
    )
    assert sizing.capped_by_margin is True
    assert sizing.notional == pytest.approx(100.0 * 5 * MARGIN_BUFFER)
    assert sizing.margin_required <= 100.0 * MARGIN_BUFFER + 1e-9
    assert sizing.risk_at_stop <= 20.0 + 1e-9


def test_qty_step_rounds_down_and_min_qty_can_skip_trade():
    sizing = calculate_position_size(
        1000.0, 2.0, 60000.0, 59400.0, 5, fee_rate=0.0005, qty_step=0.001
    )
    assert sizing.quantity == pytest.approx(0.030, abs=1e-12)  # 0.030316... rounded down
    assert sizing.risk_at_stop <= 20.0
    assert round(sizing.quantity / 0.001) * 0.001 == pytest.approx(sizing.quantity)

    too_small = calculate_position_size(
        1000.0, 2.0, 60000.0, 59400.0, 5, fee_rate=0.0005, qty_step=0.001, min_qty=0.05
    )
    assert too_small.quantity == 0.0
    assert too_small.risk_at_stop == 0.0


def test_leverage_out_of_range_is_rejected():
    for lev in (0, -1, 6, 10):
        with pytest.raises(ValueError):
            calculate_position_size(1000.0, 2.0, 60000.0, 59400.0, lev)


# ---------------------------------------------------------------------------
# Volatility-based leverage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "atr_pct, swing_pct, expected",
    [
        (0.20, 0.40, 5),   # low volatility
        (0.30, 0.74, 5),   # just under 0.75%
        (0.30, 0.75, 3),   # normal volatility
        (0.60, 1.00, 3),
        (0.80, 1.49, 3),
        (0.80, 1.50, 2),   # high volatility
        (1.20, 2.50, 2),
        (1.20, 2.99, 2),
        (1.20, 3.00, 1),   # very high volatility -> 1x
        (1.20, 6.00, 1),
    ],
)
def test_leverage_ladder(atr_pct, swing_pct, expected):
    choice = select_leverage(atr_pct, swing_pct, max_leverage=HARD_MAX_LEVERAGE)
    assert choice.leverage == expected


def test_leverage_uses_the_higher_of_atr_and_swing():
    from_swing = select_leverage(0.10, 2.0, 5)
    from_atr = select_leverage(2.0, 0.10, 5)
    assert from_swing.leverage == from_atr.leverage == 2
    assert from_swing.volatility_pct == pytest.approx(2.0)
    assert from_atr.volatility_pct == pytest.approx(2.0)


def test_leverage_never_exceeds_five_even_with_a_bigger_request():
    for max_lev in (1, 2, 3, 4, 5):
        for atr_pct, swing_pct in ((0.1, 0.1), (0.5, 1.0), (1.0, 2.0), (2.0, 5.0)):
            choice = select_leverage(atr_pct, swing_pct, max_lev)
            assert 1 <= choice.leverage <= max_lev <= HARD_MAX_LEVERAGE
    with pytest.raises(ValueError):
        select_leverage(0.2, 0.4, max_leverage=6)
    with pytest.raises(ValueError):
        select_leverage(0.2, 0.4, max_leverage=0)


def test_leverage_is_monotonic_and_not_increasing_with_volatility():
    vols = [0.1, 0.5, 0.8, 1.2, 1.6, 2.5, 3.5, 8.0]
    leverages = [select_leverage(v * 0.6, v, 5).leverage for v in vols]
    assert leverages == [5, 5, 3, 3, 2, 2, 1, 1]
    assert all(a >= b for a, b in zip(leverages, leverages[1:]))
    assert max(leverages) <= HARD_MAX_LEVERAGE


def test_lower_cap_scales_the_ladder():
    assert select_leverage(0.1, 0.2, 3).leverage == 3
    assert select_leverage(0.3, 1.0, 3).leverage == 2   # round(3 * 0.6) = 2
    assert select_leverage(0.3, 2.0, 3).leverage == 1   # round(3 * 0.4) = 1
    assert select_leverage(0.3, 4.0, 3).leverage == 1


def test_leverage_reason_explains_the_choice():
    choice = select_leverage(0.42, 1.10, 5)
    assert choice.regime == "normal"
    assert choice.leverage == 3
    assert "Chosen leverage: 3x" in choice.reason
    assert "ATR is 0.42%" in choice.reason
    assert "swing is 1.10%" in choice.reason
    assert "1.10%" in choice.reason
    assert "5x cap" in choice.reason


@pytest.mark.parametrize("atr_pct, swing_pct", [(0.0, 0.5), (-0.1, 0.5), (0.3, -0.1)])
def test_leverage_rejects_bad_volatility_values(atr_pct, swing_pct):
    with pytest.raises(ValueError):
        select_leverage(atr_pct, swing_pct, 5)


def test_hard_caps_are_the_expected_constants():
    assert HARD_MAX_RISK_PCT == 2.0
    assert HARD_MAX_LEVERAGE == 5
