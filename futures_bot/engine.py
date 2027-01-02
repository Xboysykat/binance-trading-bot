"""Main trading engine: signals, risk checks, order placement, trade tracking."""

from __future__ import annotations

import json
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from .config import Config, LIVE_CONFIRM_PHRASE, TESTNET_DEFAULT_URL
import os
from .exchange import (
    BinanceAPIError,
    BinanceFuturesClient,
    BinanceRequestUnknown,
    SymbolRules,
    format_price,
    format_quantity,
)
from .indicators import Candle, market_volatility
from .risk import calculate_position_size, calculate_stop_take, select_leverage
from .state import StateStore, evaluate_guards, record_trade_result, reset_kill_switch
from .strategy import build_strategy, timeframe_ms

INCOME_TYPES = ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE")


def utc_day(ts_ms: Optional[int] = None) -> Tuple[str, int]:
    """Return (YYYY-MM-DD in UTC, epoch ms of the start of that UTC day)."""
    now = (
        datetime.now(timezone.utc)
        if ts_ms is None
        else datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    )
    start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    return now.strftime("%Y-%m-%d"), int(start.timestamp() * 1000)


def extract_balance(account: dict) -> float:
    """Account equity in USDT used for the 2% risk rule."""
    for key in ("totalMarginBalance", "totalWalletBalance"):
        value = account.get(key)
        if value not in (None, ""):
            return float(value)
    for asset in account.get("assets", []):
        if asset.get("asset") == "USDT":
            return float(asset.get("walletBalance", 0.0) or 0.0)
    raise BinanceAPIError("could not read USDT balance from the account response")


def extract_available(account: dict) -> float:
    value = account.get("availableBalance")
    if value in (None, ""):
        return extract_balance(account)
    return float(value)


def _fmt_time(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _order_type(o: dict) -> str:
    return str(o.get("type") or o.get("orderType") or "").upper()


def _has_protection(orders: list) -> Tuple[bool, bool]:
    """Return (has stop-loss, has take-profit) for exchange-side protection orders.

    Conditional orders now live on the Algo Order API, so both regular and algo
    order shapes are accepted. The take-profit may be a TAKE_PROFIT_MARKET
    (default) or a reduce-only LIMIT order when TAKE_AS_LIMIT is enabled.
    """
    has_sl = any(
        _order_type(o) == "STOP_MARKET" and str(o.get("closePosition", "")).lower() == "true"
        for o in orders
    )
    has_tp = any(
        _order_type(o) == "TAKE_PROFIT_MARKET" and str(o.get("closePosition", "")).lower() == "true"
        for o in orders
    ) or any(
        _order_type(o) == "LIMIT" and str(o.get("reduceOnly", "")).lower() == "true"
        for o in orders
    )
    return has_sl, has_tp


class TradingEngine:
    def __init__(
        self,
        cfg: Config,
        client: BinanceFuturesClient,
        store: StateStore,
        log: logging.Logger,
    ):
        self.cfg = cfg
        self.client = client
        self.store = store
        self.log = log
        self.trade_log = logging.getLogger("futures_bot.trades")
        self.state = store.load()
        self.strategy = build_strategy(cfg)
        self.rules: Dict[str, SymbolRules] = {}
        self._last_processed: Dict[str, int] = dict(getattr(self.state, "last_processed", {}) or {})
        self._last_wait_log_ms = 0

    # ------------------------------------------------------------------ helpers

    def _save(self) -> None:
        self.state.last_processed = dict(self._last_processed)
        self.store.save(self.state)

    def _is_routine_post_only_reject(self, exc) -> bool:
        """True for a post-only (maker) entry that the exchange refused because
        it would have taken liquidity. Such a reject is a normal no-fill, not a
        system error, and must never count toward the kill switch."""
        from futures_bot.exchange import BinanceAPIError

        if not isinstance(exc, BinanceAPIError):
            return False
        code = getattr(exc, "code", None)
        if code == -5022:
            return True
        msg = str(exc).lower()
        routine_markers = (
            "5022",
            "post only",
            "post-only",
            "as maker",
            "could not be executed as maker",
            "would take",
            "take liquidity",
        )
        return any(marker in msg for marker in routine_markers)

    def _record_reject(self, reason: str) -> None:
        self.state.consecutive_rejects = int(getattr(self.state, "consecutive_rejects", 0) or 0) + 1
        self.state.last_reject_reason = str(reason)
        self.log.error("[REJECT] %s (consecutive=%d)", reason, self.state.consecutive_rejects)
        if self.state.consecutive_rejects >= 3:
            self.state.killed = True
            self.state.kill_reason = f"3 consecutive rejects: {reason}"
            self.log.critical(
                "KILL SWITCH ON: 3 consecutive rejects (%s). Restart with: python run_bot.py --reset-kill",
                reason,
            )
        self._save()

    def _clear_rejects(self) -> None:
        if int(getattr(self.state, "consecutive_rejects", 0) or 0) != 0:
            self.state.consecutive_rejects = 0
            self.state.last_reject_reason = ""
            self._save()

    def _retry_call(self, label: str, func, *args, **kwargs):
        last_exc = None
        for attempt in range(1, 4):
            try:
                result = func(*args, **kwargs)
                self._clear_rejects()
                return result
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                last_exc = exc
                # A post-only (maker) reject is a routine no-fill: do not count
                # it toward the kill switch and do not retry the same price.
                if isinstance(exc, BinanceAPIError) and self._is_routine_post_only_reject(exc):
                    raise
                self._record_reject(f"{label}: {exc}")
                if attempt < 3:
                    time.sleep(0.5)
        raise last_exc

    def _trade_event(self, event: str, **fields) -> None:
        payload = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": self.cfg.mode,
            "event": event,
        }
        payload.update(fields)
        self.trade_log.info(json.dumps(payload, default=str))

    @staticmethod
    def _new_client_id(prefix: str) -> str:
        return f"{prefix}-{secrets.token_hex(2)}"

    def _take_mult(self) -> float:
        return float(getattr(self.cfg, "take_r_multiplier", 2.0) or 2.0)

    def _fee_rates(self) -> Tuple[float, float]:
        taker = float(getattr(self.cfg, "fee_rate", 0.0005))
        maker = float(getattr(self.cfg, "maker_fee_rate", 0.0002) or 0.0)
        return maker, taker

    def _use_limit_entry(self) -> bool:
        return bool(getattr(self.cfg, "limit_entry_enabled", False))

    def _use_limit_take(self) -> bool:
        return bool(getattr(self.cfg, "take_as_limit", False))

    # ------------------------------------------------------------------ startup / check

    def reset_kill(self) -> float:
        """Manual reset of the kill switch (needs account read access)."""
        self.client.ping()
        self.client.sync_time()
        account = self.client.account()
        balance = extract_balance(account)
        reset_kill_switch(self.state, balance)
        self._save()
        return balance

    def check(self) -> bool:
        """Read-only check: connectivity, key permissions and account mode.

        Returns True when the account is ready for the bot, False otherwise.
        """
        ok = True
        self.client.ping()
        self.client.sync_time()
        account = self.client.account()
        balance = extract_balance(account)
        available = extract_available(account)
        dual = self.client.dual_side_position()
        self.log.info("[CHECK] Connection OK. mode=%s base_url=%s", self.cfg.mode, self.cfg.base_url)
        self.log.info(
            "[CHECK] Account balance: %.2f USDT (available %.2f USDT). Hedge mode: %s.",
            balance, available, "YES" if dual else "no (One-way mode)",
        )
        if dual:
            ok = False
            self.log.error("[CHECK] Account is in Hedge Mode. This bot needs One-way Mode.")
        override = float(getattr(self.cfg, "sizing_balance_usdt", 0.0) or 0.0)
        if override > 0:
            self.log.info("[CHECK] Sizing balance in use: %.2f USDT (position sizing and risk caps use this value).", override)
        for symbol in self.cfg.symbols:
            try:
                rules = self.client.symbol_rules(symbol)
                mark = self.client.mark_price(symbol)
                if rules.status != "TRADING":
                    ok = False
                self.log.info(
                    "[CHECK] %s: status=%s mark=%s tickSize=%s stepSize=%s minQty=%s minNotional=%s",
                    symbol, rules.status, mark, rules.tick_size, rules.step_size, rules.min_qty, rules.min_notional,
                )
            except Exception as exc:
                ok = False
                self.log.error("[CHECK] %s: %s", symbol, exc)
        self.log.info(
            "[CHECK] State: kill_switch=%s (%s), daily_halted_day=%s, consecutive_losses=%d, open_trades=%s",
            self.state.killed, self.state.kill_reason or "-", self.state.daily_halted_day or "-",
            self.state.consecutive_losses, list(self.state.open_trades),
        )
        self.log.info(
            "[CHECK] Risk settings: %.2f%% per trade, max %dx leverage, daily loss limit %.2f%%, "
            "%d consecutive losses, max drawdown %.2f%%.",
            self.cfg.risk_per_trade_pct, self.cfg.max_leverage, self.cfg.daily_loss_limit_pct,
            self.cfg.max_consecutive_losses, self.cfg.max_drawdown_pct,
        )
        self.log.info("[CHECK] Result: %s", "READY" if ok else "NOT READY (fix the errors above)")
        return ok

    def preflight(self) -> bool:
        """Read-only environment check. Sends no orders. Returns True when ready."""
        ok = True
        def report(name: str, passed: bool, detail: str = "") -> None:
            nonlocal ok
            status = "PASS" if passed else "FAIL"
            if not passed:
                ok = False
            line = f"[PREFLIGHT] {name}: {status}" + (f" - {detail}" if detail else "")
            self.log.info(line)
            print(line)

        # API keys present.
        report("API keys present", bool(self.cfg.api_key and self.cfg.api_secret))

        # Connectivity (read only).
        try:
            self.client.ping()
            self.client.sync_time()
            report("Exchange connectivity", True, self.cfg.base_url)
        except Exception as exc:
            report("Exchange connectivity", False, str(exc))

        # Mode / base URL / live confirm.
        if self.cfg.is_live:
            confirm = os.environ.get("BOT_LIVE_CONFIRM", "").strip()
            report(
                "Live mode confirm string",
                confirm == LIVE_CONFIRM_PHRASE,
                f"must be {LIVE_CONFIRM_PHRASE}",
            )
        else:
            base = self.cfg.base_url.lower()
            is_testnet = ("testnet" in base) or ("demo" in base)
            report("Testnet base URL in use", is_testnet, self.cfg.base_url)

        # Account read (proves keys work and are trading-capable enough to read).
        try:
            account = self.client.account()
            balance = extract_balance(account)
            dual = self.client.dual_side_position()
            report("Account read (keys work)", True, f"balance {balance:.2f} USDT")
            report("One-way mode (not hedge)", not dual)
        except Exception as exc:
            report("Account read (keys work)", False, str(exc))

        # Symbol filters and minimum notional.
        for symbol in self.cfg.symbols:
            try:
                rules = self.client.symbol_rules(symbol)
                report(
                    f"Symbol {symbol} filters loaded",
                    rules.status == "TRADING",
                    f"status={rules.status} tick={rules.tick_size} step={rules.step_size} "
                    f"minQty={rules.min_qty} minNotional={rules.min_notional}",
                )
                report(
                    f"Symbol {symbol} minimum notional",
                    rules.min_notional >= 0,
                    f"{rules.min_notional}",
                )
            except Exception as exc:
                report(f"Symbol {symbol} filters loaded", False, str(exc))

        # Fee rates.
        report(
            "Fee rates set",
            self.cfg.fee_rate > 0 and self.cfg.maker_fee_rate >= 0,
            f"taker={self.cfg.fee_rate} maker={self.cfg.maker_fee_rate}",
        )

        override = float(getattr(self.cfg, "sizing_balance_usdt", 0.0) or 0.0)
        if override > 0:
            report("Sizing balance set", True, f"{override:.2f} USDT")

        # Risk cap and kill-switch thresholds.
        report("Risk cap <= 2%", 0 < self.cfg.risk_per_trade_pct <= 2.0)
        report("Max leverage <= 5", 1 <= self.cfg.max_leverage <= 5)
        report(
            "Kill-switch thresholds valid",
            self.cfg.max_consecutive_losses >= 1 and 0 < self.cfg.max_drawdown_pct <= 100,
        )

        print(f"[PREFLIGHT] Result: {'PASS' if ok else 'FAIL'}")
        return ok

    def startup(self) -> None:
        self.client.ping()
        self.client.sync_time()
        if self.client.dual_side_position():
            raise RuntimeError(
                "The account is in Hedge Mode. This bot needs One-way Mode. "
                "Change it in Binance Futures settings (Position Mode -> One-way) and restart."
            )
        for symbol in self.cfg.symbols:
            rules = self.client.symbol_rules(symbol)
            if rules.status != "TRADING":
                raise RuntimeError(f"{symbol} is not trading (status {rules.status}).")
            self.rules[symbol] = rules
        override = float(getattr(self.cfg, "sizing_balance_usdt", 0.0) or 0.0)
        if override > 0:
            try:
                actual = extract_balance(self.client.account())
                self.log.info(
                    "[STARTUP] Sizing balance in use: %.2f USDT (exchange balance %.2f USDT is used for display and guards only).",
                    override, actual,
                )
            except Exception:
                self.log.info("[STARTUP] Sizing balance in use: %.2f USDT.", override)

        # Reconcile resting limit entries against the exchange BEFORE the foreign-position
        # check below. A limit entry that filled between two --once cycles leaves a real
        # position on the exchange; finalising it here records the open trade so the
        # bot keeps managing it instead of refusing to start.
        self._reconcile_pending_entries()

        # Refuse to start if the account already holds a position on a symbol we
        # trade that this bot did not open. Recovering or closing such a position
        # would mix the bot's accounting with someone else's trade, so the user
        # must clean the account (or reset state) first. No orders are sent here.
        for symbol in self.cfg.symbols:
            try:
                pos = self.client.position_amt(symbol)
            except Exception as exc:
                raise RuntimeError(f"Could not read the position for {symbol}: {exc}") from exc
            if abs(pos) > 0 and symbol not in (self.state.open_trades or {}):
                raise RuntimeError(
                    f"Found an existing position on {symbol} ({pos}) that this bot did not open. "
                    "Close it manually or start with a clean account; no orders were sent."
                )
        self.log.info(
            "[STARTUP] Connected to %s. One-way mode confirmed. Symbols: %s | timeframe: %s | "
            "risk per trade: %.2f%% | max leverage: %dx.",
            self.cfg.base_url, ", ".join(self.cfg.symbols), self.cfg.timeframe,
            self.cfg.risk_per_trade_pct, self.cfg.max_leverage,
        )
        self._reconcile()

    def _reconcile(self) -> None:
        """Make sure no position is left without exchange-side stop and take profit."""
        # Reconcile resting limit entries against the exchange instead of dropping them.
        self._reconcile_pending_entries()
        for symbol in self.cfg.symbols:
            rules = self.rules[symbol]
            pos = self.client.position_amt(symbol)
            orders = list(self.client.open_orders(symbol)) + list(self.client.open_algo_orders(symbol))
            if abs(pos) > 0:
                has_sl, has_tp = _has_protection(orders)
                if has_sl and has_tp:
                    self.log.info(
                        "[RECONCILE] %s has an open position %.6g with stop and take-profit orders. Leaving it alone.",
                        symbol, pos,
                    )
                    if symbol not in self.state.open_trades:
                        # Recover the trade record from the exchange so the bot keeps managing it.
                        direction = "LONG" if pos > 0 else "SHORT"
                        exit_side = "SELL" if pos > 0 else "BUY"
                        stop_price = 0.0
                        take_price = 0.0
                        for o in orders:
                            otype = _order_type(o)
                            if otype == "STOP_MARKET":
                                stop_price = float(o.get("triggerPrice") or o.get("stopPrice") or 0)
                            elif otype == "TAKE_PROFIT_MARKET":
                                take_price = float(o.get("triggerPrice") or o.get("stopPrice") or 0)
                            elif otype == "LIMIT" and str(o.get("reduceOnly", "")).lower() == "true":
                                take_price = float(o.get("price") or 0)
                        entry_price = 0.0
                        try:
                            info = self.client.position_risk(symbol)
                            for item in info:
                                if item.get("symbol") == symbol:
                                    entry_price = float(item.get("entryPrice") or 0)
                        except Exception as exc:
                            self.log.warning("[RECONCILE] %s: could not read entry price: %s", symbol, exc)
                        if entry_price <= 0:
                            try:
                                entry_price = self.client.mark_price(symbol)
                            except Exception:
                                entry_price = abs(pos) and 0.0
                        maker_rate, taker_rate = self._fee_rates()
                        take_as_limit = self._use_limit_take()
                        self.state.open_trades[symbol] = {
                            "direction": direction,
                            "qty": abs(pos),
                            "entry_price": entry_price,
                            "stop_price": stop_price,
                            "take_price": take_price,
                            "leverage": int(getattr(self.cfg, "max_leverage", 1) or 1),
                            "entry_time_ms": int(time.time() * 1000),
                            "entry_fee_rate": taker_rate,
                            "take_fee_rate": (maker_rate if take_as_limit else taker_rate),
                            "stop_fee_rate": taker_rate,
                            "risk_at_stop_usdt": round(abs(pos) * abs(entry_price - stop_price), 4),
                            "atr": 0.0,
                            "stop_distance": abs(entry_price - stop_price),
                            "trail_best_price": entry_price,
                        }
                        self._save()
                        self.log.warning(
                            "[RECONCILE] %s recovered untracked position %.6g (stop=%s, take=%s) from the exchange.",
                            symbol, pos, stop_price, take_price,
                        )
                else:
                    self.log.critical(
                        "[RECONCILE] %s has an open position %.6g WITHOUT full protection "
                        "(stop=%s, take=%s). Closing it at market now.",
                        symbol, pos, has_sl, has_tp,
                    )
                    exit_side = "SELL" if pos > 0 else "BUY"
                    self._emergency_close(symbol, exit_side, format_quantity(abs(pos), rules.step_size))
                    self.state.open_trades.pop(symbol, None)
                    self._save()
            elif orders:
                if symbol in (self.state.pending_entries or {}):
                    # A resting limit entry must keep its live order on the book.
                    self.log.info(
                        "[RECONCILE] %s has %d leftover order(s) but a pending limit entry is resting; leaving them.",
                        symbol, len(orders),
                    )
                    continue
                self.log.warning(
                    "[RECONCILE] %s has %d leftover order(s) and no position. Cancelling them.",
                    symbol, len(orders),
                )
                self.client.cancel_all_orders(symbol)

    # ------------------------------------------------------------------ emergency close

    def _emergency_close(self, symbol: str, exit_side: str, qty_str: str) -> None:
        try:
            self.client.cancel_all_orders(symbol)
        except Exception as exc:
            self.log.error("[EMERGENCY] %s: could not cancel open orders: %s", symbol, exc)
        try:
            self.client.close_position_market(
                symbol, exit_side, qty_str, self._new_client_id("fbcl")
            )
            self.log.warning(
                "[EMERGENCY] %s: market close sent (side %s, qty %s).", symbol, exit_side, qty_str
            )
        except Exception as exc:
            self.log.critical(
                "[EMERGENCY] %s: FAILED to close position: %s. CLOSE IT MANUALLY ON BINANCE NOW.",
                symbol, exc,
            )
        try:
            time.sleep(1.0)
            pos = self.client.position_amt(symbol)
            self.log.info("[EMERGENCY] %s: position after close attempt = %.6g.", symbol, pos)
        except Exception as exc:
            self.log.error("[EMERGENCY] %s: could not read position after close: %s", symbol, exc)

    # ------------------------------------------------------------------ main loop

    def run(self, once: bool = False) -> None:
        while True:
            try:
                self._step()
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                self.log.error("[LOOP] error: %s: %s", type(exc).__name__, exc)
            if once:
                try:
                    print(
                        "[ONCE] cycle complete: open_trades=%d killed=%s daily_halted=%s "
                        "processed_candles=%d"
                        % (
                            len(self.state.open_trades),
                            self.state.killed,
                            self.state.daily_halted_day or "-",
                            len(self._last_processed),
                        )
                    )
                except Exception:
                    pass
                return
            time.sleep(self.cfg.loop_seconds)

    def _realized_pnl_since(self, start_ms: int) -> float:
        """Sum of realised PnL, commissions and funding since ``start_ms`` (UTC midnight)."""
        total = 0.0
        cursor = int(start_ms)
        while True:
            batch = self.client.income(start_time=cursor, limit=1000)
            if not batch:
                break
            total += sum(
                float(item.get("income", 0) or 0)
                for item in batch
                if item.get("incomeType") in INCOME_TYPES
            )
            if len(batch) < 1000:
                break
            last_time = max(int(item.get("time", 0) or 0) for item in batch)
            if last_time < cursor:
                break
            cursor = last_time + 1
        return total

    def _read_account_and_guards(self):
        """Read balance and daily PnL, then update and evaluate the safety guards."""
        account = self.client.account()
        balance = extract_balance(account)
        available = extract_available(account)
        today, day_start_ms = utc_day()
        realized_today = self._realized_pnl_since(day_start_ms)

        before = (self.state.killed, self.state.daily_halted_day, self.state.day, self.state.consecutive_losses)
        guard = evaluate_guards(self.state, self.cfg, balance, realized_today, today)
        after = (self.state.killed, self.state.daily_halted_day, self.state.day, self.state.consecutive_losses)
        if guard.events or before != after:
            for event in guard.events:
                self.log.warning("[GUARD] %s", event)
                self._trade_event("guard", message=event)
            self._save()
        return balance, available, realized_today, today, guard

    def _step(self) -> None:
        balance, available, realized_today, today, guard = self._read_account_and_guards()

        closed_trades = self._track_open_trades()
        pending_fills = self._track_pending_entries(allow_fallback=guard.allowed)
        self._check_open_protection()
        self._trail_open_positions()
        if closed_trades or pending_fills:
            # A closed or newly opened trade can change the loss streak, the balance or
            # today's PnL. Check the guards again before any new trade is allowed.
            balance, available, realized_today, today, guard = self._read_account_and_guards()

        self.log.debug(
            "[STATUS] balance=%.2f available=%.2f daily_pnl=%.2f drawdown=%.2f%% allowed=%s",
            balance, available, guard.daily_pnl, guard.drawdown_pct, guard.allowed,
        )

        if not guard.allowed:
            now_ms = int(time.time() * 1000)
            if now_ms - self._last_wait_log_ms >= 300_000:
                self._last_wait_log_ms = now_ms
                self.log.warning(
                    "[WAIT] Trading is stopped: %s. Balance %.2f USDT, today's realised PnL %.2f USDT "
                    "(limit -%.2f USDT). Open trades are still watched.",
                    guard.reason, balance, guard.daily_pnl, guard.daily_loss_limit_amount,
                )
            self._save()
            return

        sizing_balance = balance
        override = float(getattr(self.cfg, "sizing_balance_usdt", 0.0) or 0.0)
        if override > 0:
            sizing_balance = override

        for symbol in self.cfg.symbols:
            try:
                self._process_symbol(symbol, sizing_balance, available)
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                self.log.error("[%s] exchange error: %s", symbol, exc)
            except Exception as exc:
                self.log.error("[%s] error: %s: %s", symbol, type(exc).__name__, exc)

        self._save()
    # ------------------------------------------------------------------ trailing stop management

    def _trail_open_positions(self) -> None:
        """Move the exchange-side stop in the favorable direction only.

        The trailing stop is opt-in (TRAIL_STOP_ENABLED). When the price has moved
        TRAIL_TRIGGER_R R in favor, the stop is moved TRAIL_ATR_MULT x ATR behind
        the best price seen. The stop never widens. If a replacement fails, the
        existing stop is restored by the protection watchdog.
        """
        if not bool(getattr(self.cfg, "trail_stop_enabled", False)):
            return
        trigger_r = float(getattr(self.cfg, "trail_trigger_r", 0.3) or 0.3)
        trail_mult = float(getattr(self.cfg, "trail_atr_mult", 1.0) or 1.0)
        from futures_bot.indicators import atr as atr_fn

        for symbol in self.cfg.symbols:
            try:
                pos = self.client.position_amt(symbol)
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                self.log.warning("[TRAIL] %s: could not read position: %s", symbol, exc)
                continue
            if abs(pos) == 0:
                continue
            trade = self.state.open_trades.get(symbol)
            if not isinstance(trade, dict):
                continue
            direction = "LONG" if pos > 0 else "SHORT"
            if trade.get("direction") != direction:
                continue
            rules = self.rules.get(symbol) or self.client.symbol_rules(symbol)
            self.rules[symbol] = rules
            try:
                entry = float(trade.get("entry_price") or 0.0)
                current_stop = float(trade.get("stop_price") or 0.0)
            except (TypeError, ValueError):
                continue
            if entry <= 0.0 or current_stop <= 0.0:
                continue
            stop_distance = float(trade.get("stop_distance") or abs(entry - current_stop))
            if stop_distance <= 0.0:
                stop_distance = abs(entry - current_stop)
            if stop_distance <= 0.0:
                continue

            atr = float(trade.get("atr") or 0.0)
            if atr <= 0.0:
                try:
                    needed = max(int(self.cfg.atr_period) + 5, 30)
                    candles = self.client.klines(symbol, self.cfg.timeframe, limit=needed)
                    closed = [c for c in candles if c.closed]
                    if len(closed) >= int(self.cfg.atr_period) + 1:
                        highs = [float(c.high) for c in closed]
                        lows = [float(c.low) for c in closed]
                        closes = [float(c.close) for c in closed]
                        vals = atr_fn(highs, lows, closes, int(self.cfg.atr_period))
                        atr = float(vals[-1] or 0.0)
                except Exception as exc:
                    self.log.warning("[TRAIL] %s: could not read ATR: %s", symbol, exc)
            if atr <= 0.0:
                atr = stop_distance / float(self.cfg.stop_atr_multiplier or 2.0)
            trade["atr"] = atr
            trade["stop_distance"] = stop_distance

            try:
                mark = self.client.mark_price(symbol)
            except Exception as exc:
                self.log.warning("[TRAIL] %s: could not read mark price: %s", symbol, exc)
                continue

            best = float(trade.get("trail_best_price") or entry)
            if direction == "LONG":
                if mark > best:
                    best = mark
                trade["trail_best_price"] = best
                profit_r = (best - entry) / stop_distance
                if profit_r < trigger_r:
                    continue
                candidate = best - trail_mult * atr
                if candidate <= current_stop + float(rules.tick_size):
                    continue
            else:
                if mark < best:
                    best = mark
                trade["trail_best_price"] = best
                profit_r = (entry - best) / stop_distance
                if profit_r < trigger_r:
                    continue
                candidate = best + trail_mult * atr
                if candidate >= current_stop - float(rules.tick_size):
                    continue

            new_stop_price = float(format_price(candidate, rules.tick_size))
            # Never move the stop against the position.
            if direction == "LONG" and new_stop_price <= current_stop:
                continue
            if direction == "SHORT" and new_stop_price >= current_stop:
                continue

            exit_side = "SELL" if direction == "LONG" else "BUY"
            old_algo_id = trade.get("sl_order_id")
            try:
                self.client.cancel_algo_order(symbol, old_algo_id)
            except Exception as exc:
                self.log.warning("[TRAIL] %s: could not cancel old stop %s: %s", symbol, old_algo_id, exc)
                # Leave the old stop in place rather than risk a gap.
                continue

            new_cid = self._new_client_id("fbt")
            try:
                new_order = self.client.place_stop_market(
                    symbol, exit_side, format_price(new_stop_price, rules.tick_size), new_cid
                )
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                self.log.error(
                    "[TRAIL] %s: new stop placement failed (%s). Restoring protection at the previous stop.", symbol, exc
                )
                self._check_open_protection()
                self._save()
                continue

            new_algo_id = (new_order or {}).get("algoId") or (new_order or {}).get("orderId")
            trade["stop_price"] = new_stop_price
            trade["sl_order_id"] = new_algo_id
            self._save()
            self.log.info(
                "[TRAIL] %s %s: stop moved from %.4f to %.4f (best price %.4f, trigger %.2fR, trail %.2f ATR).",
                symbol, direction, current_stop, new_stop_price, best, trigger_r, trail_mult,
            )

    # ------------------------------------------------------------------ protection watchdog

    def _check_open_protection(self) -> None:
        """Make sure every open position keeps its exchange-side stop and take profit.

        Runs on every loop, also while trading is halted. If an order vanished
        (for example it was cancelled by hand), the bot places it again from the
        saved trade record. If the position is unknown to the bot, or the orders
        cannot be restored, the position is closed at market.
        """
        for symbol in self.cfg.symbols:
            try:
                pos = self.client.position_amt(symbol)
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                self.log.warning("[PROTECT] %s: could not read position: %s", symbol, exc)
                continue
            if abs(pos) == 0:
                continue

            rules = self.rules.get(symbol) or self.client.symbol_rules(symbol)
            self.rules[symbol] = rules
            orders = list(self.client.open_orders(symbol)) + list(self.client.open_algo_orders(symbol))
            has_sl, has_tp = _has_protection(orders)
            if has_sl and has_tp:
                continue

            exit_side = "SELL" if pos > 0 else "BUY"
            direction = "LONG" if pos > 0 else "SHORT"
            trade = self.state.open_trades.get(symbol)
            if trade is None or trade.get("direction") != direction:
                self.log.critical(
                    "[PROTECT] %s position %.6g has no full protection (stop=%s, take=%s) "
                    "and is not tracked by the bot. Closing it at market now.",
                    symbol, pos, has_sl, has_tp,
                )
                self._emergency_close(symbol, exit_side, format_quantity(abs(pos), rules.step_size))
                self.state.open_trades.pop(symbol, None)
                self._save()
                continue

            prefix = self._new_client_id("fbp")
            errors = []
            try:
                if not has_sl:
                    self.client.place_stop_market(
                        symbol, exit_side,
                        format_price(float(trade["stop_price"]), rules.tick_size),
                        f"{prefix}-sl",
                    )
                    self.log.critical(
                        "[PROTECT] %s: stop-loss order was missing. Re-placed at %s.",
                        symbol, trade["stop_price"],
                    )
                if not has_tp:
                    tp_price_str = format_price(float(trade["take_price"]), rules.tick_size)
                    if self._use_limit_take():
                        self.client.place_limit_order(
                            symbol, exit_side, format_quantity(abs(pos), rules.step_size),
                            tp_price_str, f"{prefix}-tp", post_only=False, reduce_only=True,
                        )
                    else:
                        self.client.place_take_profit_market(
                            symbol, exit_side, tp_price_str, f"{prefix}-tp",
                        )
                    self.log.critical(
                        "[PROTECT] %s: take-profit order was missing. Re-placed at %s.",
                        symbol, trade["take_price"],
                    )
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                errors.append(str(exc))

            try:
                ok_sl, ok_tp = _has_protection(self.client.open_orders(symbol))
            except (BinanceAPIError, BinanceRequestUnknown) as exc:
                errors.append(f"could not verify orders ({exc})")
                ok_sl = ok_tp = False

            if not (ok_sl and ok_tp):
                self.log.critical(
                    "[PROTECT] %s: could not restore full protection (%s). Closing the position at market now.",
                    symbol, "; ".join(errors) or "orders still missing",
                )
                self._emergency_close(symbol, exit_side, format_quantity(abs(pos), rules.step_size))
                self.state.open_trades.pop(symbol, None)
                self._save()

    # ------------------------------------------------------------------ tracking closed trades

    def _track_open_trades(self) -> int:
        """Close out trades whose position is gone. Returns how many were closed."""
        closed_count = 0
        for symbol in list(self.state.open_trades.keys()):
            trade = self.state.open_trades[symbol]
            try:
                pos = self.client.position_amt(symbol)
            except Exception as exc:
                self.log.warning("[TRACK] %s: could not read position: %s", symbol, exc)
                continue
            if abs(pos) > 0:
                continue  # still open
            entry_ms = int(trade.get("entry_time_ms", 0) or 0)
            since = max(0, entry_ms - 10_000)
            try:
                fills = self.client.user_trades(symbol, start_time=since, limit=100)
            except Exception as exc:
                self.log.warning("[TRACK] %s: could not read trades: %s", symbol, exc)
                continue
            fills = [f for f in fills if int(f.get("time", 0) or 0) >= since]
            if not fills:
                continue  # exchange has not reported the fills yet; try again next loop
            net_pnl = sum(
                float(f.get("realizedPnl", 0) or 0) - float(f.get("commission", 0) or 0) for f in fills
            )
            net_pnl = round(net_pnl, 8)
            record_trade_result(self.state, net_pnl)
            self.state.open_trades.pop(symbol, None)
            self._save()
            closed_count += 1
            self.log.info(
                "[TRADE CLOSED] %s %s: net PnL %.2f USDT (after fees). Consecutive losses: %d.",
                symbol, trade.get("direction", "?"), net_pnl, self.state.consecutive_losses,
            )
            self._trade_event(
                "CLOSE",
                symbol=symbol,
                direction=trade.get("direction"),
                qty=trade.get("qty"),
                entry_price=trade.get("entry_price"),
                stop_price=trade.get("stop_price"),
                take_price=trade.get("take_price"),
                leverage=trade.get("leverage"),
                net_pnl_usdt=net_pnl,
                consecutive_losses=self.state.consecutive_losses,
            )
        return closed_count

    # ------------------------------------------------------------------ per-symbol logic

    def _latest_closed_candle_time(self, symbol: str) -> Optional[int]:
        needed = max(self.cfg.ema_slow + 5, self.cfg.atr_period + 5)
        candles = self.client.klines(symbol, self.cfg.timeframe, limit=needed)
        closed = [c for c in candles if c.closed]
        return closed[-1].open_time if closed else None

    def _process_symbol(self, symbol: str, balance: float, available: float) -> None:
        rules = self.rules.get(symbol) or self.client.symbol_rules(symbol)
        self.rules[symbol] = rules

        pos = self.client.position_amt(symbol)
        if abs(pos) > 0:
            # A position is open (ours or one we do not own). Leverage is never touched
            # while a position is open. Remember the latest candle so an old signal is
            # not used again after the position closes.
            latest = self._latest_closed_candle_time(symbol)
            if latest is not None:
                self._last_processed[symbol] = latest
            return
        if symbol in getattr(self.state, "pending_entries", {}):
            return  # resting limit entry is followed by _track_pending_entries

        needed = self.strategy.candles_needed(self.cfg)
        candles = self.client.klines(symbol, self.cfg.timeframe, limit=needed + 2)
        closed = [c for c in candles if c.closed][-needed:]
        if len(closed) < self.strategy.min_candles(self.cfg):
            self.log.info(
                "[%s] Not enough closed candles yet (%d of %d needed for %s).",
                symbol, len(closed), self.strategy.min_candles(self.cfg), self.strategy.name,
            )
            return

        last: Candle = closed[-1]
        if self._last_processed.get(symbol) == last.open_time:
            return  # this candle was already checked
        self._last_processed[symbol] = last.open_time

        # Remove leftover orders (for example from a position that closed by itself).
        leftovers = list(self.client.open_orders(symbol)) + list(self.client.open_algo_orders(symbol))
        if leftovers:
            self.log.warning("[%s] %d leftover order(s) with no position. Cancelling them.", symbol, len(leftovers))
            self.client.cancel_all_orders(symbol)

        try:
            vol = market_volatility(closed, self.cfg.atr_period)
        except ValueError as exc:
            self.log.warning("[%s] Volatility check failed: %s", symbol, exc)
            return

        signal = self.strategy.evaluate(closed, self.cfg)
        candle_text = _fmt_time(last.open_time)
        if signal is None:
            self.log.info(
                "[%s] Candle %s closed at %.4f: no signal from %s. ATR %.4f (%.2f%% of price). No trade.",
                symbol, candle_text, last.close, self.strategy.describe(self.cfg),
                vol.atr, vol.atr_pct,
            )
            return

        direction = "LONG" if signal == "LONG" else "SHORT"
        self.log.info(
            "[SIGNAL] %s %s: %s fired on the closed %s candle (%s).",
            symbol, direction, self.strategy.describe(self.cfg), self.cfg.timeframe, candle_text,
        )

        # Optional cap on how many trades may be open at the same time (0 = no cap).
        open_cap = int(getattr(self.cfg, "max_open_positions", 0) or 0)
        if open_cap > 0 and symbol not in self.state.open_trades and len(self.state.open_trades) >= open_cap:
            self.log.info(
                "[SKIP] %s %s signal skipped: %d open trade(s) already (MAX_OPEN_POSITIONS=%d).",
                symbol, direction, len(self.state.open_trades), open_cap,
            )
            return

        # Optional UTC hour block for the entry bar (for example 0,20).
        block_hours = tuple(getattr(self.cfg, "block_entry_hours", ()) or ())
        if block_hours:
            tf_ms = timeframe_ms(self.cfg.timeframe)
            entry_hour = ((last.open_time + tf_ms) % 86_400_000) // 3_600_000
            if entry_hour in block_hours:
                self.log.info(
                    "[SKIP] %s %s signal skipped: next entry bar is at %02d:00 UTC "
                    "(BLOCK_ENTRY_HOURS=%s). No order placed.",
                    symbol, direction, entry_hour,
                    ",".join(str(h) for h in block_hours),
                )
                return

        # --- leverage from volatility
        lev_choice = select_leverage(vol.atr_pct, vol.swing_pct, self.cfg.max_leverage)
        self.log.info("[LEVERAGE] %s: %dx. %s", symbol, lev_choice.leverage, lev_choice.reason)

        # --- stop / take and position size from the entry price (mark or limit level)
        mark = self.client.mark_price(symbol)
        stop_distance = vol.atr * self.cfg.stop_atr_multiplier
        limit_enabled = self._use_limit_entry()
        maker_rate, taker_rate = self._fee_rates()
        take_mult = self._take_mult()
        if limit_enabled:
            entry_fn = getattr(self.strategy, "entry_level", None)
            base_level = entry_fn(closed, self.cfg, direction) if entry_fn is not None else None
            if base_level is None:
                self.log.warning("[%s] Strategy %s gives no limit entry level. Trade skipped.", symbol, self.strategy.name)
                return
            offset = float(getattr(self.cfg, "limit_offset_atr", 0.0) or 0.0)
            if direction == "LONG":
                raw_level = base_level - offset * vol.atr
            else:
                raw_level = base_level + offset * vol.atr
            ref_price = float(format_price(raw_level, rules.tick_size))
            entry_is_maker = True
        else:
            ref_price = mark
            entry_is_maker = False
        try:
            st = calculate_stop_take(
                ref_price, direction, stop_distance, rules.tick_size, take_mult=take_mult
            )
        except ValueError as exc:
            self.log.warning("[%s] Could not build stop/take: %s", symbol, exc)
            return

        # Volatility floor: skip when the round-trip fee at the stop is too large in R.
        max_fee_in_r = float(getattr(self.cfg, "max_fee_in_r", 0.0) or 0.0)
        if max_fee_in_r > 0.0:
            entry_fee_rate = maker_rate if entry_is_maker else taker_rate
            fee_in_r = (entry_fee_rate + taker_rate) / (st.stop_distance / st.entry_price)
            if fee_in_r > max_fee_in_r + 1e-12:
                self.log.info(
                    "[SKIP] %s %s signal skipped: volatility floor. Stop %.2f%% of price is too tight; "
                    "fees would be %.4fR (MAX_FEE_IN_R=%g). No order placed.",
                    symbol, direction, st.stop_distance / st.entry_price * 100.0,
                    fee_in_r, max_fee_in_r,
                )
                return

        sizing = calculate_position_size(
            balance=balance,
            risk_pct=self.cfg.risk_per_trade_pct,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            leverage=lev_choice.leverage,
            fee_rate=self.cfg.fee_rate,
            min_qty=rules.min_qty,
            qty_step=rules.step_size,
            available_balance=available,
            max_qty=rules.max_qty or None,
        )

        self.log.info(
            "[PLAN] %s %s: entry ~%.4f | stop %.4f (-%.2f%%) | take %.4f (+%.2f%%) | R:R 1:%.2f | "
            "ATR stop distance %.4f (%.1f x ATR).",
            symbol, direction, st.entry_price, st.stop_price,
            st.stop_distance / st.entry_price * 100.0,
            st.take_price, st.reward_distance / st.entry_price * 100.0, st.risk_reward,
            stop_distance, self.cfg.stop_atr_multiplier,
        )
        self.log.info(
            "[SIZE] %s: risk budget %.2f USDT (%.2f%% of %.2f USDT balance). Order qty %.8g, "
            "notional %.2f USDT, margin %.2f USDT at %dx. Loss at stop incl. fees %.2f USDT (%.2f%% of balance)%s%s.",
            symbol, sizing.risk_budget, self.cfg.risk_per_trade_pct, balance,
            sizing.quantity, sizing.notional, sizing.margin_required, lev_choice.leverage,
            sizing.risk_at_stop, sizing.risk_pct_actual,
            " - capped by available margin" if sizing.capped_by_margin else "",
            " - capped by exchange max quantity" if sizing.capped_by_max_qty else "",
        )

        if sizing.quantity <= 0:
            self.log.info(
                "[SKIP] %s: quantity %.8g is below the exchange minimum lot %s. Trade skipped.",
                symbol, sizing.quantity, rules.min_qty,
            )
            return
        notional_at_mark = sizing.quantity * st.entry_price
        if rules.min_notional > 0 and notional_at_mark < rules.min_notional:
            self.log.info(
                "[SKIP] %s: order notional %.2f USDT is below the exchange minimum %.2f USDT. "
                "Use a larger balance or a wider stop distance.", symbol, notional_at_mark, rules.min_notional,
            )
            return

        cap = float(getattr(self.cfg, "max_open_risk_pct", 0.0) or 0.0)
        if cap > 0.0:
            open_risk = 0.0
            for t in (self.state.open_trades or {}).values():
                open_risk += float(t.get("risk_at_stop_usdt") or 0.0)
            for pe in (self.state.pending_entries or {}).values():
                try:
                    open_risk += float(pe.get("qty", 0.0) or 0.0) * abs(float(pe.get("limit_price", 0.0)) - float(pe.get("stop_price", 0.0)))
                except (TypeError, ValueError):
                    pass
            projected = (open_risk + float(sizing.risk_at_stop)) / balance * 100.0 if balance > 0 else 0.0
            if projected > cap + 1e-9:
                self.log.info(
                    "[SKIP] %s %s signal skipped: total open risk would be %.2f%% of balance "
                    "(open %.2f%% + this %.2f%%), above MAX_OPEN_RISK_PCT=%.2f%%. No order placed.",
                    symbol, direction, projected, open_risk / balance * 100.0 if balance > 0 else 0.0,
                    float(sizing.risk_at_stop) / balance * 100.0 if balance > 0 else 0.0, cap,
                )
                return

        if limit_enabled:
            self._execute_limit_entry(
                symbol, rules, direction, st, vol, lev_choice, sizing, balance, available, last, open_ms=last.open_time
            )
        else:
            self._execute_entry(symbol, rules, direction, mark, vol, lev_choice, sizing, balance, available)

    # ------------------------------------------------------------------ order execution

    def _execute_entry(
        self,
        symbol: str,
        rules: SymbolRules,
        direction: str,
        mark: float,
        vol,
        lev_choice,
        sizing,
        balance: float,
        available: float,
    ) -> None:
        side = "BUY" if direction == "LONG" else "SELL"
        exit_side = "SELL" if direction == "LONG" else "BUY"
        qty_str = format_quantity(sizing.quantity, rules.step_size)
        prefix = self._new_client_id("fb")
        entry_cid = f"{prefix}-e"
        sl_cid = f"{prefix}-sl"
        tp_cid = f"{prefix}-tp"
        maker_rate, taker_rate = self._fee_rates()
        take_mult = self._take_mult()
        take_as_limit = self._use_limit_take()

        # Margin type and leverage are set only here, when the symbol is flat.
        self.client.set_margin_type_isolated(symbol)
        self.client.set_leverage(symbol, lev_choice.leverage)

        entry_time_ms = int(time.time() * 1000)
        try:
            order = self.client.place_market_order(symbol, side, qty_str, entry_cid)
        except BinanceRequestUnknown as exc:
            # The order may or may not exist. Look it up before doing anything else.
            self.log.warning("[%s] Entry order outcome unknown (%s). Checking the order status...", symbol, exc)
            time.sleep(1.5)
            try:
                order = self.client.query_order(symbol, entry_cid)
            except Exception as exc2:
                self.log.error(
                    "[%s] Could not confirm the entry order (%s). Check the position on Binance before restarting.",
                    symbol, exc2,
                )
                return
        except BinanceAPIError as exc:
            self.log.error("[%s] Entry order rejected: %s", symbol, exc)
            return

        filled_qty = float(order.get("executedQty") or 0) or sizing.quantity
        fill_price = float(order.get("avgPrice") or 0) or mark
        if filled_qty <= 0:
            self.log.error("[%s] Entry order returned no filled quantity: %s", symbol, order.get("status"))
            return

        # Rebuild stop/take from the real fill price, same ATR distance.
        stop_distance = vol.atr * self.cfg.stop_atr_multiplier
        try:
            st = calculate_stop_take(
                fill_price, direction, stop_distance, rules.tick_size, take_mult=take_mult
            )
        except ValueError as exc:
            self.log.critical(
                "[%s] Could not build stop/take after fill (%s). Closing the position now.", symbol, exc
            )
            self._emergency_close(symbol, exit_side, format_quantity(filled_qty, rules.step_size))
            return

        actual = calculate_position_size(
            balance=balance,
            risk_pct=self.cfg.risk_per_trade_pct,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            leverage=lev_choice.leverage,
            fee_rate=self.cfg.fee_rate,
            available_balance=available,
        )
        actual_risk = min(actual.risk_budget, filled_qty * actual.loss_per_unit)
        self.log.info(
            "[FILLED] %s %s qty %.8g at %.4f (order %s). Real entry %.4f, stop %.4f, take %.4f, "
            "risk at stop incl. fees %.2f USDT (%.2f%% of balance).",
            symbol, side, filled_qty, fill_price, order.get("orderId"), st.entry_price,
            st.stop_price, st.take_price, actual_risk,
            (actual_risk / balance * 100.0) if balance > 0 else 0.0,
        )

        # Protect the position on the exchange immediately.
        sl_price_str = format_price(st.stop_price, rules.tick_size)
        tp_price_str = format_price(st.take_price, rules.tick_size)
        errors = []
        sl_order = None
        tp_order = None
        try:
            sl_order = self.client.place_stop_market(symbol, exit_side, sl_price_str, sl_cid)
        except BinanceRequestUnknown as exc:
            errors.append(f"stop loss outcome unknown ({exc})")
        except BinanceAPIError as exc:
            errors.append(f"stop loss rejected ({exc})")
        try:
            if take_as_limit:
                tp_order = self._retry_call(
                    "reduce-only take",
                    self.client.place_limit_order,
                    symbol, exit_side, format_quantity(filled_qty, rules.step_size),
                    tp_price_str, tp_cid, post_only=False, reduce_only=True,
                )
            else:
                tp_order = self.client.place_take_profit_market(symbol, exit_side, tp_price_str, tp_cid)
        except BinanceRequestUnknown as exc:
            errors.append(f"take profit outcome unknown ({exc})")
        except BinanceAPIError as exc:
            errors.append(f"take profit rejected ({exc})")

        if errors:
            # Check what really exists on the exchange before closing.
            open_cids = set()
            try:
                open_cids = {str(o.get("clientOrderId")) for o in self.client.open_orders(symbol)}
            except Exception as exc:
                errors.append(f"could not list open orders ({exc})")
            if not (sl_cid in open_cids and tp_cid in open_cids):
                self.log.critical(
                    "[EMERGENCY] %s: position is NOT fully protected: %s. Closing at market now.",
                    symbol, "; ".join(errors),
                )
                self._emergency_close(symbol, exit_side, format_quantity(filled_qty, rules.step_size))
                return
            self.log.warning(
                "[%s] Protection order response had an error (%s) but both orders exist on the exchange.",
                symbol, "; ".join(errors),
            )

        sl_order_id = (sl_order or {}).get("orderId")
        tp_order_id = (tp_order or {}).get("orderId")
        entry_fee_rate = taker_rate  # market entry pays taker
        take_fee_rate = maker_rate if take_as_limit else taker_rate
        expected_entry_fee = entry_fee_rate * filled_qty * st.entry_price
        expected_take_fee = take_fee_rate * filled_qty * st.take_price
        expected_stop_fee = taker_rate * filled_qty * st.stop_price
        self.state.open_trades[symbol] = {
            "direction": direction,
            "qty": filled_qty,
            "entry_price": st.entry_price,
            "stop_price": st.stop_price,
            "take_price": st.take_price,
            "leverage": lev_choice.leverage,
            "entry_time_ms": entry_time_ms,
            "entry_order_id": order.get("orderId"),
            "sl_order_id": sl_order_id,
            "tp_order_id": tp_order_id,
            "entry_fee_rate": entry_fee_rate,
            "take_fee_rate": take_fee_rate,
            "stop_fee_rate": taker_rate,
            "expected_entry_fee_usdt": round(expected_entry_fee, 6),
            "expected_take_fee_usdt": round(expected_take_fee, 6),
            "expected_stop_fee_usdt": round(expected_stop_fee, 6),
            "risk_at_stop_usdt": round(actual_risk, 4),
            "atr": float(vol.atr),
            "stop_distance": float(st.stop_distance),
            "trail_best_price": float(st.entry_price),
        }
        self.state.trades_today += 1
        self._save()
        self._check_open_protection()

        self.log.info(
            "[TRADE OPEN] %s %s | qty %.8g | entry %.4f | STOP %.4f | TAKE %.4f | R:R 1:%.2f | "
            "leverage %dx | risk %.2f USDT (%.2f%%) | stop order %s | take order %s.",
            symbol, direction, filled_qty, st.entry_price, st.stop_price, st.take_price, st.risk_reward,
            lev_choice.leverage, actual_risk,
            (actual_risk / balance * 100.0) if balance > 0 else 0.0,
            sl_order_id if sl_order else "ok", tp_order_id if tp_order else "ok",
        )
        self._trade_event(
            "OPEN",
            symbol=symbol,
            direction=direction,
            qty=filled_qty,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            take_price=st.take_price,
            risk_reward=st.risk_reward,
            risk_budget_usdt=round(sizing.risk_budget, 4),
            risk_at_stop_usdt=round(actual_risk, 4),
            risk_pct_of_balance=round((actual_risk / balance * 100.0) if balance > 0 else 0.0, 4),
            leverage=lev_choice.leverage,
            leverage_reason=lev_choice.reason,
            atr=vol.atr,
            atr_pct=vol.atr_pct,
            swing_pct=vol.swing_pct,
            volatility_pct=lev_choice.volatility_pct,
            notional_usdt=round(filled_qty * st.entry_price, 4),
            margin_usdt=round(filled_qty * st.entry_price / lev_choice.leverage, 4),
            balance_usdt=round(balance, 4),
            entry_order_id=order.get("orderId"),
            stop_order_id=sl_order_id,
            take_order_id=tp_order_id,
            entry_fee_rate=entry_fee_rate,
            take_fee_rate=take_fee_rate,
            stop_fee_rate=taker_rate,
            expected_entry_fee_usdt=round(expected_entry_fee, 6),
            expected_take_fee_usdt=round(expected_take_fee, 6),
            expected_stop_fee_usdt=round(expected_stop_fee, 6),
        )

    # ------------------------------------------------------------------ limit entry

    def _execute_limit_entry(
        self,
        symbol: str,
        rules: SymbolRules,
        direction: str,
        st,
        vol,
        lev_choice,
        sizing,
        balance: float,
        available: float,
        last: Candle,
        open_ms: Optional[int] = None,
    ) -> None:
        """Place a post-only limit entry at the strategy level; monitor it later."""
        side = "BUY" if direction == "LONG" else "SELL"
        qty_str = format_quantity(sizing.quantity, rules.step_size)
        prefix = self._new_client_id("fbl")
        entry_cid = f"{prefix}-e"
        maker_rate, taker_rate = self._fee_rates()
        take_mult = self._take_mult()

        self.client.set_margin_type_isolated(symbol)
        self.client.set_leverage(symbol, lev_choice.leverage)
        price_str = format_price(st.entry_price, rules.tick_size)
        try:
            order = self._retry_call(
                "post-only limit entry",
                self.client.place_limit_order,
                symbol, side, qty_str, price_str, entry_cid, post_only=True,
            )
        except BinanceRequestUnknown as exc:
            self.log.warning(
                "[%s] Limit entry outcome unknown (%s). Checking the order status...", symbol, exc
            )
            time.sleep(1.5)
            try:
                order = self.client.query_order(symbol, entry_cid)
            except Exception as exc2:
                self.log.error(
                    "[%s] Could not confirm the limit entry (%s). Check open orders on Binance before restarting.",
                    symbol, exc2,
                )
                return
        except BinanceAPIError as exc:
            if self._is_routine_post_only_reject(exc):
                self.log.warning(
                    "[%s] Post-only limit entry rejected (routine no-fill): %s. No position and no fee.",
                    symbol, exc,
                )
            else:
                self.log.warning("[%s] Post-only limit entry rejected: %s. No position and no fee.", symbol, exc)
            # Drop any phantom pending entry that never reached the exchange and
            # mark this bar as handled so the bot does not hammer the same signal.
            pending_map = getattr(self.state, "pending_entries", None)
            if isinstance(pending_map, dict):
                pending_map.pop(symbol, None)
            bar_open = last.open_time if last is not None else open_ms
            if bar_open is not None:
                self._last_processed[symbol] = bar_open
            self._save()
            return

        status = str(order.get("status", "")).upper()
        if status == "FILLED":
            filled_qty = float(order.get("executedQty") or 0) or sizing.quantity
            fill_price = float(order.get("avgPrice") or 0) or st.entry_price
            self._finish_entry_after_fill(
                symbol, rules, direction, order, filled_qty, fill_price,
                atr=vol.atr, atr_pct=vol.atr_pct, swing_pct=vol.swing_pct,
                leverage=lev_choice.leverage, lev_reason=lev_choice.reason,
                volatility_pct=getattr(lev_choice, "volatility_pct", None),
                balance=balance, risk_budget=sizing.risk_budget,
                entry_fee_rate=maker_rate, entry_time_ms=int(time.time() * 1000),
            )
            return

        tf_ms = timeframe_ms(self.cfg.timeframe)
        entry_bar_open_ms = last.open_time + tf_ms
        pending = {
            "direction": direction,
            "qty": sizing.quantity,
            "limit_price": st.entry_price,
            "stop_price": st.stop_price,
            "take_price": st.take_price,
            "leverage": lev_choice.leverage,
            "lev_reason": lev_choice.reason,
            "volatility_pct": getattr(lev_choice, "volatility_pct", None),
            "atr": vol.atr,
            "atr_pct": vol.atr_pct,
            "swing_pct": vol.swing_pct,
            "risk_budget": sizing.risk_budget,
            "risk_at_stop_usdt": round(sizing.risk_at_stop, 4),
            "balance_before": balance,
            "risk_pct_of_balance": sizing.risk_pct_actual,
            "entry_client_id": entry_cid,
            "entry_order_id": order.get("orderId"),
            "signal_time_ms": last.open_time,
            "entry_bar_open_ms": entry_bar_open_ms,
            "bar_close_time_ms": last.open_time + 2 * tf_ms - 1,
            "entry_fee_rate": maker_rate,
        }
        self.state.pending_entries[symbol] = pending
        self._save()
        self.log.info(
            "[LIMIT ENTRY] %s %s post-only LIMIT qty %.8g at %.4f (order %s). Stays pending until "
            "filled; the stop %.4f and take %.4f are placed only after a fill.",
            symbol, side, sizing.quantity, st.entry_price, order.get("orderId"),
            st.stop_price, st.take_price,
        )

    def _finish_entry_after_fill(
        self,
        symbol: str,
        rules: SymbolRules,
        direction: str,
        order: dict,
        filled_qty: float,
        fill_price: float,
        *,
        atr: float,
        atr_pct: float,
        swing_pct: float,
        leverage: int,
        lev_reason: str,
        volatility_pct,
        balance: float,
        risk_budget: float,
        entry_fee_rate: float,
        entry_time_ms: int,
    ) -> None:
        """Build stop/take from the real fill and protect the position on the exchange."""
        exit_side = "SELL" if direction == "LONG" else "BUY"
        side = "BUY" if direction == "LONG" else "SELL"
        maker_rate, taker_rate = self._fee_rates()
        take_mult = self._take_mult()
        take_as_limit = self._use_limit_take()
        stop_distance = atr * self.cfg.stop_atr_multiplier
        try:
            st = calculate_stop_take(
                fill_price, direction, stop_distance, rules.tick_size, take_mult=take_mult
            )
        except ValueError as exc:
            self.log.critical(
                "[%s] Could not build stop/take after fill (%s). Closing the position now.", symbol, exc
            )
            self._emergency_close(symbol, exit_side, format_quantity(filled_qty, rules.step_size))
            return

        actual = calculate_position_size(
            balance=balance,
            risk_pct=self.cfg.risk_per_trade_pct,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            leverage=leverage,
            fee_rate=self.cfg.fee_rate,
            available_balance=balance,
        )
        actual_risk = min(actual.risk_budget, filled_qty * actual.loss_per_unit)
        self.log.info(
            "[FILLED] %s %s qty %.8g at %.4f (order %s). Real entry %.4f, stop %.4f, take %.4f, "
            "risk at stop incl. fees %.2f USDT (%.2f%% of balance).",
            symbol, side, filled_qty, fill_price, order.get("orderId"), st.entry_price,
            st.stop_price, st.take_price, actual_risk,
            (actual_risk / balance * 100.0) if balance > 0 else 0.0,
        )

        prefix = self._new_client_id("fb")
        sl_cid = f"{prefix}-sl"
        tp_cid = f"{prefix}-tp"
        sl_price_str = format_price(st.stop_price, rules.tick_size)
        tp_price_str = format_price(st.take_price, rules.tick_size)

        # Adopt protection that already exists on the exchange (for example a
        # position that filled between two cycles and was protected by hand)
        # instead of placing duplicates.
        existing_orders = list(self.client.open_orders(symbol)) + list(self.client.open_algo_orders(symbol))
        has_sl, has_tp = _has_protection(existing_orders)
        adopt_sl_id = None
        adopt_tp_id = None
        adopt_stop_price = None
        adopt_take_price = None
        for o in existing_orders:
            otype = _order_type(o)
            if otype == "STOP_MARKET" and str(o.get("closePosition", "")).lower() == "true":
                if adopt_stop_price is None:
                    adopt_stop_price = float(o.get("triggerPrice") or o.get("stopPrice") or 0)
                if adopt_sl_id is None:
                    adopt_sl_id = o.get("algoId") or o.get("orderId") or o.get("algoOrderId")
            elif otype == "TAKE_PROFIT_MARKET" and str(o.get("closePosition", "")).lower() == "true":
                if adopt_take_price is None:
                    adopt_take_price = float(o.get("triggerPrice") or o.get("stopPrice") or 0)
                if adopt_tp_id is None:
                    adopt_tp_id = o.get("algoId") or o.get("orderId") or o.get("algoOrderId")
            elif otype == "LIMIT" and str(o.get("reduceOnly", "")).lower() == "true":
                if adopt_take_price is None:
                    adopt_take_price = float(o.get("price") or 0)
                if adopt_tp_id is None:
                    adopt_tp_id = o.get("orderId") or o.get("algoId") or o.get("algoOrderId")

        errors = []
        sl_order = None
        tp_order = None
        if not has_sl:
            try:
                sl_order = self.client.place_stop_market(symbol, exit_side, sl_price_str, sl_cid)
            except BinanceRequestUnknown as exc:
                errors.append(f"stop loss outcome unknown ({exc})")
            except BinanceAPIError as exc:
                errors.append(f"stop loss rejected ({exc})")
        if not has_tp:
            try:
                if take_as_limit:
                    tp_order = self._retry_call(
                        "reduce-only take",
                        self.client.place_limit_order,
                        symbol, exit_side, format_quantity(filled_qty, rules.step_size),
                        tp_price_str, tp_cid, post_only=False, reduce_only=True,
                    )
                else:
                    tp_order = self.client.place_take_profit_market(symbol, exit_side, tp_price_str, tp_cid)
            except BinanceRequestUnknown as exc:
                errors.append(f"take profit outcome unknown ({exc})")
            except BinanceAPIError as exc:
                errors.append(f"take profit rejected ({exc})")

        if errors:
            orders_after = list(self.client.open_orders(symbol)) + list(self.client.open_algo_orders(symbol))
            ok_sl, ok_tp = _has_protection(orders_after)
            if not (ok_sl and ok_tp):
                self.log.critical(
                    "[EMERGENCY] %s: position is NOT fully protected: %s. Closing at market now.",
                    symbol, "; ".join(errors),
                )
                self._emergency_close(symbol, exit_side, format_quantity(filled_qty, rules.step_size))
                return

        if has_sl:
            sl_order_id = adopt_sl_id
            final_stop_price = adopt_stop_price if (adopt_stop_price and adopt_stop_price > 0) else st.stop_price
        else:
            sl_order_id = (sl_order or {}).get("algoId") or (sl_order or {}).get("orderId")
            final_stop_price = st.stop_price
        if has_tp:
            tp_order_id = adopt_tp_id
            final_take_price = adopt_take_price if (adopt_take_price and adopt_take_price > 0) else st.take_price
        else:
            tp_order_id = (tp_order or {}).get("algoId") or (tp_order or {}).get("orderId")
            final_take_price = st.take_price

        take_fee_rate = maker_rate if take_as_limit else taker_rate
        if final_stop_price != st.stop_price:
            adopted_loss_per_unit = abs(st.entry_price - final_stop_price) + taker_rate * (st.entry_price + final_stop_price)
            actual_risk = min(actual.risk_budget, filled_qty * adopted_loss_per_unit)
        expected_entry_fee = entry_fee_rate * filled_qty * st.entry_price
        expected_take_fee = take_fee_rate * filled_qty * final_take_price
        expected_stop_fee = taker_rate * filled_qty * final_stop_price
        self.state.open_trades[symbol] = {
            "direction": direction,
            "qty": filled_qty,
            "entry_price": st.entry_price,
            "stop_price": final_stop_price,
            "take_price": final_take_price,
            "leverage": leverage,
            "entry_time_ms": entry_time_ms,
            "entry_order_id": order.get("orderId"),
            "sl_order_id": sl_order_id,
            "tp_order_id": tp_order_id,
            "entry_fee_rate": entry_fee_rate,
            "take_fee_rate": take_fee_rate,
            "stop_fee_rate": taker_rate,
            "expected_entry_fee_usdt": round(expected_entry_fee, 6),
            "expected_take_fee_usdt": round(expected_take_fee, 6),
            "expected_stop_fee_usdt": round(expected_stop_fee, 6),
            "risk_at_stop_usdt": round(actual_risk, 4),
            "atr": float(atr),
            "stop_distance": float(abs(st.entry_price - final_stop_price)),
            "trail_best_price": float(st.entry_price),
        }
        self.state.trades_today += 1
        self._save()
        self._check_open_protection()
        self.log.info(
            "[TRADE OPEN] %s %s | qty %.8g | entry %.4f | STOP %.4f | TAKE %.4f | R:R 1:%.2f | "
            "leverage %dx | risk %.2f USDT (%.2f%%) | stop order %s | take order %s.",
            symbol, direction, filled_qty, st.entry_price, st.stop_price, st.take_price, st.risk_reward,
            leverage, actual_risk, (actual_risk / balance * 100.0) if balance > 0 else 0.0,
            sl_order_id if sl_order else "ok", tp_order_id if tp_order else "ok",
        )
        self._trade_event(
            "OPEN",
            symbol=symbol,
            direction=direction,
            qty=filled_qty,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            take_price=st.take_price,
            risk_reward=st.risk_reward,
            risk_budget_usdt=round(risk_budget, 4),
            risk_at_stop_usdt=round(actual_risk, 4),
            risk_pct_of_balance=round((actual_risk / balance * 100.0) if balance > 0 else 0.0, 4),
            leverage=leverage,
            leverage_reason=lev_reason,
            atr=atr,
            atr_pct=atr_pct,
            swing_pct=swing_pct,
            volatility_pct=volatility_pct,
            notional_usdt=round(filled_qty * st.entry_price, 4),
            margin_usdt=round(filled_qty * st.entry_price / leverage, 4),
            balance_usdt=round(balance, 4),
            entry_order_id=order.get("orderId"),
            stop_order_id=sl_order_id,
            take_order_id=tp_order_id,
            entry_fee_rate=entry_fee_rate,
            take_fee_rate=take_fee_rate,
            stop_fee_rate=taker_rate,
            expected_entry_fee_usdt=round(expected_entry_fee, 6),
            expected_take_fee_usdt=round(expected_take_fee, 6),
            expected_stop_fee_usdt=round(expected_stop_fee, 6),
        )

    def _reconcile_pending_entries(self) -> None:
        """Reconcile resting limit entries against the exchange.

        Unlike the runtime tracker, this never cancels a resting order and never
        runs a market fallback. Filled or partially filled entries are finalised
        (stop and take placed, or adopted if protection already exists); terminal
        entries are dropped; open entries are kept in pending.
        """
        pending_map = getattr(self.state, "pending_entries", None)
        if not pending_map:
            return
        for symbol in list(pending_map.keys()):
            p = pending_map.get(symbol)
            if not isinstance(p, dict):
                pending_map.pop(symbol, None)
                self._save()
                continue
            self._finalize_pending_if_filled(symbol, p)

    def _finalize_pending_if_filled(self, symbol: str, p: dict) -> int:
        """Finalise a pending entry when it has (partially) filled.

        Returns 1 when a fill was finalised, -1 when the entry was dropped, and
        0 when it is still open (or could not be queried).
        """
        rules = self.rules.get(symbol)
        if rules is None:
            try:
                rules = self.client.symbol_rules(symbol)
            except Exception:
                rules = None
        if rules is not None:
            self.rules[symbol] = rules
        pending_map = self.state.pending_entries
        maker_rate, taker_rate = self._fee_rates()
        try:
            order = self.client.query_order(symbol, p["entry_client_id"])
        except BinanceAPIError as exc:
            if exc.code == -2013:  # order never reached the book
                pending_map.pop(symbol, None)
                self._save()
                self.log.info(
                    "[MISSED] %s limit entry %s not found on the exchange. No position and no fee.",
                    symbol, p["entry_client_id"],
                )
                return -1
            self.log.warning("[LIMIT] %s: could not query entry order: %s", symbol, exc)
            return 0
        except Exception as exc:
            self.log.warning("[LIMIT] %s: could not query entry order: %s", symbol, exc)
            return 0

        status = str(order.get("status", "")).upper()
        executed_qty = float(order.get("executedQty") or 0)
        if status == "PARTIALLY_FILLED" or (status in ("CANCELED",) and executed_qty > 0):
            if status == "PARTIALLY_FILLED":
                try:
                    self.client.cancel_order(symbol, p["entry_client_id"])
                    self.log.info("[PARTIAL FILL] %s cancelled the unfilled remainder of the limit entry.", symbol)
                except Exception as exc:
                    self.log.warning("[PARTIAL FILL] %s: could not cancel remainder: %s", symbol, exc)
                try:
                    order = self.client.query_order(symbol, p["entry_client_id"])
                except Exception:
                    pass
                status = str(order.get("status", "")).upper()
                executed_qty = float(order.get("executedQty") or 0) or executed_qty
            if executed_qty > 0:
                filled_qty = executed_qty
                fill_price = float(order.get("avgPrice") or 0) or p["limit_price"]
                self.log.info(
                    "[PARTIAL FILL] %s limit entry filled %.8g of %.8g at %.4f. Sizing stop/take on the real filled quantity.",
                    symbol, filled_qty, p["qty"], fill_price,
                )
                pending_map.pop(symbol, None)
                self._finish_entry_after_fill(
                    symbol, rules, p["direction"], order, filled_qty, fill_price,
                    atr=p["atr"], atr_pct=p["atr_pct"], swing_pct=p["swing_pct"],
                    leverage=p["leverage"], lev_reason=p.get("lev_reason", ""),
                    volatility_pct=p.get("volatility_pct"), balance=p["balance_before"],
                    risk_budget=p["risk_budget"], entry_fee_rate=p.get("entry_fee_rate", maker_rate),
                    entry_time_ms=int(order.get("updateTime") or time.time() * 1000),
                )
                return 1
        if status == "FILLED":
            filled_qty = float(order.get("executedQty") or 0) or p["qty"]
            fill_price = float(order.get("avgPrice") or 0) or p["limit_price"]
            pending_map.pop(symbol, None)
            self._finish_entry_after_fill(
                symbol, rules, p["direction"], order, filled_qty, fill_price,
                atr=p["atr"], atr_pct=p["atr_pct"], swing_pct=p["swing_pct"],
                leverage=p["leverage"], lev_reason=p.get("lev_reason", ""),
                volatility_pct=p.get("volatility_pct"), balance=p["balance_before"],
                risk_budget=p["risk_budget"], entry_fee_rate=p.get("entry_fee_rate", maker_rate),
                entry_time_ms=int(order.get("updateTime") or time.time() * 1000),
            )
            return 1
        if status in ("CANCELED", "EXPIRED", "REJECTED"):
            pending_map.pop(symbol, None)
            self._save()
            self.log.info(
                "[MISSED] %s limit entry ended with status %s. No position and no fee.",
                symbol, status,
            )
            return -1

        # Still open: keep it in pending and leave the live order on the book.
        return 0

    def _track_pending_entries(self, allow_fallback: bool = False) -> int:
        """Follow resting limit entries. Returns how many became filled positions."""
        pending_map = getattr(self.state, "pending_entries", None)
        if not pending_map:
            return 0
        filled_count = 0
        maker_rate, taker_rate = self._fee_rates()
        for symbol in list(pending_map.keys()):
            p = pending_map.get(symbol)
            if not isinstance(p, dict):
                pending_map.pop(symbol, None)
                self._save()
                continue
            rules = self.rules.get(symbol) or self.client.symbol_rules(symbol)
            self.rules[symbol] = rules
            result = self._finalize_pending_if_filled(symbol, p)
            if result == 1:
                filled_count += 1
                continue
            if result == -1:
                continue
            # Still pending: re-query for the bar-close handling below.
            try:
                order = self.client.query_order(symbol, p["entry_client_id"])
            except Exception:
                continue

            now_ms = int(time.time() * 1000)
            if now_ms <= int(p["bar_close_time_ms"]):
                continue  # still resting inside the entry bar

            # The entry bar closed and the limit order is still open: cancel it.
            try:
                self.client.cancel_order(symbol, p["entry_client_id"])
            except Exception as exc:
                self.log.warning("[LIMIT] %s: could not cancel limit entry: %s", symbol, exc)
            try:
                order_after = self.client.query_order(symbol, p["entry_client_id"])
            except Exception:
                order_after = order
            if str(order_after.get("status", "")).upper() == "FILLED":
                filled_qty = float(order_after.get("executedQty") or 0) or p["qty"]
                fill_price = float(order_after.get("avgPrice") or 0) or p["limit_price"]
                pending_map.pop(symbol, None)
                self._finish_entry_after_fill(
                    symbol, rules, p["direction"], order_after, filled_qty, fill_price,
                    atr=p["atr"], atr_pct=p["atr_pct"], swing_pct=p["swing_pct"],
                    leverage=p["leverage"], lev_reason=p.get("lev_reason", ""),
                    volatility_pct=p.get("volatility_pct"), balance=p["balance_before"],
                    risk_budget=p["risk_budget"], entry_fee_rate=p.get("entry_fee_rate", maker_rate),
                    entry_time_ms=int(order_after.get("updateTime") or time.time() * 1000),
                )
                filled_count += 1
                continue

            fallback = False
            if allow_fallback:
                try:
                    cs = [
                        c for c in self.client.klines(symbol, self.cfg.timeframe, limit=4)
                        if c.closed and c.open_time == int(p["entry_bar_open_ms"])
                    ]
                    if cs:
                        close = cs[-1].close
                        if p["direction"] == "LONG" and close < p["limit_price"]:
                            fallback = True
                        elif p["direction"] == "SHORT" and close > p["limit_price"]:
                            fallback = True
                except Exception as exc:
                    self.log.warning("[LIMIT] %s: could not read the entry bar: %s", symbol, exc)
            pending_map.pop(symbol, None)
            self._save()
            if not fallback:
                self.log.info(
                    "[MISSED] %s limit entry at %.4f was not filled and the bar did not close "
                    "through the level. No position and no fee.",
                    symbol, p["limit_price"],
                )
                continue

            # Market fallback: the bar closed through the limit level without a fill.
            try:
                mark = self.client.mark_price(symbol)
                stop_distance = p["atr"] * self.cfg.stop_atr_multiplier
                st = calculate_stop_take(
                    mark, p["direction"], stop_distance, rules.tick_size, take_mult=self._take_mult()
                )
                sizing = calculate_position_size(
                    balance=p["balance_before"],
                    risk_pct=self.cfg.risk_per_trade_pct,
                    entry_price=st.entry_price,
                    stop_price=st.stop_price,
                    leverage=p["leverage"],
                    fee_rate=self.cfg.fee_rate,
                    min_qty=rules.min_qty,
                    qty_step=rules.step_size,
                    available_balance=p["balance_before"],
                    max_qty=rules.max_qty or None,
                )
                if sizing.quantity <= 0:
                    raise ValueError("fallback quantity is below the minimum lot")
                notional = sizing.quantity * st.entry_price
                if rules.min_notional > 0 and notional < rules.min_notional:
                    raise ValueError("fallback notional below exchange minimum")
                side = "BUY" if p["direction"] == "LONG" else "SELL"
                order = self.client.place_market_order(
                    symbol, side, format_quantity(sizing.quantity, rules.step_size),
                    self._new_client_id("fbf") + "-e",
                )
                filled_qty = float(order.get("executedQty") or 0) or sizing.quantity
                fill_price = float(order.get("avgPrice") or 0) or mark
                self.log.warning(
                    "[LIMIT FALLBACK] %s: bar closed through %.4f. Market entry qty %.8g at %.4f.",
                    symbol, p["limit_price"], filled_qty, fill_price,
                )
                self._finish_entry_after_fill(
                    symbol, rules, p["direction"], order, filled_qty, fill_price,
                    atr=p["atr"], atr_pct=p["atr_pct"], swing_pct=p["swing_pct"],
                    leverage=p["leverage"], lev_reason=p.get("lev_reason", ""),
                    volatility_pct=p.get("volatility_pct"), balance=p["balance_before"],
                    risk_budget=sizing.risk_budget, entry_fee_rate=taker_rate,
                    entry_time_ms=int(time.time() * 1000),
                )
                filled_count += 1
            except Exception as exc:
                self.log.error("[LIMIT FALLBACK] %s: market fallback failed: %s", symbol, exc)
        return filled_count
