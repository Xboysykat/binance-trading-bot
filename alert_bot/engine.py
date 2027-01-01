"""Signal state machine for the alert bot (no network here, easy to test).

One stream = one (symbol, timeframe), for example BTCUSDT@4h. Each stream keeps
its last 150 closed candles, a position state (NONE / LONG / SHORT), the open
trade record and the last Telegram alert time. Modes:

  alert (default)  Telegram message only. The message includes the reason and a
                   suggested 1:2 plan for a 1000 USDT reference balance.
  paper            Same, plus a simulated position with the real risk engine:
                   2% risk cap, 1:2 stop/take, volatility leverage (max 5x),
                   fees 0.05% per side. Stop/take are checked on each closed
                   candle; an opposite signal closes at the candle close.
  trade            Sends real/testnet orders through alert_bot.trader (same risk
                   engine, exchange-side stop and take). Testnet is the default.

Telegram messages follow ALERT_COOLDOWN_SECONDS (default 3600 = 1 hour) per
stream, like the user's original script. A blocked message does not block the
state change or a trade; it is only not sent.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

from futures_bot.backtest import _check_exit
from futures_bot.backtest_data import default_rules
from futures_bot.indicators import Candle, market_volatility
from futures_bot.risk import calculate_position_size, calculate_stop_take, select_leverage

from .backtest import entry_direction, is_exit_signal
from .market import stream_key
from .signals import AlertStrategy
from .state import AlertStateStore, ensure_stream

MODE_LABELS = {"alert": "ALERT", "paper": "PAPER", "trade": "TRADE"}


def _time_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _px(value: float) -> str:
    text = f"{value:,.4f}".rstrip("0").rstrip(".")
    return text


def compute_plan(
    cfg, symbol: str, direction: str, history: Sequence[Candle], reference_price: float, balance: float
) -> Optional[dict]:
    """Suggested trade plan with the unchanged risk engine (1:2, 2% cap, vol leverage)."""
    rules = default_rules(symbol)
    try:
        vol = market_volatility(history, cfg.atr_period)
    except ValueError:
        return None
    lev = select_leverage(vol.atr_pct, vol.swing_pct, cfg.max_leverage)
    try:
        st = calculate_stop_take(reference_price, direction, vol.atr * cfg.stop_atr_multiplier, rules.tick_size)
    except ValueError:
        return None
    sizing = calculate_position_size(
        balance=balance,
        risk_pct=cfg.risk_per_trade_pct,
        entry_price=st.entry_price,
        stop_price=st.stop_price,
        leverage=lev.leverage,
        fee_rate=cfg.fee_rate,
        min_qty=rules.min_qty,
        qty_step=rules.step_size,
        available_balance=balance,
        max_qty=rules.max_qty or None,
    )
    if sizing.quantity <= 0 or sizing.quantity * st.entry_price < rules.min_notional:
        return None
    return {
        "direction": direction,
        "entry_price": st.entry_price,
        "stop_price": st.stop_price,
        "take_price": st.take_price,
        "stop_distance": st.stop_distance,
        "reward_distance": st.reward_distance,
        "risk_reward": st.risk_reward,
        "qty": sizing.quantity,
        "notional": sizing.notional,
        "leverage": lev.leverage,
        "risk_usdt": sizing.risk_at_stop,
        "risk_pct": sizing.risk_pct_actual,
        "atr": vol.atr,
        "atr_pct": vol.atr_pct,
        "swing_pct": vol.swing_pct,
        "balance": balance,
    }


def _trade_result(trade: dict, direction: str, exit_price: float, fee_rate: float) -> tuple:
    """Return (gross, fees, net) for closing a trade at exit_price."""
    entry = float(trade["entry_price"])
    qty = float(trade["qty"])
    gross = (exit_price - entry) * qty if direction == "LONG" else (entry - exit_price) * qty
    fees = fee_rate * qty * (entry + exit_price)
    return gross, fees, gross - fees


class AlertEngine:
    def __init__(
        self,
        cfg,
        strategy: AlertStrategy,
        store: AlertStateStore,
        log: logging.Logger,
        trader=None,
    ):
        self.cfg = cfg
        self.strategy = strategy
        self.store = store
        self.log = log
        self.trader = trader
        self.state = store.load()
        self.histories: Dict[str, List[Candle]] = {}
        for key in cfg.stream_keys():
            ensure_stream(self.state, key, cfg.paper_start_balance)
        self._dirty = False

    # ------------------------------------------------------------------ state helpers

    def _stream(self, key: str) -> dict:
        return ensure_stream(self.state, key, self.cfg.paper_start_balance)

    def save(self) -> None:
        self.store.save(self.state)
        self._dirty = False

    def _maybe_notify(self, stream: dict, event: dict, now_ms: int) -> None:
        cooldown_ms = int(self.cfg.cooldown_seconds) * 1000
        if now_ms - int(stream.get("last_alert_ms", 0) or 0) >= cooldown_ms:
            event["notify"] = True
            stream["last_alert_ms"] = int(now_ms)
        else:
            event["notify"] = False

    # ------------------------------------------------------------------ warm-up

    def warmup(self, key: str, candles: Sequence[Candle]) -> int:
        """Fill the history from REST. No alerts and no state changes are made here."""
        closed = [c for c in candles if c.closed]
        history = list(closed[-self.strategy.candles_needed():])
        self.histories[key] = history
        if history:
            stream = self._stream(key)
            last = history[-1].open_time
            if last > int(stream.get("last_candle_open_time", 0) or 0):
                stream["last_candle_open_time"] = last
            self._dirty = True
        return len(history)

    # ------------------------------------------------------------------ candles

    def on_closed_candle(
        self, symbol: str, timeframe: str, candle: Candle, now_ms: int
    ) -> List[dict]:
        """Process one CLOSED candle. Returns the events to log / send to Telegram."""
        if not candle.closed:
            return []
        symbol = symbol.upper()
        timeframe = timeframe.lower()
        key = stream_key(symbol, timeframe)
        stream = self._stream(key)
        history = self.histories.setdefault(key, [])
        if candle.open_time <= int(stream.get("last_candle_open_time", 0) or 0):
            return []  # already processed (REST warm-up or a repeated message)
        if history and candle.open_time <= history[-1].open_time:
            return []
        history.append(candle)
        max_len = self.strategy.candles_needed()
        if len(history) > max_len:
            del history[:-max_len]

        events: List[dict] = []
        position = stream.get("position", "NONE")
        mode = self.cfg.mode

        # Trade mode: check if an exchange-side stop/take closed the position.
        if mode == "trade" and position != "NONE" and self.trader is not None:
            try:
                still_open = self.trader.has_position(symbol)
            except Exception as exc:  # network problem: keep state and try next candle
                self.log.warning("[%s] Could not read position (%s). Keeping state.", key, type(exc).__name__)
                still_open = True
            if not still_open:
                trade = stream.get("trade") or {}
                stream["position"] = "NONE"
                stream["trade"] = None
                event = {
                    "event": "CLOSE", "close_reason": "EXCHANGE", "symbol": symbol,
                    "timeframe": timeframe, "key": key, "direction": position,
                    "price": candle.close, "time_ms": candle.open_time, "mode": mode,
                    "reason": "Position closed on the exchange (stop loss or take profit hit).",
                    "trade": trade, "notify": True, "signal": None,
                }
                stream["last_alert_ms"] = int(now_ms)
                events.append(event)
                position = "NONE"

        # Paper mode: check stop / take on this candle first.
        if mode == "paper" and position != "NONE":
            trade = stream.get("trade")
            if trade:
                hit = _check_exit(trade, candle)
                if hit is not None:
                    exit_price, reason_text = hit
                    _, _, net = _trade_result(trade, position, exit_price, self.cfg.fee_rate)
                    balance = float(stream.get("paper_balance", self.cfg.paper_start_balance)) + net
                    stream["paper_balance"] = balance
                    event = {
                        "event": "CLOSE", "close_reason": reason_text, "symbol": symbol,
                        "timeframe": timeframe, "key": key, "direction": position,
                        "price": exit_price, "time_ms": candle.open_time, "mode": mode,
                        "reason": (
                            "Paper stop loss hit." if reason_text == "STOP" else "Paper take profit hit."
                        ),
                        "trade": trade, "net_pnl": net, "balance": balance, "signal": None,
                    }
                    self._maybe_notify(stream, event, now_ms)
                    events.append(event)
                    stream["position"] = "NONE"
                    stream["trade"] = None
                    stream["last_candle_open_time"] = candle.open_time
                    self._dirty = True
                    self.save()
                    return events

        stream["last_candle_open_time"] = candle.open_time
        self._dirty = True

        if len(history) < self.strategy.min_candles():
            self.save()
            return events

        signal = self.strategy.evaluate(history)
        if signal is not None:
            stream["last_signal"] = signal
        if signal is None:
            self.save()
            return events

        if position == "NONE":
            direction = entry_direction(self.strategy, signal)
            if direction is not None:
                events.extend(self._open(key, stream, symbol, timeframe, direction, signal, history, candle, now_ms))
        elif is_exit_signal(self.strategy, position, signal):
            events.extend(self._close(key, stream, symbol, timeframe, position, signal, history, candle, now_ms))
        self.save()
        return events

    # ------------------------------------------------------------------ open / close

    def _open(
        self, key: str, stream: dict, symbol: str, timeframe: str, direction: str,
        signal: str, history: Sequence[Candle], candle: Candle, now_ms: int,
    ) -> List[dict]:
        mode = self.cfg.mode
        if mode == "trade":
            if self.trader is None:
                return []
            try:
                plan = self.trader.open_position(symbol, direction, history)
            except Exception as exc:
                self.log.error("[%s] Trade open failed: %s: %s", key, type(exc).__name__, exc)
                return []
            if plan is None:
                self.log.info("[%s] %s signal, but the trade was skipped (see reason above).", key, signal)
                return []
        else:
            balance = (
                float(stream.get("paper_balance", self.cfg.paper_start_balance))
                if mode == "paper" else float(self.cfg.paper_start_balance)
            )
            plan = compute_plan(self.cfg, symbol, direction, history, candle.close, balance)
            if plan is None:
                self.log.info("[%s] %s signal, but the size is below the exchange minimum. Skipped.", key, signal)
                return []

        trade = dict(plan)
        trade["opened_ms"] = int(now_ms)
        trade["signal_time_ms"] = int(candle.open_time)
        stream["position"] = direction
        stream["trade"] = trade
        event = {
            "event": "OPEN", "symbol": symbol, "timeframe": timeframe, "key": key,
            "direction": direction, "signal": signal, "price": candle.close,
            "time_ms": candle.open_time, "mode": mode,
            "reason": self.strategy.reason_text(signal, history),
            "trade": trade, "notify": True,
        }
        self._maybe_notify(stream, event, now_ms)
        return [event]

    def _close(
        self, key: str, stream: dict, symbol: str, timeframe: str, position: str,
        signal: str, history: Sequence[Candle], candle: Candle, now_ms: int,
    ) -> List[dict]:
        mode = self.cfg.mode
        trade = stream.get("trade") or {}
        event = {
            "event": "CLOSE", "close_reason": "SIGNAL", "symbol": symbol, "timeframe": timeframe,
            "key": key, "direction": position, "signal": signal, "price": candle.close,
            "time_ms": candle.open_time, "mode": mode,
            "reason": self.strategy.reason_text(signal, history), "trade": trade, "notify": True,
        }
        if mode == "trade":
            if self.trader is None:
                return []
            try:
                closed = self.trader.close_position(symbol, position, float(trade.get("qty", 0) or 0))
            except Exception as exc:
                self.log.error("[%s] Trade close failed: %s: %s", key, type(exc).__name__, exc)
                return []
            if not closed:
                self.log.error("[%s] Could not close the position on the exchange. State kept.", key)
                return []
        elif mode == "paper":
            _, _, net = _trade_result(trade, position, candle.close, self.cfg.fee_rate)
            balance = float(stream.get("paper_balance", self.cfg.paper_start_balance)) + net
            stream["paper_balance"] = balance
            event["net_pnl"] = net
            event["balance"] = balance
        stream["position"] = "NONE"
        stream["trade"] = None
        self._maybe_notify(stream, event, now_ms)
        return [event]

    # ------------------------------------------------------------------ trade watchdog

    def reconcile(self) -> List[dict]:
        """Trade mode: check open positions for exchange-side closes / missing protection."""
        if self.cfg.mode != "trade" or self.trader is None:
            return []
        events: List[dict] = []
        changed = False
        for key, stream in self.state.get("streams", {}).items():
            position = stream.get("position", "NONE")
            if position == "NONE":
                continue
            symbol = key.split("@")[0]
            try:
                events.extend(self.trader.reconcile(key, stream))
                changed = True
            except Exception as exc:
                self.log.warning("[%s] Watchdog check failed: %s", key, type(exc).__name__)
        if changed:
            self.save()
        return events


def format_signal_message(event: dict, cfg) -> str:
    """Build the Telegram text for an event (no secrets are included)."""
    mode_label = MODE_LABELS.get(event.get("mode", "alert"), "ALERT")
    symbol = event["symbol"]
    timeframe = event["timeframe"]
    signal = event.get("signal")
    if event["event"] == "OPEN":
        head = f"[{mode_label}] {signal} signal: {symbol} {timeframe}"
    elif event.get("close_reason") == "SIGNAL":
        head = f"[{mode_label}] {signal} signal - close {event['direction']}: {symbol} {timeframe}"
    elif event.get("close_reason") == "EXCHANGE":
        head = f"[{mode_label}] Position closed on the exchange: {symbol} {timeframe}"
    else:
        head = f"[{mode_label}] {event.get('close_reason', 'CLOSE')} hit - close {event['direction']}: {symbol} {timeframe}"

    lines = [
        head,
        f"Signal candle closed at {_px(event['price'])} ({_time_text(event['time_ms'])})",
        f"Reason: {event.get('reason', 'n/a')}",
    ]
    trade = event.get("trade") or {}
    if event["event"] == "OPEN" and trade:
        entry = trade.get("entry_price", 0.0)
        stop = trade.get("stop_price", 0.0)
        take = trade.get("take_price", 0.0)
        stop_pct = (stop - entry) / entry * 100.0 if entry else 0.0
        take_pct = (take - entry) / entry * 100.0 if entry else 0.0
        if event.get("mode") == "alert":
            lines.append(
                f"Suggested plan (if traded, {trade.get('balance', cfg.paper_start_balance):.2f} USDT, "
                f"{cfg.risk_per_trade_pct:g}% risk): entry ~{_px(entry)}, stop {_px(stop)} ({stop_pct:+.2f}%), "
                f"take {_px(take)} ({take_pct:+.2f}%), size {trade.get('qty', 0):.6g}, "
                f"leverage {trade.get('leverage', 1)}x, risk {trade.get('risk_usdt', 0):.2f} USDT "
                f"({trade.get('risk_pct', 0):.2f}% of balance), reward:risk 1:{trade.get('risk_reward', 2.0):.2f}"
            )
        elif event.get("mode") == "paper":
            lines.append(
                f"Paper trade opened: entry {_px(entry)}, stop {_px(stop)} ({stop_pct:+.2f}%), "
                f"take {_px(take)} ({take_pct:+.2f}%), size {trade.get('qty', 0):.6g}, "
                f"leverage {trade.get('leverage', 1)}x, risk {trade.get('risk_usdt', 0):.2f} USDT "
                f"({trade.get('risk_pct', 0):.2f}%), reward:risk 1:{trade.get('risk_reward', 2.0):.2f}"
            )
        else:
            lines.append(
                f"Order filled: entry {_px(entry)}, stop {_px(stop)} ({stop_pct:+.2f}%), "
                f"take {_px(take)} ({take_pct:+.2f}%), size {trade.get('qty', 0):.6g}, "
                f"leverage {trade.get('leverage', 1)}x, risk {trade.get('risk_usdt', 0):.2f} USDT "
                f"({trade.get('risk_pct', 0):.2f}%). Stop and take are on the exchange."
            )
    if event["event"] == "CLOSE":
        if event.get("mode") == "paper" and "net_pnl" in event:
            exit_px = event["price"]
            entry = dict(trade).get("entry_price")
            entry_text = f", entry {_px(entry)}" if isinstance(entry, (int, float)) else ""
            lines.append(
                f"Paper trade closed at {_px(exit_px)}{entry_text}: PnL {event['net_pnl']:+.2f} USDT, "
                f"paper balance {event['balance']:.2f} USDT"
            )
        elif event.get("mode") == "trade":
            lines.append("Position closed at market. Open stop/take orders were cancelled.")
        else:
            lines.append("If you followed the alert, manage or close the position yourself.")
    lines.append("No tested rule was shown to be profitable. Alerts are information, not financial advice.")
    return "\n".join(lines)
