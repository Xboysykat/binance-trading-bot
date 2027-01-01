"""Settings for the alert bot (.env or environment variables).

Secrets: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are read from the environment
or a local .env file only. They are never hardcoded, never printed and never
written to the log (the dataclass hides them in repr).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping, Optional

from dotenv import load_dotenv

from futures_bot.config import (
    LIVE_CONFIRM_PHRASE,
    LIVE_DEFAULT_URL,
    TESTNET_DEFAULT_URL,
    VALID_TIMEFRAMES,
    ConfigError,
)
from futures_bot.risk import HARD_MAX_LEVERAGE, HARD_MAX_RISK_PCT

from .signals import ALERT_STRATEGY_NAMES, DEFAULT_ALERT_STRATEGY

ALERT_MODES = ("alert", "paper", "trade")
DEFAULT_SYMBOLS = "BTCUSDT,ETHUSDT,SOLUSDT"
DEFAULT_TIMEFRAMES = "4h,1d"
DEFAULT_REST_URL = "https://fapi.binance.com"
DEFAULT_WS_URL = "wss://fstream.binance.com"

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{4,20}$")
_STREAM_TIMEFRAMES = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d")


@dataclass(frozen=True)
class AlertConfig:
    mode: str                      # alert (default) | paper | trade
    telegram_token: str = field(repr=False)
    telegram_chat_id: str = field(repr=False)
    symbols: tuple
    timeframes: tuple
    strategy: str
    cooldown_seconds: int
    risk_per_trade_pct: float
    max_leverage: int
    stop_atr_multiplier: float
    atr_period: int
    fee_rate: float
    paper_start_balance: float
    rest_url: str
    ws_url: str
    log_dir: str
    state_file: str
    # trade mode only
    binance_api_key: str = field(repr=False, default="")
    binance_api_secret: str = field(repr=False, default="")
    bot_mode: str = "testnet"
    base_url: str = TESTNET_DEFAULT_URL

    @property
    def live(self) -> bool:
        return self.mode == "trade" and self.bot_mode == "live"

    def stream_keys(self) -> list:
        return [f"{symbol}@{tf}" for symbol in self.symbols for tf in self.timeframes]


def _parse_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        raise ConfigError(f"{name} must be a number (got {raw!r}).") from None


def _parse_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(float(str(raw).strip()))
    except ValueError:
        raise ConfigError(f"{name} must be a whole number (got {raw!r}).") from None


def _parse_list(env: Mapping[str, str], name: str, default: str, validator, kind: str) -> tuple:
    raw = env.get(name)
    text = default if raw is None or str(raw).strip() == "" else str(raw)
    items = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        if not validator(item):
            raise ConfigError(f"{name} contains an invalid {kind}: {item!r}.")
        item = item.upper() if kind == "symbol" else item
        if item not in items:
            items.append(item)
    if not items:
        raise ConfigError(f"{name} must contain at least one {kind}.")
    return tuple(items)


def load_alert_config(
    env: Optional[Mapping[str, str]] = None,
    require_telegram: bool = True,
    overrides: Optional[Mapping[str, str]] = None,
) -> AlertConfig:
    """Build a validated AlertConfig. Raises ConfigError with a safe message."""
    if env is None:
        load_dotenv()  # reads .env in the current folder; does not override real env vars
        env = os.environ
    if overrides:
        env = {**dict(env), **{k: v for k, v in overrides.items() if v is not None}}

    mode = str(env.get("ALERT_MODE", "alert") or "alert").strip().lower()
    if mode not in ALERT_MODES:
        raise ConfigError("ALERT_MODE must be 'alert', 'paper' or 'trade'.")

    token = str(env.get("TELEGRAM_BOT_TOKEN", "") or "").strip()
    chat_id = str(env.get("TELEGRAM_CHAT_ID", "") or "").strip()
    if require_telegram and (not token or not chat_id):
        raise ConfigError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are missing. Put them in your .env "
            "(see alert_bot/.env.example). Create the bot with BotFather first."
        )

    symbols = _parse_list(
        env, "SYMBOLS", DEFAULT_SYMBOLS, lambda s: bool(_SYMBOL_RE.match(s.upper())), "symbol"
    )
    timeframes = _parse_list(
        env, "TIMEFRAMES", DEFAULT_TIMEFRAMES,
        lambda t: t.lower() in _STREAM_TIMEFRAMES, "timeframe",
    )
    timeframes = tuple(t.lower() for t in timeframes)
    for tf in timeframes:
        if tf not in VALID_TIMEFRAMES:  # pragma: no cover - kept for future changes
            raise ConfigError(f"TIMEFRAMES contains an unsupported value: {tf!r}.")

    strategy = str(env.get("ALERT_STRATEGY", DEFAULT_ALERT_STRATEGY) or DEFAULT_ALERT_STRATEGY).strip().lower()
    if strategy not in ALERT_STRATEGY_NAMES:
        raise ConfigError(
            f"ALERT_STRATEGY {strategy!r} is not known. Choose one of: {', '.join(ALERT_STRATEGY_NAMES)}."
        )

    cooldown = _parse_int(env, "ALERT_COOLDOWN_SECONDS", 3600)
    if cooldown < 0:
        raise ConfigError("ALERT_COOLDOWN_SECONDS cannot be negative.")

    risk_pct = _parse_float(env, "RISK_PER_TRADE_PCT", 2.0)
    if not (0 < risk_pct <= HARD_MAX_RISK_PCT):
        raise ConfigError(
            f"RISK_PER_TRADE_PCT must be more than 0 and at most {HARD_MAX_RISK_PCT:g}."
        )
    max_leverage = _parse_int(env, "MAX_LEVERAGE", HARD_MAX_LEVERAGE)
    if not (1 <= max_leverage <= HARD_MAX_LEVERAGE):
        raise ConfigError(f"MAX_LEVERAGE must be between 1 and {HARD_MAX_LEVERAGE}.")
    stop_mult = _parse_float(env, "STOP_ATR_MULTIPLIER", 1.5)
    if stop_mult <= 0:
        raise ConfigError("STOP_ATR_MULTIPLIER must be more than 0.")
    atr_period = _parse_int(env, "ATR_PERIOD", 14)
    if atr_period < 2:
        raise ConfigError("ATR_PERIOD must be 2 or more.")
    fee_rate = _parse_float(env, "FEE_RATE", 0.0005)
    if not (0 <= fee_rate <= 0.01):
        raise ConfigError("FEE_RATE must be between 0 and 0.01 (0.0005 = 0.05%).")
    paper_balance = _parse_float(env, "PAPER_START_BALANCE", 1000.0)
    if paper_balance <= 0:
        raise ConfigError("PAPER_START_BALANCE must be more than 0.")

    rest_url = str(env.get("ALERT_REST_URL", DEFAULT_REST_URL) or DEFAULT_REST_URL).strip().rstrip("/")
    ws_url = str(env.get("ALERT_WS_URL", DEFAULT_WS_URL) or DEFAULT_WS_URL).strip().rstrip("/")
    log_dir = str(env.get("LOG_DIR", "logs") or "logs").strip()
    state_file = str(env.get("STATE_FILE", "state/alert_state.json") or "state/alert_state.json").strip()

    # Trade mode needs API keys. Testnet is the default; live needs the strict confirmation.
    api_key = str(env.get("BINANCE_API_KEY", "") or "").strip()
    api_secret = str(env.get("BINANCE_API_SECRET", "") or "").strip()
    bot_mode = str(env.get("BOT_MODE", "testnet") or "testnet").strip().lower()
    base_url = TESTNET_DEFAULT_URL
    if mode == "trade":
        if bot_mode not in ("testnet", "live"):
            raise ConfigError("BOT_MODE must be 'testnet' or 'live'.")
        if not api_key or not api_secret:
            raise ConfigError(
                "Trade mode needs BINANCE_API_KEY and BINANCE_API_SECRET (testnet keys first). "
                "Use ALERT_MODE=alert or ALERT_MODE=paper to run without keys."
            )
        if bot_mode == "live":
            confirm = str(env.get("BOT_LIVE_CONFIRM", "") or "").strip()
            if confirm != LIVE_CONFIRM_PHRASE:
                raise ConfigError(
                    "Live trade mode is an explicit opt-in. Set BOT_MODE=live AND "
                    f"BOT_LIVE_CONFIRM={LIVE_CONFIRM_PHRASE}. This trades REAL money. "
                    "No strategy in this project was shown to be profitable - use testnet or alerts."
                )
            base_url = str(env.get("LIVE_BASE_URL", LIVE_DEFAULT_URL) or LIVE_DEFAULT_URL).strip().rstrip("/")
        else:
            base_url = str(env.get("TESTNET_BASE_URL", TESTNET_DEFAULT_URL) or TESTNET_DEFAULT_URL).strip().rstrip("/")

    return AlertConfig(
        mode=mode,
        telegram_token=token,
        telegram_chat_id=chat_id,
        symbols=symbols,
        timeframes=timeframes,
        strategy=strategy,
        cooldown_seconds=cooldown,
        risk_per_trade_pct=risk_pct,
        max_leverage=max_leverage,
        stop_atr_multiplier=stop_mult,
        atr_period=atr_period,
        fee_rate=fee_rate,
        paper_start_balance=paper_balance,
        rest_url=rest_url,
        ws_url=ws_url,
        log_dir=log_dir,
        state_file=state_file,
        binance_api_key=api_key,
        binance_api_secret=api_secret,
        bot_mode=bot_mode,
        base_url=base_url,
    )
