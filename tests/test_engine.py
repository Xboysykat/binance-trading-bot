"""End-to-end engine test against an in-memory fake exchange (no network)."""

import json
import logging
import time
from types import SimpleNamespace

import pytest

from futures_bot.engine import TradingEngine
from futures_bot.exchange import BinanceAPIError, BinanceRequestUnknown, SymbolRules
from futures_bot.indicators import Candle, market_volatility
from futures_bot.risk import select_leverage
from futures_bot.state import BotState, StateStore
from futures_bot.strategy import ema_cross_signal


def make_config(tmp_path):
    return SimpleNamespace(
        mode="testnet",
        base_url="https://testnet.binancefuture.com",
        api_key="dummy-key-value",
        api_secret="dummy-secret-value",
        is_live=False,
        symbols=("BTCUSDT",),
        timeframe="15m",
        risk_per_trade_pct=2.0,
        max_leverage=5,
        daily_loss_limit_pct=5.0,
        max_consecutive_losses=3,
        max_drawdown_pct=10.0,
        stop_atr_multiplier=1.5,
        trail_stop_enabled=False,
        trail_trigger_r=0.3,
        trail_atr_mult=1.0,
        strategy="ema_cross",
        htf_timeframe="4h",
        htf_ema_period=50,
        adx_period=14,
        adx_min=20.0,
        donchian_lookback=20,
        ema_fast=9,
        ema_slow=21,
        atr_period=14,
        loop_seconds=20,
        fee_rate=0.0005,
        log_dir=str(tmp_path / "logs"),
        state_file=str(tmp_path / "state" / "state.json"),
    )


def cross_candles(direction="LONG"):
    if direction == "LONG":
        closes = [130.0 - 0.5 * i for i in range(30)] + [115.0 + 2.0 * i for i in range(25)]
    else:
        closes = [70.0 + 0.5 * i for i in range(30)] + [85.0 - 2.0 * i for i in range(25)]
    candles = []
    for i, close in enumerate(closes):
        open_ = closes[i - 1] if i > 0 else close
        candles.append(
            Candle(
                open_time=i * 900_000,
                open=open_,
                high=max(open_, close) + 0.2,
                low=min(open_, close) - 0.2,
                close=close,
                volume=100.0,
                close_time=i * 900_000 + 899_999,
                closed=True,
            )
        )
    cross_at = next(i for i in range(len(candles)) if ema_cross_signal(candles[: i + 1], 9, 21) == direction)
    closed = candles[: cross_at + 1]
    # Add the still-forming candle: the engine must ignore it.
    last = closed[-1]
    forming = Candle(
        open_time=last.open_time + 900_000,
        open=last.close,
        high=last.close + 50.0,
        low=last.close - 50.0,
        close=last.close + 40.0,
        volume=1.0,
        close_time=last.close_time + 900_000,
        closed=False,
    )
    return closed + [forming]


class FakeClient:
    def __init__(self, candles, mark, balance=1000.0):
        self.candles = candles
        self.mark = mark
        self.balance = balance
        self.position = 0.0
        self.orders = []           # every order request
        self.protective = []       # open protective orders
        self.by_cid = {}           # limit entry orders by client id
        self.leverage_calls = []
        self.margin_calls = []
        self.close_calls = []
        self.income_items = []
        self.trades = []
        self.fail_stop = False
        self.fail_stop_unknown = False
        self.dual = False
        self._order_id = 100
        self.rules = SymbolRules(
            symbol="BTCUSDT", status="TRADING", tick_size=0.1, step_size=0.001,
            min_qty=0.001, max_qty=1000.0, min_notional=20.0,
        )

    # public
    def ping(self):
        return None

    def sync_time(self):
        return None

    def dual_side_position(self):
        return self.dual

    def symbol_rules(self, symbol):
        return self.rules

    def klines(self, symbol, interval, limit=200):
        return self.candles[-limit:]

    def mark_price(self, symbol):
        return self.mark

    # signed
    def account(self):
        return {"totalMarginBalance": str(self.balance), "availableBalance": str(self.balance)}

    def income(self, start_time, limit=1000):
        return list(self.income_items)

    def position_amt(self, symbol):
        return self.position

    def open_orders(self, symbol):
        out = []
        for o in self.protective:
            item = {
                "type": o["type"], "closePosition": o.get("closePosition", "false"),
                "clientOrderId": o["newClientOrderId"], "reduceOnly": o.get("reduceOnly", "false"),
            }
            if "stopPrice" in o:
                item["triggerPrice"] = o["stopPrice"]
                item["stopPrice"] = o["stopPrice"]
            if "price" in o:
                item["price"] = o["price"]
            out.append(item)
        return out

    def open_algo_orders(self, symbol):
        out = []
        for o in self.protective:
            item = {
                "algoId": o["orderId"], "clientOrderId": o["newClientOrderId"], "type": o["type"],
                "closePosition": o.get("closePosition", "false"), "reduceOnly": o.get("reduceOnly", "false"),
            }
            if "stopPrice" in o:
                item["triggerPrice"] = o["stopPrice"]
                item["stopPrice"] = o["stopPrice"]
            if "price" in o:
                item["price"] = o["price"]
            out.append(item)
        return out

    def set_margin_type_isolated(self, symbol):
        self.margin_calls.append(symbol)

    def set_leverage(self, symbol, leverage):
        self.leverage_calls.append((symbol, leverage))
        return {"leverage": leverage}

    def place_market_order(self, symbol, side, quantity, new_client_order_id):
        self._order_id += 1
        qty = float(quantity)
        self.position += qty if side == "BUY" else -qty
        self.orders.append({
            "kind": "ENTRY", "symbol": symbol, "side": side, "type": "MARKET",
            "quantity": quantity, "client_id": new_client_order_id, "orderId": self._order_id,
        })
        return {"orderId": self._order_id, "avgPrice": f"{self.mark:.4f}", "executedQty": quantity, "status": "FILLED"}

    def _protection(self, symbol, side, stop_price, cid, order_type, kind):
        self._order_id += 1
        self.protective.append({
            "type": order_type, "newClientOrderId": cid, "side": side, "stopPrice": stop_price,
            "closePosition": "true", "orderId": self._order_id,
        })
        self.orders.append({
            "kind": kind, "symbol": symbol, "side": side, "type": order_type,
            "stopPrice": stop_price, "closePosition": "true", "client_id": cid, "orderId": self._order_id,
        })
        return {"orderId": self._order_id, "status": "NEW"}

    def place_stop_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        if self.fail_stop_unknown:
            raise BinanceRequestUnknown("simulated timeout")
        if self.fail_stop:
            raise BinanceAPIError("Order would immediately trigger. (code -2021, HTTP 400)", -2021, 400)
        return self._protection(symbol, side, stop_price, new_client_order_id, "STOP_MARKET", "STOP")

    def place_take_profit_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        return self._protection(symbol, side, stop_price, new_client_order_id, "TAKE_PROFIT_MARKET", "TAKE")

    def place_limit_order(self, symbol, side, quantity, price, new_client_order_id,
                          post_only=False, reduce_only=False):
        self._order_id += 1
        if reduce_only:
            self.protective.append({
                "type": "LIMIT", "newClientOrderId": new_client_order_id, "side": side,
                "price": price, "reduceOnly": "true", "quantity": quantity, "closePosition": "false",
            })
            self.orders.append({
                "kind": "TAKE_LIMIT", "symbol": symbol, "side": side, "type": "LIMIT",
                "price": price, "quantity": quantity, "reduceOnly": "true",
                "client_id": new_client_order_id, "orderId": self._order_id,
            })
            return {"orderId": self._order_id, "status": "NEW", "price": price}
        order = {
            "orderId": self._order_id, "status": "NEW", "executedQty": "0", "avgPrice": "0",
            "price": price, "quantity": quantity, "side": side, "type": "LIMIT",
        }
        self.by_cid[new_client_order_id] = order
        self.orders.append({
            "kind": "LIMIT_ENTRY", "symbol": symbol, "side": side, "type": "LIMIT",
            "price": price, "quantity": quantity, "timeInForce": "GTX" if post_only else "GTC",
            "client_id": new_client_order_id, "orderId": self._order_id,
        })
        return dict(order)

    def cancel_order(self, symbol, client_order_id):
        if client_order_id in self.by_cid:
            self.by_cid[client_order_id]["status"] = "CANCELED"
            return dict(self.by_cid[client_order_id])
        raise BinanceAPIError("Order does not exist.", -2013, 400)

    def query_order(self, symbol, client_order_id):
        if client_order_id in self.by_cid:
            return dict(self.by_cid[client_order_id])
        for order in self.orders:
            if order["client_id"] == client_order_id:
                return {"orderId": order["orderId"], "avgPrice": f"{self.mark:.4f}", "executedQty": order.get("quantity", "0"), "status": "FILLED"}
        raise BinanceAPIError("Order does not exist.", -2013, 400)

    def cancel_all_orders(self, symbol):
        self.protective = []

    def cancel_algo_order(self, symbol, algo_id):
        self.protective = [o for o in self.protective if o.get("orderId") != algo_id]

    def close_position_market(self, symbol, side, quantity, new_client_order_id):
        self._order_id += 1
        qty = float(quantity)
        self.position += qty if side == "BUY" else -qty
        self.close_calls.append({"symbol": symbol, "side": side, "quantity": quantity})
        return {"orderId": self._order_id, "status": "FILLED"}

    def user_trades(self, symbol, start_time, limit=100):
        return [t for t in self.trades if t["time"] >= start_time]


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


def make_logger():
    logger = logging.getLogger("test_engine")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
    handler = ListHandler()
    logger.addHandler(handler)
    return logger, handler


def make_engine(tmp_path, fake, state=None):
    cfg = make_config(tmp_path)
    store = StateStore(cfg.state_file)
    if state is not None:
        store.save(state)
    logger, handler = make_logger()
    engine = TradingEngine(cfg, fake, store, logger)
    engine.startup()
    return engine, handler, store


def test_long_entry_sets_two_percent_risk_and_one_to_two_protection(tmp_path):
    candles = cross_candles("LONG")
    mark = candles[-2].close
    fake = FakeClient(candles, mark=mark, balance=1000.0)
    engine, handler, store = make_engine(tmp_path, fake)

    engine._step()

    entry = [o for o in fake.orders if o["kind"] == "ENTRY"]
    stop = [o for o in fake.orders if o["kind"] == "STOP"]
    take = [o for o in fake.orders if o["kind"] == "TAKE"]
    assert len(entry) == 1 and len(stop) == 1 and len(take) == 1
    assert entry[0]["side"] == "BUY" and entry[0]["type"] == "MARKET"
    assert stop[0]["side"] == "SELL" and stop[0]["type"] == "STOP_MARKET" and stop[0]["closePosition"] == "true"
    assert take[0]["side"] == "SELL" and take[0]["type"] == "TAKE_PROFIT_MARKET" and take[0]["closePosition"] == "true"

    closed = [c for c in candles if c.closed]
    vol = market_volatility(closed, 14)
    expected_lev = select_leverage(vol.atr_pct, vol.swing_pct, 5)
    assert fake.leverage_calls == [("BTCUSDT", expected_lev.leverage)]
    assert fake.margin_calls == ["BTCUSDT"]

    entry_price = float(f"{mark:.4f}")
    stop_price = float(stop[0]["stopPrice"])
    take_price = float(take[0]["stopPrice"])
    qty = float(entry[0]["quantity"])

    # 1:2 reward-to-risk (prices are rounded to the 0.1 tick, so allow one tick).
    risk_distance = entry_price - stop_price
    reward_distance = take_price - entry_price
    assert risk_distance == pytest.approx(1.5 * vol.atr, abs=0.1)
    assert reward_distance == pytest.approx(2.0 * risk_distance, abs=0.11)
    assert reward_distance >= 2.0 * risk_distance - 1e-9
    for price in (stop_price, take_price):
        assert price == pytest.approx(round(price / 0.1) * 0.1, abs=1e-9)

    # Total loss at the stop (price loss + fees) never exceeds 2% of balance.
    total_loss = qty * risk_distance + qty * 0.0005 * (entry_price + stop_price)
    assert total_loss <= 1000.0 * 0.02 + 1e-6
    assert total_loss > 15.0  # sizing uses most of the budget, not a tiny slice
    assert 1 <= expected_lev.leverage <= 5

    # State and logs.
    saved = store.load()
    assert "BTCUSDT" in saved.open_trades
    trade = saved.open_trades["BTCUSDT"]
    assert trade["stop_price"] == stop_price and trade["take_price"] == take_price
    assert saved.trades_today == 1
    messages = "\n".join(handler.records)
    assert "[SIGNAL] BTCUSDT LONG" in messages
    assert "[LEVERAGE] BTCUSDT: " in messages and "Chosen leverage:" in messages
    assert "[TRADE OPEN] BTCUSDT LONG" in messages

    # Second loop on the same candle and an open position: no new orders.
    engine._step()
    assert len(fake.orders) == 3


def test_short_entry_uses_sell_and_symmetric_prices(tmp_path):
    candles = cross_candles("SHORT")
    mark = candles[-2].close
    fake = FakeClient(candles, mark=mark, balance=500.0)
    engine, _, _ = make_engine(tmp_path, fake)

    engine._step()

    entry = [o for o in fake.orders if o["kind"] == "ENTRY"]
    stop = [o for o in fake.orders if o["kind"] == "STOP"]
    take = [o for o in fake.orders if o["kind"] == "TAKE"]
    assert len(entry) == len(stop) == len(take) == 1
    assert entry[0]["side"] == "SELL"
    assert stop[0]["side"] == "BUY" and take[0]["side"] == "BUY"
    entry_price = float(f"{mark:.4f}")
    stop_price = float(stop[0]["stopPrice"])
    take_price = float(take[0]["stopPrice"])
    assert stop_price > entry_price > take_price
    assert entry_price - take_price == pytest.approx(2.0 * (stop_price - entry_price), abs=0.11)
    qty = float(entry[0]["quantity"])
    assert qty * (stop_price - entry_price) + qty * 0.0005 * (entry_price + stop_price) <= 500.0 * 0.02 + 1e-6


def test_missing_stop_order_triggers_emergency_close(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    fake.fail_stop = True
    engine, handler, store = make_engine(tmp_path, fake)

    engine._step()

    assert len(fake.close_calls) == 1
    assert fake.close_calls[0]["side"] == "SELL"
    assert fake.position == pytest.approx(0.0)
    saved = store.load()
    assert saved.open_trades == {}
    messages = "\n".join(handler.records)
    assert "[EMERGENCY] BTCUSDT" in messages
    assert "Closing at market now" in messages


def test_unknown_stop_order_outcome_with_existing_orders_is_kept(tmp_path, monkeypatch):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)

    original_stop = fake.place_stop_market

    def stop_then_timeout(symbol, side, stop_price, cid, working_type="MARK_PRICE"):
        original_stop(symbol, side, stop_price, cid, working_type)
        raise BinanceRequestUnknown("simulated timeout after the order was accepted")

    fake.place_stop_market = stop_then_timeout
    engine, handler, store = make_engine(tmp_path, fake)

    engine._step()

    # The order exists on the exchange, so the position is protected and stays open.
    assert fake.close_calls == []
    saved = store.load()
    assert "BTCUSDT" in saved.open_trades
    assert "both orders exist on the exchange" in "\n".join(handler.records)


def test_daily_loss_limit_blocks_new_trades(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=950.0)
    # Day start balance becomes 950; a realised loss of 60 exceeds the 5% limit (47.5).
    fake.income_items = [{"income": "-60", "incomeType": "REALIZED_PNL", "time": 0}]
    engine, handler, store = make_engine(tmp_path, fake)

    engine._step()

    assert fake.orders == []
    saved = store.load()
    assert saved.daily_halted_day != ""
    assert saved.killed is False
    assert "DAILY LOSS LIMIT" in "\n".join(handler.records)


def test_kill_switch_from_saved_state_blocks_new_trades(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    state = BotState(killed=True, kill_reason="3 consecutive losses (limit 3).", peak_balance=1000.0)
    engine, handler, _ = make_engine(tmp_path, fake, state=state)

    engine._step()

    assert fake.orders == []
    assert "Trading is stopped: kill switch" in "\n".join(handler.records)


def test_closed_trade_updates_consecutive_losses(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    engine, handler, store = make_engine(tmp_path, fake)
    engine._step()
    assert "BTCUSDT" in store.load().open_trades

    # Simulate the exchange closing the position on the stop loss.
    now_ms = int(time.time() * 1000) + 1000
    fake.trades = [
        {"realizedPnl": "0", "commission": "0.5", "time": now_ms - 500},
        {"realizedPnl": "-12.0", "commission": "0.5", "time": now_ms},
    ]
    fake.position = 0.0

    engine._step()

    saved = store.load()
    assert saved.open_trades == {}
    assert saved.consecutive_losses == 1
    messages = "\n".join(handler.records)
    assert "[TRADE CLOSED] BTCUSDT LONG: net PnL -13.00 USDT" in messages


def test_orphan_position_without_protection_is_refused_at_startup(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    fake.position = 0.5  # a long position with no stop/take orders on the exchange

    cfg = make_config(tmp_path)
    store = StateStore(cfg.state_file)
    logger, handler = make_logger()
    engine = TradingEngine(cfg, fake, store, logger)
    with pytest.raises(RuntimeError, match="did not open"):
        engine.startup()

    # Refusing to start must not send any order or touch the position.
    assert fake.close_calls == []
    assert fake.position == pytest.approx(0.5)


def test_trade_log_writes_json_lines(tmp_path):
    import futures_bot.logging_setup as logging_setup

    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    cfg = make_config(tmp_path)
    logger = logging_setup.setup_logging(cfg.log_dir)
    engine = TradingEngine(cfg, fake, StateStore(cfg.state_file), logger)
    engine.startup()
    engine._step()

    trade_file = tmp_path / "logs" / "trades.jsonl"
    assert trade_file.exists()
    events = [json.loads(line) for line in trade_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    opened = [e for e in events if e["event"] == "OPEN"]
    assert len(opened) == 1
    event = opened[0]
    assert event["symbol"] == "BTCUSDT"
    assert event["direction"] == "LONG"
    assert event["risk_pct_of_balance"] <= 2.0
    assert event["risk_reward"] == pytest.approx(2.0, abs=0.001)
    assert "Chosen leverage" in event["leverage_reason"]
    assert (tmp_path / "logs" / "bot.log").exists()
    # API keys must never reach the logs.
    text = (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8")
    assert cfg.api_key not in text and cfg.api_secret not in text


def flat_candles(count=80):
    return [
        Candle(
            open_time=i * 900_000, open=100.0, high=100.5, low=99.5, close=100.0,
            volume=10.0, close_time=i * 900_000 + 899_999, closed=True,
        )
        for i in range(count)
    ]


def test_leverage_is_not_changed_while_a_position_is_open(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    engine, _, _ = make_engine(tmp_path, fake)

    engine._step()
    assert len(fake.leverage_calls) == 1
    calls_after_entry = list(fake.leverage_calls)
    assert fake.position > 0

    for _ in range(3):
        engine._step()

    assert fake.leverage_calls == calls_after_entry   # never touched while the position is open
    assert fake.margin_calls == ["BTCUSDT"]
    assert len([o for o in fake.orders if o["kind"] == "ENTRY"]) == 1


def test_third_loss_turns_kill_switch_on_before_any_new_trade(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    state = BotState(consecutive_losses=2, peak_balance=1000.0)
    engine, handler, store = make_engine(tmp_path, fake, state=state)

    engine._step()
    assert len([o for o in fake.orders if o["kind"] == "ENTRY"]) == 1

    # The position is stopped out, and a fresh SHORT cross is waiting on the newest candle.
    fake.candles = cross_candles("SHORT")
    fake.mark = fake.candles[-2].close
    fake.position = 0.0
    now_ms = int(time.time() * 1000) + 1000
    fake.trades = [
        {"realizedPnl": "0", "commission": "0.5", "time": now_ms - 500},
        {"realizedPnl": "-12.0", "commission": "0.5", "time": now_ms},
    ]

    engine._step()  # the losing trade closes in this loop

    saved = store.load()
    assert saved.consecutive_losses == 3
    assert saved.killed is True
    assert saved.open_trades == {}
    # No new entry on the same loop after the kill switch turned on.
    assert len([o for o in fake.orders if o["kind"] == "ENTRY"]) == 1
    assert "KILL SWITCH ON" in "\n".join(handler.records)


def test_missing_stop_order_is_replaced_by_watchdog(tmp_path):
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    engine, handler, store = make_engine(tmp_path, fake)
    engine._step()
    assert len(fake.protective) == 2

    # The stop-loss order vanishes (for example cancelled by hand in the Binance app).
    fake.protective = [o for o in fake.protective if o["type"] != "STOP_MARKET"]
    engine._step()

    types = [o["type"] for o in fake.protective]
    assert types.count("STOP_MARKET") == 1
    assert types.count("TAKE_PROFIT_MARKET") == 1
    assert fake.close_calls == []
    assert fake.position > 0
    messages = "\n".join(handler.records)
    assert "stop-loss order was missing. Re-placed" in messages
    saved_stop = store.load().open_trades["BTCUSDT"]["stop_price"]
    new_stops = [o for o in fake.orders if o["kind"] == "STOP"]
    assert float(new_stops[-1]["stopPrice"]) == pytest.approx(float(saved_stop), abs=1e-9)

    # Next loop: both orders exist, so nothing new is placed.
    count = len(fake.orders)
    engine._step()
    assert len(fake.orders) == count


def test_untracked_position_without_protection_is_closed_by_watchdog(tmp_path, monkeypatch):
    monkeypatch.setattr("futures_bot.engine.time.sleep", lambda seconds: None)
    fake = FakeClient(flat_candles(), mark=100.0, balance=1000.0)
    engine, handler, _ = make_engine(tmp_path, fake)

    # A position appears that the bot does not know, with no stop/take orders on the exchange.
    fake.position = 0.25
    engine._step()

    assert len(fake.close_calls) == 1
    assert fake.close_calls[0]["side"] == "SELL"
    assert fake.position == pytest.approx(0.0)
    assert "not tracked by the bot" in "\n".join(handler.records)


def test_watchdog_closes_position_when_stop_cannot_be_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr("futures_bot.engine.time.sleep", lambda seconds: None)
    candles = cross_candles("LONG")
    fake = FakeClient(candles, mark=candles[-2].close, balance=1000.0)
    engine, handler, store = make_engine(tmp_path, fake)
    engine._step()

    fake.protective = [o for o in fake.protective if o["type"] != "STOP_MARKET"]
    fake.fail_stop = True   # re-placing fails with an exchange error
    engine._step()

    assert len(fake.close_calls) == 1
    assert fake.close_calls[0]["side"] == "SELL"
    assert fake.position == pytest.approx(0.0)
    assert store.load().open_trades == {}
    assert "could not restore full protection" in "\n".join(handler.records)


def test_check_reports_ready_and_not_ready(tmp_path):
    fake = FakeClient(flat_candles(), mark=100.0, balance=1000.0)
    engine, _, _ = make_engine(tmp_path, fake)
    assert engine.check() is True

    fake.dual = True   # Hedge mode: the bot must not start
    assert engine.check() is False


def test_reset_kill_clears_switch_and_resets_peak(tmp_path):
    fake = FakeClient(flat_candles(), mark=100.0, balance=900.0)
    state = BotState(killed=True, kill_reason="test", consecutive_losses=3, peak_balance=1000.0, daily_halted_day="2026-01-01")
    engine, _, store = make_engine(tmp_path, fake, state=state)

    balance = engine.reset_kill()

    assert balance == 900.0
    saved = store.load()
    assert saved.killed is False and saved.kill_reason == ""
    assert saved.consecutive_losses == 0
    assert saved.daily_halted_day == ""
    assert saved.peak_balance == 900.0
