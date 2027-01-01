"""Tests for the --testnet-selftest mode (mainnet refusal and cleanup)."""

from __future__ import annotations

import types

import pytest

from futures_bot.config import Config
from futures_bot.exchange import SymbolRules


class FakeConfig:
    def __init__(self, base_url):
        self.api_key = "k"
        self.api_secret = "s"
        self.base_url = base_url
        self.sizing_balance_usdt = 0.0


class FakeRules(SymbolRules):
    pass


class FakeClient:
    def __init__(self):
        self.position = 0.0
        self.closed = []
        self.cancelled = 0
        self.leverage_calls = []
        self.mark = 48900.0
        self.rules = SymbolRules(
            symbol="BTCUSDT", status="TRADING", tick_size=0.1, step_size=0.0001,
            min_qty=0.0001, max_qty=100.0, min_notional=50.0,
        )
        self.entry_should_fail = False
        self.stop_should_fail = False
        self._order_id = 1000

    def ping(self):
        return None

    def sync_time(self):
        return None

    def position_amt(self, symbol):
        return self.position

    def symbol_rules(self, symbol):
        return self.rules

    def mark_price(self, symbol):
        return self.mark

    def set_leverage(self, symbol, leverage):
        self.leverage_calls.append((symbol, leverage))
        return {"leverage": leverage}

    def place_market_order(self, symbol, side, quantity, new_client_order_id):
        if self.entry_should_fail:
            raise RuntimeError("entry failed")
        self._order_id += 1
        qty = float(quantity)
        self.position += qty if side == "BUY" else -qty
        return {"orderId": self._order_id, "status": "FILLED", "executedQty": quantity, "avgPrice": str(self.mark)}

    def place_stop_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        if self.stop_should_fail:
            raise RuntimeError("stop failed")
        self._order_id += 1
        return {"algoId": self._order_id, "algoStatus": "NEW", "orderType": "STOP_MARKET", "triggerPrice": stop_price}

    def place_take_profit_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        self._order_id += 1
        return {"algoId": self._order_id, "algoStatus": "NEW", "orderType": "TAKE_PROFIT_MARKET", "triggerPrice": stop_price}

    def open_algo_orders(self, symbol):
        return [
            {"orderType": "STOP_MARKET", "triggerPrice": "48400.0", "closePosition": "true"},
            {"orderType": "TAKE_PROFIT_MARKET", "triggerPrice": "49400.0", "closePosition": "true"},
        ]

    def open_orders(self, symbol):
        return []

    def user_trades(self, symbol, start_time, limit=100):
        return []

    def close_position_market(self, symbol, side, quantity, new_client_order_id):
        self._order_id += 1
        qty = float(quantity)
        self.position += qty if side == "BUY" else -qty
        self.closed.append((side, quantity))
        return {"orderId": self._order_id, "status": "FILLED", "executedQty": quantity}

    def cancel_all_orders(self, symbol):
        self.cancelled += 1

    def cancel_all_algo_orders(self, symbol):
        pass


def test_selftest_refuses_mainnet(monkeypatch):
    import run_bot

    monkeypatch.setattr(run_bot, "load_config", lambda **kw: FakeConfig("https://fapi.binance.com"))
    args = types.SimpleNamespace(strategy=None)
    assert run_bot.run_testnet_selftest_mode(args) == 1


def test_selftest_cleanup_on_failure(monkeypatch):
    import run_bot

    fake_client = FakeClient()
    fake_client.stop_should_fail = True
    monkeypatch.setattr(run_bot, "load_config", lambda **kw: FakeConfig("https://testnet.binancefuture.com"))
    monkeypatch.setattr("futures_bot.exchange.BinanceFuturesClient", lambda *a, **k: fake_client)
    args = types.SimpleNamespace(strategy=None)
    rc = run_bot.run_testnet_selftest_mode(args)
    assert rc == 1
    # cleanup should have closed the position and cancelled orders
    assert fake_client.position == 0.0
    assert fake_client.closed, "cleanup did not close the position"
    assert fake_client.cancelled >= 1