"""Portfolio backtest for the cross-sectional momentum rule (``momentum_rs``).

This rule needs every pair at the same time, so it does not fit the per-symbol
Strategy.evaluate interface used by the live engine. It is a research rule in
this file (shared by tools/walkforward.py). It reuses the SAME risk code as the
live bot: calculate_stop_take (1:2), calculate_position_size (max 2% risk),
select_leverage (volatility ladder, max 5x), market_volatility and the same
trade close / guard helpers as futures_bot/backtest.py.

Rule (fixed, standard cross-sectional momentum):
  * every 24h (00:00 UTC), rank all pairs by their return over the last
    LOOKBACK_DAYS days, using closed candles only
  * LONG the strongest pair, but only if its return is above 0
  * SHORT the weakest pair, but only if its return is below 0
  * a position is rotated out at the next 00:00 UTC open when its pair is no
    longer the strongest / weakest (reason "ROTATE")
  * stop = STOP_ATR_MULTIPLIER x ATR(14) at the signal, take = 2 x stop
  * entry at the open of the next candle (no look-ahead), fees on both sides
  * one long + one short at most; each risks up to 2% of the shared balance,
    so total open risk can reach 4% (same as the two-symbol live bot)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from .backtest import BacktestTrade, _check_exit, _close_trade
from .exchange import SymbolRules
from .indicators import Candle, market_volatility
from .risk import calculate_position_size, calculate_stop_take, select_leverage

DAY_MS = 86_400_000

# Fixed, standard lengths.
RS_LOOKBACK_DAYS = 30
RS_REBALANCE_MS = DAY_MS
RS_STOP_ATR_MULTIPLIER = 1.5
RS_ATR_PERIOD = 14


@dataclass
class PortfolioResult:
    symbols: List[str]
    timeframe: str
    days: int
    start_balance: float
    end_balance: float
    window_start_ms: int
    window_end_ms: int
    trades: List[BacktestTrade] = field(default_factory=list)
    max_drawdown_pct: float = 0.0
    max_consecutive_losses: int = 0
    decisions: int = 0
    settings: dict = field(default_factory=dict)

    def metrics(self) -> dict:
        trades = self.trades
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        total_r = sum(t.r_multiple for t in trades)
        return {
            "trades": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(len(wins) / len(trades) * 100.0, 2) if trades else 0.0,
            "total_r": round(total_r, 3),
            "avg_win_r": round(sum(t.r_multiple for t in wins) / len(wins), 3) if wins else 0.0,
            "avg_loss_r": round(sum(t.r_multiple for t in losses) / len(losses), 3) if losses else 0.0,
            "expectancy_r": round(total_r / len(trades), 3) if trades else 0.0,
            "return_pct": round((self.end_balance / self.start_balance - 1.0) * 100.0, 3),
            "max_drawdown_pct": round(self.max_drawdown_pct, 3),
            "max_consecutive_losses": self.max_consecutive_losses,
            "total_fees_usdt": round(sum(t.fees for t in trades), 4),
        }


def _timeframe_ms(timeframe: str) -> int:
    from .indicators import timeframe_ms

    return timeframe_ms(timeframe)


def simulate_portfolio(
    series_by_symbol: Dict[str, Sequence[Candle]],
    rules_by_symbol: Dict[str, SymbolRules],
    cfg,
    window_start_ms: int,
    window_end_ms: int,
    start_balance: float = 1000.0,
    days: Optional[int] = None,
    lookback_days: int = RS_LOOKBACK_DAYS,
    stop_atr_multiplier: float = RS_STOP_ATR_MULTIPLIER,
) -> PortfolioResult:
    """Run the cross-sectional momentum rule over a window.

    ``cfg`` needs: timeframe, risk_per_trade_pct, max_leverage, atr_period, fee_rate.
    Candles before ``window_start_ms`` are warm-up history only.
    """
    if start_balance <= 0:
        raise ValueError("start_balance must be positive")
    tf_ms = _timeframe_ms(cfg.timeframe)
    bar_ms = tf_ms
    if RS_REBALANCE_MS % tf_ms != 0:
        raise ValueError("the execution timeframe must divide 24h for momentum_rs")
    step_ms = RS_REBALANCE_MS // tf_ms  # candles per rebalance day
    lookback_bars = int(round(lookback_days * DAY_MS / bar_ms))
    vol_history = RS_ATR_PERIOD + 1

    symbols = sorted(series_by_symbol)
    if len(symbols) < 2:
        raise ValueError("momentum_rs needs at least two symbols")
    arrays: Dict[str, List[Candle]] = {}
    maps: Dict[str, Dict[int, Candle]] = {}
    for sym in symbols:
        arr = [c for c in series_by_symbol[sym] if c.closed]
        arrays[sym] = arr
        maps[sym] = {c.open_time: c for c in arr}

    # Common timestamps (aligned candles present in every symbol).
    common = set(maps[symbols[0]])
    for sym in symbols[1:]:
        common &= set(maps[sym])
    times = sorted(common)
    min_index = max(lookback_bars, vol_history) + 2

    balance = float(start_balance)
    initial_balance = balance
    peak = balance
    max_dd = 0.0
    trades: List[BacktestTrade] = []
    open_pos: Dict[str, dict] = {}  # symbol -> position (at most one per symbol)
    decisions = 0

    def close_position(pos: dict, price: float, reason: str, exit_time_ms: int) -> None:
        """Close one position on the shared realized balance (up to two can be open at once)."""
        nonlocal balance, peak, max_dd
        trade = _close_trade(pos, price, reason, exit_time_ms, cfg.fee_rate, initial_balance)
        balance += trade.net_pnl
        trade.balance_after = balance
        trades.append(trade)
        if balance > peak:
            peak = balance
        if peak > 0:
            max_dd = max(max_dd, (peak - balance) / peak * 100.0)

    # ptr[sym] = number of candles of that symbol with open_time < current time
    # (so arr[p] is the candle that starts at t, and arr[:p] are closed candles)
    ptr: Dict[str, int] = {sym: 0 for sym in symbols}

    for ti, t in enumerate(times):
        for sym in symbols:
            arr = arrays[sym]
            p = ptr[sym]
            while p < len(arr) and arr[p].open_time < t:
                p += 1
            ptr[sym] = p
        if ti < min_index:
            continue
        if t > window_end_ms:
            break
        in_window = t >= window_start_ms

        # 1) Daily rebalance: rank by momentum over the last `lookback_bars` closed candles.
        target: Dict[str, Optional[str]] = {}
        if t % RS_REBALANCE_MS == 0 and in_window:
            decisions += 1
            momentum: Dict[str, float] = {}
            for sym in symbols:
                p = ptr[sym]
                arr = arrays[sym]
                if p < lookback_bars + 1:
                    continue
                # last closed candle is arr[p - 1] (its close is known before t)
                old = arr[p - 1 - lookback_bars].close
                new = arr[p - 1].close
                if old > 0:
                    momentum[sym] = new / old - 1.0
            if len(momentum) >= 2:
                ranked = sorted(momentum, key=lambda s: momentum[s], reverse=True)
                strongest, weakest = ranked[0], ranked[-1]
                target["LONG"] = strongest if momentum[strongest] > 0 else None
                target["SHORT"] = weakest if momentum[weakest] < 0 else None
            else:
                target = {"LONG": None, "SHORT": None}

            # Rotate out positions whose pair is no longer the extreme one.
            for sym in list(open_pos):
                pos = open_pos[sym]
                if target.get(pos["direction"]) != sym:
                    close_position(pos, maps[sym][t].open, "ROTATE", t)
                    del open_pos[sym]

        # 2) Stop / take check for every open position on this candle.
        for sym in list(open_pos):
            pos = open_pos[sym]
            hit = _check_exit(pos, maps[sym][t])
            if hit is not None:
                exit_price, reason = hit
                close_position(pos, exit_price, reason, t)
                del open_pos[sym]

        # 3) Open the long / short target for this day.
        if not in_window or t % RS_REBALANCE_MS != 0:
            continue
        for direction in ("LONG", "SHORT"):
            sym = target.get(direction)
            if sym is None or sym in open_pos:
                continue
            if any(p["direction"] == direction for p in open_pos.values()):
                continue
            arr = arrays[sym]
            p = ptr[sym]
            if p >= len(arr) or arr[p].open_time != t:
                continue
            entry_candle = arr[p]
            history = arr[max(0, p - vol_history): p]  # last closed candles before t
            if len(history) < RS_ATR_PERIOD + 1:
                continue
            try:
                vol = market_volatility(history, RS_ATR_PERIOD)
            except ValueError:
                continue
            lev_choice = select_leverage(vol.atr_pct, vol.swing_pct, cfg.max_leverage)
            entry_price = entry_candle.open
            try:
                st = calculate_stop_take(
                    entry_price, direction, vol.atr * stop_atr_multiplier, rules_by_symbol[sym].tick_size
                )
            except ValueError:
                continue
            sizing = calculate_position_size(
                balance=balance,
                risk_pct=cfg.risk_per_trade_pct,
                entry_price=st.entry_price,
                stop_price=st.stop_price,
                leverage=lev_choice.leverage,
                fee_rate=cfg.fee_rate,
                min_qty=rules_by_symbol[sym].min_qty,
                qty_step=rules_by_symbol[sym].step_size,
                available_balance=balance,
                max_qty=rules_by_symbol[sym].max_qty or None,
            )
            if sizing.quantity <= 0 or sizing.quantity * st.entry_price < rules_by_symbol[sym].min_notional:
                continue
            open_pos[sym] = {
                "symbol": sym,
                "direction": direction,
                "signal_time_ms": t - bar_ms,
                "entry_time_ms": t,
                "entry_price": st.entry_price,
                "stop_price": st.stop_price,
                "take_price": st.take_price,
                "stop_distance": st.stop_distance,
                "reward_distance": st.reward_distance,
                "risk_reward": st.risk_reward,
                "qty": sizing.quantity,
                "leverage": lev_choice.leverage,
                "balance_before": balance,
                "risk_budget": sizing.risk_budget,
                "risk_at_stop": sizing.risk_at_stop,
                "risk_pct_of_balance": sizing.risk_pct_actual,
                "atr": vol.atr,
                "atr_pct": vol.atr_pct,
                "swing_pct": vol.swing_pct,
            }

    # Close anything still open at the last candle inside the window.
    window_times = [x for x in times if window_start_ms <= x <= window_end_ms]
    last_t = window_times[-1] if window_times else times[-1]
    for sym in list(open_pos):
        pos = open_pos[sym]
        last = maps[sym].get(last_t) or maps[sym][max(maps[sym])]
        close_position(pos, last.close, "END", last.close_time)
        del open_pos[sym]

    max_streak = cur = 0
    for trade in trades:
        if trade.net_pnl < 0:
            cur += 1
            max_streak = max(max_streak, cur)
        else:
            cur = 0

    return PortfolioResult(
        symbols=symbols,
        timeframe=cfg.timeframe,
        days=int(days) if days is not None else 0,
        start_balance=initial_balance,
        end_balance=balance,
        window_start_ms=int(window_start_ms),
        window_end_ms=int(window_end_ms),
        trades=trades,
        max_drawdown_pct=max_dd,
        max_consecutive_losses=max_streak,
        decisions=decisions,
        settings={
            "strategy": "momentum_rs",
            "strategy_description": (
                f"Cross-sectional momentum: rank by {lookback_days}-day return, "
                "long the strongest (if positive) / short the weakest (if negative), "
                "rebalance every 24h, 1.5 x ATR stop, 2R target"
            ),
            "lookback_days": lookback_days,
            "rebalance_hours": RS_REBALANCE_MS // 3_600_000,
            "stop_atr_multiplier": stop_atr_multiplier,
            "risk_per_trade_pct": cfg.risk_per_trade_pct,
            "max_leverage": cfg.max_leverage,
            "atr_period": RS_ATR_PERIOD,
            "fee_rate": cfg.fee_rate,
        },
    )
