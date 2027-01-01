"""Tests for the high win rate preset (R4_ALL50) and its opt-in building blocks."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from futures_bot.backtest import BacktestTrade, guard_failures, simulate, trade_rule_problems
from futures_bot.config import ConfigError, load_config
from futures_bot.engine import TradingEngine, _has_protection
from futures_bot.exchange import BinanceAPIError, SymbolRules
from futures_bot.indicators import Candle
from futures_bot.risk import calculate_position_size, calculate_stop_take
from futures_bot.state import StateStore
from futures_bot.strategy import STRATEGY_NAMES, HighWinRateStrategy, build_strategy, ema

BASE_ENV = {"BINANCE_API_KEY": "dummy-key-value", "BINANCE_API_SECRET": "dummy-secret-value"}
RULES = SymbolRules(
    symbol="BTCUSDT", status="TRADING", tick_size=0.01, step_size=0.001,
    min_qty=0.001, max_qty=1000.0, min_notional=5.0,
)
HIGH_WIN_ENV = dict(
    BASE_ENV,
    STRATEGY="high_win_rate",
    TIMEFRAME="4h",
    HTF_TIMEFRAME="1d",
    HTF_EMA_PERIOD="200",
    STOP_ATR_MULTIPLIER="2.0",
    TAKE_R_MULTIPLIER="0.5",
    LIMIT_ENTRY_ENABLED="true",
    LIMIT_OFFSET_ATR="0.5",
    LIMIT_PAD_ATR="0.0",
    MAKER_FEE_RATE="0.0002",
    MAX_FEE_IN_R="0.010",
    ADX_MIN="25",
    BLOCK_ENTRY_HOURS="0,20",
    MAX_OPEN_POSITIONS="5",
    TAKE_AS_LIMIT="true",
)


def make_candles(n=40, tf_ms=900_000, closed_last=True):
    """Small oscillating candles around 100 with a non-zero ATR."""
    candles = []
    for i in range(n):
        price = 100.0 + (0.5 if i % 2 == 0 else -0.5)
        open_ = 100.0
        is_last = i == n - 1
        candles.append(
            Candle(
                open_time=i * tf_ms,
                open=open_,
                high=max(open_, price) + 0.5,
                low=min(open_, price) - 0.5,
                close=price,
                volume=100.0,
                close_time=i * tf_ms + tf_ms - 1,
                closed=(not is_last) if closed_last else True,
            )
        )
    return candles


def make_cfg(tmp_path, **overrides):
    base = dict(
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
        stop_atr_multiplier=2.0,
        strategy="ema_cross",
        htf_timeframe="1d",
        htf_ema_period=200,
        adx_period=14,
        adx_min=25.0,
        donchian_lookback=20,
        ema_fast=9,
        ema_slow=21,
        atr_period=14,
        loop_seconds=20,
        fee_rate=0.0005,
        log_dir=str(tmp_path / "logs"),
        state_file=str(tmp_path / "state" / "state.json"),
        max_open_positions=5,
        maker_fee_rate=0.0002,
        take_r_multiplier=0.5,
        limit_entry_enabled=True,
        limit_pad_atr=0.0,
        limit_offset_atr=0.5,
        max_fee_in_r=0.01,
        block_entry_hours=(),
        take_as_limit=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


def make_logger():
    logger = logging.getLogger("test_high_win_rate")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
    handler = ListHandler()
    logger.addHandler(handler)
    return logger, handler


class StubStrategy:
    name = "stub"

    def __init__(self, signal="LONG", level=100.0):
        self.signal = signal
        self.level = level

    def candles_needed(self, cfg):
        return 30

    def min_candles(self, cfg):
        return 20

    def evaluate(self, candles, cfg):
        return self.signal

    def entry_level(self, candles, cfg, direction):
        return self.level

    def describe(self, cfg):
        return "stub strategy"


class FakeClient:
    def __init__(self, candles, mark=100.0, balance=1000.0):
        self.candles = candles
        self.mark = mark
        self.balance = balance
        self.position = 0.0
        self.orders = []            # every order request
        self.protective = []        # open protective orders
        self.by_cid = {}            # limit entry orders by client id
        self.leverage_calls = []
        self.margin_calls = []
        self.mark_calls = 0
        self.income_items = []
        self.dual = False
        self._order_id = 100
        self.rules = RULES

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
        self.mark_calls += 1
        return self.mark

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
                "type": o["type"],
                "clientOrderId": o["newClientOrderId"],
                "reduceOnly": "true" if o.get("reduceOnly") else "false",
            }
            if o["type"] in ("STOP_MARKET", "TAKE_PROFIT_MARKET"):
                item["closePosition"] = "true"
                item["stopPrice"] = o["stopPrice"]
            else:
                item["price"] = o.get("price")
            out.append(item)
        return out

    def open_algo_orders(self, symbol):
        return []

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
        return {"orderId": self._order_id, "avgPrice": f"{self.mark:.4f}",
                "executedQty": quantity, "status": "FILLED"}

    def place_limit_order(self, symbol, side, quantity, price, new_client_order_id,
                          post_only=False, reduce_only=False):
        self._order_id += 1
        if reduce_only:
            self.protective.append({
                "type": "LIMIT", "newClientOrderId": new_client_order_id, "side": side,
                "price": price, "reduceOnly": True, "quantity": quantity,
            })
            self.orders.append({
                "kind": "TAKE_LIMIT", "symbol": symbol, "side": side, "type": "LIMIT",
                "price": price, "quantity": quantity, "reduceOnly": True,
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

    def query_order(self, symbol, client_order_id):
        if client_order_id in self.by_cid:
            return dict(self.by_cid[client_order_id])
        raise BinanceAPIError("Order does not exist.", -2013, 400)

    def cancel_order(self, symbol, client_order_id):
        if client_order_id in self.by_cid:
            self.by_cid[client_order_id]["status"] = "CANCELED"
            return dict(self.by_cid[client_order_id])
        raise BinanceAPIError("Order does not exist.", -2013, 400)

    def _protection(self, symbol, side, price, cid, order_type, kind):
        self._order_id += 1
        self.protective.append({
            "type": order_type, "newClientOrderId": cid, "side": side, "stopPrice": price,
            "closePosition": True,
        })
        self.orders.append({
            "kind": kind, "symbol": symbol, "side": side, "type": order_type,
            "stopPrice": price, "closePosition": "true", "client_id": cid, "orderId": self._order_id,
        })
        return {"orderId": self._order_id, "status": "NEW"}

    def place_stop_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        return self._protection(symbol, side, stop_price, new_client_order_id, "STOP_MARKET", "STOP")

    def place_take_profit_market(self, symbol, side, stop_price, new_client_order_id, working_type="MARK_PRICE"):
        return self._protection(symbol, side, stop_price, new_client_order_id, "TAKE_PROFIT_MARKET", "TAKE")

    def cancel_all_orders(self, symbol):
        return None

    def close_position_market(self, symbol, side, quantity, new_client_order_id):
        qty = float(quantity)
        self.position += qty if side == "BUY" else -qty
        self.orders.append({"kind": "EMERGENCY", "side": side, "quantity": quantity})
        return {"orderId": 999, "status": "FILLED"}

    def user_trades(self, symbol, start_time, limit=100):
        return []


def make_engine(tmp_path, cfg, fake, strategy=None):
    store = StateStore(cfg.state_file)
    logger, handler = make_logger()
    engine = TradingEngine(cfg, fake, store, logger)
    if strategy is not None:
        engine.strategy = strategy
    engine.startup()
    return engine, handler, store


# ---------------------------------------------------------------------------
# Config and strategy
# ---------------------------------------------------------------------------


def test_defaults_keep_old_behaviour_and_high_win_env_parses():
    cfg = load_config(env=dict(BASE_ENV))
    assert cfg.take_r_multiplier == 2.0
    assert cfg.limit_entry_enabled is False
    assert cfg.limit_offset_atr == 0.0 and cfg.limit_pad_atr == 0.0
    assert cfg.maker_fee_rate == 0.0002
    assert cfg.max_fee_in_r == 0.0
    assert cfg.block_entry_hours == ()
    assert cfg.take_as_limit is False

    hw = load_config(env=dict(HIGH_WIN_ENV))
    assert hw.strategy == "high_win_rate"
    assert hw.take_r_multiplier == 0.5
    assert hw.limit_entry_enabled is True
    assert hw.limit_offset_atr == 0.5
    assert hw.maker_fee_rate == 0.0002
    assert hw.max_fee_in_r == 0.01
    assert hw.block_entry_hours == (0, 20)
    assert hw.take_as_limit is True
    assert hw.max_open_positions == 5


@pytest.mark.parametrize("key,value", [
    ("TAKE_R_MULTIPLIER", "0"),
    ("TAKE_R_MULTIPLIER", "0.25"),
    ("TAKE_R_MULTIPLIER", "11"),
    ("LIMIT_PAD_ATR", "-0.1"),
    ("LIMIT_OFFSET_ATR", "6"),
    ("MAKER_FEE_RATE", "0.02"),
    ("MAX_FEE_IN_R", "0.6"),
    ("BLOCK_ENTRY_HOURS", "0,24"),
    ("BLOCK_ENTRY_HOURS", "noon"),
    ("LIMIT_ENTRY_ENABLED", "maybe"),
])
def test_high_win_options_are_validated(key, value):
    env = dict(HIGH_WIN_ENV)
    env[key] = value
    with pytest.raises(ConfigError):
        load_config(env=env)


def test_strategy_registry_and_trend_gate():
    assert "high_win_rate" in STRATEGY_NAMES
    cfg = make_cfg(tmp_path=None) if False else SimpleNamespace(
        strategy="high_win_rate", timeframe="4h", htf_timeframe="1d", htf_ema_period=200,
        adx_period=14, adx_min=25.0, stop_atr_multiplier=2.0, ema_fast=9, ema_slow=21,
        atr_period=14, donchian_lookback=20,
    )
    strat = build_strategy(cfg)
    assert isinstance(strat, HighWinRateStrategy)

    def trend(n, step):
        out = []
        price = 100.0
        for i in range(n):
            price += step
            out.append(Candle(
                open_time=i * 14_400_000, open=price - step, high=price + 0.05,
                low=price - step - 0.05, close=price, volume=10.0,
                close_time=i * 14_400_000 + 14_399_999, closed=True,
            ))
        return out

    up = trend(1300, 0.05)
    down = trend(1300, -0.05)
    assert strat.evaluate(up, cfg) == "LONG"
    assert strat.evaluate(down, cfg) == "SHORT"
    # Flat market: ADX gate blocks the signal (ADX ~ 0 < 25).
    flat = [Candle(
        open_time=i * 14_400_000, open=100.0, high=100.1, low=99.9, close=100.0,
        volume=10.0, close_time=i * 14_400_000 + 14_399_999, closed=True,
    ) for i in range(1300)]
    assert strat.evaluate(flat, cfg) is None
    level = strat.entry_level(up, cfg, "LONG")
    assert level == pytest.approx(ema([c.close for c in up], 20)[-1])


# ---------------------------------------------------------------------------
# Risk guard and take below 1R
# ---------------------------------------------------------------------------


def test_take_below_one_r_and_two_percent_risk_cap_still_hold():
    st = calculate_stop_take(100.0, "LONG", 2.0, tick_size=0.01, take_mult=0.5)
    assert st.reward_distance == pytest.approx(0.5 * st.stop_distance, abs=0.011)
    assert st.risk_reward >= 0.5 - 1e-9
    with pytest.raises(ValueError):
        calculate_position_size(
            balance=1000.0, risk_pct=2.01, entry_price=100.0, stop_price=98.0, leverage=5
        )


def _valid_trade(**overrides):
    row = dict(
        symbol="TESTUSDT", direction="LONG", signal_time_ms=0, entry_time_ms=1, exit_time_ms=2,
        entry_price=100.0, stop_price=99.0, take_price=102.0, qty=1.0, leverage=5,
        balance_before=1000.0, balance_after=1002.0, risk_budget=20.0, risk_at_stop=19.0,
        risk_pct_of_balance=1.9, risk_pct_of_start_balance=1.9, stop_distance=1.0,
        reward_distance=2.0, risk_reward=2.0, exit_reason="TAKE", exit_price=102.0,
        gross_pnl=2.0, fees=1.0, net_pnl=1.0, r_multiple=0.05, atr=0.66, atr_pct=0.66,
        swing_pct=1.0,
    )
    row.update(overrides)
    return BacktestTrade(**row)


def test_guard_rejects_above_two_percent_and_uses_configured_take():
    bad = _valid_trade(risk_at_stop=20.01, risk_pct_of_balance=2.001)
    problems = trade_rule_problems(bad, take_mult=0.5)
    assert any("above 2% of the balance at entry" in p for p in problems)
    assert any("2.001000%" in p for p in problems)
    # A 0.5R take is accepted with take_mult=0.5 and rejected by the old 1:2 guard.
    half_r = _valid_trade(take_price=100.5, reward_distance=0.5, risk_reward=0.5)
    assert trade_rule_problems(half_r, take_mult=0.5) == []
    assert guard_failures([half_r])[0][0] == 0


# ---------------------------------------------------------------------------
# Backtest: limits, fees per side, filters
# ---------------------------------------------------------------------------


def test_backtest_unfilled_limit_leaves_no_position_and_no_fee(monkeypatch):
    stale = [Candle(
        open_time=i * 14_400_000, open=200.0 + i, high=201.0 + i, low=199.5 + i,
        close=200.5 + i, volume=10.0, close_time=i * 14_400_000 + 14_399_999, closed=True,
    ) for i in range(40)]
    cfg = SimpleNamespace(
        timeframe="4h", risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=2.0,
        ema_fast=9, ema_slow=21, atr_period=14, fee_rate=0.0005,
        strategy="stub", htf_timeframe="1d", htf_ema_period=200, adx_period=14, adx_min=25.0,
        donchian_lookback=20, maker_fee_rate=0.0002, take_r_multiplier=0.5,
        limit_entry_enabled=True, limit_offset_atr=0.0, limit_pad_atr=0.0,
        max_fee_in_r=0.0, block_entry_hours=(), take_as_limit=True,
    )
    monkeypatch.setattr("futures_bot.backtest.build_strategy", lambda _cfg: StubStrategy(level=100.0))
    result = simulate(stale, cfg, "TESTUSDT", RULES, start_balance=1000.0)
    assert result.signals >= 1
    assert result.trades == []
    assert result.end_balance == 1000.0
    assert result.metrics()["total_fees_usdt"] == 0.0


def _backtest_cfg(**overrides):
    base = dict(
        timeframe="4h", risk_per_trade_pct=2.0, max_leverage=5, stop_atr_multiplier=2.0,
        ema_fast=9, ema_slow=21, atr_period=14, fee_rate=0.0005,
        strategy="stub", htf_timeframe="1d", htf_ema_period=200, adx_period=14, adx_min=25.0,
        donchian_lookback=20, maker_fee_rate=0.0002, take_r_multiplier=0.5,
        limit_entry_enabled=True, limit_offset_atr=0.0, limit_pad_atr=0.0,
        max_fee_in_r=0.0, block_entry_hours=(), take_as_limit=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _oscillating_history(n=21):
    out = []
    for i in range(n):
        price = 100.0 + (0.5 if i % 2 == 0 else -0.5)
        out.append(Candle(
            open_time=i * 14_400_000, open=100.0, high=101.5, low=98.5, close=price,
            volume=10.0, close_time=i * 14_400_000 + 14_399_999, closed=True,
        ))
    return out


def _candle(index, open_, high, low, close):
    return Candle(
        open_time=index * 14_400_000, open=open_, high=high, low=low, close=close,
        volume=10.0, close_time=index * 14_400_000 + 14_399_999, closed=True,
    )


def test_backtest_fees_match_maker_and_taker_per_side(monkeypatch):
    monkeypatch.setattr("futures_bot.backtest.build_strategy", lambda _cfg: StubStrategy(level=100.0))

    # Maker limit entry, maker limit take.
    candles = _oscillating_history(21) + [
        _candle(21, 105.0, 106.0, 99.0, 104.0),   # touches 100 limit
        _candle(22, 100.0, 110.0, 99.0, 105.0),   # touches 0.5R take
    ]
    result = simulate(candles, _backtest_cfg(take_as_limit=True), "TESTUSDT", RULES, start_balance=1000.0)
    assert len(result.trades) == 1
    t = result.trades[0]
    assert t.exit_reason == "TAKE"
    assert t.entry_price == pytest.approx(100.0)
    assert t.reward_distance == pytest.approx(0.5 * t.stop_distance, abs=0.02)
    assert t.entry_fee_rate == 0.0002 and t.exit_fee_rate == 0.0002
    assert t.entry_fee == pytest.approx(0.0002 * t.qty * t.entry_price)
    assert t.exit_fee == pytest.approx(0.0002 * t.qty * t.exit_price)
    assert t.fees == pytest.approx(t.entry_fee + t.exit_fee)
    assert guard_failures([t], take_mult=0.5) == []

    # Maker limit entry, taker stop.
    stop_candles = _oscillating_history(21) + [
        _candle(21, 105.0, 106.0, 99.0, 104.0),
        _candle(22, 100.0, 101.0, 80.0, 95.0),
    ]
    stop_result = simulate(stop_candles, _backtest_cfg(take_as_limit=True), "TESTUSDT", RULES, start_balance=1000.0)
    t2 = stop_result.trades[0]
    assert t2.exit_reason == "STOP"
    assert t2.entry_fee_rate == 0.0002 and t2.exit_fee_rate == 0.0005
    assert t2.entry_fee == pytest.approx(0.0002 * t2.qty * t2.entry_price)
    assert t2.exit_fee == pytest.approx(0.0005 * t2.qty * t2.exit_price)
    assert t2.fees == pytest.approx(t2.entry_fee + t2.exit_fee)

    # Market entry (taker), take-profit market (taker).
    market_candles = _oscillating_history(21) + [
        _candle(21, 100.0, 110.0, 99.0, 105.0),
    ]
    market_result = simulate(
        market_candles,
        _backtest_cfg(limit_entry_enabled=False, take_as_limit=False),
        "TESTUSDT", RULES, start_balance=1000.0,
    )
    t3 = market_result.trades[0]
    assert t3.exit_reason == "TAKE"
    assert t3.entry_fee_rate == 0.0005 and t3.exit_fee_rate == 0.0005
    assert t3.fees == pytest.approx(0.0005 * t3.qty * (t3.entry_price + t3.exit_price))


def test_backtest_skips_hour_block_and_volatility_floor(monkeypatch):
    monkeypatch.setattr("futures_bot.backtest.build_strategy", lambda _cfg: StubStrategy(level=100.0))
    candles = _oscillating_history(21) + [
        _candle(21, 105.0, 106.0, 99.0, 104.0),
        _candle(22, 100.0, 110.0, 99.0, 105.0),
    ]
    # Candle 21 starts at 21 * 4h -> 04:00 UTC.
    hour = (candles[21].open_time % 86_400_000) // 3_600_000
    blocked = simulate(
        candles[:22], _backtest_cfg(block_entry_hours=(hour,)), "TESTUSDT", RULES, start_balance=1000.0
    )
    assert blocked.trades == [] and blocked.skipped_signals >= 1

    # Stop distance is ~4% of price; fees 0.07% / R needs a 7% stop, so the floor skips.
    floored = simulate(
        candles, _backtest_cfg(max_fee_in_r=0.01), "TESTUSDT", RULES, start_balance=1000.0
    )
    assert floored.trades == [] and floored.skipped_signals >= 1


# ---------------------------------------------------------------------------
# Live engine: skipped trades, unfilled limits, take below 1R
# ---------------------------------------------------------------------------


def test_engine_hour_block_vol_floor_and_adx_gate_do_not_place_orders(tmp_path):
    candles = make_candles(40)
    tf_ms = 900_000
    last_closed = candles[-2]
    entry_hour = ((last_closed.open_time + tf_ms) % 86_400_000) // 3_600_000

    # Hour block.
    fake = FakeClient(candles)
    cfg = make_cfg(tmp_path / "hour", block_entry_hours=(entry_hour,), max_fee_in_r=0.0)
    engine, _, _ = make_engine(tmp_path / "hour", cfg, fake, StubStrategy(level=99.0))
    engine._step()
    assert fake.orders == [] and fake.margin_calls == [] and fake.leverage_calls == []
    assert fake.position == 0.0 and engine.state.open_trades == {}

    # Volatility floor.
    fake = FakeClient(candles)
    cfg = make_cfg(tmp_path / "floor", max_fee_in_r=0.001, limit_entry_enabled=False)
    engine, _, _ = make_engine(tmp_path / "floor", cfg, fake, StubStrategy())
    engine._step()
    assert fake.orders == [] and fake.margin_calls == [] and fake.leverage_calls == []
    assert fake.position == 0.0 and engine.state.open_trades == {}

    # ADX gate: real high_win_rate strategy on flat candles returns no signal.
    flat = [Candle(
        open_time=i * 14_400_000, open=100.0, high=100.1, low=99.9, close=100.0,
        volume=10.0, close_time=i * 14_400_000 + 14_399_999, closed=True,
    ) for i in range(1300)]
    fake = FakeClient(flat)
    cfg = make_cfg(
        tmp_path / "adx", strategy="high_win_rate", timeframe="4h", htf_timeframe="1d", max_fee_in_r=0.0
    )
    engine, _, _ = make_engine(tmp_path / "adx", cfg, fake)
    engine._step()
    assert fake.orders == [] and fake.margin_calls == [] and fake.leverage_calls == []
    assert fake.position == 0.0 and engine.state.open_trades == {}


def test_engine_unfilled_limit_leaves_no_position_and_no_fee(tmp_path):
    candles = make_candles(40)
    fake = FakeClient(candles, mark=100.0)
    cfg = make_cfg(
        tmp_path, block_entry_hours=(), max_fee_in_r=0.0, limit_entry_enabled=True, limit_offset_atr=0.0
    )
    engine, handler, store = make_engine(tmp_path, cfg, fake, StubStrategy(level=99.0))

    engine._step()
    pending = store.load().pending_entries
    assert "BTCUSDT" in pending
    assert fake.position == 0.0 and engine.state.open_trades == {}
    assert [o["kind"] for o in fake.orders] == ["LIMIT_ENTRY"]
    assert fake.orders[0]["timeInForce"] == "GTX"
    assert float(fake.orders[0]["price"]) == pytest.approx(99.0)
    assert fake.protective == []

    # Next loop: the order never filled and the bar did not close through the level.
    engine._step()
    assert store.load().pending_entries == {}
    assert fake.position == 0.0 and engine.state.open_trades == {}
    assert [o["kind"] for o in fake.orders] == ["LIMIT_ENTRY"]  # no market order, no stop/take
    assert "No position and no fee" in "\n".join(handler.records)


def test_engine_take_below_one_r_places_exchange_stop_and_take(tmp_path):
    candles = make_candles(40)
    fake = FakeClient(candles, mark=100.0)
    cfg = make_cfg(
        tmp_path, limit_entry_enabled=False, take_r_multiplier=0.5, take_as_limit=True,
        max_fee_in_r=0.0, block_entry_hours=(),
    )
    engine, _, _ = make_engine(tmp_path, cfg, fake, StubStrategy())

    engine._step()

    assert len(fake.protective) == 2
    stop = [o for o in fake.protective if o["type"] == "STOP_MARKET"]
    take = [o for o in fake.protective if o["type"] == "LIMIT"]
    assert len(stop) == 1 and len(take) == 1
    assert take[0]["reduceOnly"] is True
    entry = float(stop[0]["stopPrice"])
    stop_price = float(stop[0]["stopPrice"])
    entry_price = engine.state.open_trades["BTCUSDT"]["entry_price"]
    take_price = float(take[0]["price"])
    risk_d = abs(entry_price - stop_price)
    reward_d = abs(take_price - entry_price)
    assert reward_d == pytest.approx(0.5 * risk_d, abs=0.02)
    assert round(entry, 4) == round(stop_price, 4)
    trade = engine.state.open_trades["BTCUSDT"]
    assert trade["entry_fee_rate"] == 0.0005   # market entry = taker
    assert trade["take_fee_rate"] == 0.0002    # limit take = maker
    assert trade["stop_fee_rate"] == 0.0005
    assert _has_protection(fake.open_orders("BTCUSDT")) == (True, True)


def test_engine_filled_limit_uses_maker_entry_and_records_fees(tmp_path):
    candles = make_candles(40)
    fake = FakeClient(candles, mark=100.0)
    cfg = make_cfg(
        tmp_path, block_entry_hours=(), max_fee_in_r=0.0, limit_entry_enabled=True,
        limit_offset_atr=0.0, take_as_limit=True,
    )
    engine, _, store = make_engine(tmp_path, cfg, fake, StubStrategy(level=99.0))
    engine._step()
    pending = store.load().pending_entries["BTCUSDT"]
    cid = pending["entry_client_id"]
    order = fake.by_cid[cid]
    order["status"] = "FILLED"
    order["executedQty"] = f"{pending['qty']:.8f}"
    order["avgPrice"] = "99.0"
    fake.position = pending["qty"]

    engine._step()

    assert store.load().pending_entries == {}
    trade = engine.state.open_trades["BTCUSDT"]
    assert trade["entry_price"] == pytest.approx(99.0)
    assert trade["entry_fee_rate"] == 0.0002   # limit maker entry
    assert trade["take_fee_rate"] == 0.0002    # limit maker take
    assert trade["stop_fee_rate"] == 0.0005
    assert trade["expected_entry_fee_usdt"] == pytest.approx(
        0.0002 * trade["qty"] * 99.0, abs=1e-6
    )
    kinds = [o["kind"] for o in fake.orders]
    assert "STOP" in kinds and "TAKE_LIMIT" in kinds
