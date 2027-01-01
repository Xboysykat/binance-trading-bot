"""Tests for the Telegram alert bot (alert_bot/).

Covers the signal rules, the original-rule contradiction, the state machine
(open / close / cooldown / restart / paper stop), config and secret handling,
Telegram redaction, REST warm-up parsing, WebSocket reconnect with backoff,
the trade-mode adapter (with a fake exchange client) and the rule backtest guard.
"""

import json
import logging
import random
from types import SimpleNamespace

import pytest
import requests

from alert_bot.backtest import entry_direction, is_exit_signal, simulate_rule
from alert_bot.config import load_alert_config
from alert_bot.engine import AlertEngine, compute_plan, format_signal_message, _time_text
from alert_bot.market import (
    combined_stream_url,
    fetch_closed_klines,
    parse_kline_message,
    stream_key,
    stream_name,
)
from alert_bot.signals import (
    ALERT_STRATEGY_NAMES,
    DEFAULT_ALERT_STRATEGY,
    MacdCrossTrend,
    OriginalRsiMacdEma,
    Rsi40Trend,
    Rsi50Trend,
    build_alert_strategy,
    compute_context,
    macd,
)
from alert_bot.state import AlertStateStore
from alert_bot.telegram import TelegramClient, redact
from alert_bot.trader import AlertTrader
from futures_bot.backtest import guard_failures
from futures_bot.config import ConfigError
from futures_bot.exchange import BinanceAPIError, SymbolRules
from futures_bot.indicators import Candle, ema, rsi
from futures_bot.risk import calculate_stop_take

from test_strategies import random_walk_candles

BASE_MS = (1_700_000_000_000 // 86_400_000) * 86_400_000  # 00:00 UTC
FOUR_H = 14_400_000


def make_cfg(**overrides):
    base = dict(
        mode="alert", symbols=("BTCUSDT",), timeframes=("4h",), strategy="macd_cross_trend",
        cooldown_seconds=3600, risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=1.5,
        atr_period=14, fee_rate=0.0005, paper_start_balance=1000.0,
        rest_url="http://rest.invalid", ws_url="ws://ws.invalid", state_file="", log_dir="logs",
    )
    base.update(overrides)
    cfg = SimpleNamespace(**base)
    cfg.stream_keys = lambda: [f"{s}@{t}" for s in cfg.symbols for t in cfg.timeframes]
    return cfg


def candles_4h(seed=7, n=900, start=100.0):
    return random_walk_candles(seed, n=n, start=start, step_seconds=14_400)


def _find_signal(candles, strategy, side, start=61):
    history_len = strategy.candles_needed()
    for i in range(start, len(candles)):
        history = candles[max(0, i + 1 - history_len): i + 1]
        if strategy.evaluate(history) == side:
            return i
    return None


def _find_after(candles, strategy, side, start):
    history_len = strategy.candles_needed()
    for i in range(start, len(candles)):
        history = candles[max(0, i + 1 - history_len): i + 1]
        if strategy.evaluate(history) == side:
            return i
    return None


# ---------------------------------------------------------------------------
# Signals
# ---------------------------------------------------------------------------


def test_macd_line_is_ema12_minus_ema26_and_signal_is_ema9_of_it():
    closes = [c.close for c in candles_4h(3, 200)]
    line, sig = macd(closes)
    fast, slow = ema(closes, 12), ema(closes, 26)
    assert line[24] is None and line[25] is not None
    assert line[25] == pytest.approx(fast[25] - slow[25])
    assert line[-1] == pytest.approx(fast[-1] - slow[-1])
    assert sig[25 + 9 - 2] is None and sig[25 + 9 - 1] is not None
    assert sig[-1] is not None
    flat = [100.0] * 80
    flat_line, flat_sig = macd(flat)
    assert flat_line[-1] == pytest.approx(0.0)
    assert flat_sig[-1] == pytest.approx(0.0)
    with pytest.raises(ValueError):
        macd(closes, fast=12, slow=12, signal=9)


def test_original_rule_is_a_contradiction_and_never_fires():
    # Steady uptrend: RSI is high, close is above EMA(50) -> RSI < 14 is impossible.
    up = [100.0 + i * 0.8 for i in range(200)]
    up_candles = [
        Candle(BASE_MS + i * FOUR_H, p, p + 0.5, p - 0.5, p, 10.0, BASE_MS + i * FOUR_H + FOUR_H - 1)
        for i, p in enumerate(up)
    ]
    ctx = compute_context(up_candles)
    assert ctx.rsi > 70 and ctx.close > ctx.ema_trend
    assert OriginalRsiMacdEma().evaluate(up_candles) is None

    # Crash: RSI is very low, but then the close is below EMA(50).
    down = [200.0 - i * 1.5 for i in range(200)]
    down_candles = [
        Candle(BASE_MS + i * FOUR_H, p, p + 0.5, p - 0.5, p, 10.0, BASE_MS + i * FOUR_H + FOUR_H - 1)
        for i, p in enumerate(down)
    ]
    ctx = compute_context(down_candles)
    assert ctx.rsi < 14 and ctx.close < ctx.ema_trend
    assert OriginalRsiMacdEma().evaluate(down_candles) is None

    # And on 900 synthetic candles the original rule still produces no BUY at all.
    candles = candles_4h(7, 900)
    strategy = OriginalRsiMacdEma()
    history_len = strategy.candles_needed()
    hits = [
        i for i in range(60, len(candles))
        if strategy.evaluate(candles[i + 1 - history_len: i + 1]) == "BUY"
    ]
    assert hits == []


def test_original_rule_returns_a_valid_reason_when_it_would_fire():
    strategy = OriginalRsiMacdEma()
    ctx = SimpleNamespace(
        close=110.0, ema_trend=100.0, rsi=12.5, rsi_prev=13.0,
        macd=2.0, macd_signal=1.0, macd_prev=1.5, macd_signal_prev=1.6,
    )
    reason = strategy.reason_for("BUY", ctx)
    assert "RSI(14) 12.5 < 14" in reason and "MACD" in reason and "EMA(50)" in reason


def test_rsi50_trend_emits_buy_and_sell_with_the_right_conditions():
    candles = candles_4h(7, 900)
    strategy = Rsi50Trend()
    history_len = strategy.candles_needed()
    buys = sells = 0
    for i in range(60, len(candles)):
        history = candles[i + 1 - history_len: i + 1]
        side = strategy.evaluate(history)
        if side is None:
            continue
        ctx = compute_context(history)
        if side == "BUY":
            buys += 1
            assert ctx.close > ctx.ema_trend and ctx.rsi < 50
        else:
            sells += 1
            assert ctx.rsi > 60 or ctx.close < ctx.ema_trend
    assert buys > 0 and sells > 0
    reason = strategy.reason_text("BUY", candles[-history_len:]) if strategy.evaluate(candles[-history_len:]) == "BUY" else None
    if reason is not None:
        assert "RSI(14)" in reason and "EMA(50)" in reason


def test_macd_cross_trend_signals_follow_the_cross_and_the_trend_filter():
    candles = candles_4h(7, 900)
    strategy = MacdCrossTrend()
    history_len = strategy.candles_needed()
    buys = 0
    for i in range(60, len(candles)):
        history = candles[i + 1 - history_len: i + 1]
        side = strategy.evaluate(history)
        if side is None:
            continue
        ctx = compute_context(history)
        if side == "BUY":
            buys += 1
            assert ctx.macd_cross_up and ctx.close > ctx.ema_trend
        else:
            assert ctx.macd_cross_down or ctx.close < ctx.ema_trend
    assert buys > 0


def test_rsi40_trend_is_harder_to_trigger_than_rsi50_trend():
    candles = candles_4h(7, 900)
    history_len = 150
    hits40 = sum(
        1 for i in range(60, len(candles))
        if Rsi40Trend().evaluate(candles[i + 1 - history_len: i + 1]) == "BUY"
    )
    hits50 = sum(
        1 for i in range(60, len(candles))
        if Rsi50Trend().evaluate(candles[i + 1 - history_len: i + 1]) == "BUY"
    )
    assert hits50 >= hits40


def test_registry_and_default_strategy():
    assert set(ALERT_STRATEGY_NAMES) == {
        "rsi14_macd_ema", "rsi45_macd_ema", "rsi40_trend", "rsi50_trend",
        "macd_cross_trend", "rsi_macd_both", "macd_cross_both",
    }
    assert DEFAULT_ALERT_STRATEGY == "macd_cross_trend"
    for name in ALERT_STRATEGY_NAMES:
        strategy = build_alert_strategy(name)
        assert strategy.name == name and strategy.description
        assert 1 < strategy.min_candles() <= strategy.candles_needed()
    with pytest.raises(ValueError):
        build_alert_strategy("magic")


def test_state_machine_helpers_for_long_only_and_long_short_rules():
    long_only = build_alert_strategy("rsi50_trend")
    assert entry_direction(long_only, "BUY") == "LONG"
    assert entry_direction(long_only, "SELL") is None
    assert is_exit_signal(long_only, "LONG", "SELL") is True
    assert is_exit_signal(long_only, "LONG", "BUY") is False
    assert is_exit_signal(long_only, "NONE", "SELL") is False

    both = build_alert_strategy("macd_cross_both")
    assert entry_direction(both, "SELL") == "SHORT"
    assert is_exit_signal(both, "SHORT", "BUY") is True
    assert is_exit_signal(both, "SHORT", "SELL") is False


# ---------------------------------------------------------------------------
# Config and secrets
# ---------------------------------------------------------------------------


def _env(**extra):
    env = {"TELEGRAM_BOT_TOKEN": "123456:SUPERSECRETTOKEN", "TELEGRAM_CHAT_ID": "987654321"}
    env.update(extra)
    return env


def test_config_defaults_are_alert_mode_and_hide_secrets():
    cfg = load_alert_config(env=_env())
    assert cfg.mode == "alert" and cfg.live is False
    assert cfg.symbols == ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    assert cfg.timeframes == ("4h", "1d")
    assert cfg.strategy == DEFAULT_ALERT_STRATEGY
    assert cfg.cooldown_seconds == 3600
    assert cfg.risk_per_trade_pct == 2.0 and cfg.max_leverage == 5
    assert "BTCUSDT@4h" in cfg.stream_keys() and "SOLUSDT@1d" in cfg.stream_keys()
    text = repr(cfg) + str(cfg)
    assert "SUPERSECRETTOKEN" not in text
    assert "987654321" not in text


def test_config_requires_telegram_token_and_chat_id():
    with pytest.raises(ConfigError) as exc:
        load_alert_config(env={})
    assert "TELEGRAM_BOT_TOKEN" in str(exc.value)
    with pytest.raises(ConfigError):
        load_alert_config(env={"TELEGRAM_BOT_TOKEN": "x"})
    # --check can run without Telegram.
    cfg = load_alert_config(env={}, require_telegram=False)
    assert cfg.telegram_token == "" and cfg.mode == "alert"


def test_config_alert_and_paper_need_no_api_keys():
    assert load_alert_config(env=_env(ALERT_MODE="paper")).mode == "paper"
    with pytest.raises(ConfigError) as exc:
        load_alert_config(env=_env(ALERT_MODE="trade"))
    assert "BINANCE_API_KEY" in str(exc.value)


def test_config_trade_mode_defaults_to_testnet_and_live_needs_confirmation():
    env = _env(ALERT_MODE="trade", BINANCE_API_KEY="myapikeyvalue", BINANCE_API_SECRET="myapisecretvalue")
    cfg = load_alert_config(env=env)
    assert cfg.bot_mode == "testnet" and cfg.live is False
    assert "testnet.binancefuture.com" in cfg.base_url
    text = repr(cfg) + str(cfg)
    assert "SUPERSECRETTOKEN" not in text
    assert "myapikeyvalue" not in text and "myapisecretvalue" not in text
    with pytest.raises(ConfigError) as exc:
        load_alert_config(env={**env, "BOT_MODE": "live"})
    assert "BOT_LIVE_CONFIRM" in str(exc.value)
    assert "myapisecretvalue" not in str(exc.value)
    live = load_alert_config(env={
        **env, "BOT_MODE": "live", "BOT_LIVE_CONFIRM": "YES_I_UNDERSTAND_REAL_MONEY_RISK",
    })
    assert live.live is True and "fapi.binance.com" in live.base_url


def test_config_rejects_bad_values():
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(ALERT_MODE="auto"))
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(ALERT_STRATEGY="magic"))
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(RISK_PER_TRADE_PCT="2.5"))
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(MAX_LEVERAGE="10"))
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(SYMBOLS="btcusdt,bad symbol"))
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(TIMEFRAMES="7m"))
    with pytest.raises(ConfigError):
        load_alert_config(env=_env(ALERT_COOLDOWN_SECONDS="-1"))
    cfg = load_alert_config(env=_env(ALERT_MODE="paper"), overrides={"ALERT_MODE": "alert"})
    assert cfg.mode == "alert"


# ---------------------------------------------------------------------------
# State machine: warmup, open, close, cooldown, restart, paper stop
# ---------------------------------------------------------------------------


def test_warmup_prevents_old_alerts_and_restart_restores_position(tmp_path):
    candles = candles_4h(7, 900)
    strategy = Rsi50Trend()
    buy_i = _find_signal(candles, strategy, "BUY")
    assert buy_i is not None
    exit_i = _find_after(candles, strategy, "SELL", buy_i + 1)
    assert exit_i is not None

    state_path = str(tmp_path / "state.json")
    cfg = make_cfg(mode="alert", strategy="rsi50_trend")
    log = logging.getLogger("test.alert")
    store = AlertStateStore(state_path)
    engine = AlertEngine(cfg, strategy, store, log)
    assert engine.warmup("BTCUSDT@4h", candles[:buy_i]) >= 60
    engine.save()

    # The warm-up candle itself is already processed: no alert on repeat.
    assert engine.on_closed_candle("BTCUSDT", "4h", candles[buy_i - 1], candles[buy_i - 1].close_time + 1) == []

    events = engine.on_closed_candle("BTCUSDT", "4h", candles[buy_i], candles[buy_i].close_time + 1)
    assert len(events) == 1
    event = events[0]
    assert event["event"] == "OPEN" and event["direction"] == "LONG" and event["signal"] == "BUY"
    assert event["notify"] is True
    trade = event["trade"]
    assert trade["qty"] > 0
    assert 0 < trade["risk_pct"] <= 2.0 + 1e-9
    assert trade["take_price"] >= trade["entry_price"] + 2 * (trade["entry_price"] - trade["stop_price"]) - 1e-9
    assert trade["leverage"] <= 5
    assert "RSI(14)" in event["reason"] or "MACD" in event["reason"]

    # Duplicate candle is ignored.
    assert engine.on_closed_candle("BTCUSDT", "4h", candles[buy_i], candles[buy_i].close_time + 1) == []
    stream = engine.state["streams"]["BTCUSDT@4h"]
    assert stream["position"] == "LONG" and stream["trade"] is not None

    # Restart: a new engine with the same state file keeps the position.
    engine2 = AlertEngine(cfg, strategy, AlertStateStore(state_path), log)
    assert engine2.state["streams"]["BTCUSDT@4h"]["position"] == "LONG"
    assert engine2.warmup("BTCUSDT@4h", candles[:buy_i + 1]) == min(150, buy_i + 1)
    assert engine2.on_closed_candle("BTCUSDT", "4h", candles[buy_i], candles[buy_i].close_time + 1) == []

    # Feed the candles up to the exit signal. Alert mode ignores stops, so no early close.
    for i in range(buy_i + 1, exit_i):
        engine2.on_closed_candle("BTCUSDT", "4h", candles[i], candles[i].close_time + 1)
    assert engine2.state["streams"]["BTCUSDT@4h"]["position"] == "LONG"
    exit_events = engine2.on_closed_candle("BTCUSDT", "4h", candles[exit_i], candles[exit_i].close_time + 1)
    assert len(exit_events) == 1
    assert exit_events[0]["event"] == "CLOSE" and exit_events[0]["close_reason"] == "SIGNAL"
    assert exit_events[0]["direction"] == "LONG"
    assert engine2.state["streams"]["BTCUSDT@4h"]["position"] == "NONE"


def test_cooldown_blocks_the_telegram_message_but_not_the_state_change(tmp_path):
    candles = candles_4h(7, 900)
    strategy = Rsi50Trend()
    buy1 = _find_signal(candles, strategy, "BUY")
    exit1 = _find_after(candles, strategy, "SELL", buy1 + 1)
    buy2 = _find_after(candles, strategy, "BUY", exit1 + 1)
    cfg = make_cfg(mode="alert", strategy="rsi50_trend", cooldown_seconds=3600)
    log = logging.getLogger("test.alert")
    engine = AlertEngine(cfg, strategy, AlertStateStore(str(tmp_path / "s.json")), log)
    engine.warmup("BTCUSDT@4h", candles[:buy1])

    t0 = candles[buy1].close_time + 1
    e1 = engine.on_closed_candle("BTCUSDT", "4h", candles[buy1], t0)[0]
    assert e1["notify"] is True
    for i in range(buy1 + 1, exit1):
        engine.on_closed_candle("BTCUSDT", "4h", candles[i], candles[i].close_time + 1)
    # Exit arrives 15 minutes later (well inside the 1 hour cooldown).
    t_exit = t0 + 15 * 60 * 1000
    e_exit = engine.on_closed_candle("BTCUSDT", "4h", candles[exit1], t_exit)[0]
    assert e_exit["event"] == "CLOSE" and e_exit["notify"] is False
    # Next buy, one minute later: state changes, message still in cooldown.
    for i in range(exit1 + 1, buy2):
        engine.on_closed_candle("BTCUSDT", "4h", candles[i], t_exit + 60_000)
    e2 = engine.on_closed_candle("BTCUSDT", "4h", candles[buy2], t_exit + 60_000)[0]
    assert e2["event"] == "OPEN" and e2["notify"] is False
    assert engine.state["streams"]["BTCUSDT@4h"]["position"] == "LONG"


def test_paper_mode_stop_loss_updates_the_paper_balance(tmp_path):
    candles = candles_4h(7, 900)
    strategy = Rsi50Trend()
    buy_i = _find_signal(candles, strategy, "BUY")
    cfg = make_cfg(mode="paper", strategy="rsi50_trend")
    log = logging.getLogger("test.alert")
    engine = AlertEngine(cfg, strategy, AlertStateStore(str(tmp_path / "p.json")), log)
    engine.warmup("BTCUSDT@4h", candles[:buy_i])
    events = engine.on_closed_candle("BTCUSDT", "4h", candles[buy_i], candles[buy_i].close_time + 1)
    assert events[0]["event"] == "OPEN"
    trade = events[0]["trade"]
    assert events[0]["notify"] is True
    stream = engine.state["streams"]["BTCUSDT@4h"]
    assert stream["position"] == "LONG"

    entry_candle = candles[buy_i]
    next_t = entry_candle.open_time + FOUR_H
    crash = Candle(
        open_time=next_t, open=trade["entry_price"], high=trade["entry_price"] * 1.001,
        low=trade["stop_price"] - 1.0, close=trade["stop_price"] - 0.5, volume=10.0,
        close_time=next_t + FOUR_H - 1, closed=True,
    )
    out = engine.on_closed_candle("BTCUSDT", "4h", crash, next_t + FOUR_H)
    assert len(out) == 1 and out[0]["event"] == "CLOSE" and out[0]["close_reason"] == "STOP"
    assert out[0]["price"] == pytest.approx(trade["stop_price"])
    assert out[0]["net_pnl"] < 0
    assert out[0]["balance"] == pytest.approx(1000.0 + out[0]["net_pnl"])
    assert stream["position"] == "NONE"
    assert stream["paper_balance"] == pytest.approx(out[0]["balance"])
    assert engine.state["streams"]["BTCUSDT@4h"]["trade"] is None


def test_plan_is_below_2pct_risk_and_exactly_1_to_2():
    candles = candles_4h(11, 200)
    cfg = make_cfg(mode="alert")
    plan = compute_plan(cfg, "BTCUSDT", "LONG", candles[-80:], 100.0, 1000.0)
    assert plan is not None
    assert plan["risk_usdt"] <= 20.0 + 1e-9
    assert plan["risk_pct"] <= 2.0 + 1e-9
    expected = calculate_stop_take(100.0, "LONG", plan["atr"] * 1.5, 0.10)
    assert plan["stop_price"] == expected.stop_price and plan["take_price"] == expected.take_price
    assert plan["risk_reward"] >= 2.0
    assert 1 <= plan["leverage"] <= 5


def test_unknown_strategy_or_missing_trade_in_paper_does_not_break_engine(tmp_path):
    strategy = Rsi50Trend()
    cfg = make_cfg(mode="paper", paper_start_balance=1.0)  # too small for min notional
    log = logging.getLogger("test.alert")
    candles = candles_4h(7, 900)
    buy_i = _find_signal(candles, strategy, "BUY")
    engine = AlertEngine(cfg, strategy, AlertStateStore(str(tmp_path / "small.json")), log)
    engine.warmup("BTCUSDT@4h", candles[:buy_i])
    events = engine.on_closed_candle("BTCUSDT", "4h", candles[buy_i], candles[buy_i].close_time + 1)
    assert events == []
    assert engine.state["streams"]["BTCUSDT@4h"]["position"] == "NONE"


# ---------------------------------------------------------------------------
# Telegram and message text
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class _FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def post(self, url, data=None, timeout=None):
        self.calls.append({"url": url, "data": data, "timeout": timeout})
        if self.error is not None:
            raise self.error
        return self.response


def test_telegram_send_success_and_payload():
    session = _FakeSession(_FakeResponse(200, {"ok": True}))
    client = TelegramClient("123:SECRET", "42", session=session)
    assert client.send("hello") is True
    assert session.calls[0]["data"]["chat_id"] == "42"
    assert session.calls[0]["data"]["text"] == "hello"
    assert "SECRET" in session.calls[0]["url"]  # the token goes to Telegram only


def test_telegram_errors_never_log_the_token(caplog):
    log = logging.getLogger("test.telegram")
    failing = _FakeSession(_FakeResponse(401, {"ok": False, "description": "Unauthorized"}))
    client = TelegramClient("123:SECRET", "42", session=failing)
    with caplog.at_level(logging.WARNING, logger="test.telegram"):
        assert client.send("x", log=log) is False
    assert "SECRET" not in caplog.text

    caplog.clear()
    exc = requests.ConnectionError("POST https://api.telegram.org/bot123:SECRET/sendMessage failed")
    with caplog.at_level(logging.WARNING, logger="test.telegram"):
        assert TelegramClient("123:SECRET", "42", session=_FakeSession(error=exc)).send("x", log=log) is False
    assert "SECRET" not in caplog.text and "***" in caplog.text

    bad_json = _FakeSession(_FakeResponse(200, None))
    bad_json.response.json = lambda: (_ for _ in ()).throw(ValueError("no json"))
    assert TelegramClient("123:SECRET", "42", session=bad_json).send("x", log=log) is False


def test_redact_and_repr_hide_secrets():
    assert redact("url bot123:SECRET/x", "123:SECRET") == "url bot***/x"
    client = TelegramClient("123:SECRET", "42")
    assert "SECRET" not in repr(client) and "42" not in repr(client)


def test_message_text_has_symbol_reason_and_plan_and_no_secret():
    cfg = make_cfg()
    candles = candles_4h(11, 200)
    plan = compute_plan(cfg, "BTCUSDT", "LONG", candles[-80:], 100.0, 1000.0)
    event = {
        "event": "OPEN", "symbol": "BTCUSDT", "timeframe": "4h", "mode": "alert",
        "signal": "BUY", "direction": "LONG", "price": 100.0, "time_ms": BASE_MS,
        "reason": "close 100 > EMA(50) 95 and RSI(14) 41.0 < 45", "trade": plan, "notify": True,
    }
    text = format_signal_message(event, cfg)
    assert "[ALERT] BUY signal: BTCUSDT 4h" in text
    assert "Reason: close 100" in text
    assert "stop" in text and "take" in text and "leverage" in text and "1:2" in text
    assert "not financial advice" in text.lower()
    assert "SECRET" not in text
    assert _time_text(BASE_MS) == "2023-11-14 00:00 UTC"

    close_event = dict(event, event="CLOSE", close_reason="STOP", mode="paper",
                       signal=None, price=plan["stop_price"], net_pnl=-19.5, balance=980.5,
                       reason="Paper stop loss hit.")
    close_text = format_signal_message(close_event, cfg)
    assert "[PAPER] STOP hit" in close_text and "PnL -19.50 USDT" in close_text and "980.50" in close_text

    both = build_alert_strategy("macd_cross_both")
    event2 = dict(event, signal="SELL", direction="SHORT", event="OPEN", reason="MACD crossed below signal")
    assert "SELL signal" in format_signal_message(event2, cfg)
    assert both.allow_short is True


# ---------------------------------------------------------------------------
# Market data: URLs, WebSocket parsing, REST warm-up
# ---------------------------------------------------------------------------


def test_stream_names_and_urls():
    assert stream_name("BTCUSDT", "4h") == "btcusdt@kline_4h"
    assert stream_key("btcusdt", "4h") == "BTCUSDT@4h"
    url = combined_stream_url("wss://fstream.binance.com", ["btcusdt@kline_4h", "ethusdt@kline_1d"])
    assert url == "wss://fstream.binance.com/stream?streams=btcusdt@kline_4h/ethusdt@kline_1d"
    assert combined_stream_url("wss://fstream.binance.com/stream", ["a@kline_1h"]) == (
        "wss://fstream.binance.com/stream?streams=a@kline_1h"
    )


def _kline_msg(closed=True):
    return json.dumps({
        "stream": "btcusdt@kline_4h",
        "data": {
            "e": "kline", "s": "BTCUSDT",
            "k": {"t": BASE_MS, "o": "100.0", "h": "101.0", "l": "99.0", "c": "100.5",
                  "v": "12.5", "x": closed, "i": "4h", "T": BASE_MS + FOUR_H - 1},
        },
    })


def test_parse_kline_message_handles_closed_open_and_garbage():
    parsed = parse_kline_message(_kline_msg(closed=True))
    assert parsed["key"] == "BTCUSDT@4h" and parsed["symbol"] == "BTCUSDT" and parsed["timeframe"] == "4h"
    candle = parsed["candle"]
    assert candle.closed is True and candle.close == 100.5 and candle.open_time == BASE_MS
    assert parse_kline_message(_kline_msg(closed=False))["candle"].closed is False
    assert parse_kline_message(json.dumps({"e": "aggTrade"})) is None
    assert parse_kline_message("not json") is None
    assert parse_kline_message(None) is None
    assert parse_kline_message(json.dumps({"e": "kline", "s": "BTCUSDT", "k": {"t": "bad"}})) is None


def test_fetch_closed_klines_filters_open_candles_and_sorts():
    now_ms = BASE_MS + 3 * FOUR_H
    rows = [
        [BASE_MS + FOUR_H, "2", "3", "1", "2.5", "5", BASE_MS + 2 * FOUR_H - 1],
        [BASE_MS, "1", "2", "0.5", "1.5", "4", BASE_MS + FOUR_H - 1],
        [BASE_MS + 2 * FOUR_H, "2.5", "4", "2", "3", "6", now_ms + FOUR_H - 1],  # still open
    ]

    class Session:
        def get(self, url, params=None, timeout=None):
            assert url.endswith("/fapi/v1/klines") and params["symbol"] == "BTCUSDT"
            return _FakeResponse(200, rows)

    candles = fetch_closed_klines("https://rest.invalid", "btcusdt", "4h", limit=10, session=Session(), now_ms=now_ms)
    assert [c.open_time for c in candles] == [BASE_MS, BASE_MS + FOUR_H]
    assert all(c.closed for c in candles)

    class BadSession:
        def get(self, url, params=None, timeout=None):
            return _FakeResponse(451, {})

    with pytest.raises(RuntimeError):
        fetch_closed_klines("https://rest.invalid", "BTCUSDT", "4h", session=BadSession(), now_ms=now_ms)


# ---------------------------------------------------------------------------
# WebSocket loop: reconnect with backoff
# ---------------------------------------------------------------------------


class _WSRaises:
    def recv(self):
        raise ConnectionError("closed by server")

    def close(self):
        pass


class _WSOneMessage:
    def __init__(self, message, after=None):
        self.message = message
        self.after = after
        self.sent = False

    def recv(self):
        if not self.sent:
            self.sent = True
            return self.message
        raise ConnectionError("again")

    def close(self):
        pass


class _FakeEngine:
    def __init__(self):
        self.calls = []

    def on_closed_candle(self, symbol, timeframe, candle, now_ms):
        self.calls.append((symbol, timeframe, candle))
        return [{
            "event": "OPEN", "symbol": symbol, "timeframe": timeframe, "mode": "alert",
            "signal": "BUY", "direction": "LONG", "price": candle.close, "time_ms": candle.open_time,
            "reason": "test", "trade": {}, "notify": True,
        }]

    def reconcile(self):
        return []


def test_websocket_loop_reconnects_with_backoff_and_sends_one_alert():
    from alert_bot.bot import run_loop

    cfg = make_cfg(symbols=("BTCUSDT",), timeframes=("4h",), mode="alert")
    engine = _FakeEngine()
    sent = []
    sleeps = []
    stop = SimpleNamespace(flag=False)

    class Stop:
        def is_set(self):
            return stop.flag

    class Telegram:
        def send(self, text, log=None):
            sent.append(text)
            stop.flag = True  # stop after the first alert
            return True

    sockets = [(_WSRaises(),), (_WSOneMessage(_kline_msg()),)]
    index = {"n": 0}

    def connect(url, timeout=None):
        item = sockets[index["n"]][0]
        index["n"] += 1
        return item

    run_loop(cfg, engine, Telegram(), logging.getLogger("test.bot"), connect=connect,
             stop_event=Stop(), sleep=lambda s: sleeps.append(s), now_ms=lambda: BASE_MS + FOUR_H)
    assert sleeps == [1]
    assert len(sent) == 1 and "[ALERT] BUY signal: BTCUSDT 4h" in sent[0]
    assert len(engine.calls) == 1 and engine.calls[0][0] == "BTCUSDT"


def test_websocket_loop_ignores_open_candles():
    from alert_bot.bot import run_loop

    cfg = make_cfg(symbols=("BTCUSDT",), timeframes=("4h",), mode="alert")
    engine = _FakeEngine()
    sleeps = []
    state = {"calls": 0}

    class Stop:
        def is_set(self):
            return state["calls"] >= 1

    def connect(url, timeout=None):
        state["calls"] += 1
        return _WSOneMessage(_kline_msg(closed=False))

    run_loop(cfg, engine, SimpleNamespace(send=lambda *a, **k: True), logging.getLogger("test.bot"),
             connect=connect, stop_event=Stop(), sleep=lambda s: sleeps.append(s))
    assert engine.calls == [] and sleeps == [] and state["calls"] == 1


# ---------------------------------------------------------------------------
# Trade mode adapter with a fake exchange client
# ---------------------------------------------------------------------------


BTC_RULES = SymbolRules(
    symbol="BTCUSDT", status="TRADING", tick_size=0.10, step_size=0.001,
    min_qty=0.001, max_qty=1000.0, min_notional=100.0,
)


class FakeBinance:
    def __init__(self, fail_stop=False):
        self.position = 0.0
        self.leverage = None
        self.margin_set = False
        self.market_orders = []
        self.open_orders_list = []
        self.cancelled = 0
        self.closed_orders = []
        self.fail_stop = fail_stop
        self._next_id = 100

    def symbol_rules(self, symbol):
        return BTC_RULES

    def account(self):
        return {"totalMarginBalance": "1000.0", "availableBalance": "1000.0"}

    def mark_price(self, symbol):
        return 60000.0

    def position_amt(self, symbol):
        return self.position

    def set_margin_type_isolated(self, symbol):
        self.margin_set = True

    def set_leverage(self, symbol, leverage):
        self.leverage = leverage
        return {}

    def place_market_order(self, symbol, side, quantity, new_client_order_id):
        qty = float(quantity)
        self.market_orders.append((side, qty, new_client_order_id))
        self.position += qty if side == "BUY" else -qty
        self._next_id += 1
        return {"orderId": self._next_id, "executedQty": quantity, "avgPrice": "60000.0", "status": "FILLED"}

    def place_stop_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        if self.fail_stop:
            raise BinanceAPIError("stop rejected", code=-2021, status=400)
        self._next_id += 1
        self.open_orders_list.append({"type": "STOP_MARKET", "closePosition": "true",
                                      "side": side, "stopPrice": stop_price, "orderId": self._next_id})
        return {"orderId": self._next_id}

    def place_take_profit_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        self._next_id += 1
        self.open_orders_list.append({"type": "TAKE_PROFIT_MARKET", "closePosition": "true",
                                      "side": side, "stopPrice": stop_price, "orderId": self._next_id})
        return {"orderId": self._next_id}

    def open_orders(self, symbol):
        return list(self.open_orders_list)

    def open_algo_orders(self, symbol):
        return []

    def cancel_all_orders(self, symbol):
        self.cancelled += 1
        self.open_orders_list = []

    def close_position_market(self, symbol, side, quantity, new_client_order_id):
        qty = float(quantity)
        self.closed_orders.append((side, qty))
        self.position += qty if side == "BUY" else -qty
        self._next_id += 1
        return {"orderId": self._next_id, "status": "FILLED"}


def _trader_cfg():
    return make_cfg(mode="trade", symbols=("BTCUSDT",), timeframes=("4h",))


def test_trade_mode_opens_with_stop_and_take_on_the_exchange_and_closes():
    fake = FakeBinance()
    log = logging.getLogger("test.trader")
    trader = AlertTrader(_trader_cfg(), fake, log)
    history = candles_4h(3, 80)
    plan = trader.open_position("BTCUSDT", "LONG", history)
    assert plan is not None
    assert fake.margin_set and 1 <= fake.leverage <= 5
    assert fake.position > 0 and fake.market_orders[0][0] == "BUY"
    assert plan["stop_price"] < plan["entry_price"] < plan["take_price"]
    assert plan["take_price"] - plan["entry_price"] >= 2 * (plan["entry_price"] - plan["stop_price"]) - 0.2
    assert plan["risk_pct"] <= 2.0 + 1e-6 and plan["risk_usdt"] <= 20.0 + 1e-6
    types = {o["type"]: o for o in fake.open_orders_list}
    assert set(types) == {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
    assert types["STOP_MARKET"]["closePosition"] == "true" and types["STOP_MARKET"]["side"] == "SELL"
    assert float(types["STOP_MARKET"]["stopPrice"]) == pytest.approx(plan["stop_price"])
    assert float(types["TAKE_PROFIT_MARKET"]["stopPrice"]) == pytest.approx(plan["take_price"])

    # Already open: a second entry is skipped.
    assert trader.open_position("BTCUSDT", "LONG", history) is None

    assert trader.close_position("BTCUSDT", "LONG", plan["qty"]) is True
    assert fake.cancelled >= 1 and fake.position == pytest.approx(0.0)
    assert fake.closed_orders[-1][0] == "SELL"


def test_trade_mode_closes_immediately_when_stop_order_is_rejected():
    fake = FakeBinance(fail_stop=True)
    trader = AlertTrader(_trader_cfg(), fake, logging.getLogger("test.trader"))
    plan = trader.open_position("BTCUSDT", "LONG", candles_4h(3, 80))
    assert plan is None
    assert fake.closed_orders, "position must be closed when protection cannot be placed"
    assert fake.position == pytest.approx(0.0)
    assert fake.open_orders_list == []


def test_trade_mode_reconcile_replaces_missing_stop_and_detects_exchange_close():
    fake = FakeBinance()
    trader = AlertTrader(_trader_cfg(), fake, logging.getLogger("test.trader"))
    plan = trader.open_position("BTCUSDT", "LONG", candles_4h(3, 80))
    stream = {"position": "LONG", "trade": plan}
    # Remove the stop order by hand: the watchdog re-places it.
    fake.open_orders_list = [o for o in fake.open_orders_list if o["type"] != "STOP_MARKET"]
    assert trader.reconcile("BTCUSDT@4h", stream) == []
    assert any(o["type"] == "STOP_MARKET" for o in fake.open_orders_list)

    # Stop loss hit on the exchange: position becomes zero.
    fake.position = 0.0
    events = trader.reconcile("BTCUSDT@4h", stream)
    assert len(events) == 1 and events[0]["event"] == "CLOSE" and events[0]["close_reason"] == "EXCHANGE"
    assert stream["position"] == "NONE" and stream["trade"] is None


def test_trade_mode_reconcile_emergency_closes_when_protection_cannot_be_replaced():
    fake = FakeBinance()
    trader = AlertTrader(_trader_cfg(), fake, logging.getLogger("test.trader"))
    plan = trader.open_position("BTCUSDT", "LONG", candles_4h(3, 80))
    stream = {"position": "LONG", "trade": plan}
    fake.open_orders_list = []
    fake.fail_stop = True
    events = trader.reconcile("BTCUSDT@4h", stream)
    assert len(events) == 1 and events[0]["close_reason"] == "EMERGENCY"
    assert fake.position == pytest.approx(0.0)
    assert stream["position"] == "NONE"


# ---------------------------------------------------------------------------
# Rule backtest
# ---------------------------------------------------------------------------


def test_simulate_rule_keeps_risk_rules_and_original_rule_trades_nothing():
    from test_strategies import make_cfg as make_bt_cfg

    candles = random_walk_candles(7, n=900, step_seconds=14_400)
    rules = SymbolRules(symbol="TESTUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
                        min_qty=0.001, max_qty=500.0, min_notional=5.0)
    bt_cfg = make_bt_cfg(timeframe="4h")
    strategy = Rsi50Trend()
    result = simulate_rule(candles, bt_cfg, "TESTUSDT", rules, strategy, start_balance=1000.0)
    assert len(result.trades) > 0
    assert guard_failures(result.trades) == []
    for trade in result.trades:
        assert trade.risk_at_stop <= trade.balance_before * 0.02 + 1e-7
        assert trade.reward_distance >= 2.0 * trade.stop_distance - 1e-9
        assert trade.risk_reward >= 2.0 - 1e-9
    assert result.settings["strategy"] == "rsi50_trend"

    original = simulate_rule(candles, bt_cfg, "TESTUSDT", rules, OriginalRsiMacdEma(), start_balance=1000.0)
    assert original.trades == [] and original.signals == 0
    assert original.settings["raw_signal_counts"]["BUY"] == 0
    assert original.end_balance == pytest.approx(1000.0)
