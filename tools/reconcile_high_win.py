"""Reconcile the bot's high_win_rate preset backtest against the R4_ALL50 study.

Uses the bot's own backtest path (futures_bot.backtest.simulate -> live strategy,
risk, limit/fee/filter code) on the same 38 pairs, the same 4h candles built
from Binance 15m archives, and the same OOS periods (2024, 2025, 2026 Jan-Nov).

The bot backtest is single-symbol (each symbol gets its own 1000 USDT). To
compare with the study's one shared account and 5-position cap, the per-symbol
bot trades are replayed on one shared 1000 USDT account: max 5 concurrent
positions, 2% of the current shared balance risked per trade, PnL in R from the
bot trade. Yearly accounts start fresh at 1000 USDT, same as the study.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import sys
import time
from bisect import bisect_left
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from futures_bot.backtest import BacktestTrade, guard_failures, simulate  # noqa: E402
from futures_bot.indicators import Candle  # noqa: E402
from tools.fee_wall import prepare_timeframe  # noqa: E402
from tools.portfolio_walkforward import DAY_MS, PERIODS  # noqa: E402

TF = "4h"
TF_MS = 14_400_000
OUT_DIR = os.path.join(ROOT, "logs", "study", "reconcile_high_win")
PRESET_ENV = {
    "STOP_ATR_MULTIPLIER": 2.0,
    "TAKE_R_MULTIPLIER": 0.5,
    "LIMIT_ENTRY_ENABLED": True,
    "LIMIT_OFFSET_ATR": 0.5,
    "LIMIT_PAD_ATR": 0.0,
    "MAKER_FEE_RATE": 0.0002,
    "MAX_FEE_IN_R": 0.010,
    "ADX_MIN": 25.0,
    "BLOCK_ENTRY_HOURS": (0, 20),
    "TAKE_AS_LIMIT": True,
    "MAX_OPEN_POSITIONS": 5,
}

_G_DATA = []  # filled before fork; workers read copy-on-write


def build_cfg():
    return SimpleNamespace(
        timeframe=TF,
        strategy="high_win_rate",
        htf_timeframe="1d",
        htf_ema_period=200,
        adx_period=14,
        adx_min=25.0,
        stop_atr_multiplier=2.0,
        ema_fast=9,
        ema_slow=21,
        atr_period=14,
        donchian_lookback=20,
        risk_per_trade_pct=2.0,
        max_leverage=5,
        fee_rate=0.0005,           # taker 0.05%
        maker_fee_rate=0.0002,     # maker 0.02%
        take_r_multiplier=0.5,
        limit_entry_enabled=True,
        limit_offset_atr=0.5,
        limit_pad_atr=0.0,
        max_fee_in_r=0.010,
        block_entry_hours=(0, 20),
        take_as_limit=True,
        max_open_positions=5,
    )


def _periods():
    out = []
    for name, start, end_excl in PERIODS:
        if not name.startswith("OOS_"):
            continue
        out.append((name, start, end_excl))
    return out


def _candles_for(pair, start_ms: int, end_ms: int, warmup_bars: int):
    """Build Candle list around [start, end] with enough warm-up bars."""
    grid_start = None
    # Reconstruct open times from the aligned arrays: PairData.offset is the index
    # of GRID_START_MS in the arrays (pre-grid history is kept before it).
    from tools.portfolio_walkforward import GRID_START_MS
    grid_start = GRID_START_MS
    off = pair.offset
    n = len(pair.c)
    times = [grid_start + (i - off) * TF_MS for i in range(n)]
    lo = max(0, bisect_left(times, start_ms) - warmup_bars)
    hi = min(n, bisect_left(times, end_ms))
    return [
        Candle(
            open_time=times[i],
            open=pair.o[i],
            high=pair.h[i],
            low=pair.l[i],
            close=pair.c[i],
            volume=pair.volume[i] if pair.volume is not None else 0.0,
            close_time=times[i] + TF_MS - 1,
            closed=True,
        )
        for i in range(lo, hi)
    ], times[lo], times[hi - 1] if hi > lo else end_ms


def _work(task):
    idx, symbol, period_name, start_ms, end_ms = task
    pair = _G_DATA[idx]
    cfg = build_cfg()
    # Warm-up: strategy.candles_needed is 1272 bars; keep a bit more.
    history_len = 1272
    candles, first_ms, last_ms = _candles_for(pair, start_ms, end_ms, history_len + 30)
    days = int(round((end_ms - start_ms) / DAY_MS))
    result = simulate(
        candles, cfg, symbol, pair.rules, start_balance=1000.0,
        window_start_ms=start_ms, window_end_ms=end_ms - TF_MS, days=days,
    )
    rows = []
    for t in result.trades:
        row = t.to_dict()
        row["period"] = period_name
        rows.append(row)
    return period_name, symbol, rows, result.metrics()


def _month_key(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m")


def replay_portfolio(trades: List[dict], start_ms: int, end_ms: int, start_balance: float = 1000.0):
    """Replay bot trades on one shared account: max 5 open, 2% risk, compounding."""
    ordered = sorted(trades, key=lambda t: (t["entry_time_ms"], t["symbol"]))
    accepted = []
    for t in ordered:
        if not (start_ms <= t["entry_time_ms"] < end_ms):
            continue
        entry = int(t["entry_time_ms"])
        exit_ms = int(t["exit_time_ms"])
        active = [a for a in accepted if int(a["exit_time_ms"]) > entry]
        if len(active) >= 5:
            continue
        realized = sum(float(a["net_pnl_usdt"]) for a in accepted if int(a["exit_time_ms"]) <= entry)
        balance = start_balance + realized
        if balance <= 0:
            continue
        net = balance * 0.02 * float(t["r_multiple"])
        accepted.append(
            dict(symbol=t["symbol"], entry_time_ms=entry, exit_time_ms=exit_ms,
                 r_multiple=float(t["r_multiple"]), net_pnl_usdt=net,
                 period=t["period"], exit_reason=t["exit_reason"])
        )
    # Equity curve and monthly returns.
    months = []
    y, m = datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).year, \
        datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).month
    end_dt = datetime.fromtimestamp((end_ms - 1) / 1000.0, tz=timezone.utc)
    while (y, m) <= (end_dt.year, end_dt.month):
        months.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    monthly = []
    eq = start_balance
    peak = eq
    max_dd = 0.0
    sorted_acc = sorted(accepted, key=lambda a: a["exit_time_ms"])
    cursor = 0
    prev_eq = start_balance
    for yy, mm in months:
        while cursor < len(sorted_acc):
            a = sorted_acc[cursor]
            dt = datetime.fromtimestamp(a["exit_time_ms"] / 1000.0, tz=timezone.utc)
            if (dt.year, dt.month) > (yy, mm):
                break
            eq += a["net_pnl_usdt"]
            cursor += 1
            peak = max(peak, eq)
            if peak > 0:
                max_dd = max(max_dd, (peak - eq) / peak * 100.0)
        ret = (eq / prev_eq - 1.0) * 100.0 if prev_eq > 0 else 0.0
        monthly.append({"month": f"{yy:04d}-{mm:02d}", "return_pct": round(ret, 3), "equity": round(eq, 2)})
        prev_eq = eq
    n_months = len(monthly)
    total_ret = (eq / start_balance - 1.0) * 100.0
    monthly_geom = ((eq / start_balance) ** (1.0 / n_months) - 1.0) * 100.0 if n_months and eq > 0 else 0.0
    wins = [a for a in accepted if a["net_pnl_usdt"] > 0]
    by_year = {}
    for yy in sorted({int(mo["month"][:4]) for mo in monthly}):
        end_eq = [mo["equity"] for mo in monthly if mo["month"].startswith(str(yy))][-1]
        prev = [mo["equity"] for mo in monthly if int(mo["month"][:4]) < yy]
        start_eq = prev[-1] if prev else start_balance
        by_year[yy] = round((end_eq / start_eq - 1.0) * 100.0, 3) if start_eq > 0 else 0.0
    return {
        "trades": len(accepted),
        "wins": len(wins),
        "win_rate_pct": round(len(wins) / len(accepted) * 100.0, 2) if accepted else 0.0,
        "total_return_pct": round(total_ret, 3),
        "monthly_pct": round(monthly_geom, 3),
        "max_drawdown_pct": round(max_dd, 3),
        "worst_month_pct": round(min(mo["return_pct"] for mo in monthly), 3) if monthly else 0.0,
        "months": n_months,
        "year_returns_pct": by_year,
        "monthly": monthly,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--limit-pairs", type=int, default=0)
    args = ap.parse_args(argv)
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = time.time()
    print("[reconcile] loading 38 pairs (4h from 15m archives)", flush=True)
    pairs, dropped, gaps = prepare_timeframe(TF, ["pa20_daily200_slope"], limit_pairs=args.limit_pairs or None)
    global _G_DATA
    _G_DATA = pairs
    print(f"[reconcile] pairs={len(pairs)} dropped={dropped} ({time.time() - t0:.1f}s)", flush=True)

    periods = _periods()
    tasks = [
        (idx, p.symbol, name, start, end_excl)
        for idx, p in enumerate(pairs)
        for name, start, end_excl in periods
    ]
    results = []
    if args.workers > 1:
        ctx = mp.get_context("fork")
        with ctx.Pool(args.workers) as pool:
            for i, res in enumerate(pool.imap_unordered(_work, tasks, chunksize=1), 1):
                results.append(res)
                if i % 10 == 0 or i == len(tasks):
                    print(f"[reconcile] {i}/{len(tasks)} runs ({time.time() - t0:.0f}s)", flush=True)
    else:
        for i, task in enumerate(tasks, 1):
            results.append(_work(task))
            if i % 5 == 0 or i == len(tasks):
                print(f"[reconcile] {i}/{len(tasks)} runs ({time.time() - t0:.0f}s)", flush=True)

    # Pooled bot trades (all pairs/years).
    all_rows = []
    for period_name, symbol, rows, metrics in results:
        all_rows.extend(rows)
    trades = [BacktestTrade(**{k: v for k, v in r.items() if k != "period"}) for r in all_rows]
    wins = [t for t in trades if t.net_pnl > 0]
    pooled = {
        "trades": len(trades),
        "wins": len(wins),
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 2) if trades else 0.0,
        "expectancy_r": round(sum(t.r_multiple for t in trades) / len(trades), 4) if trades else 0.0,
        "guard_failures": len(guard_failures(trades, take_mult=0.5)),
        "risk_breaches": sum(1 for t in trades if t.risk_at_stop > t.balance_before * 0.02 + 1e-7),
        "max_risk_pct": round(max((t.risk_pct_of_balance for t in trades), default=0.0), 4),
        "total_fees_usdt": round(sum(t.fees for t in trades), 4),
        "fee_check_failures": sum(
            1 for t in trades
            if abs(t.fees - (t.entry_fee + t.exit_fee)) > 1e-6 * max(1.0, t.fees) + 1e-9
        ),
        "entry_fee_rates": sorted({t.entry_fee_rate for t in trades}),
        "exit_fee_rates": sorted({t.exit_fee_rate for t in trades}),
    }

    # Portfolio replay per period/year, fresh 1000 each year.
    by_period = {}
    replay = {}
    for name, start, end_excl in periods:
        rows = [r for r in all_rows if r["period"] == name]
        by_period[name] = {
            "trades": len(rows),
            "win_rate_pct": round(sum(1 for r in rows if r["net_pnl"] > 0) / len(rows) * 100.0, 2) if rows else 0.0,
        }
        replay[name] = replay_portfolio(rows, start, end_excl)
    combined = replay_portfolio(all_rows, periods[0][1], periods[-1][2])

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pairs": [p.symbol for p in pairs],
        "dropped": dropped,
        "pooled_bot_trades": pooled,
        "per_period_bot": by_period,
        "portfolio_replay": replay,
        "combined_2024_2026": combined,
        "study": {
            "win_rate_pct": 74.25,
            "monthly_pct": 2.552,
            "total_return_pct": 141.48,
            "max_drawdown_pct": 18.65,
            "worst_month_pct": -17.65,
            "year_returns_pct": {"2024": 47.53, "2025": 25.27, "2026": 30.66},
            "trades": 435,
        },
    }
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    with open(os.path.join(OUT_DIR, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump(all_rows, fh, indent=1)

    print("\nBot backtest with R4_ALL50 settings (same 38 pairs, 2024-2026):")
    print(f"  pooled trades: {pooled['trades']} | win rate: {pooled['win_rate_pct']:.2f}% | "
          f"expectancy: {pooled['expectancy_r']:+.4f}R | guard failures: {pooled['guard_failures']} | "
          f"max risk: {pooled['max_risk_pct']:.4f}%")
    print(f"  fees: {pooled['total_fees_usdt']:.2f} USDT | fee check failures: {pooled['fee_check_failures']} | "
          f"entry rates {pooled['entry_fee_rates']} | exit rates {pooled['exit_fee_rates']}")
    for name, _, _ in periods:
        rp = replay[name]
        bp = by_period[name]
        print(f"  {name}: bot {bp['trades']} trades win {bp['win_rate_pct']:.2f}% | "
              f"portfolio replay: {rp['trades']} trades win {rp['win_rate_pct']:.2f}% "
              f"return {rp['total_return_pct']:+.2f}% maxDD {rp['max_drawdown_pct']:.2f}%")
    print(f"  COMBINED 2024-2026 portfolio replay: win {combined['win_rate_pct']:.2f}% | "
          f"monthly {combined['monthly_pct']:+.3f}% | return {combined['total_return_pct']:+.2f}% | "
          f"max DD {combined['max_drawdown_pct']:.2f}% | worst month {combined['worst_month_pct']:+.2f}% | "
          f"years {combined['year_returns_pct']}")
    print(f"  STUDY R4_ALL50: win 74.25% | monthly +2.552% | return +141.48% | "
          f"max DD 18.65% | worst month -17.65% | years 2024 +47.53%, 2025 +25.27%, 2026 +30.66%")
    print(f"[reconcile] done in {time.time() - t0:.1f}s -> {os.path.join(OUT_DIR, 'summary.json')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
