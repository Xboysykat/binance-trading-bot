"""Run the alert bot: REST warm-up, WebSocket klines, Telegram messages.

    python -m alert_bot                 # same as: python -m alert_bot.bot
    python -m alert_bot --check         # read settings and warm-up only, then exit
    python -m alert_bot --mode paper    # override ALERT_MODE for this run

The bot needs a machine that stays on (your computer kept awake, a Raspberry
Pi or a VPS). If it stops, no alerts are sent; exchange-side stop/take orders
of an open trade-mode position stay on Binance.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from typing import Callable, List, Optional

from dotenv import load_dotenv

from futures_bot.config import ConfigError
from futures_bot.exchange import BinanceFuturesClient
from futures_bot.logging_setup import setup_logging

from .config import load_alert_config
from .engine import AlertEngine, format_signal_message
from .market import (
    combined_stream_url,
    fetch_closed_klines,
    parse_kline_message,
    stream_key,
    stream_name,
)
from .signals import build_alert_strategy
from .state import AlertStateStore
from .telegram import TelegramClient

BACKOFF_MAX_SECONDS = 60
RECONCILE_EVERY_SECONDS = 20


def _now_ms() -> int:
    return int(time.time() * 1000)


def _log_event(log: logging.Logger, event: dict) -> None:
    if event["event"] == "OPEN":
        trade = event.get("trade") or {}
        log.info(
            "[%s] %s %s %s at %.4f | reason: %s | plan: entry %.4f stop %.4f take %.4f qty %.6g "
            "leverage %sx risk %.2f USDT (%.2f%%) | Telegram: %s",
            event["mode"].upper(), event["signal"], event["symbol"], event["timeframe"], event["price"],
            event.get("reason", ""), trade.get("entry_price", 0.0), trade.get("stop_price", 0.0),
            trade.get("take_price", 0.0), trade.get("qty", 0.0), trade.get("leverage", 1),
            trade.get("risk_usdt", 0.0), trade.get("risk_pct", 0.0),
            "sent" if event.get("notify") else "skipped (cooldown)",
        )
    else:
        extra = ""
        if "net_pnl" in event:
            extra = f" | PnL {event['net_pnl']:+.2f} USDT, balance {event['balance']:.2f}"
        log.info(
            "[%s] CLOSE %s %s %s (%s) at %.4f%s | Telegram: %s",
            event["mode"].upper(), event["symbol"], event["timeframe"], event["direction"],
            event.get("close_reason", "CLOSE"), event["price"], extra,
            "sent" if event.get("notify") else "skipped (cooldown)",
        )


def handle_events(events: List[dict], telegram, log: logging.Logger, cfg, send: bool = True) -> None:
    for event in events:
        _log_event(log, event)
        if send and event.get("notify"):
            telegram.send(format_signal_message(event, cfg), log=log)


def warm_up(cfg, engine: AlertEngine, log: logging.Logger) -> None:
    """Load closed candles over REST so indicators work on the first live candle."""
    strategy = engine.strategy
    for symbol in cfg.symbols:
        for timeframe in cfg.timeframes:
            key = stream_key(symbol, timeframe)
            try:
                candles = fetch_closed_klines(
                    cfg.rest_url, symbol, timeframe, limit=strategy.candles_needed() + 20
                )
            except RuntimeError as exc:
                log.warning("Warm-up failed for %s: %s", key, exc)
                continue
            count = engine.warmup(key, candles)
            log.info("[%s] Warm-up: %d closed candles loaded from REST.", key, count)
    engine.save()


def _make_telegram(cfg) -> TelegramClient:
    return TelegramClient(cfg.telegram_token, cfg.telegram_chat_id)


def _make_trader(cfg, log: logging.Logger):
    from .trader import AlertTrader

    client = BinanceFuturesClient(cfg.binance_api_key, cfg.binance_api_secret, cfg.base_url)
    client.ping()
    client.sync_time()
    if client.dual_side_position():
        raise ConfigError(
            "The futures account is in Hedge mode. Switch it to One-way mode before trade mode."
        )
    return AlertTrader(cfg, client, log)


def _log_settings(cfg, strategy, log: logging.Logger) -> None:
    # Never print tokens, chat id or API keys here.
    log.info(
        "Alert bot settings: mode=%s | strategy=%s (%s) | symbols=%s | timeframes=%s | "
        "cooldown=%ss | risk/trade=%.2f%% | max leverage=%dx | stop=%.1fx ATR(%d) | fee=%g | "
        "rest=%s | state=%s | telegram_chat_id=*** | telegram_token=***",
        cfg.mode, strategy.name, strategy.description, ",".join(cfg.symbols), ",".join(cfg.timeframes),
        cfg.cooldown_seconds, cfg.risk_per_trade_pct, cfg.max_leverage, cfg.stop_atr_multiplier,
        cfg.atr_period, cfg.fee_rate, cfg.rest_url, cfg.state_file,
    )
    if cfg.live:
        log.warning(
            "LIVE TRADE MODE: REAL MONEY. No tested rule was shown to be profitable. "
            "Stop now if you did not mean this (Ctrl+C)."
        )
    elif cfg.mode == "trade":
        log.warning("TRADE MODE on testnet: paper funds, real testnet orders.")
    elif cfg.mode == "paper":
        log.info("PAPER MODE: simulated trades, no real orders, no API keys needed.")
    else:
        log.info("ALERT MODE: Telegram messages only. No orders are placed.")


def run_loop(
    cfg,
    engine: AlertEngine,
    telegram,
    log: logging.Logger,
    connect: Optional[Callable] = None,
    stop_event=None,
    sleep=time.sleep,
    now_ms: Optional[Callable[[], int]] = None,
) -> None:
    """WebSocket loop with reconnect and exponential backoff (1s .. 60s)."""
    if connect is None:
        import websocket

        connect = websocket.create_connection
    clock = now_ms or _now_ms
    streams = [stream_name(s, tf) for s in cfg.symbols for tf in cfg.timeframes]
    url = combined_stream_url(cfg.ws_url, streams)
    backoff = 1
    while stop_event is None or not stop_event.is_set():
        ws = None
        try:
            log.info("Connecting to WebSocket (%d streams)...", len(streams))
            ws = connect(url, timeout=30)
            log.info("WebSocket connected.")
            backoff = 1
            last_reconcile = 0.0
            while stop_event is None or not stop_event.is_set():
                raw = ws.recv()
                if raw is None or raw == "":
                    raise ConnectionError("empty WebSocket message")
                parsed = parse_kline_message(raw)
                if parsed is not None and parsed["candle"].closed:
                    events = engine.on_closed_candle(
                        parsed["symbol"], parsed["timeframe"], parsed["candle"], clock()
                    )
                    handle_events(events, telegram, log, cfg)
                if cfg.mode == "trade" and time.monotonic() - last_reconcile >= RECONCILE_EVERY_SECONDS:
                    last_reconcile = time.monotonic()
                    handle_events(engine.reconcile(), telegram, log, cfg)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            log.warning(
                "WebSocket problem: %s: %s. Reconnecting in %ss...",
                type(exc).__name__, str(exc)[:200], backoff,
            )
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
        if stop_event is not None and stop_event.is_set():
            break
        sleep(backoff)
        backoff = min(BACKOFF_MAX_SECONDS, backoff * 2)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Telegram alert bot for Binance USDⓈ-M futures klines.")
    parser.add_argument("--check", action="store_true", help="load settings, warm-up and exit (no WebSocket, no alerts)")
    parser.add_argument("--mode", choices=("alert", "paper", "trade"), default=None, help="override ALERT_MODE")
    args = parser.parse_args(argv)

    load_dotenv()
    try:
        cfg = load_alert_config(env=dict(os.environ), require_telegram=not args.check,
                                overrides={"ALERT_MODE": args.mode} if args.mode else None)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    log = setup_logging(cfg.log_dir)
    strategy = build_alert_strategy(cfg.strategy)
    log.info("=" * 72)
    _log_settings(cfg, strategy, log)

    store = AlertStateStore(cfg.state_file)
    telegram = _make_telegram(cfg)
    trader = None
    if cfg.mode == "trade":
        try:
            trader = _make_trader(cfg, log)
        except Exception as exc:
            print(f"Trade mode could not start: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2

    engine = AlertEngine(cfg, strategy, store, log, trader=trader)
    warm_up(cfg, engine, log)

    if args.check:
        log.info("--check done: settings are valid (no WebSocket, no alerts). %d stream(s):", len(cfg.stream_keys()))
        for key in cfg.stream_keys():
            stream = engine.state["streams"].get(key, {})
            count = len(engine.histories.get(key, []))
            log.info("  %s: %d warm-up candles, position %s", key, count, stream.get("position", "NONE"))
        return 0

    if not cfg.telegram_token or not cfg.telegram_chat_id:
        print("Configuration error: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required to run.", file=sys.stderr)
        return 2
    telegram.send(
        f"Alert bot started. Mode: {cfg.mode}. Strategy: {cfg.strategy}. "
        f"Pairs: {', '.join(cfg.symbols)}. Timeframes: {', '.join(cfg.timeframes)}.",
        log=log,
    )

    stop_event = None
    try:
        import threading

        stop_event = threading.Event()

        def _stop(*_args):
            log.info("Stop signal received. Shutting down...")
            stop_event.set()

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
    except (ValueError, ImportError):  # not the main thread (for example in tests)
        stop_event = None

    try:
        run_loop(cfg, engine, telegram, log, stop_event=stop_event)
    except KeyboardInterrupt:
        log.info("Stopped by user (Ctrl+C).")
    finally:
        engine.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
