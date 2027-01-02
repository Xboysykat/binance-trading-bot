"""Configuration loading and validation.

All values come from environment variables (or a local .env file).
API keys are never hardcoded and never printed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping, Optional

from dotenv import load_dotenv

from .risk import HARD_MAX_LEVERAGE, HARD_MAX_RISK_PCT
from .strategy import MAX_KLINES, STRATEGY_NAMES, timeframe_ms

LIVE_CONFIRM_PHRASE = "YES_I_UNDERSTAND_REAL_MONEY_RISK"
TESTNET_DEFAULT_URL = "https://testnet.binancefuture.com"
LIVE_DEFAULT_URL = "https://fapi.binance.com"

VALID_TIMEFRAMES = (
    "1m", "3m", "5m", "15m", "30m",
    "1h", "2h", "4h", "6h", "8h", "12h",
    "1d", "3d", "1w", "1M",
)
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{4,20}$")


class ConfigError(ValueError):
    """Raised when the configuration is missing or not safe."""


@dataclass(frozen=True)
class Config:
    mode: str
    api_key: str = field(repr=False)
    api_secret: str = field(repr=False)
    base_url: str
    symbols: tuple
    timeframe: str
    risk_per_trade_pct: float
    max_leverage: int
    daily_loss_limit_pct: float
    max_consecutive_losses: int
    max_drawdown_pct: float
    stop_atr_multiplier: float
    strategy: str
    htf_timeframe: str
    htf_ema_period: int
    adx_period: int
    adx_min: float
    donchian_lookback: int
    ema_fast: int
    ema_slow: int
    atr_period: int
    loop_seconds: int
    fee_rate: float
    log_dir: str
    state_file: str
    max_open_positions: int = 0  # 0 = no cap; 5 = best-effort preset (matches the backtest)
    max_open_risk_pct: float = 0.0  # 0 = off; cap on total open risk as % of balance (e.g. 10)
    sizing_balance_usdt: float = 0.0  # 0 = use the exchange balance; testnet/demo only override for sizing
    # Opt-in high-win-rate features (defaults keep the old 1:2 market-entry behaviour)
    maker_fee_rate: float = 0.0002
    take_r_multiplier: float = 2.0
    limit_entry_enabled: bool = False
    limit_pad_atr: float = 0.0
    limit_offset_atr: float = 0.0
    max_fee_in_r: float = 0.0
    block_entry_hours: tuple = ()
    take_as_limit: bool = False
    trail_stop_enabled: bool = False
    trail_trigger_r: float = 0.3
    trail_atr_mult: float = 1.0

    @property
    def is_live(self) -> bool:
        return self.mode == "live"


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


def _parse_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true/false (or 1/0), got {raw!r}.")


def _parse_hours(env: Mapping[str, str], name: str) -> tuple:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return ()
    out = []
    for part in str(raw).split(","):
        item = part.strip()
        if not item:
            continue
        try:
            hour = int(item)
        except ValueError:
            raise ConfigError(f"{name} must be a comma list of UTC hours 0..23 (got {raw!r}).") from None
        if not (0 <= hour <= 23):
            raise ConfigError(f"{name} hours must be between 0 and 23 (got {hour}).")
        if hour not in out:
            out.append(hour)
    return tuple(out)


def _parse_symbols(env: Mapping[str, str]) -> tuple:
    raw = env.get("SYMBOLS")
    text = "BTCUSDT,ETHUSDT" if raw is None or str(raw).strip() == "" else str(raw)
    symbols = []
    for part in text.split(","):
        sym = part.strip().upper()
        if not sym:
            continue
        if not _SYMBOL_RE.match(sym):
            raise ConfigError(f"SYMBOLS contains an invalid symbol: {sym!r}.")
        if sym not in symbols:
            symbols.append(sym)
    if not symbols:
        raise ConfigError("SYMBOLS must contain at least one pair, for example BTCUSDT,ETHUSDT.")
    return tuple(symbols)


def load_config(
    env: Optional[Mapping[str, str]] = None,
    require_keys: bool = True,
    overrides: Optional[Mapping[str, str]] = None,
) -> Config:
    """Build a validated Config from environment variables or a mapping.

    ``require_keys=False`` is used by the backtest mode, which never touches
    the account and therefore needs no API keys.
    """
    if env is None:
        load_dotenv()  # reads .env in the current folder, does not override real env vars
        env = os.environ
    if overrides:
        env = {**dict(env), **{k: v for k, v in overrides.items() if v is not None}}

    mode = str(env.get("BOT_MODE", "testnet") or "testnet").strip().lower()
    if mode not in ("testnet", "live"):
        raise ConfigError("BOT_MODE must be 'testnet' or 'live'.")

    api_key = str(env.get("BINANCE_API_KEY", "") or "").strip()
    api_secret = str(env.get("BINANCE_API_SECRET", "") or "").strip()
    if require_keys and (not api_key or not api_secret):
        raise ConfigError(
            "BINANCE_API_KEY and BINANCE_API_SECRET are missing. "
            "Put them in your .env file (see .env.example). Never share them."
        )

    if mode == "live" and require_keys:
        confirm = str(env.get("BOT_LIVE_CONFIRM", "") or "").strip()
        if confirm != LIVE_CONFIRM_PHRASE:
            raise ConfigError(
                "Live mode is an explicit opt-in. Set BOT_MODE=live AND "
                f"BOT_LIVE_CONFIRM={LIVE_CONFIRM_PHRASE} in your .env file. "
                "This trades REAL money. Test on testnet first."
            )
        base_url = str(env.get("LIVE_BASE_URL", LIVE_DEFAULT_URL) or LIVE_DEFAULT_URL).strip().rstrip("/")
    else:
        base_url = str(env.get("TESTNET_BASE_URL", TESTNET_DEFAULT_URL) or TESTNET_DEFAULT_URL).strip().rstrip("/")

    timeframe = str(env.get("TIMEFRAME", "15m") or "15m").strip()
    if timeframe not in VALID_TIMEFRAMES:
        raise ConfigError(
            f"TIMEFRAME {timeframe!r} is not valid. Use one of: {', '.join(VALID_TIMEFRAMES)}."
        )

    risk_pct = _parse_float(env, "RISK_PER_TRADE_PCT", 2.0)
    if not (0 < risk_pct <= HARD_MAX_RISK_PCT):
        raise ConfigError(
            f"RISK_PER_TRADE_PCT must be more than 0 and at most {HARD_MAX_RISK_PCT:g} "
            "(hard cap: never more than 2% of balance on one trade)."
        )

    max_leverage = _parse_int(env, "MAX_LEVERAGE", HARD_MAX_LEVERAGE)
    if not (1 <= max_leverage <= HARD_MAX_LEVERAGE):
        raise ConfigError(
            f"MAX_LEVERAGE must be between 1 and {HARD_MAX_LEVERAGE} (hard cap: 5x)."
        )

    daily_loss_pct = _parse_float(env, "DAILY_LOSS_LIMIT_PCT", 5.0)
    if not (0 < daily_loss_pct <= 100):
        raise ConfigError("DAILY_LOSS_LIMIT_PCT must be more than 0 and at most 100.")

    max_consecutive = _parse_int(env, "MAX_CONSECUTIVE_LOSSES", 3)
    if max_consecutive < 1:
        raise ConfigError("MAX_CONSECUTIVE_LOSSES must be 1 or more.")

    max_drawdown_pct = _parse_float(env, "MAX_DRAWDOWN_PCT", 10.0)
    if not (0 < max_drawdown_pct <= 100):
        raise ConfigError("MAX_DRAWDOWN_PCT must be more than 0 and at most 100.")

    stop_mult = _parse_float(env, "STOP_ATR_MULTIPLIER", 1.5)
    if stop_mult <= 0:
        raise ConfigError("STOP_ATR_MULTIPLIER must be more than 0.")

    strategy = str(env.get("STRATEGY", "ema_cross") or "ema_cross").strip().lower()
    if strategy not in STRATEGY_NAMES:
        raise ConfigError(
            f"STRATEGY {strategy!r} is not known. Choose one of: {', '.join(STRATEGY_NAMES)}."
        )

    htf_timeframe = str(env.get("HTF_TIMEFRAME", "4h") or "4h").strip()
    if htf_timeframe not in VALID_TIMEFRAMES:
        raise ConfigError(
            f"HTF_TIMEFRAME {htf_timeframe!r} is not valid. Use one of: {', '.join(VALID_TIMEFRAMES)}."
        )
    htf_ema_period = _parse_int(env, "HTF_EMA_PERIOD", 50)
    if htf_ema_period < 2:
        raise ConfigError("HTF_EMA_PERIOD must be 2 or more.")
    adx_period = _parse_int(env, "ADX_PERIOD", 14)
    if adx_period < 2:
        raise ConfigError("ADX_PERIOD must be 2 or more.")
    adx_min = _parse_float(env, "ADX_MIN", 20.0)
    if not (0 <= adx_min <= 100):
        raise ConfigError("ADX_MIN must be between 0 and 100.")
    donchian_lookback = _parse_int(env, "DONCHIAN_LOOKBACK", 20)
    if donchian_lookback < 2:
        raise ConfigError("DONCHIAN_LOOKBACK must be 2 or more.")

    if strategy in ("ema_htf", "donchian_daily", "ema20_pullback_daily", "high_win_rate", "high_win_rate_ensemble"):
        tf_ms = timeframe_ms(timeframe)
        htf_ms = timeframe_ms(htf_timeframe)
        if htf_ms <= tf_ms or htf_ms % tf_ms != 0:
            raise ConfigError(
                f"HTF_TIMEFRAME ({htf_timeframe}) must be larger than TIMEFRAME ({timeframe}) "
                f"and a whole multiple of it for the {strategy} strategy."
            )
        extra_slope = 10 if strategy in ("high_win_rate", "high_win_rate_ensemble") else 0
        needed = (htf_ema_period + 2 + extra_slope) * (htf_ms // tf_ms)
        if needed > MAX_KLINES - 2:
            raise ConfigError(
                f"Strategy {strategy} needs {needed} closed {timeframe} candles for the "
                f"{htf_timeframe} EMA({htf_ema_period}) filter, but Binance returns at most "
                f"{MAX_KLINES - 2} usable candles. Use a higher TIMEFRAME or a lower HTF_EMA_PERIOD."
            )

    max_open_positions = _parse_int(env, "MAX_OPEN_POSITIONS", 0)
    if not (0 <= max_open_positions <= 50):
        raise ConfigError("MAX_OPEN_POSITIONS must be between 0 and 50 (0 = no cap).")
    max_open_risk_pct = _parse_float(env, "MAX_OPEN_RISK_PCT", 0.0)
    if not (0 <= max_open_risk_pct <= 100):
        raise ConfigError("MAX_OPEN_RISK_PCT must be between 0 and 100 (0 = off).")

    sizing_balance_usdt = _parse_float(env, "SIZING_BALANCE_USDT", 0.0)
    if sizing_balance_usdt < 0:
        raise ConfigError("SIZING_BALANCE_USDT must be 0 or a positive number (0 = use the exchange balance).")
    if sizing_balance_usdt > 0:
        base = base_url.lower()
        if "testnet" not in base and "demo" not in base:
            raise ConfigError(
                "SIZING_BALANCE_USDT can only be set on a testnet or demo base URL. "
                "It is never allowed on a mainnet host."
            )

    ema_fast = _parse_int(env, "EMA_FAST", 9)
    ema_slow = _parse_int(env, "EMA_SLOW", 21)
    if ema_fast < 2 or ema_slow <= ema_fast:
        raise ConfigError("EMA_FAST must be 2 or more and EMA_SLOW must be larger than EMA_FAST.")

    atr_period = _parse_int(env, "ATR_PERIOD", 14)
    if atr_period < 2:
        raise ConfigError("ATR_PERIOD must be 2 or more.")

    loop_seconds = _parse_int(env, "LOOP_SECONDS", 20)
    if not (5 <= loop_seconds <= 3600):
        raise ConfigError("LOOP_SECONDS must be between 5 and 3600.")

    fee_rate = _parse_float(env, "FEE_RATE", 0.0005)
    if not (0 <= fee_rate <= 0.01):
        raise ConfigError("FEE_RATE must be between 0 and 0.01 (0.0005 = 0.05%).")

    maker_fee_rate = _parse_float(env, "MAKER_FEE_RATE", 0.0002)
    if not (0 <= maker_fee_rate <= 0.01):
        raise ConfigError("MAKER_FEE_RATE must be between 0 and 0.01 (0.0002 = 0.02%).")
    take_mult = _parse_float(env, "TAKE_R_MULTIPLIER", 2.0)
    if not (0.5 <= take_mult <= 10.0):
        raise ConfigError("TAKE_R_MULTIPLIER must be between 0.5 and 10 (2.0 = 1:2, 0.5 = 1:0.5).")
    limit_enabled = _parse_bool(env, "LIMIT_ENTRY_ENABLED", False)
    limit_pad = _parse_float(env, "LIMIT_PAD_ATR", 0.0)
    if not (0 <= limit_pad <= 5.0):
        raise ConfigError("LIMIT_PAD_ATR must be between 0 and 5.")
    limit_offset = _parse_float(env, "LIMIT_OFFSET_ATR", 0.0)
    if not (0 <= limit_offset <= 5.0):
        raise ConfigError("LIMIT_OFFSET_ATR must be between 0 and 5.")
    max_fee_in_r = _parse_float(env, "MAX_FEE_IN_R", 0.0)
    if not (0 <= max_fee_in_r <= 0.5):
        raise ConfigError("MAX_FEE_IN_R must be between 0 and 0.5 (0 = off).")
    block_hours = _parse_hours(env, "BLOCK_ENTRY_HOURS")
    take_as_limit = _parse_bool(env, "TAKE_AS_LIMIT", False)
    trail_enabled = _parse_bool(env, "TRAIL_STOP_ENABLED", False)
    trail_trigger_r = _parse_float(env, "TRAIL_TRIGGER_R", 0.3)
    if not (0.0 < trail_trigger_r <= 5.0):
        raise ConfigError("TRAIL_TRIGGER_R must be between 0 and 5.")
    trail_atr_mult = _parse_float(env, "TRAIL_ATR_MULT", 1.0)
    if not (0.1 <= trail_atr_mult <= 10.0):
        raise ConfigError("TRAIL_ATR_MULT must be between 0.1 and 10.")

    log_dir = str(env.get("LOG_DIR", "logs") or "logs").strip()
    state_file = str(env.get("STATE_FILE", "state/state.json") or "state/state.json").strip()

    return Config(
        mode=mode,
        api_key=api_key,
        api_secret=api_secret,
        base_url=base_url,
        symbols=_parse_symbols(env),
        timeframe=timeframe,
        risk_per_trade_pct=risk_pct,
        max_leverage=max_leverage,
        daily_loss_limit_pct=daily_loss_pct,
        max_consecutive_losses=max_consecutive,
        max_drawdown_pct=max_drawdown_pct,
        stop_atr_multiplier=stop_mult,
        strategy=strategy,
        htf_timeframe=htf_timeframe,
        htf_ema_period=htf_ema_period,
        adx_period=adx_period,
        adx_min=adx_min,
        donchian_lookback=donchian_lookback,
        ema_fast=ema_fast,
        ema_slow=ema_slow,
        atr_period=atr_period,
        loop_seconds=loop_seconds,
        fee_rate=fee_rate,
        log_dir=log_dir,
        state_file=state_file,
        max_open_positions=max_open_positions,
        max_open_risk_pct=max_open_risk_pct,
        sizing_balance_usdt=sizing_balance_usdt,
        maker_fee_rate=maker_fee_rate,
        take_r_multiplier=take_mult,
        limit_entry_enabled=limit_enabled,
        limit_pad_atr=limit_pad,
        limit_offset_atr=limit_offset,
        max_fee_in_r=max_fee_in_r,
        block_entry_hours=block_hours,
        take_as_limit=take_as_limit,
        trail_stop_enabled=trail_enabled,
        trail_trigger_r=trail_trigger_r,
        trail_atr_mult=trail_atr_mult,
    )
