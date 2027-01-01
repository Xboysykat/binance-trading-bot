#!/usr/bin/env python3
"""Compare a small, FIXED set of strategy variants in-sample and out-of-sample.

Rules of this experiment:
  * risk, sizing, leverage and safety code are unchanged; only the entry signal differs
  * the variant list is fixed and small (no grid search, no parameter tuning)
  * older 70% of the days = in-sample (IS), newest 30% = out-of-sample (OOS)
  * a variant is "promising" only when it makes money after fees in BOTH parts

Usage:
    python tools/compare_variants.py --days 365 --symbols BTCUSDT,ETHUSDT --balance 1000
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

from futures_bot.backtest import guard_failures, save_result, simulate  # noqa: E402
from futures_bot.backtest_data import VISION_BASE, default_rules, fetch_klines, parse_end_date  # noqa: E402
from futures_bot.config import load_config  # noqa: E402
from futures_bot.strategy import build_strategy  # noqa: E402

IN_SAMPLE_SHARE = 0.70


@dataclass(frozen=True)
class Variant:
    vid: str
    label: str
    strategy: str
    timeframe: str
    stop_atr_multiplier: float


# Fixed list. Nothing here was picked after looking at the OOS data.
VARIANTS = [
    Variant("V0", "EMA 9/21 cross, 15m, stop 1.5 ATR (current default)", "ema_cross", "15m", 1.5),
    Variant("V1", "EMA 9/21 cross, 1h, stop 1.5 ATR", "ema_cross", "1h", 1.5),
    Variant("V2", "EMA 9/21 cross, 4h, stop 1.5 ATR", "ema_cross", "4h", 1.5),
    Variant("V3", "EMA 9/21 cross, 15m, stop 2.5 ATR (wider stop)", "ema_cross", "15m", 2.5),
    Variant("V4", "EMA 9/21 cross, 15m + 4h EMA(50) trend filter", "ema_htf", "15m", 1.5),
    Variant("V5", "EMA 9/21 cross, 1h + 4h EMA(50) trend filter (HTF trend only)", "ema_htf", "1h", 1.5),
    Variant("V6", "EMA 9/21 cross, 15m + ADX(14) >= 20 chop filter", "ema_adx", "15m", 1.5),
    Variant("V7", "Donchian(20) breakout, 4h, stop 1.5 ATR", "donchian", "4h", 1.5),
]


def _ms(day: date) -> int:
    from datetime import datetime, timezone

    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def _window_metrics(m: dict) -> list:
    return [
        str(m["trades"]), f"{m['win_rate_pct']:.2f}%", f"{m['total_r']:.2f}", f"{m['avg_win_r']:.2f}",
        f"{m['avg_loss_r']:.2f}", str(m["risk_breaches"]), str(m["ratio_breaches"]),
        f"{m['return_pct']:.2f}",
    ]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=365, help="total complete UTC days (default 365)")
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    parser.add_argument("--balance", type=float, default=1000.0)
    parser.add_argument("--end-date", default=None, help="last UTC day, YYYY-MM-DD (default: latest published day)")
    parser.add_argument("--cache-dir", default=".cache/binance_vision")
    parser.add_argument("--data-url", default=None)
    parser.add_argument("--out-dir", default="logs/backtest/variants")
    args = parser.parse_args(argv)

    if args.days < 10:
        print("--days must be at least 10 for an in-sample / out-of-sample split", file=sys.stderr)
        return 2

    load_dotenv()
    base_cfg = load_config(env=dict(os.environ), require_keys=False)

    # The newest published day decides the window end.
    provisional_end = parse_end_date(args.end_date)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    # Variant configs + per-timeframe warmup requirement.
    variant_cfgs = {}
    warmup_by_timeframe = {}
    for variant in VARIANTS:
        cfg = replace(
            base_cfg,
            strategy=variant.strategy,
            timeframe=variant.timeframe,
            stop_atr_multiplier=variant.stop_atr_multiplier,
        )
        strategy = build_strategy(cfg)
        variant_cfgs[variant.vid] = (cfg, strategy)
        need = strategy.candles_needed(cfg) + 5
        warmup_by_timeframe[variant.timeframe] = max(warmup_by_timeframe.get(variant.timeframe, 0), need)

    # Fetch all needed data once per (symbol, timeframe).
    data = {}
    for symbol in symbols:
        for timeframe, warmup in warmup_by_timeframe.items():
            print(f"Loading {symbol} {timeframe} ({args.days} days + warmup {warmup} candles)...", flush=True)
            data[(symbol, timeframe)] = fetch_klines(
                symbol, timeframe, args.days, end_date=provisional_end, min_warmup_candles=warmup,
                cache_dir=args.cache_dir, base_url=args.data_url or VISION_BASE,
            )

    # Actual window after trimming unpublished trailing days (same for all series).
    end_day = min(d.end_day for d in data.values())
    start_day = end_day - timedelta(days=args.days - 1)
    is_days = int(round(args.days * IN_SAMPLE_SHARE))
    oos_days = args.days - is_days
    is_end = start_day + timedelta(days=is_days - 1)
    oos_start = is_end + timedelta(days=1)
    is_start_ms, is_end_ms = _ms(start_day), _ms(is_end) + 86_400_000 - 1
    oos_start_ms, oos_end_ms = _ms(oos_start), _ms(end_day) + 86_400_000 - 1

    print()
    print(
        f"In-sample: {start_day} .. {is_end} ({is_days} days) | "
        f"Out-of-sample: {oos_start} .. {end_day} ({oos_days} days) | start balance {args.balance:.2f} USDT | "
        f"fee {base_cfg.fee_rate:g} | risk {base_cfg.risk_per_trade_pct:g}%/trade | max leverage {base_cfg.max_leverage}x"
    )

    runs = {}  # (vid, symbol, part) -> BacktestResult
    failures = []
    for variant in VARIANTS:
        cfg, strategy = variant_cfgs[variant.vid]
        for symbol in symbols:
            rules = default_rules(symbol)
            series = data[(symbol, variant.timeframe)].candles
            for part, w_start, w_end, part_days in (
                ("IS", is_start_ms, is_end_ms, is_days),
                ("OOS", oos_start_ms, oos_end_ms, oos_days),
            ):
                result = simulate(
                    series, cfg, symbol, rules, start_balance=args.balance,
                    window_start_ms=w_start, window_end_ms=w_end, days=part_days,
                )
                runs[(variant.vid, symbol, part)] = result
                save_result(result, base_cfg.log_dir, prefix=f"{variant.vid}_{part}_")
                for idx, problems in guard_failures(result.trades):
                    failures.append(f"{variant.vid} {symbol} {part} trade #{idx + 1}: {'; '.join(problems)}")

    # Benchmark (buy and hold over each part) for context.
    bench = {}
    for symbol in symbols:
        hourly = data[(symbol, "1h")].candles
        for part, w_start, w_end in (("IS", is_start_ms, is_end_ms), ("OOS", oos_start_ms, oos_end_ms)):
            window = [c for c in hourly if w_start <= c.open_time <= w_end]
            bench[(symbol, part)] = (window[-1].close / window[0].open - 1.0) * 100.0

    header = (
        "| ID | Symbol | Trades | Win rate | Total R | Avg win R | Avg loss R | 2% breaks | 1:2 breaks | Return % |"
    )
    sep = "|---|---|---|---|---|---|---|---|---|---|"
    for part, title in (("IS", "IN-SAMPLE (older 70%)"), ("OOS", "OUT-OF-SAMPLE (newest 30%)")):
        print()
        print(f"### {title}")
        print()
        print(header)
        print(sep)
        for variant in VARIANTS:
            for symbol in symbols:
                m = runs[(variant.vid, symbol, part)].metrics()
                print(f"| {variant.vid} | {symbol} | " + " | ".join(_window_metrics(m)) + " |")

    print()
    print("### Details (fees, leverage, losing streaks, skipped signals)")
    print()
    print("| ID | Symbol | Part | Signals | Skipped | Avg leverage | Max losing streak | Fees USDT | End balance |")
    print("|---|---|---|---|---|---|---|---|---|")
    for variant in VARIANTS:
        for symbol in symbols:
            for part in ("IS", "OOS"):
                m = runs[(variant.vid, symbol, part)].metrics()
                print(
                    f"| {variant.vid} | {symbol} | {part} | {m['signals']} | {m['skipped_signals']} | "
                    f"{m['avg_leverage']:.2f}x | {m['max_consecutive_losses']} | {m['total_fees_usdt']:.2f} | "
                    f"{m['end_balance']:.2f} |"
                )

    print()
    print("### Verdict per variant")
    print()
    print(
        "Promising = total R above 0 after fees in BOTH in-sample and out-of-sample, "
        "on BOTH symbols. Anything else is not put forward."
    )
    print()
    print("| ID | Variant | IS total R (BTC / ETH) | OOS total R (BTC / ETH) | OOS trades (BTC / ETH) | OOS win rate (BTC / ETH) | OOS return % (BTC / ETH) | Verdict |")
    print("|---|---|---|---|---|---|---|---|")
    summary = {"window": {"start": str(start_day), "is_end": str(is_end), "oos_start": str(oos_start), "end": str(end_day),
                          "is_days": is_days, "oos_days": oos_days, "balance": args.balance},
               "variants": []}
    for variant in VARIANTS:
        is_m = [runs[(variant.vid, s, "IS")].metrics() for s in symbols]
        oos_m = [runs[(variant.vid, s, "OOS")].metrics() for s in symbols]
        is_r = " / ".join(f"{m['total_r']:.2f}" for m in is_m)
        oos_r = " / ".join(f"{m['total_r']:.2f}" for m in oos_m)
        oos_trades = " / ".join(str(m["trades"]) for m in oos_m)
        oos_win = " / ".join(f"{m['win_rate_pct']:.2f}%" for m in oos_m)
        oos_ret = " / ".join(f"{m['return_pct']:.2f}" for m in oos_m)
        is_pos = all(m["total_r"] > 0 and m["return_pct"] > 0 for m in is_m)
        oos_pos = all(m["total_r"] > 0 and m["return_pct"] > 0 for m in oos_m)
        verdict = "promising" if (is_pos and oos_pos) else "not promising"
        print(
            f"| {variant.vid} | {variant.label} | {is_r} | {oos_r} | {oos_trades} | {oos_win} | {oos_ret} | {verdict} |"
        )
        summary["variants"].append({
            "id": variant.vid, "label": variant.label, "strategy": variant.strategy,
            "timeframe": variant.timeframe, "stop_atr_multiplier": variant.stop_atr_multiplier,
            "verdict": verdict,
            "runs": {s: {"IS": runs[(variant.vid, s, "IS")].metrics(), "OOS": runs[(variant.vid, s, "OOS")].metrics()} for s in symbols},
        })

    print()
    print("Buy-and-hold benchmark over the same parts: " + ", ".join(
        f"{s} IS {bench[(s, 'IS')]:+.2f}% / OOS {bench[(s, 'OOS')]:+.2f}%" for s in symbols
    ))
    print()
    if failures:
        print("GUARD CHECK FAILED:")
        for line in failures[:50]:
            print(f"  - {line}")
        return 1
    print(
        "Guard check: PASS. 0 trades risked more than 2% of the balance at entry, "
        "0 trades had a reward smaller than twice the stop distance (all variants, both parts)."
    )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    print(f"Summary saved to {out_dir / 'summary.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
