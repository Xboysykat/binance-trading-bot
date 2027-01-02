"""Tests for routine post-only (maker) entry rejects not tripping the kill switch."""

import pytest

from futures_bot.exchange import BinanceAPIError
from tests.test_high_win_rate import (
    FakeClient,
    StubStrategy,
    make_candles,
    make_cfg,
    make_engine,
)


def _post_only_reject(*args, **kwargs):
    raise BinanceAPIError(
        "Due to the order could not be executed as maker, the Post Only order will be rejected",
        -5022,
        400,
    )


def _real_error(*args, **kwargs):
    raise BinanceAPIError("insufficient margin", -2019, 400)


def test_post_only_entry_reject_leaves_rejects_zero_and_killed_false(tmp_path):
    candles = make_candles(40)
    fake = FakeClient(candles, mark=100.0)
    fake.place_limit_order = _post_only_reject
    cfg = make_cfg(tmp_path, limit_entry_enabled=True, block_entry_hours=(), max_fee_in_r=0.0)
    engine, handler, store = make_engine(tmp_path, cfg, fake, StubStrategy(level=99.0))

    engine._step()

    state = store.load()
    assert state.consecutive_rejects == 0
    assert state.killed is False
    assert state.pending_entries == {}
    assert "BTCUSDT" in state.last_processed


def test_three_post_only_rejects_in_a_row_leave_killed_false(tmp_path):
    candles = make_candles(40)
    fake = FakeClient(candles, mark=100.0)
    fake.place_limit_order = _post_only_reject
    cfg = make_cfg(tmp_path, limit_entry_enabled=True, block_entry_hours=(), max_fee_in_r=0.0)
    engine, handler, store = make_engine(tmp_path, cfg, fake, StubStrategy(level=99.0))

    for _ in range(3):
        engine._last_processed.pop("BTCUSDT", None)
        engine._step()

    state = store.load()
    assert state.consecutive_rejects == 0
    assert state.killed is False


def test_real_error_increments_and_kills_at_three(tmp_path):
    candles = make_candles(40)
    fake = FakeClient(candles, mark=100.0)
    fake.place_limit_order = _real_error
    cfg = make_cfg(tmp_path, limit_entry_enabled=True, block_entry_hours=(), max_fee_in_r=0.0)
    engine, handler, store = make_engine(tmp_path, cfg, fake, StubStrategy(level=99.0))

    engine._step()

    state = store.load()
    assert state.consecutive_rejects == 3
    assert state.killed is True
