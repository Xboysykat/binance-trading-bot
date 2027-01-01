"""Paper backtest that reuses the live strategy, risk and sizing code.

No network here: candles are passed in. The simulation is deliberately simple
and conservative:

  * a signal on a closed candle enters at the OPEN of the next candle (no slippage)
  * stop loss and take profit trigger when the candle high/low reaches the price
  * if one candle touches both stop and take, the STOP is used (worst case)
  * fees are charged on the entry notional and on the exit notional (cfg.fee_rate)
  * one position per symbol at a time; no new entry on the candle where a position closed
  * the last open position is closed at the last candle close (reason "END")

Limits: no gap slippage through the stop, no funding fees, no partial fills,
and the live kill switch / daily loss limit are not applied to the equity curve.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

from .exchange import SymbolRules, format_price
from .indicators import Candle, market_volatility
from .risk import (
    HARD_MAX_RISK_PCT,
    calculate_position_size,
    calculate_stop_take,
    select_leverage,
)
from .strategy import build_strategy


@dataclass
class BacktestTrade:
    symbol: str
    direction: str
    signal_time_ms: int
    entry_time_ms: int
    exit_time_ms: int
    entry_price: float
    stop_price: float
    take_price: float
    qty: float
    leverage: int
    balance_before: float
    balance_after: float
    risk_budget: float
    risk_at_stop: float
    risk_pct_of_balance: float
    risk_pct_of_start_balance: float
    stop_distance: float
    reward_distance: float
    risk_reward: float
    exit_reason: str
    exit_price: float
    gross_pnl: float
    fees: float
    net_pnl: float
    r_multiple: float
    atr: float
    atr_pct: float
    swing_pct: float
    entry_fee_rate: float = 0.0
    exit_fee_rate: float = 0.0
    entry_fee: float = 0.0
    exit_fee: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BacktestResult:
    symbol: str
    timeframe: str
    days: int
    start_balance: float
    end_balance: float
    window_start_ms: int
    window_end_ms: int
    candle_count: int
    trades: List[BacktestTrade]
    signals: int
    skipped_signals: int
    max_drawdown_pct: float
    max_consecutive_losses: int
    settings: dict

    def metrics(self) -> dict:
        trades = self.trades
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        total_r = sum(t.r_multiple for t in trades)
        take_mult = float(self.settings.get("take_r_multiplier", 2.0) or 2.0)
        ratio_breaches = sum(
            1 for t in trades if t.reward_distance < take_mult * t.stop_distance - 1e-9
        )
        risk_breaches = sum(
            1 for t in trades
            if t.risk_at_stop > t.balance_before * HARD_MAX_RISK_PCT / 100.0 + 1e-7
        )
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "days": self.days,
            "data_start": _date_text(self.window_start_ms),
            "data_end": _date_text(self.window_end_ms),
            "candles": self.candle_count,
            "start_balance": round(self.start_balance, 2),
            "end_balance": round(self.end_balance, 2),
            "return_pct": round((self.end_balance / self.start_balance - 1.0) * 100.0, 3),
            "trades": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(len(wins) / len(trades) * 100.0, 2) if trades else 0.0,
            "total_r": round(total_r, 3),
            "avg_win_r": round(sum(t.r_multiple for t in wins) / len(wins), 3) if wins else 0.0,
            "avg_loss_r": round(sum(t.r_multiple for t in losses) / len(losses), 3) if losses else 0.0,
            "expectancy_r": round(total_r / len(trades), 3) if trades else 0.0,
            "max_risk_pct_of_balance_at_entry": round(max((t.risk_pct_of_balance for t in trades), default=0.0), 4),
            "max_risk_pct_of_start_balance": round(max((t.risk_pct_of_start_balance for t in trades), default=0.0), 4),
            "max_drawdown_pct": round(self.max_drawdown_pct, 3),
            "max_consecutive_losses": self.max_consecutive_losses,
            "ratio_breaches": ratio_breaches,
            "risk_breaches": risk_breaches,
            "signals": self.signals,
            "skipped_signals": self.skipped_signals,
            "avg_leverage": round(sum(t.leverage for t in trades) / len(trades), 2) if trades else 0.0,
            "total_fees_usdt": round(sum(t.fees for t in trades), 4),
        }


def _date_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Rule guard (also used by the pytest guard test)
# ---------------------------------------------------------------------------


def trade_rule_problems(
    trade: BacktestTrade, risk_cap_pct: float = HARD_MAX_RISK_PCT, take_mult: float = 2.0
) -> List[str]:
    """Return the list of broken rules for one trade. Empty list = trade is OK.

    The 2% risk cap is always enforced. ``take_mult`` defaults to 2.0 (old 1:2
    presets) and can be lowered for the opt-in high-win-rate preset (0.5R).
    """
    problems: List[str] = []
    allowed_risk = trade.balance_before * risk_cap_pct / 100.0
    if trade.risk_at_stop > allowed_risk + 1e-7:
        problems.append(
            f"risk {trade.risk_at_stop:.6f} USDT is above {risk_cap_pct:g}% of the balance at entry "
            f"({allowed_risk:.6f} USDT)"
        )
    if trade.risk_pct_of_balance > risk_cap_pct + 1e-7:
        problems.append(
            f"risk is {trade.risk_pct_of_balance:.6f}% of the balance at entry (limit {risk_cap_pct:g}%)"
        )
    if trade.reward_distance < take_mult * trade.stop_distance - 1e-9:
        problems.append(
            f"reward distance {trade.reward_distance:.10g} is smaller than {take_mult:g} x stop distance "
            f"{trade.stop_distance:.10g}"
        )
    if trade.risk_reward < take_mult - 1e-9:
        problems.append(f"risk-to-reward is 1:{trade.risk_reward:.10g} (minimum 1:{take_mult:g})")
    return problems


def guard_failures(
    trades: List[BacktestTrade], risk_cap_pct: float = HARD_MAX_RISK_PCT, take_mult: float = 2.0
) -> List[Tuple[int, List[str]]]:
    """Return [(trade_index, [problems])] for every trade that broke a rule."""
    out: List[Tuple[int, List[str]]] = []
    for index, trade in enumerate(trades):
        problems = trade_rule_problems(trade, risk_cap_pct=risk_cap_pct, take_mult=take_mult)
        if problems:
            out.append((index, problems))
    return out


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


def _check_exit(pos: dict, candle: Candle) -> Optional[Tuple[float, str]]:
    """Return (exit_price, reason) if the stop or take is reached in this candle."""
    if pos["direction"] == "LONG":
        if candle.low <= pos["stop_price"]:
            return pos["stop_price"], "STOP"
        if candle.high >= pos["take_price"]:
            return pos["take_price"], "TAKE"
    else:
        if candle.high >= pos["stop_price"]:
            return pos["stop_price"], "STOP"
        if candle.low <= pos["take_price"]:
            return pos["take_price"], "TAKE"
    return None


def _close_trade(
    pos: dict,
    exit_price: float,
    reason: str,
    exit_time_ms: int,
    fee_rate: float,
    start_balance: float,
    entry_fee_rate: Optional[float] = None,
    exit_fee_rate: Optional[float] = None,
) -> BacktestTrade:
    """Close one position and charge the maker/taker fee of each side separately."""
    qty = pos["qty"]
    entry = pos["entry_price"]
    if pos["direction"] == "LONG":
        gross = (exit_price - entry) * qty
    else:
        gross = (entry - exit_price) * qty
    in_rate = fee_rate if entry_fee_rate is None else entry_fee_rate
    out_rate = fee_rate if exit_fee_rate is None else exit_fee_rate
    entry_fee = in_rate * qty * entry
    exit_fee = out_rate * qty * exit_price
    fees = entry_fee + exit_fee
    net = gross - fees
    after = pos["balance_before"] + net
    r_multiple = net / pos["risk_at_stop"] if pos["risk_at_stop"] > 0 else 0.0
    return BacktestTrade(
        symbol=pos["symbol"],
        direction=pos["direction"],
        signal_time_ms=pos["signal_time_ms"],
        entry_time_ms=pos["entry_time_ms"],
        exit_time_ms=exit_time_ms,
        entry_price=entry,
        stop_price=pos["stop_price"],
        take_price=pos["take_price"],
        qty=qty,
        leverage=pos["leverage"],
        balance_before=pos["balance_before"],
        balance_after=after,
        risk_budget=pos["risk_budget"],
        risk_at_stop=pos["risk_at_stop"],
        risk_pct_of_balance=pos["risk_pct_of_balance"],
        risk_pct_of_start_balance=pos["risk_at_stop"] / start_balance * 100.0,
        stop_distance=pos["stop_distance"],
        reward_distance=pos["reward_distance"],
        risk_reward=pos["risk_reward"],
        exit_reason=reason,
        exit_price=exit_price,
        gross_pnl=gross,
        fees=fees,
        net_pnl=net,
        r_multiple=r_multiple,
        atr=pos["atr"],
        atr_pct=pos["atr_pct"],
        swing_pct=pos["swing_pct"],
        entry_fee_rate=in_rate,
        exit_fee_rate=out_rate,
        entry_fee=entry_fee,
        exit_fee=exit_fee,
    )


def simulate(
    candles: List[Candle],
    cfg,
    symbol: str,
    rules: SymbolRules,
    start_balance: float = 1000.0,
    window_start_ms: Optional[int] = None,
    window_end_ms: Optional[int] = None,
    days: Optional[int] = None,
) -> BacktestResult:
    """Run the live strategy + risk code over closed candles.

    ``cfg`` needs: timeframe, risk_per_trade_pct, max_leverage, stop_atr_multiplier,
    ema_fast, ema_slow, atr_period, fee_rate and the strategy settings (strategy,
    htf_timeframe, htf_ema_period, adx_period, adx_min, donchian_lookback).
    Candles before ``window_start_ms`` are only used as warm-up history.
    """
    if start_balance <= 0:
        raise ValueError("start_balance must be positive")
    strategy = build_strategy(cfg)
    closed = [c for c in candles if c.closed]
    min_history = strategy.min_candles(cfg)
    if len(closed) < min_history + 2:
        raise ValueError(f"not enough closed candles for the backtest ({len(closed)})")

    # Same history window as the live bot (it asks Binance for this many candles).
    history_len = strategy.candles_needed(cfg)
    win_start = int(window_start_ms) if window_start_ms is not None else closed[min_history].open_time
    win_end = int(window_end_ms) if window_end_ms is not None else closed[-1].close_time

    balance = float(start_balance)
    start_balance = balance
    peak = balance
    max_dd = 0.0
    trades: List[BacktestTrade] = []
    pos: Optional[Dict] = None
    last_processed: Optional[int] = None
    signals = 0
    skipped = 0

    # Opt-in features; getattr defaults keep old configs / tests on the 1:2 path.
    taker_fee_rate = float(cfg.fee_rate)
    maker_fee_rate = float(getattr(cfg, "maker_fee_rate", 0.0002) or 0.0)
    take_mult = float(getattr(cfg, "take_r_multiplier", 2.0) or 2.0)
    limit_enabled = bool(getattr(cfg, "limit_entry_enabled", False))
    limit_offset_atr = float(getattr(cfg, "limit_offset_atr", 0.0) or 0.0)
    limit_pad_atr = float(getattr(cfg, "limit_pad_atr", 0.0) or 0.0)
    max_fee_in_r = float(getattr(cfg, "max_fee_in_r", 0.0) or 0.0)
    block_hours = tuple(getattr(cfg, "block_entry_hours", ()) or ())
    take_as_limit = bool(getattr(cfg, "take_as_limit", False))

    for i in range(min_history, len(closed)):
        c = closed[i]

        if pos is not None:
            if pos.get("limit_entry") and i == pos.get("entry_bar_index"):
                continue  # intrabar limit fill: exits start on the next bar
            hit = _check_exit(pos, c)
            if hit is not None:
                exit_price, reason = hit
                exit_rate = maker_fee_rate if (take_as_limit and reason == "TAKE") else taker_fee_rate
                trade = _close_trade(
                    pos,
                    exit_price,
                    reason,
                    c.open_time,
                    taker_fee_rate,
                    start_balance,
                    entry_fee_rate=pos.get("entry_fee_rate"),
                    exit_fee_rate=exit_rate,
                )
                trades.append(trade)
                balance = trade.balance_after
                if balance > peak:
                    peak = balance
                if peak > 0:
                    max_dd = max(max_dd, (peak - balance) / peak * 100.0)
                pos = None
                last_processed = c.open_time  # no new entry on the candle where the trade closed
            continue

        if c.open_time < win_start:
            continue
        if c.open_time > win_end:
            break
        if last_processed == c.open_time:
            continue
        if i + 1 >= len(closed):
            break  # no next candle to enter at
        last_processed = c.open_time

        history = closed[max(0, i + 1 - history_len): i + 1]
        signal = strategy.evaluate(history, cfg)
        if signal is None:
            continue
        signals += 1

        try:
            vol = market_volatility(history, cfg.atr_period)
        except ValueError:
            skipped += 1
            continue
        lev_choice = select_leverage(vol.atr_pct, vol.swing_pct, cfg.max_leverage)
        entry_candle = closed[i + 1]
        if block_hours:
            entry_hour = (entry_candle.open_time % 86_400_000) // 3_600_000
            if entry_hour in block_hours:
                skipped += 1
                continue

        entry_is_maker = False
        if limit_enabled:
            base = strategy.entry_level(history, cfg, signal)
            if base is None:
                skipped += 1
                continue
            if signal == "LONG":
                raw_level = base - limit_offset_atr * vol.atr
            else:
                raw_level = base + limit_offset_atr * vol.atr
            level = float(format_price(raw_level, rules.tick_size))
            pad = limit_pad_atr * vol.atr
            if signal == "LONG":
                if entry_candle.low <= level - pad:
                    raw_entry = min(entry_candle.open, level)
                    entry_is_maker = True
                elif entry_candle.close < level:
                    # The bar closed through the limit level: fall back to market.
                    raw_entry = entry_candle.close
                else:
                    skipped += 1  # limit never filled, no position and no fee
                    continue
            else:
                if entry_candle.high >= level + pad:
                    raw_entry = max(entry_candle.open, level)
                    entry_is_maker = True
                elif entry_candle.close > level:
                    raw_entry = entry_candle.close
                else:
                    skipped += 1
                    continue
            raw_entry = float(format_price(raw_entry, rules.tick_size))
        else:
            raw_entry = entry_candle.open
        try:
            st = calculate_stop_take(
                raw_entry,
                signal,
                vol.atr * cfg.stop_atr_multiplier,
                rules.tick_size,
                take_mult=take_mult,
            )
        except ValueError:
            skipped += 1
            continue
        entry_fee_rate = maker_fee_rate if entry_is_maker else taker_fee_rate
        if max_fee_in_r > 0.0:
            # Fee at the worst intended exit (taker stop) as a share of the risk (R).
            fee_in_r = (entry_fee_rate + taker_fee_rate) / (st.stop_distance / st.entry_price)
            if fee_in_r > max_fee_in_r + 1e-12:
                skipped += 1  # volatility floor: stop too tight for the fee cap
                continue
        sizing = calculate_position_size(
            balance=balance,
            risk_pct=cfg.risk_per_trade_pct,
            entry_price=st.entry_price,
            stop_price=st.stop_price,
            leverage=lev_choice.leverage,
            fee_rate=cfg.fee_rate,
            min_qty=rules.min_qty,
            qty_step=rules.step_size,
            available_balance=balance,
            max_qty=rules.max_qty or None,
        )
        if sizing.quantity <= 0 or sizing.quantity * st.entry_price < rules.min_notional:
            skipped += 1
            continue

        pos = {
            "symbol": symbol,
            "direction": signal,
            "signal_time_ms": c.open_time,
            "entry_time_ms": entry_candle.open_time,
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
            "entry_bar_index": i + 1,
            "limit_entry": limit_enabled,
            "entry_fee_rate": entry_fee_rate,
        }

    if pos is not None:
        last = closed[-1]
        trade = _close_trade(
            pos,
            last.close,
            "END",
            last.close_time,
            taker_fee_rate,
            start_balance,
            entry_fee_rate=pos.get("entry_fee_rate"),
            exit_fee_rate=taker_fee_rate,
        )
        trades.append(trade)
        balance = trade.balance_after
        if balance > peak:
            peak = balance
        if peak > 0:
            max_dd = max(max_dd, (peak - balance) / peak * 100.0)

    max_streak = cur = 0
    for trade in trades:
        if trade.net_pnl < 0:
            cur += 1
            max_streak = max(max_streak, cur)
        else:
            cur = 0

    settings = {
        "strategy": strategy.name,
        "strategy_description": strategy.describe(cfg),
        "risk_per_trade_pct": cfg.risk_per_trade_pct,
        "max_leverage": cfg.max_leverage,
        "stop_atr_multiplier": cfg.stop_atr_multiplier,
        "ema_fast": cfg.ema_fast,
        "ema_slow": cfg.ema_slow,
        "atr_period": cfg.atr_period,
        "fee_rate": cfg.fee_rate,
        "taker_fee_rate": taker_fee_rate,
        "maker_fee_rate": maker_fee_rate,
        "take_r_multiplier": take_mult,
        "limit_entry_enabled": limit_enabled,
        "limit_offset_atr": limit_offset_atr,
        "limit_pad_atr": limit_pad_atr,
        "max_fee_in_r": max_fee_in_r,
        "block_entry_hours": list(block_hours),
        "take_as_limit": take_as_limit,
        "tick_size": rules.tick_size,
        "step_size": rules.step_size,
        "min_qty": rules.min_qty,
        "min_notional": rules.min_notional,
    }
    return BacktestResult(
        symbol=symbol,
        timeframe=cfg.timeframe,
        days=int(days) if days is not None else 0,
        start_balance=start_balance,
        end_balance=balance,
        window_start_ms=win_start,
        window_end_ms=win_end,
        candle_count=len([c for c in closed if win_start <= c.open_time <= win_end]),
        trades=trades,
        signals=signals,
        skipped_signals=skipped,
        max_drawdown_pct=max_dd,
        max_consecutive_losses=max_streak,
        settings=settings,
    )


# ---------------------------------------------------------------------------
# Report helpers
# ---------------------------------------------------------------------------


def format_results_table(results: List[BacktestResult]) -> str:
    lines = [
        "| Symbol | Timeframe | Days | Trades | Win rate | Total R | Avg win R | Avg loss R | Max risk % of balance | Max risk % of start balance | Max DD % | 1:2 breaks | 2% breaks | Return % |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for result in results:
        m = result.metrics()
        lines.append(
            f"| {m['symbol']} | {m['timeframe']} | {m['days']} | {m['trades']} | {m['win_rate_pct']:.2f}% | "
            f"{m['total_r']:.2f} | {m['avg_win_r']:.2f} | {m['avg_loss_r']:.2f} | "
            f"{m['max_risk_pct_of_balance_at_entry']:.4f} | {m['max_risk_pct_of_start_balance']:.4f} | "
            f"{m['max_drawdown_pct']:.2f} | {m['ratio_breaches']} | {m['risk_breaches']} | "
            f"{m['return_pct']:.2f} |"
        )
    lines.append("")
    lines.append("| Symbol | Days | Data window | Candles | Signals | Skipped | Avg leverage | Max losing streak | Fees USDT | End balance |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for result in results:
        m = result.metrics()
        lines.append(
            f"| {m['symbol']} | {m['days']} | {m['data_start']} .. {m['data_end']} | {m['candles']} | "
            f"{m['signals']} | {m['skipped_signals']} | {m['avg_leverage']:.2f}x | "
            f"{m['max_consecutive_losses']} | {m['total_fees_usdt']:.2f} | {m['end_balance']:.2f} |"
        )
    return "\n".join(lines)


def save_result(result: BacktestResult, log_dir: str, prefix: str = "", subdir: str = "variants") -> str:
    """Write the full result (metrics + every trade) as JSON under logs/backtest/.

    With a ``prefix`` the file goes to ``logs/backtest/<subdir>/`` (default: variants).
    """
    folder = os.path.join(log_dir, "backtest") if not prefix else os.path.join(log_dir, "backtest", subdir)
    os.makedirs(folder, exist_ok=True)
    end_text = _date_text(result.window_end_ms).replace("-", "")
    name = f"{prefix}{result.symbol}_{result.timeframe}_{result.days}d_{end_text}.json"
    path = os.path.join(folder, name)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "metrics": result.metrics(),
        "settings": result.settings,
        "trades": [t.to_dict() for t in result.trades],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return path
