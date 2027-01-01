#!/usr/bin/env python3
"""Honest walk-forward test of new standard strategy ideas on liquid pairs.

Rules of the experiment:
  * risk, sizing, leverage and safety code are unchanged; only the entry signal changes
  * the list of candidates and their timeframes is FIXED (no grid search, no tuning)
  * 10 liquid USDT pairs, data from 2021-01-01 to 2026-12-29 (about 6 years)
  * walk-forward: choose on 2021-2022 (in-sample). Then test untouched, year by
    year: 2023, 2024, 2025, 2026. Each year starts again with 1000 USDT.
  * every pair gets its own 1000 USDT account (the live bot runs one account per
    pair). "Combined" = sum of R and the average return across the 10 pairs.
  * a candidate counts as "promising" only when ALL of these hold:
      - in-sample: combined total R > 0, combined return > 0, >= 6 of 10 pairs positive
      - out-of-sample (4 years together): combined total R > 0, combined return > 0,
        >= 6 of 10 pairs positive, and at least 3 of the 4 OOS years positive

Usage:
    python tools/walkforward.py                 # uses tools/walkforward_data/ cache
    python tools/walkforward.py --workers 4
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

from futures_bot.backtest import guard_failures, save_result, simulate  # noqa: E402
from futures_bot.backtest_data import VISION_BASE, default_rules, fetch_klines  # noqa: E402
from futures_bot.config import load_config  # noqa: E402
from futures_bot.indicators import timeframe_ms  # noqa: E402
from futures_bot.portfolio_backtest import simulate_portfolio  # noqa: E402
from futures_bot.strategy import build_strategy  # noqa: E402

SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "DOGEUSDT", "ADAUSDT", "LINKUSDT", "LTCUSDT", "DOTUSDT",
]
END_DATE = "2026-12-29"
DATA_DAYS = 2250  # 2020-11-15 .. 2026-12-29 (warm-up before 2021-01-01 included)
BALANCE = 1000.0
DAY_MS = 86_400_000

WINDOWS = [
    {"name": "IS-2021-2022", "start": "2021-01-01", "end": "2022-12-31"},
    {"name": "OOS-2023", "start": "2023-01-01", "end": "2023-12-31"},
    {"name": "OOS-2024", "start": "2024-01-01", "end": "2024-12-31"},
    {"name": "OOS-2025", "start": "2025-01-01", "end": "2025-12-31"},
    {"name": "OOS-2026", "start": "2026-01-01", "end": "2026-12-29"},
]
OOS_WINDOWS = [w for w in WINDOWS if w["name"].startswith("OOS")]

# Fixed list. Nothing here was picked after looking at the out-of-sample data.
CANDIDATES = [
    {"cid": "B0", "strategy": "ema_cross", "timeframe": "4h", "portfolio": False,
     "label": "EMA 9/21 cross, 4h (baseline: existing ema_cross)"},
    {"cid": "S1", "strategy": "ema_pullback", "timeframe": "4h", "portfolio": False,
     "label": "Trend pullback: EMA 50/200 trend + RSI(14) dip to 40/60 + EMA(20) reclaim, 4h"},
    {"cid": "S2", "strategy": "ema_pullback", "timeframe": "1h", "portfolio": False,
     "label": "Trend pullback: EMA 50/200 trend + RSI(14) dip to 40/60 + EMA(20) reclaim, 1h"},
    {"cid": "S3", "strategy": "breakout_vol", "timeframe": "4h", "portfolio": False,
     "label": "Volume-expansion breakout: Donchian(20) close breakout + volume > 1.5 x 20-bar average, 4h"},
    {"cid": "S4", "strategy": "range_reversion", "timeframe": "1h", "portfolio": False,
     "label": "Range mean reversion: Bollinger(20, 2) + RSI(14) < 30 / > 70, ADX(14) < 20, EMA(200) trend filter, 1h"},
    {"cid": "S5", "strategy": "momentum_rs", "timeframe": "4h", "portfolio": True,
     "label": "Cross-sectional momentum: 30-day return rank, long strongest / short weakest of 10 pairs, 24h rebalance, 4h"},
]


def _day_ms(text: str) -> int:
    d = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


def _window_bounds(win: dict):
    ws = _day_ms(win["start"])
    we = _day_ms(win["end"]) + DAY_MS - 1
    return ws, we


def _quiet(*_args, **_kwargs):
    return None


def _run_symbol(task):
    """Worker: run one candidate on one symbol for all windows."""
    cand, symbol, cache_dir, log_dir, balance = task
    load_dotenv()
    base_cfg = load_config(env=dict(os.environ), require_keys=False)
    cfg = replace(base_cfg, strategy=cand["strategy"], timeframe=cand["timeframe"])
    strategy = build_strategy(cfg)
    tf_ms = timeframe_ms(cfg.timeframe)
    warmup_candles = strategy.candles_needed(cfg) + 40
    warmup_ms = warmup_candles * tf_ms
    data = fetch_klines(
        symbol, cand["timeframe"], DATA_DAYS, end_date=datetime.strptime(END_DATE, "%Y-%m-%d").date(),
        min_warmup_candles=10, cache_dir=cache_dir, log=_quiet,
    )
    series = data.candles
    rules = default_rules(symbol)
    metrics = {}
    failures = []
    for win in WINDOWS:
        ws, we = _window_bounds(win)
        sliced = [c for c in series if ws - warmup_ms <= c.open_time <= we]
        result = simulate(
            sliced, cfg, symbol, rules, start_balance=balance,
            window_start_ms=ws, window_end_ms=we, days=_days(ws, we),
        )
        save_result(
            result, log_dir, prefix=f"{cand['cid']}_{win['name']}_", subdir="walkforward"
        )
        m = result.metrics()
        m["symbol"] = symbol
        m["window"] = win["name"]
        metrics[win["name"]] = m
        for idx, problems in guard_failures(result.trades):
            failures.append(f"{cand['cid']} {symbol} {win['name']} trade #{idx + 1}: {'; '.join(problems)}")
    return cand["cid"], symbol, metrics, failures


def _days(ws: int, we: int) -> int:
    return int(round((we + 1 - ws) / DAY_MS))


def _fetch_one(args):
    symbol, timeframe, cache_dir = args
    try:
        fetch_klines(
            symbol, timeframe, DATA_DAYS, end_date=datetime.strptime(END_DATE, "%Y-%m-%d").date(),
            min_warmup_candles=10, cache_dir=cache_dir, log=_quiet,
        )
        return True, None
    except Exception as exc:  # pragma: no cover - network
        return False, f"{symbol} {timeframe}: {type(exc).__name__}: {exc}"


def _run_portfolio(cand, symbols, cache_dir, log_dir, balance, out_dir):
    load_dotenv()
    base_cfg = load_config(env=dict(os.environ), require_keys=False)
    cfg = replace(base_cfg, strategy=cand["strategy"], timeframe=cand["timeframe"])
    series = {}
    rules = {}
    for symbol in symbols:
        data = fetch_klines(
            symbol, cand["timeframe"], DATA_DAYS, end_date=datetime.strptime(END_DATE, "%Y-%m-%d").date(),
            min_warmup_candles=10, cache_dir=cache_dir, log=_quiet,
        )
        series[symbol] = data.candles
        rules[symbol] = default_rules(symbol)
    metrics = {}
    per_pair = {}
    failures = []
    runs = {}
    for win in WINDOWS:
        ws, we = _window_bounds(win)
        result = simulate_portfolio(
            series, rules, cfg, window_start_ms=ws, window_end_ms=we,
            start_balance=balance, days=_days(ws, we),
        )
        m = result.metrics()
        m["window"] = win["name"]
        metrics[win["name"]] = m
        runs[win["name"]] = {
            "metrics": m,
            "settings": result.settings,
            "trades": [t.to_dict() for t in result.trades],
        }
        for symbol in symbols:
            rows = [t for t in result.trades if t.symbol == symbol]
            net = sum(t.net_pnl for t in rows)
            per_pair.setdefault(symbol, {})[win["name"]] = {
                "trades": len(rows),
                "wins": sum(1 for t in rows if t.net_pnl > 0),
                "total_r": round(sum(t.r_multiple for t in rows), 3),
                "net_pnl": round(net, 4),
                "return_pct": round(net / balance * 100.0, 3),
            }
        for idx, problems in guard_failures(result.trades):
            failures.append(f"{cand['cid']} {win['name']} trade #{idx + 1}: {'; '.join(problems)}")
    folder = Path(log_dir) / "backtest" / "walkforward"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{cand['cid']}_OOS_ALL_momentum_rs_4h_{END_DATE.replace('-', '')}.json", "w", encoding="utf-8") as fh:
        json.dump({
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "metrics": {"combined": metrics, "per_pair_attribution": per_pair},
            "settings": runs[WINDOWS[0]["name"]]["settings"],
            "runs": {k: v["metrics"] for k, v in runs.items()},
            "trades": [t for v in runs.values() for t in v["trades"]],
        }, fh, indent=2)
    return cand["cid"], per_pair, metrics, failures


def _pct(x):
    return f"{x:+.2f}%"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=min(6, os.cpu_count() or 2))
    parser.add_argument("--cache-dir", default=".cache/binance_vision")
    parser.add_argument("--log-dir", default="logs")
    parser.add_argument("--out-dir", default="logs/backtest/walkforward")
    parser.add_argument("--symbols", default=",".join(SYMBOLS))
    args = parser.parse_args(argv)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    t0 = time.time()

    # 1) Download every needed (symbol, timeframe) once, in parallel.
    needed = sorted({(c["timeframe"], s) for c in CANDIDATES if not c["portfolio"] for s in symbols}
                    | {("4h", s) for s in symbols if any(c["portfolio"] for c in CANDIDATES)})
    print(f"Loading data for {len(symbols)} symbols, timeframes {sorted({tf for tf, _ in needed})}: "
          f"{DATA_DAYS} days to {END_DATE} (Binance public data portal, cached)...", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(_fetch_one, (s, tf, args.cache_dir)) for tf, s in needed]
        errors = []
        for fut in as_completed(futures):
            ok, err = fut.result()
            if not ok:
                errors.append(err)
    if errors:
        for err in errors:
            print(f"  data error: {err}", file=sys.stderr)
        return 1
    print(f"  data ready in {time.time() - t0:.0f}s", flush=True)

    # 2) Single-symbol candidates in parallel workers.
    runs = {}      # cid -> symbol -> window -> metrics
    failures = []
    single = [c for c in CANDIDATES if not c["portfolio"]]
    tasks = [(c, s, args.cache_dir, args.log_dir, BALANCE) for c in single for s in symbols]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(_run_symbol, t) for t in tasks]
        done = 0
        for fut in as_completed(futures):
            cid, symbol, metrics, fails = fut.result()
            runs.setdefault(cid, {})[symbol] = metrics
            failures.extend(fails)
            done += 1
            print(f"  [{done}/{len(tasks)}] {cid} {symbol} done ({time.time() - t0:.0f}s)", flush=True)

    # 3) Portfolio candidate (all pairs at once).
    per_pair_rs = {}
    for cand in CANDIDATES:
        if cand["portfolio"]:
            cid, per_pair, metrics, fails = _run_portfolio(
                cand, symbols, args.cache_dir, args.log_dir, BALANCE, args.out_dir
            )
            per_pair_rs[cid] = per_pair
            runs[cid] = {"__portfolio__": metrics}
            failures.extend(fails)
            print(f"  {cid} portfolio done ({time.time() - t0:.0f}s)", flush=True)

    # 4) Aggregation.
    def window_metrics(cid, symbol, wname):
        if symbol == "__portfolio__":
            return runs[cid]["__portfolio__"][wname]
        return runs[cid][symbol][wname]

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data": {"end_date": END_DATE, "days": DATA_DAYS, "symbols": symbols, "balance_per_pair": BALANCE},
        "windows": WINDOWS,
        "candidates": [],
    }
    verdict_rows = []
    for cand in CANDIDATES:
        cid = cand["cid"]
        is_w = WINDOWS[0]["name"]
        if cand["portfolio"]:
            def mlist(wname):
                return [runs[cid]["__portfolio__"][wname]]
            pair_list = None
        else:
            def mlist(wname):
                return [runs[cid][s][wname] for s in symbols]
            pair_list = symbols
        is_metrics = mlist(is_w)
        is_r = sum(m["total_r"] for m in is_metrics)
        is_ret = sum(m["return_pct"] for m in is_metrics) / len(is_metrics)
        is_trades = sum(m["trades"] for m in is_metrics)
        if cand["portfolio"]:
            pp = per_pair_rs[cid]
            oos_pair_r = {s: sum(pp[s][w["name"]]["total_r"] for w in OOS_WINDOWS) for s in symbols}
            # portfolio years compound (one shared account)
            growth = 1.0
            for w in OOS_WINDOWS:
                growth *= 1.0 + runs[cid]["__portfolio__"][w["name"]]["return_pct"] / 100.0
            oos_ret = (growth - 1.0) * 100.0
        else:
            oos_pair_r = {s: sum(runs[cid][s][w["name"]]["total_r"] for w in OOS_WINDOWS) for s in symbols}
            oos_ret = sum(
                sum(runs[cid][s][w["name"]]["return_pct"] for s in symbols) / len(symbols)
                for w in OOS_WINDOWS
            ) / len(OOS_WINDOWS)
        is_pairs_pos = sum(1 for v in (
            {s: runs[cid][s][is_w]["total_r"] for s in symbols} if not cand["portfolio"]
            else {s: per_pair_rs[cid][s][is_w]["total_r"] for s in symbols}
        ).values() if v > 0)
        oos_pairs_pos = sum(1 for v in oos_pair_r.values() if v > 0)
        oos_r = sum(oos_pair_r.values())
        oos_trades = sum(
            (runs[cid]["__portfolio__"][w["name"]]["trades"] if cand["portfolio"]
             else sum(runs[cid][s][w["name"]]["trades"] for s in symbols))
            for w in OOS_WINDOWS
        )
        year_rs = {}
        for w in OOS_WINDOWS:
            if cand["portfolio"]:
                year_rs[w["name"]] = runs[cid]["__portfolio__"][w["name"]]["total_r"]
            else:
                year_rs[w["name"]] = sum(runs[cid][s][w["name"]]["total_r"] for s in symbols)
        oos_years_pos = sum(1 for v in year_rs.values() if v > 0)
        promising = (
            is_r > 0 and is_ret > 0 and is_pairs_pos >= 6
            and oos_r > 0 and oos_ret > 0 and oos_pairs_pos >= 6 and oos_years_pos >= 3
        )
        entry = {
            "cid": cid, "label": cand["label"], "strategy": cand["strategy"], "timeframe": cand["timeframe"],
            "portfolio": cand["portfolio"],
            "verdict": "PROMISING" if promising else "not promising",
            "is": {"total_r": round(is_r, 3), "return_pct": round(is_ret, 3), "trades": is_trades,
                   "pairs_positive": is_pairs_pos, "pairs": len(symbols)},
            "oos": {"total_r": round(oos_r, 3), "return_pct": round(oos_ret, 3), "trades": oos_trades,
                    "pairs_positive": oos_pairs_pos, "pairs": len(symbols), "years_positive": oos_years_pos,
                    "year_total_r": {k: round(v, 3) for k, v in year_rs.items()}},
            "per_pair_total_r": {
                s: {"IS": round((per_pair_rs[cid][s][is_w]["total_r"] if cand["portfolio"]
                                 else runs[cid][s][is_w]["total_r"]), 3),
                    "OOS": round(oos_pair_r[s], 3)} for s in symbols
            },
            "runs": (
                {"__portfolio__": {w["name"]: runs[cid]["__portfolio__"][w["name"]] for w in WINDOWS}}
                if cand["portfolio"] else
                {s: {w["name"]: runs[cid][s][w["name"]] for w in WINDOWS} for s in symbols}
            ),
        }
        if cand["portfolio"]:
            entry["per_pair_attribution"] = per_pair_rs[cid]
        summary["candidates"].append(entry)
        verdict_rows.append(entry)

    # 5) Print report.
    print()
    print("=" * 110)
    print("WALK-FORWARD TEST: 10 USDT pairs, 2021-01-01 .. 2026-12-29, start balance 1000 USDT per pair, "
          "risk 2%/trade, 1:2, max leverage 5x, fee 0.05%/side")
    print("In-sample (selection): 2021-01-01 .. 2022-12-31 | Out-of-sample: 2023, 2024, 2025, 2026 tested untouched, year by year")
    print("=" * 110)
    print()
    print("### A. Verdict summary")
    print()
    print("| ID | Candidate | IS total R | IS return % | IS pairs + | OOS total R | OOS return % | OOS pairs + | Positive OOS years | Verdict |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for e in verdict_rows:
        print(
            f"| {e['cid']} | {e['label']} | {e['is']['total_r']:+.2f} | {_pct(e['is']['return_pct'])} | "
            f"{e['is']['pairs_positive']}/{e['is']['pairs']} | {e['oos']['total_r']:+.2f} | "
            f"{_pct(e['oos']['return_pct'])} | {e['oos']['pairs_positive']}/{e['oos']['pairs']} | "
            f"{e['oos']['years_positive']}/4 | {e['verdict']} |"
        )

    print()
    print("### B. Combined results per window (all pairs together)")
    print()
    print("| ID | Window | Trades | Win rate | Total R | Avg win R | Avg loss R | Expectancy R | Return % | Pairs positive |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for cand in CANDIDATES:
        cid = cand["cid"]
        for w in WINDOWS:
            if cand["portfolio"]:
                ms = [window_metrics(cid, "__portfolio__", w["name"])]
            else:
                ms = [window_metrics(cid, s, w["name"]) for s in symbols]
            trades = sum(m["trades"] for m in ms)
            wins = sum(m["wins"] for m in ms)
            total_r = sum(m["total_r"] for m in ms)
            avg_win = (sum(m["avg_win_r"] * (m["wins"]) for m in ms) / wins) if wins else 0.0
            losses = sum(m["losses"] for m in ms)
            avg_loss = (
                sum(m["avg_loss_r"] * m["losses"] for m in ms) / losses if losses else 0.0
            )
            ret = sum(m["return_pct"] for m in ms) / len(ms)
            if cand["portfolio"]:
                pairs_pos = sum(1 for s in symbols if per_pair_rs[cid][s][w["name"]]["total_r"] > 0)
            else:
                pairs_pos = sum(1 for m in ms if m["total_r"] > 0)
            win_rate = wins / trades * 100.0 if trades else 0.0
            exp = total_r / trades if trades else 0.0
            print(
                f"| {cid} | {w['name']} | {trades} | {win_rate:.2f}% | {total_r:+.2f} | {avg_win:.2f} | "
                f"{avg_loss:.2f} | {exp:+.3f} | {_pct(ret)} | {pairs_pos}/{len(symbols)} |"
            )

    print()
    print("### C. Per-pair results (IS whole period, OOS = 4 years together)")
    print()
    print("| ID | Pair | IS trades | IS total R | IS return % | OOS trades | OOS total R | OOS return % | OOS win rate |")
    print("|---|---|---|---|---|---|---|---|---|")
    for cand in CANDIDATES:
        cid = cand["cid"]
        if cand["portfolio"]:
            pp = per_pair_rs[cid]
            for s in symbols:
                is_m = pp[s][WINDOWS[0]["name"]]
                oos_trades = sum(pp[s][w["name"]]["trades"] for w in OOS_WINDOWS)
                oos_wins = sum(pp[s][w["name"]]["wins"] for w in OOS_WINDOWS)
                oos_r = sum(pp[s][w["name"]]["total_r"] for w in OOS_WINDOWS)
                oos_ret = sum(pp[s][w["name"]]["return_pct"] for w in OOS_WINDOWS)
                wr = oos_wins / oos_trades * 100.0 if oos_trades else 0.0
                print(
                    f"| {cid} | {s} | {is_m['trades']} | {is_m['total_r']:+.2f} | {_pct(is_m['return_pct'])} | "
                    f"{oos_trades} | {oos_r:+.2f} | {_pct(oos_ret)} | {wr:.2f}% |"
                )
        else:
            for s in symbols:
                is_m = runs[cid][s][WINDOWS[0]["name"]]
                oos = [runs[cid][s][w["name"]] for w in OOS_WINDOWS]
                oos_trades = sum(m["trades"] for m in oos)
                oos_wins = sum(m["wins"] for m in oos)
                oos_r = sum(m["total_r"] for m in oos)
                oos_ret = sum(m["return_pct"] for m in oos)
                wr = oos_wins / oos_trades * 100.0 if oos_trades else 0.0
                print(
                    f"| {cid} | {s} | {is_m['trades']} | {is_m['total_r']:+.2f} | {_pct(is_m['return_pct'])} | "
                    f"{oos_trades} | {oos_r:+.2f} | {_pct(oos_ret)} | {wr:.2f}% |"
                )

    # Buy & hold benchmark per window (average across the 10 pairs) for context.
    print()
    print("### D. Buy-and-hold benchmark (average return across the 10 pairs, same windows)")
    print()
    bench_rows = []
    hourly_cache = {}
    for s in symbols:
        data = fetch_klines(
            s, "1h", DATA_DAYS, end_date=datetime.strptime(END_DATE, "%Y-%m-%d").date(),
            min_warmup_candles=10, cache_dir=args.cache_dir, log=_quiet,
        )
        hourly_cache[s] = data.candles
    print("| Window | Average buy & hold % | BTCUSDT % | ETHUSDT % | Pairs up |")
    print("|---|---|---|---|---|")
    for w in WINDOWS:
        ws, we = _window_bounds(w)
        rets = {}
        for s in symbols:
            window = [c for c in hourly_cache[s] if ws <= c.open_time <= we]
            rets[s] = (window[-1].close / window[0].open - 1.0) * 100.0 if window else 0.0
        avg = sum(rets.values()) / len(rets)
        up = sum(1 for v in rets.values() if v > 0)
        print(f"| {w['name']} | {_pct(avg)} | {_pct(rets.get('BTCUSDT', 0.0))} | {_pct(rets.get('ETHUSDT', 0.0))} | {up}/{len(symbols)} |")
        bench_rows.append({"window": w["name"], "average_pct": round(avg, 3),
                           "pairs": {s: round(v, 3) for s, v in rets.items()}})
    summary["benchmark_buy_and_hold"] = bench_rows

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
              "0 trades had a reward smaller than twice the stop distance (all candidates, all windows, all pairs).")
    print(f"Summary saved to {out_dir / 'summary.json'}")
    print(f"Total time: {time.time() - t0:.0f}s")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
