"""Tests for the high_win_rate_ensemble preset and the total open risk cap."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from futures_bot.config import ConfigError, load_config
from futures_bot.state import StateStore
from futures_bot.strategy import STRATEGY_NAMES, HighWinRateEnsembleStrategy, build_strategy

BASE_ENV = {"BINANCE_API_KEY": "dummy-key-value", "BINANCE_API_SECRET": "dummy-secret-value"}

ENSEMBLE_ENV = dict(
    BASE_ENV,
    STRATEGY="high_win_rate_ensemble",
    TIMEFRAME="4h",
    HTF_TIMEFRAME="1d",
    HTF_EMA_PERIOD="200",
    STOP_ATR_MULTIPLIER="2.0",
    TAKE_R_MULTIPLIER="0.5",
    LIMIT_ENTRY_ENABLED="true",
    LIMIT_OFFSET_ATR="0.5",
    LIMIT_PAD_ATR="0.0",
    MAKER_FEE_RATE="0.0002",
    MAX_FEE_IN_R="0.010",
    ADX_MIN="30",
    BLOCK_ENTRY_HOURS="0,20",
    MAX_OPEN_POSITIONS="5",
    MAX_OPEN_RISK_PCT="10",
    TAKE_AS_LIMIT="true",
)


def test_strategy_registered_and_builds():
    assert "high_win_rate_ensemble" in STRATEGY_NAMES
    cfg = load_config(env=dict(ENSEMBLE_ENV), require_keys=False)
    assert cfg.strategy == "high_win_rate_ensemble"
    assert cfg.adx_min == 30.0
    assert cfg.max_open_risk_pct == 10.0
    strat = build_strategy(cfg)
    assert isinstance(strat, HighWinRateEnsembleStrategy)


def test_ensemble_config_values():
    cfg = load_config(env=dict(ENSEMBLE_ENV), require_keys=False)
    assert cfg.timeframe == "4h"
    assert cfg.htf_timeframe == "1d"
    assert cfg.htf_ema_period == 200
    assert cfg.stop_atr_multiplier == 2.0
    assert cfg.take_r_multiplier == 0.5
    assert cfg.limit_entry_enabled is True
    assert cfg.limit_offset_atr == 0.5
    assert cfg.max_fee_in_r == 0.01
    assert cfg.block_entry_hours == (0, 20)
    assert cfg.max_open_positions == 5
    assert cfg.max_open_risk_pct == 10.0
    assert cfg.adx_min == 30.0


def test_max_open_risk_pct_validated():
    bad = dict(ENSEMBLE_ENV, MAX_OPEN_RISK_PCT="150")
    with pytest.raises(ConfigError):
        load_config(env=bad, require_keys=False)
    bad2 = dict(ENSEMBLE_ENV, MAX_OPEN_RISK_PCT="-1")
    with pytest.raises(ConfigError):
        load_config(env=bad2, require_keys=False)


def test_open_risk_cap_refuses_entry(monkeypatch, tmp_path):
    # Reuse helpers from test_high_win_rate by importing
    import importlib.util, os
    spec = importlib.util.spec_from_file_location("thr", os.path.join(os.path.dirname(__file__), "test_high_win_rate.py"))
    thr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(thr)

    candles = thr.make_candles(40)
    fake = thr.FakeClient(candles, mark=100.0, balance=1000.0)
    cfg = thr.make_cfg(
        tmp_path, strategy="ema_cross", limit_entry_enabled=True, block_entry_hours=(),
        max_fee_in_r=0.0, max_open_risk_pct=10.0, max_open_positions=0,
    )
    engine, handler, store = thr.make_engine(tmp_path, cfg, fake, thr.StubStrategy(level=100.0))
    # Seed an open trade whose risk already uses ~9.5% of balance.
    store_loaded = store.load()
    store_loaded.open_trades["OTHERUSDT"] = {
        "direction": "LONG", "qty": 1.0, "entry_price": 100.0, "stop_price": 90.0,
        "risk_at_stop_usdt": 95.0,
    }
    store.save(store_loaded)
    # Reload into engine state
    engine.state = store.load()

    pending_before = "BTCUSDT" in store.load().pending_entries
    engine._step()
    # The new entry must be refused: no pending entry created.
    assert "BTCUSDT" not in store.load().pending_entries
    assert any("total open risk" in m for m in handler.records)


def test_open_risk_cap_allows_entry_when_under(tmp_path):
    import importlib.util, os
    spec = importlib.util.spec_from_file_location("thr", os.path.join(os.path.dirname(__file__), "test_high_win_rate.py"))
    thr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(thr)

    candles = thr.make_candles(40)
    fake = thr.FakeClient(candles, mark=100.0, balance=1000.0)
    cfg = thr.make_cfg(
        tmp_path, strategy="ema_cross", limit_entry_enabled=True, block_entry_hours=(),
        max_fee_in_r=0.0, max_open_risk_pct=10.0, max_open_positions=0,
    )
    engine, handler, store = thr.make_engine(tmp_path, cfg, fake, thr.StubStrategy(level=100.0))
    # Seed a small open trade risk (1% of balance).
    store_loaded = store.load()
    store_loaded.open_trades["OTHERUSDT"] = {
        "direction": "LONG", "qty": 1.0, "entry_price": 100.0, "stop_price": 99.0,
        "risk_at_stop_usdt": 10.0,
    }
    store.save(store_loaded)
    engine.state = store.load()

    engine._step()
    # Entry should proceed: a pending entry is created, no refusal.
    assert "BTCUSDT" in store.load().pending_entries
    assert not any("total open risk" in m for m in handler.records)
