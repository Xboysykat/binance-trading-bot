"""Trade mode for the alert bot: real/testnet orders with exchange-side stop and take.

Testnet is the default (BOT_MODE=testnet). Live mode needs the same explicit
confirmation phrase as the main bot. The risk code is the SAME as the main bot:
  * calculate_stop_take  (1:2 reward)
  * calculate_position_size  (max 2% risk of balance, fees inside the risk)
  * select_leverage  (volatility ladder, max 5x)
Orders: MARKET entry, then STOP_MARKET and TAKE_PROFIT_MARKET with
closePosition=true placed immediately. An opposite signal cancels the orders
and closes the position at market (reduceOnly).

Limits (honest): unlike the main bot (run_bot.py) this small trader has NO
daily loss limit, NO kill switch and NO daily-PnL check. It is meant for
testnet checks only. No strategy in this project was shown to be profitable.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import List, Optional, Sequence

from futures_bot.engine import extract_available, extract_balance
from futures_bot.exchange import (
    BinanceAPIError,
    BinanceFuturesClient,
    BinanceRequestUnknown,
    format_price,
    format_quantity,
)
from futures_bot.indicators import Candle, market_volatility
from futures_bot.risk import calculate_position_size, calculate_stop_take, select_leverage

from .market import stream_key  # noqa: F401  (re-exported for tests)


def _has_protection(orders: list) -> tuple:
    has_sl = any(
        o.get("type") == "STOP_MARKET" and str(o.get("closePosition", "")).lower() == "true"
        for o in orders
    )
    has_tp = any(
        o.get("type") == "TAKE_PROFIT_MARKET" and str(o.get("closePosition", "")).lower() == "true"
        for o in orders
    )
    return has_sl, has_tp


class AlertTrader:
    def __init__(self, cfg, client: BinanceFuturesClient, log: logging.Logger, sleep=time.sleep):
        self.cfg = cfg
        self.client = client
        self.log = log
        self._sleep = sleep

    @staticmethod
    def _cid(prefix: str) -> str:
        return f"{prefix}-{secrets.token_hex(3)}"

    def has_position(self, symbol: str) -> bool:
        return abs(self.client.position_amt(symbol)) > 0

    # ------------------------------------------------------------------ open

    def open_position(
        self, symbol: str, direction: str, history: Sequence[Candle]
    ) -> Optional[dict]:
        """Open a market position and protect it with exchange-side stop and take.

        Returns the plan dict on success, None when the trade was skipped.
        """
        cfg = self.cfg
        try:
            rules = self.client.symbol_rules(symbol)
        except (BinanceAPIError, BinanceRequestUnknown) as exc:
            self.log.error("[%s] Could not read symbol rules: %s", symbol, exc)
            return None
        if rules.status != "TRADING":
            self.log.warning("[%s] Symbol status is %s. Trade skipped.", symbol, rules.status)
            return None
        if self.has_position(symbol):
            self.log.info("[%s] Position already open on the exchange. Trade skipped.", symbol)
            return None
        try:
            account = self.client.account()
            balance = extract_balance(account)
            available = extract_available(account)
            mark = self.client.mark_price(symbol)
            vol = market_volatility(history, cfg.atr_period)
        except (BinanceAPIError, BinanceRequestUnknown, ValueError) as exc:
            self.log.error("[%s] Could not prepare the trade: %s", symbol, exc)
            return None

        lev_choice = select_leverage(vol.atr_pct, vol.swing_pct, cfg.max_leverage)
        stop_distance = vol.atr * cfg.stop_atr_multiplier
        try:
            st = calculate_stop_take(mark, direction, stop_distance, rules.tick_size)
        except ValueError as exc:
            self.log.warning("[%s] Could not build stop/take: %s", symbol, exc)
            return None
        sizing = calculate_position_size(
            balance=balance,
            risk_pct=cfg.risk_per_trade_pct,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            leverage=lev_choice.leverage,
            fee_rate=cfg.fee_rate,
            min_qty=rules.min_qty,
            qty_step=rules.step_size,
            available_balance=available,
            max_qty=rules.max_qty or None,
        )
        if sizing.quantity <= 0 or sizing.quantity * st.entry_price < rules.min_notional:
            self.log.info(
                "[%s] Size %.8g (notional %.2f) is below the exchange minimum. Trade skipped.",
                symbol, sizing.quantity, sizing.quantity * st.entry_price,
            )
            return None

        side = "BUY" if direction == "LONG" else "SELL"
        exit_side = "SELL" if direction == "LONG" else "BUY"
        qty_str = format_quantity(sizing.quantity, rules.step_size)
        prefix = self._cid("ab")
        entry_cid, sl_cid, tp_cid = f"{prefix}-e", f"{prefix}-sl", f"{prefix}-tp"

        try:
            self.client.set_margin_type_isolated(symbol)
            self.client.set_leverage(symbol, lev_choice.leverage)
        except (BinanceAPIError, BinanceRequestUnknown) as exc:
            self.log.error("[%s] Could not set margin/leverage: %s", symbol, exc)
            return None
        try:
            order = self.client.place_market_order(symbol, side, qty_str, entry_cid)
        except BinanceRequestUnknown as exc:
            self.log.warning("[%s] Entry order outcome unknown (%s). Checking status...", symbol, exc)
            self._sleep(1.5)
            try:
                order = self.client.query_order(symbol, entry_cid)
            except Exception as exc2:
                self.log.error(
                    "[%s] Could not confirm the entry order (%s). Check the position on Binance before restarting.",
                    symbol, exc2,
                )
                return None
        except BinanceAPIError as exc:
            self.log.error("[%s] Entry order rejected: %s", symbol, exc)
            return None

        filled_qty = float(order.get("executedQty") or 0) or sizing.quantity
        fill_price = float(order.get("avgPrice") or 0) or mark
        if filled_qty <= 0:
            self.log.error("[%s] Entry order filled nothing (status %s).", symbol, order.get("status"))
            return None

        try:
            st = calculate_stop_take(fill_price, direction, stop_distance, rules.tick_size)
        except ValueError as exc:
            self.log.critical("[%s] Could not build stop/take after fill (%s). Closing now.", symbol, exc)
            self._emergency_close(symbol, exit_side, filled_qty, rules.step_size)
            return None

        errors = []
        sl_order = tp_order = None
        try:
            sl_order = self.client.place_stop_market(
                symbol, exit_side, format_price(st.stop_price, rules.tick_size), sl_cid
            )
        except BinanceRequestUnknown as exc:
            errors.append(f"stop loss outcome unknown ({exc})")
        except BinanceAPIError as exc:
            errors.append(f"stop loss rejected ({exc})")
        try:
            tp_order = self.client.place_take_profit_market(
                symbol, exit_side, format_price(st.take_price, rules.tick_size), tp_cid
            )
        except BinanceRequestUnknown as exc:
            errors.append(f"take profit outcome unknown ({exc})")
        except BinanceAPIError as exc:
            errors.append(f"take profit rejected ({exc})")
        if errors:
            self.log.critical("[%s] Protection problem: %s. Closing the position now.", symbol, "; ".join(errors))
            self._emergency_close(symbol, exit_side, filled_qty, rules.step_size)
            return None

        loss_per_unit = abs(fill_price - st.stop_price) + cfg.fee_rate * (fill_price + st.stop_price)
        risk_at_stop = filled_qty * loss_per_unit
        return {
            "direction": direction,
            "entry_price": fill_price,
            "stop_price": st.stop_price,
            "take_price": st.take_price,
            "stop_distance": abs(fill_price - st.stop_price),
            "reward_distance": abs(st.take_price - fill_price),
            "risk_reward": st.risk_reward,
            "qty": filled_qty,
            "leverage": lev_choice.leverage,
            "risk_usdt": risk_at_stop,
            "risk_pct": (risk_at_stop / balance * 100.0) if balance > 0 else 0.0,
            "balance": balance,
            "atr": vol.atr,
            "atr_pct": vol.atr_pct,
            "order_id": order.get("orderId"),
            "sl_order_id": sl_order.get("orderId") if sl_order else None,
            "tp_order_id": tp_order.get("orderId") if tp_order else None,
        }

    # ------------------------------------------------------------------ close

    def _emergency_close(self, symbol: str, exit_side: str, qty: float, step_size: float) -> bool:
        try:
            self.client.cancel_all_orders(symbol)
        except (BinanceAPIError, BinanceRequestUnknown) as exc:
            self.log.error("[%s] Could not cancel orders: %s", symbol, exc)
        try:
            self.client.close_position_market(
                symbol, exit_side, format_quantity(qty, step_size), self._cid("ab-x")
            )
            return True
        except (BinanceAPIError, BinanceRequestUnknown) as exc:
            self.log.critical("[%s] Emergency close failed: %s. CLOSE THE POSITION BY HAND.", symbol, exc)
            return False

    def close_position(self, symbol: str, direction: str, qty: float = 0.0) -> bool:
        """Cancel the stop/take orders and close the whole position at market."""
        try:
            rules = self.client.symbol_rules(symbol)
            exit_side = "SELL" if direction == "LONG" else "BUY"
            try:
                self.client.cancel_all_orders(symbol)
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                self.log.warning("[%s] Could not cancel orders before closing: %s", symbol, exc)
            amount = abs(self.client.position_amt(symbol))
            if amount <= 0:
                return True  # already flat (closed by stop/take)
            quantity = min(qty, amount) if qty > 0 else amount
            try:
                self.client.close_position_market(
                    symbol, exit_side, format_quantity(quantity, rules.step_size), self._cid("ab-c")
                )
                return True
            except BinanceRequestUnknown as exc:
                self.log.warning("[%s] Close order outcome unknown (%s). Checking position...", symbol, exc)
                self._sleep(1.5)
                return not self.has_position(symbol)
            except BinanceAPIError as exc:
                self.log.error("[%s] Close order rejected: %s", symbol, exc)
                return False
        except (BinanceAPIError, BinanceRequestUnknown) as exc:
            self.log.error("[%s] Could not close position: %s", symbol, exc)
            return False

    # ------------------------------------------------------------------ watchdog

    def reconcile(self, key: str, stream: dict) -> List[dict]:
        """Check one trade-mode stream: exchange-side close, or missing stop/take."""
        symbol = key.split("@")[0]
        timeframe = key.split("@")[1] if "@" in key else ""
        position = stream.get("position", "NONE")
        if position == "NONE":
            return []
        trade = stream.get("trade") or {}
        events: List[dict] = []
        if not self.has_position(symbol):
            stream["position"] = "NONE"
            stream["trade"] = None
            events.append({
                "event": "CLOSE", "close_reason": "EXCHANGE", "symbol": symbol, "timeframe": timeframe,
                "key": key, "direction": position, "price": float(trade.get("entry_price", 0.0) or 0.0),
                "time_ms": int(time.time() * 1000), "mode": self.cfg.mode,
                "reason": "Position closed on the exchange (stop loss or take profit hit).",
                "trade": trade, "notify": True, "signal": None,
            })
            return events

        rules = self.client.symbol_rules(symbol)
        orders = self.client.open_orders(symbol)
        has_sl, has_tp = _has_protection(orders)
        errors = []
        if not has_sl:
            try:
                self.client.place_stop_market(
                    symbol, "SELL" if position == "LONG" else "BUY",
                    format_price(float(trade["stop_price"]), rules.tick_size), self._cid("ab-sl"),
                )
            except (BinanceAPIError, BinanceRequestUnknown, KeyError, ValueError) as exc:
                errors.append(f"stop ({exc})")
        if not has_tp:
            try:
                self.client.place_take_profit_market(
                    symbol, "SELL" if position == "LONG" else "BUY",
                    format_price(float(trade["take_price"]), rules.tick_size), self._cid("ab-tp"),
                )
            except (BinanceAPIError, BinanceRequestUnknown, KeyError, ValueError) as exc:
                errors.append(f"take ({exc})")
        if errors:
            self.log.critical("[%s] Missing protection could not be re-placed: %s", key, "; ".join(errors))
            amount = abs(self.client.position_amt(symbol))
            if amount > 0:
                exit_side = "SELL" if position == "LONG" else "BUY"
                self._emergency_close(symbol, exit_side, amount, rules.step_size)
            stream["position"] = "NONE"
            stream["trade"] = None
            events.append({
                "event": "CLOSE", "close_reason": "EMERGENCY", "symbol": symbol, "timeframe": timeframe,
                "key": key, "direction": position, "price": float(trade.get("entry_price", 0.0) or 0.0),
                "time_ms": int(time.time() * 1000), "mode": self.cfg.mode,
                "reason": "Protection orders were missing and could not be re-placed. Emergency close.",
                "trade": trade, "notify": True, "signal": None,
            })
        return events
