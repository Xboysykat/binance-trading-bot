"""Unit tests for configuration safety (testnet default, live opt-in, caps, secrets)."""

import pytest

from futures_bot.config import (
    LIVE_CONFIRM_PHRASE,
    ConfigError,
    load_config,
)

BASE_ENV = {"BINANCE_API_KEY": "dummy-key-value", "BINANCE_API_SECRET": "dummy-secret-value"}


def env(**extra):
    out = dict(BASE_ENV)
    out.update(extra)
    return out


def test_defaults_are_testnet_and_safe():
    with pytest.raises(ConfigError):
        # make_config() with env=None would read .env; test with empty mapping instead
        load_config(env={})
    cfg = load_config(env())
    assert cfg.mode == "testnet"
    assert cfg.is_live is False
    assert cfg.base_url == "https://testnet.binancefuture.com"
    assert cfg.symbols == ("BTCUSDT", "ETHUSDT")
    assert cfg.timeframe == "15m"
    assert cfg.risk_per_trade_pct == 2.0
    assert cfg.max_leverage == 5
    assert cfg.daily_loss_limit_pct == 5.0
    assert cfg.max_consecutive_losses == 3
    assert cfg.max_drawdown_pct == 10.0
    assert cfg.stop_atr_multiplier == 1.5
    assert cfg.strategy == "ema_cross"
    assert cfg.htf_timeframe == "4h"
    assert cfg.htf_ema_period == 50
    assert cfg.adx_period == 14
    assert cfg.adx_min == 20.0
    assert cfg.donchian_lookback == 20


def test_strategy_selection_and_validation():
    for name in (
        "ema_cross", "ema_htf", "ema_adx", "donchian",
        "ema_pullback", "breakout_vol", "range_reversion",
    ):
        assert load_config(env=env(STRATEGY=name)).strategy == name
    cfg = load_config(env=env(STRATEGY="ema_htf", TIMEFRAME="1h", HTF_TIMEFRAME="4h"))
    assert cfg.strategy == "ema_htf"
    # CLI-style override beats the environment
    assert load_config(env=env(), overrides={"STRATEGY": "donchian"}).strategy == "donchian"

    with pytest.raises(ConfigError):
        load_config(env=env(STRATEGY="magic"))
    with pytest.raises(ConfigError):
        load_config(env=env(STRATEGY="ema_htf", TIMEFRAME="4h", HTF_TIMEFRAME="4h"))  # not larger
    with pytest.raises(ConfigError):
        load_config(env=env(STRATEGY="ema_htf", TIMEFRAME="4h", HTF_TIMEFRAME="6h"))  # not a multiple
    with pytest.raises(ConfigError):
        load_config(env=env(STRATEGY="ema_htf", HTF_TIMEFRAME="90m"))  # unknown timeframe
    with pytest.raises(ConfigError):
        load_config(env=env(STRATEGY="ema_htf", TIMEFRAME="5m", HTF_TIMEFRAME="4h"))  # too many candles
    with pytest.raises(ConfigError):
        load_config(env=env(ADX_PERIOD="1"))
    with pytest.raises(ConfigError):
        load_config(env=env(ADX_MIN="150"))
    with pytest.raises(ConfigError):
        load_config(env=env(DONCHIAN_LOOKBACK="1"))
    with pytest.raises(ConfigError):
        load_config(env=env(HTF_EMA_PERIOD="1"))


def test_secrets_are_hidden_from_repr():
    cfg = load_config(env())
    text = repr(cfg)
    assert "dummy-key-value" not in text
    assert "dummy-secret-value" not in text


def test_live_mode_requires_explicit_confirmation():
    with pytest.raises(ConfigError) as err:
        load_config(env(BOT_MODE="live"))
    assert "BOT_LIVE_CONFIRM" in str(err.value)

    with pytest.raises(ConfigError):
        load_config(env(BOT_MODE="live", BOT_LIVE_CONFIRM="yes"))

    cfg = load_config(env(BOT_MODE="live", BOT_LIVE_CONFIRM=LIVE_CONFIRM_PHRASE))
    assert cfg.mode == "live" and cfg.is_live is True
    assert cfg.base_url == "https://fapi.binance.com"


def test_live_confirmation_is_ignored_in_testnet_mode():
    cfg = load_config(env(BOT_MODE="testnet", BOT_LIVE_CONFIRM=LIVE_CONFIRM_PHRASE))
    assert cfg.mode == "testnet"
    assert cfg.base_url.startswith("https://testnet")


def test_unknown_mode_is_rejected():
    with pytest.raises(ConfigError):
        load_config(env(BOT_MODE="production"))


def test_missing_keys_are_rejected_without_echoing_values():
    with pytest.raises(ConfigError) as err:
        load_config(env={})
    assert "BINANCE_API_KEY" in str(err.value)
    with pytest.raises(ConfigError):
        load_config(env(BINANCE_API_SECRET=""))


@pytest.mark.parametrize(
    "overrides",
    [
        {"RISK_PER_TRADE_PCT": "2.1"},
        {"RISK_PER_TRADE_PCT": "5"},
        {"RISK_PER_TRADE_PCT": "0"},
        {"RISK_PER_TRADE_PCT": "-1"},
        {"MAX_LEVERAGE": "6"},
        {"MAX_LEVERAGE": "0"},
        {"DAILY_LOSS_LIMIT_PCT": "0"},
        {"MAX_CONSECUTIVE_LOSSES": "0"},
        {"MAX_DRAWDOWN_PCT": "0"},
        {"STOP_ATR_MULTIPLIER": "0"},
        {"TIMEFRAME": "2m"},
        {"SYMBOLS": "btc-usdt"},
        {"SYMBOLS": " , "},
        {"EMA_FAST": "21", "EMA_SLOW": "9"},
        {"LOOP_SECONDS": "1"},
        {"FEE_RATE": "0.5"},
        {"RISK_PER_TRADE_PCT": "abc"},
    ],
)
def test_unsafe_or_invalid_values_are_rejected(overrides):
    with pytest.raises(ConfigError):
        load_config(env(**overrides))


def test_backtest_config_needs_no_keys_and_accepts_overrides():
    cfg = load_config(env={}, require_keys=False, overrides={"SYMBOLS": "btcusdt", "TIMEFRAME": "1h"})
    assert cfg.symbols == ("BTCUSDT",)
    assert cfg.timeframe == "1h"
    assert cfg.api_key == "" and cfg.api_secret == ""
    assert cfg.is_live is False
    # The risk caps are still enforced in backtest mode.
    with pytest.raises(ConfigError):
        load_config(env={"RISK_PER_TRADE_PCT": "3"}, require_keys=False)
    with pytest.raises(ConfigError):
        load_config(env={"MAX_LEVERAGE": "6"}, require_keys=False)


def test_valid_custom_settings_are_loaded():
    cfg = load_config(
        env(
            SYMBOLS="btcusdt, solusdt,btcusdt",
            TIMEFRAME="1h",
            RISK_PER_TRADE_PCT="1.25",
            MAX_LEVERAGE="3",
            DAILY_LOSS_LIMIT_PCT="3",
            MAX_CONSECUTIVE_LOSSES="2",
            MAX_DRAWDOWN_PCT="8",
            STOP_ATR_MULTIPLIER="2",
            TESTNET_BASE_URL="https://demo-fapi.binance.com/",
        )
    )
    assert cfg.symbols == ("BTCUSDT", "SOLUSDT")
    assert cfg.timeframe == "1h"
    assert cfg.risk_per_trade_pct == 1.25
    assert cfg.max_leverage == 3
    assert cfg.daily_loss_limit_pct == 3.0
    assert cfg.max_consecutive_losses == 2
    assert cfg.max_drawdown_pct == 8.0
    assert cfg.stop_atr_multiplier == 2.0
    assert cfg.base_url == "https://demo-fapi.binance.com"


def test_sizing_balance_applies_on_testnet():
    cfg = load_config(env=env(SIZING_BALANCE_USDT="1000"))
    assert cfg.sizing_balance_usdt == 1000.0


def test_sizing_balance_refused_on_mainnet_host():
    with pytest.raises(ConfigError):
        load_config(env=env(BOT_MODE="live", BOT_LIVE_CONFIRM=LIVE_CONFIRM_PHRASE, SIZING_BALANCE_USDT="1000"))
    with pytest.raises(ConfigError):
        load_config(env=env(TESTNET_BASE_URL="https://fapi.binance.com", SIZING_BALANCE_USDT="1000"))
    with pytest.raises(ConfigError):
        load_config(env=env(SIZING_BALANCE_USDT="-1"))


def test_sizing_balance_unset_leaves_default():
    cfg = load_config(env=env())
    assert cfg.sizing_balance_usdt == 0.0
