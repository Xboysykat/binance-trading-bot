"""Backtest the alert bot's RSI/MACD/EMA rules on real Binance klines.

This is the same style as futures_bot/backtest.py, with one difference: the
alert rules have a position state (NONE / LONG / SHORT) and an exit signal
(SELL closes a LONG, BUY closes a SHORT). Entry and exit signals are evaluated
on CLOSED candles only and executed at the NEXT candle open (no look-ahead).
Stop loss / take profit still come from the unchanged risk engine:
  * stop = STOP_ATR_MULTIPLIER x ATR(14), take profit = 2 x stop distance (1:2)
  * size from calculate_position_size (max 2% of balance, fees inside the risk)
  * leverage from select_leverage (volatility ladder, max 5x)
  * if one candle touches both stop and take, the stop is used
  * fees 0.05% per side (cfg.fee_rate)
  * no live kill switch / daily loss limit in the equity curve

Run:
    python -m alert_bot.backtest
    python -m alert_bot.backtest --symbols BTCUSDT,ETHUSDT,SOLUSDT --balance 1000
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from dotenv import load_dotenv

from futures_bot.backtest import (
    BacktestResult,
    BacktestTrade,
    _check_exit,
    _close_trade,
    guard_failures,
    save_result,
)
from futures_bot.backtest_data import VISION_BASE, default_rules, fetch_klines
from futures_bot.config import load_config
from futures_bot.exchange import SymbolRules
from futures_bot.indicators import Candle, market_volatility, timeframe_ms
from futures_bot.risk import calculate_position_size, calculate_stop_take, select_leverage

from .signals import AlertStrategy, build_alert_strategy

END_DATE = "2026-12-29"
FIRST_DAY = {"BTCUSDT": "2020-01-01", "ETHUSDT": "2020-01-01", "SOLUSDT": "2020-09-01"}
IS_END = "2023-12-31"
OOS_START = "2024-01-01"
DAY_MS = 86_400_000

# Fixed list, written before the test ran. O0 is the user's original rule.
CANDIDATES = [
    ("O0", "rsi14_macd_ema", "ORIGINAL rule (RSI < 14 + MACD > signal + close > EMA50)"),
    ("F1", "rsi45_macd_ema", "Fix 1: same rule, RSI < 45 instead of 14"),
    ("F2", "rsi40_trend", "Fix 2: uptrend pullback (close > EMA50 + RSI < 40), exit RSI > 60 or close < EMA50"),
    ("F3", "macd_cross_trend", "Fix 3: MACD cross up + close > EMA50, exit MACD cross down or close < EMA50"),
    ("F4", "rsi_macd_both", "Fix 4: RSI 40 / 60 + MACD + EMA50, long and short"),
    ("F5", "macd_cross_both", "Fix 5: MACD cross + EMA50, long and short"),
    ("F6", "rsi50_trend", "Fix 6: uptrend pullback (close > EMA50 + RSI < 50), exit RSI > 60 or close < EMA50"),
]
TIMEFRAMES = ("4h", "1d")


# ---------------------------------------------------------------------------
# State machine helpers (shared with the live alert bot)
# ---------------------------------------------------------------------------


def entry_direction(strategy: AlertStrategy, signal: Optional[str]) -> Optional[str]:
    """Direction to open when flat for a signal, or None when the signal is not an entry."""
    if signal == "BUY":
        return "LONG"
    if signal == "SELL" and strategy.allow_short:
        return "SHORT"
    return None


def is_exit_signal(strategy: AlertStrategy, position_direction: str, signal: Optional[str]) -> bool:
    """True when the signal closes an open position."""
    if position_direction == "LONG" and signal == "SELL":
        return True
    if position_direction == "SHORT" and signal == "BUY":
        return True
    return False


def _day_ms(text: str) -> int:
    d = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


def simulate_rule(
    candles: Sequence[Candle],
    cfg,
    symbol: str,
    rules: SymbolRules,
    strategy: AlertStrategy,
    start_balance: float = 1000.0,
    window_start_ms: Optional[int] = None,
    window_end_ms: Optional[int] = None,
    days: Optional[int] = None,
) -> BacktestResult:
    """Run one alert rule over closed candles with the existing risk engine.

    ``cfg`` needs: timeframe, risk_per_trade_pct, max_leverage,
    stop_atr_multiplier, atr_period, fee_rate.
    """
    if start_balance <= 0:
        raise ValueError("start_balance must be positive")
    closed = [c for c in candles if c.closed]
    min_history = strategy.min_candles()
    if len(closed) < min_history + 2:
        raise ValueError(f"not enough closed candles for the alert backtest ({len(closed)})")
    history_len = strategy.candles_needed()
    win_start = int(window_start_ms) if window_start_ms is not None else closed[min_history].open_time
    win_end = int(window_end_ms) if window_end_ms is not None else closed[-1].close_time

    balance = float(start_balance)
    initial_balance = balance
    peak = balance
    max_dd = 0.0
    trades: List[BacktestTrade] = []
    pos: Optional[Dict] = None
    signals = 0
    skipped = 0
    raw_counts = {"BUY": 0, "SELL": 0}

    def record(trade: BacktestTrade) -> None:
        nonlocal balance, peak, max_dd
        trades.append(trade)
        balance = trade.balance_after
        if balance > peak:
            peak = balance
        if peak > 0:
            max_dd = max(max_dd, (peak - balance) / peak * 100.0)

    i = min_history
    while i < len(closed):
        c = closed[i]
        in_window = win_start <= c.open_time <= win_end
        history = closed[max(0, i + 1 - history_len): i + 1]
        signal = strategy.evaluate(history) if (in_window or pos is not None) else None
        if in_window and signal is not None:
            raw_counts[signal] += 1

        if pos is not None:
            hit = _check_exit(pos, c)
            if hit is not None:
                exit_price, reason = hit
                record(_close_trade(pos, exit_price, reason, c.open_time, cfg.fee_rate, initial_balance))
                pos = None
                i += 1
                continue
            if in_window and i + 1 < len(closed) and is_exit_signal(strategy, pos["direction"], signal):
                exit_candle = closed[i + 1]
                record(
                    _close_trade(
                        pos, exit_candle.open, "SIGNAL", exit_candle.open_time, cfg.fee_rate, initial_balance
                    )
                )
                pos = None
                i += 2  # no new entry on the candle whose open was used to exit
                continue
            i += 1
            continue

        if not in_window:
            i += 1
            continue
        if i + 1 >= len(closed):
            break
        direction = entry_direction(strategy, signal)
        if direction is None:
            i += 1
            continue
        signals += 1

        entry_candle = closed[i + 1]
        entry_price = entry_candle.open
        try:
            vol = market_volatility(history, cfg.atr_period)
        except ValueError:
            skipped += 1
            i += 1
            continue
        lev_choice = select_leverage(vol.atr_pct, vol.swing_pct, cfg.max_leverage)
        try:
            st = calculate_stop_take(
                entry_price, direction, vol.atr * cfg.stop_atr_multiplier, rules.tick_size
            )
        except ValueError:
            skipped += 1
            i += 1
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
            i += 1
            continue

        pos = {
            "symbol": symbol,
            "direction": direction,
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
        }
        i += 1

    if pos is not None:
        last = closed[-1]
        record(_close_trade(pos, last.close, "END", last.close_time, cfg.fee_rate, initial_balance))
        pos = None

    max_streak = cur = 0
    for trade in trades:
        if trade.net_pnl < 0:
            cur += 1
            max_streak = max(max_streak, cur)
        else:
            cur = 0

    settings = {
        "strategy": strategy.name,
        "strategy_description": strategy.description,
        "allow_short": strategy.allow_short,
        "raw_signal_counts": raw_counts,
        "risk_per_trade_pct": cfg.risk_per_trade_pct,
        "max_leverage": cfg.max_leverage,
        "stop_atr_multiplier": cfg.stop_atr_multiplier,
        "atr_period": cfg.atr_period,
        "fee_rate": cfg.fee_rate,
        "tick_size": rules.tick_size,
        "step_size": rules.step_size,
        "min_qty": rules.min_qty,
        "min_notional": rules.min_notional,
    }
    return BacktestResult(
        symbol=symbol,
        timeframe=cfg.timeframe,
        days=int(days) if days is not None else 0,
        start_balance=initial_balance,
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
# Runner: original rule + fixed variants, in-sample / out-of-sample
# ---------------------------------------------------------------------------


def _pct(x: float) -> str:
    return f"{x:+.2f}%"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    parser.add_argument("--balance", type=float, default=1000.0)
    parser.add_argument("--cache-dir", default=".cache/binance_vision")
    parser.add_argument("--out-dir", default="logs/backtest/alertbot")
    args = parser.parse_args(argv)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    t0 = time.time()

    load_dotenv()
    base_cfg = load_config(env=dict(os.environ), require_keys=False)
    end_date = datetime.strptime(END_DATE, "%Y-%m-%d").date()
    end_ms = _day_ms(END_DATE) + DAY_MS - 1
    is_end_ms = _day_ms(IS_END) + DAY_MS - 1
    oos_start_ms = _day_ms(OOS_START)

    # Load data once per (symbol, timeframe).
    data = {}
    first_days = {}
    for symbol in symbols:
        first = date.fromisoformat(FIRST_DAY.get(symbol, "2020-01-01"))
        first_days[symbol] = first
        total_days = (end_date - first).days + 1
        for tf in TIMEFRAMES:
            print(f"Loading {symbol} {tf} ({total_days} days to {END_DATE})...", flush=True)
            data[(symbol, tf)] = fetch_klines(
                symbol, tf, total_days, end_date=end_date, min_warmup_candles=80,
                cache_dir=args.cache_dir, base_url=VISION_BASE, log=lambda *a, **k: None,
            )
    print(f"Data ready in {time.time() - t0:.0f}s", flush=True)

    def window_bounds(symbol: str, part: str):
        start = _day_ms(first_days[symbol].isoformat())
        if part == "IS":
            return start, is_end_ms
        return max(oos_start_ms, start), end_ms

    runs: Dict[tuple, BacktestResult] = {}
    failures: List[str] = []
    strategies = {cid: build_alert_strategy(name) for cid, name, _ in CANDIDATES}

    for cid, name, _label in CANDIDATES:
        strategy = strategies[cid]
        for tf in TIMEFRAMES:
            cfg = replace(base_cfg, timeframe=tf)
            tf_ms = timeframe_ms(tf)
            warmup_ms = (strategy.candles_needed() + 20) * tf_ms
            for symbol in symbols:
                series = data[(symbol, tf)].candles
                rules = default_rules(symbol)
                for part in ("IS", "OOS"):
                    ws, we = window_bounds(symbol, part)
                    sliced = [c for c in series if ws - warmup_ms <= c.open_time <= we]
                    result = simulate_rule(
                        sliced, cfg, symbol, rules, strategy, start_balance=args.balance,
                        window_start_ms=ws, window_end_ms=we, days=int(round((we + 1 - ws) / DAY_MS)),
                    )
                    runs[(cid, tf, symbol, part)] = result
                    save_result(result, base_cfg.log_dir, prefix=f"{cid}_{part}_", subdir="alertbot")
                    for idx, problems in guard_failures(result.trades):
                        failures.append(
                            f"{cid} {tf} {symbol} {part} trade #{idx + 1}: {'; '.join(problems)}"
                        )
    print("Backtests done; building report...", flush=True)

    summary = {
        "data": {"end_date": END_DATE, "is_end": IS_END, "oos_start": OOS_START,
                 "symbols": symbols, "first_day": {k: str(v) for k, v in first_days.items()},
                 "timeframes": list(TIMEFRAMES), "balance": args.balance},
        "candidates": [],
    }

    def agg(cid, tf, part):
        ms = [runs[(cid, tf, s, part)].metrics() for s in symbols]
        total_r = sum(m["total_r"] for m in ms)
        ret = sum(m["return_pct"] for m in ms) / len(ms)
        trades = sum(m["trades"] for m in ms)
        wins = sum(m["wins"] for m in ms)
        losses = sum(m["losses"] for m in ms)
        avg_win = sum(m["avg_win_r"] * m["wins"] for m in ms) / wins if wins else 0.0
        avg_loss = sum(m["avg_loss_r"] * m["losses"] for m in ms) / losses if losses else 0.0
        raw = {"BUY": 0, "SELL": 0}
        alerts = 0
        for s in symbols:
            r = runs[(cid, tf, s, part)]
            raw["BUY"] += r.settings["raw_signal_counts"]["BUY"]
            raw["SELL"] += r.settings["raw_signal_counts"]["SELL"]
            alerts += r.signals
        return {
            "trades": trades, "wins": wins, "losses": losses, "total_r": round(total_r, 3),
            "return_pct": round(ret, 3), "win_rate_pct": round(wins / trades * 100.0, 2) if trades else 0.0,
            "avg_win_r": round(avg_win, 3), "avg_loss_r": round(avg_loss, 3),
            "raw_buy": raw["BUY"], "raw_sell": raw["SELL"], "alerts": alerts,
            "symbols_positive": sum(1 for m in ms if m["total_r"] > 0 and m["return_pct"] > 0),
        }

    print()
    print("=" * 110)
    print("ALERT RULE BACKTEST: 1:2 reward, 2% risk per trade, volatility leverage (max 5x), fee 0.05%/side")
    print(f"In-sample: {first_days[symbols[0]]} .. {IS_END} | Out-of-sample: {OOS_START} .. {END_DATE} | "
          f"start balance {args.balance:.2f} USDT per symbol")
    print("=" * 110)

    print()
    print("### A. The original rule (O0) first: how often does it fire?")
    print()
    print("| Timeframe | Pair | Data window | Raw BUY condition hits | Raw SELL condition hits | Alerts (while flat / long) | Trades | Win rate | Total R | Return % |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for tf in TIMEFRAMES:
        for symbol in symbols:
            for part in ("IS", "OOS"):
                r = runs[("O0", tf, symbol, part)]
                m = r.metrics()
                raw = r.settings["raw_signal_counts"]
                print(
                    f"| {tf} | {symbol} ({part}) | {m['data_start']} .. {m['data_end']} | {raw['BUY']} | "
                    f"{raw['SELL']} | {r.signals} | {m['trades']} | {m['win_rate_pct']:.2f}% | "
                    f"{m['total_r']:+.2f} | {_pct(m['return_pct'])} |"
                )

    print()
    print("### B. Combined results per candidate and timeframe (all pairs)")
    print()
    print("| ID | Timeframe | New idea | Part | Alerts | Trades | Win rate | Total R | Avg win R | Avg loss R | Return % | Pairs + |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for cid, _name, label in CANDIDATES:
        for tf in TIMEFRAMES:
            for part in ("IS", "OOS"):
                a = agg(cid, tf, part)
                print(
                    f"| {cid} | {tf} | {label} | {part} | {a['alerts']} | {a['trades']} | {a['win_rate_pct']:.2f}% | "
                    f"{a['total_r']:+.2f} | {a['avg_win_r']:.2f} | {a['avg_loss_r']:.2f} | "
                    f"{_pct(a['return_pct'])} | {a['symbols_positive']}/{len(symbols)} |"
                )

    print()
    print("### C. Per-pair results (IS and OOS)")
    print()
    print("| ID | TF | Pair | IS alerts | IS trades | IS win rate | IS total R | IS return % | OOS alerts | OOS trades | OOS win rate | OOS total R | OOS return % |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for cid, _name, _label in CANDIDATES:
        for tf in TIMEFRAMES:
            for symbol in symbols:
                vals = {}
                for part in ("IS", "OOS"):
                    r = runs[(cid, tf, symbol, part)]
                    m = r.metrics()
                    vals[part] = (r.signals, m["trades"], m["win_rate_pct"], m["total_r"], m["return_pct"])
                i_, o_ = vals["IS"], vals["OOS"]
                print(
                    f"| {cid} | {tf} | {symbol} | {i_[0]} | {i_[1]} | {i_[2]:.2f}% | {i_[3]:+.2f} | {_pct(i_[4])} | "
                    f"{o_[0]} | {o_[1]} | {o_[2]:.2f}% | {o_[3]:+.2f} | {_pct(o_[4])} |"
                )

    print()
    print("### D. Verdict")
    print()
    print("Promising = IS and OOS combined total R > 0 and return > 0, and at least 2 of 3 pairs positive in OOS.")
    print()
    print("| ID | Timeframe | Rule | IS total R / return | OOS total R / return | OOS trades | OOS pairs + | Verdict |")
    print("|---|---|---|---|---|---|---|---|")
    for cid, _name, label in CANDIDATES:
        for tf in TIMEFRAMES:
            is_a, oos_a = agg(cid, tf, "IS"), agg(cid, tf, "OOS")
            promising = (
                is_a["total_r"] > 0 and is_a["return_pct"] > 0
                and oos_a["total_r"] > 0 and oos_a["return_pct"] > 0
                and oos_a["symbols_positive"] >= 2
            )
            verdict = "promising" if promising else "not promising"
            print(
                f"| {cid} | {tf} | {label} | {is_a['total_r']:+.2f}R / {_pct(is_a['return_pct'])} | "
                f"{oos_a['total_r']:+.2f}R / {_pct(oos_a['return_pct'])} | {oos_a['trades']} | "
                f"{oos_a['symbols_positive']}/{len(symbols)} | {verdict} |"
            )
            summary["candidates"].append({
                "id": cid, "name": _name, "label": label, "timeframe": tf, "verdict": verdict,
                "IS": is_a, "OOS": oos_a,
                "per_symbol": {
                    s: {p: runs[(cid, tf, s, p)].metrics() for p in ("IS", "OOS")} for s in symbols
                },
            })

    # Buy and hold context per symbol and timeframe (daily closes).
    print()
    print("### E. Buy-and-hold benchmark (same windows)")
    print()
    print("| Pair | IS % | OOS % |")
    print("|---|---|---|")
    bench = {}
    for symbol in symbols:
        daily = data[(symbol, "1d")].candles
        row = {}
        for part in ("IS", "OOS"):
            ws, we = window_bounds(symbol, part)
            window = [c for c in daily if ws <= c.open_time <= we]
            row[part] = round((window[-1].close / window[0].open - 1.0) * 100.0, 2) if window else 0.0
        bench[symbol] = row
        print(f"| {symbol} | {_pct(row['IS'])} | {_pct(row['OOS'])} |")
    summary["benchmark_buy_and_hold"] = bench

    summary["guard_failures"] = failures[:50]
    summary["guard"] = "PASS" if not failures else "FAIL"
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    print()
    if failures:
        print("GUARD CHECK FAILED:")
        for line in failures[:50]:
            print(f"  - {line}")
    else:
        print("Guard check: PASS. 0 trades risked more than 2% of the balance at entry, "
              "0 trades had a reward smaller than twice the stop distance (all rules, timeframes, pairs, parts).")
    print(f"Summary saved to {out_dir / 'summary.json'}")
    print(f"Total time: {time.time() - t0:.0f}s")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
