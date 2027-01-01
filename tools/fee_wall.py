#!/usr/bin/env python3
"""Fee-wall study (round 3, 2026-12): cut the cost per trade to reach 70% at a close target.

Fixed before running (see _build_variants). 24 variants, nothing tuned:

  Entries (the two from round 2):
    A = EMA(20) pullback reclaim + daily EMA(200) trend filter
    B = plain Donchian(20) close breakout
  Timeframes / stops:
    4h with stop 2 x ATR(14)  (baseline, same as round 2)
    4h with stop 3 x ATR(14)  (wide stop, fee smaller in R)
    1d with stop 1.5 x ATR(14) (daily ATR stop; wider in price terms)
  Targets: 1:0.5 and 1:1 (the close targets where the win rate is high)
  Fee mixes:
    T = taker both sides, no limit entry: 0.05% per side (baseline)
    M = resting limit entry at the pullback level (EMA20 for A, the broken
        Donchian level for B) + take-profit limit (maker 0.02% per side),
        stop is a market exit (taker 0.05%). End-of-period close is taker.

Fee in R = fee_rate x 2 / stop_distance (percent units: 100 x rate / stop%).
Position sizing keeps the conservative 0.05% per side fee buffer, so the loss
at the stop never exceeds 2% of the balance. Volatility leverage cap stays 5x.

Walk-forward: in-sample 2021-01-01..2023-12-31; OOS 2024, 2025, 2026 (Jan-Nov)
separately, each starting again from 1000 USDT; 38 pairs; one account; max 5 open
trades; one trade per pair; no slippage; no funding.

Outputs (outside logs/backtest because take ratios below 1:2 are research only):
  logs/study/fee_wall/fw_{vid}_{period}_{tf}.json
  logs/study/fee_wall/summary.json
  logs/fee_wall_report.txt
  logs/fee_wall_yearly.csv, logs/fee_wall_pairs.csv, logs/fee_wall_monthly.csv

Usage:
    .venv/bin/python tools/fee_wall.py --skip-fetch
    .venv/bin/python tools/fee_wall.py --report-only
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import os
import statistics
import sys
import time
from bisect import bisect_left
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from futures_bot.portfolio_sim import (  # noqa: E402
    DAY_MS,
    MAKER_FEE_RATE,
    TAKER_FEE_RATE,
    PairData,
    PortfolioRun,
    Variant,
    build_pair_data,
    simulate_portfolio,
)
from tools.portfolio_walkforward import (  # noqa: E402
    DATA_END_EXCL_MS,
    GRID_START_MS,
    LOG_DIR,
    PAIRS_15M,
    PERIODS,
    _rules_for,
    fetch_all,
)
from tools.reward_curve import (  # noqa: E402
    pair_rows,
    study_guard,
)
from tools.winshape_walkforward import (  # noqa: E402
    align_arrays_vol,
    combine_oos,
    load_arrays_vol,
    month_rows,
    summarize_months,
)

OUT_DIR = os.path.join(LOG_DIR, "study", "fee_wall")
TF_MS = {"4h": 14_400_000, "1d": DAY_MS}
MAX_POSITIONS = 5
SIGNAL_KEYS = [
    "pa20_daily200", "pa20_daily200_limit", "don20", "don20_limit",
]

ENTRIES = (
    ("A", "EMA20 pullback + daily EMA200", "pa20_daily200", "pa20_daily200_limit", "ema20"),
    ("B", "Donchian(20) breakout", "don20", "don20_limit", "don20"),
)
TAKES = (("05", 0.5), ("10", 1.0))
FEE_MODES = (("T", "taker 0.05% both sides", False), ("M", "maker entry+take 0.02%, taker stop", True))


def _build_variants() -> Tuple[Variant, ...]:
    out: List[Variant] = []
    for tf in ("4h", "1d"):
        stops = (2.0, 3.0) if tf == "4h" else (1.5,)
        for eid, elabel, sig_m, sig_l, lvl in ENTRIES:
            for ttag, tv in TAKES:
                for sm in stops:
                    stag = f"{int(round(sm * 10)):02d}"
                    for ftag, flabel, maker in FEE_MODES:
                        vid = f"{eid}{tf}_{ttag}_S{stag}_{ftag}"
                        entry_mode = "limit" if maker else "market"
                        sig_key = sig_l if maker else sig_m
                        label = (
                            f"{elabel}, {tf}, stop {sm:g}xATR, take 1:{tv:g}, "
                            f"{'limit/maker' if maker else 'market/taker'}"
                        )
                        out.append(Variant(
                            vid, label, tf, sig_key, sm, take_mult=tv,
                            entry_mode=entry_mode, maker_fees=maker, limit_level=lvl,
                        ))
    return tuple(out)


VARIANTS = _build_variants()
VMAP = {v.vid: v for v in VARIANTS}


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def resample_with_volume(t, o, h, l, c, v, dst_ms: int):
    """Resample 15m candles to a larger timeframe, bucketed from the UTC epoch.

    Bucket open time = floor(t / dst_ms) * dst_ms so a partial first day (pair
    listed mid-day) still aligns to the daily grid.
    """
    from array import array
    ot = array("q"); oo = array("d"); oh = array("d"); ol = array("d"); oc = array("d"); ov = array("d")
    cur = -1
    for i in range(len(t)):
        b = t[i] // dst_ms
        if b != cur:
            cur = b
            ot.append(b * dst_ms); oo.append(o[i]); oh.append(h[i]); ol.append(l[i]); oc.append(c[i]); ov.append(v[i])
        else:
            if h[i] > oh[-1]:
                oh[-1] = h[i]
            if l[i] < ol[-1]:
                ol[-1] = l[i]
            oc[-1] = c[i]
            ov[-1] += v[i]
    return ot, oo, oh, ol, oc, ov


def prepare_timeframe(tf: str, signal_keys: Sequence[str], limit_pairs: Optional[int] = None):
    tf_ms = TF_MS[tf]
    n_rel = (DATA_END_EXCL_MS - GRID_START_MS) // tf_ms
    max_gap_bars = max(1, int(20 * DAY_MS // tf_ms))
    symbols = list(PAIRS_15M)
    if limit_pairs:
        symbols = symbols[:limit_pairs]
    pairs: List[PairData] = []
    dropped: List[str] = []
    gaps: Dict[str, int] = {}
    t0 = time.time()
    for idx, sym in enumerate(symbols):
        data = load_arrays_vol(sym, "15m")
        t, o, h, l, c, v = resample_with_volume(
            data["t"], data["o"], data["h"], data["l"], data["c"], data["v"], tf_ms
        )
        del data
        aligned = align_arrays_vol(t, o, h, l, c, v, GRID_START_MS, tf_ms, n_rel, max_gap_bars)
        if aligned is None:
            dropped.append(sym)
            print(f"[{tf}] DROP {sym}", flush=True)
            continue
        t, o, h, l, c, v, filled = aligned
        if filled:
            gaps[sym] = filled
        off = bisect_left(t, GRID_START_MS)
        sample = [c[off + r] for r in range(0, n_rel, max(1, n_rel // 250))]
        med = sorted(sample)[len(sample) // 2]
        rules = _rules_for(sym, med)
        pd = build_pair_data(
            sym, tf, tf_ms, rules, t, h, l, c, o, GRID_START_MS, n_rel, signal_keys, volumes=v
        )
        pairs.append(pd)
        if (idx + 1) % 5 == 0 or idx + 1 == len(symbols):
            print(f"[{tf}] prepared {idx + 1}/{len(symbols)} pairs ({time.time() - t0:.0f}s)", flush=True)
    return pairs, dropped, gaps


# ---------------------------------------------------------------------------
# Fee audit + fee math
# ---------------------------------------------------------------------------

def fee_audit(trades, maker: bool) -> dict:
    """Check that each trade's recorded fees equal the chosen maker/taker mix."""
    fails = 0
    max_dev = 0.0
    total_fees = 0.0
    total_price_risk = 0.0
    stop_pcts: List[float] = []
    for t in trades:
        entry_rate = MAKER_FEE_RATE if maker else TAKER_FEE_RATE
        exit_rate = MAKER_FEE_RATE if (maker and t.exit_reason == "TAKE") else TAKER_FEE_RATE
        expected = t.qty * (entry_rate * t.entry_price + exit_rate * t.exit_price)
        dev = abs(t.fees - expected)
        if dev > max_dev:
            max_dev = dev
        if dev > 1e-6 * max(1.0, expected) + 1e-9:
            fails += 1
        total_fees += t.fees
        price_risk = t.qty * t.stop_distance
        total_price_risk += price_risk
        if t.entry_price > 0:
            stop_pcts.append(t.stop_distance / t.entry_price * 100.0)
    med_stop = statistics.median(stop_pcts) if stop_pcts else 0.0
    return {
        "checked": len(trades),
        "fee_failures": fails,
        "max_fee_deviation": round(max_dev, 8),
        "total_fees": round(total_fees, 4),
        "total_price_risk": round(total_price_risk, 4),
        "fee_in_r_measured": round(total_fees / total_price_risk, 4) if total_price_risk > 0 else 0.0,
        "median_stop_pct": round(med_stop, 3),
    }


def fee_r_from_stop(stop_pct: float, maker: bool, win: bool) -> float:
    """Round-trip fee in R for a stop distance in percent of price."""
    if stop_pct <= 0:
        return 0.0
    if maker:
        rates = (MAKER_FEE_RATE + MAKER_FEE_RATE) if win else (MAKER_FEE_RATE + TAKER_FEE_RATE)
    else:
        rates = TAKER_FEE_RATE * 2.0
    return rates * 100.0 / stop_pct


def breakeven_win_rate_asym(take_mult: float, fee_win_r: float, fee_loss_r: float) -> float:
    """p*(take - fee_win) = (1-p)*(1 + fee_loss) -> p = (1+fl)/(1+take+fl-fw)."""
    return (1.0 + fee_loss_r) / (1.0 + take_mult + fee_loss_r - fee_win_r) * 100.0


def expectancy_r_asym(win_pct: float, take_mult: float, fee_win_r: float, fee_loss_r: float) -> float:
    p = win_pct / 100.0
    return p * (take_mult - fee_win_r) - (1.0 - p) * (1.0 + fee_loss_r)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def build_report(summary: dict) -> str:
    lines: List[str] = []
    ap = lines.append
    ap("Fee-wall study: cutting cost per trade at close targets (70% question, round 3)")
    ap("=" * 86)
    ap("Data: Binance USD-M perpetual monthly archives via 15m -> 4h/1d, last complete month 2026-11.")
    ap("In-sample 2021-01-01..2023-12-31 | OOS 2024, 2025, 2026 (Jan-Nov), each fresh 1000 USDT.")
    ap("38 pairs, one account, risk 2% of balance per trade (cap), volatility leverage max 5x,")
    ap("max 5 open trades, one trade per pair, no slippage, no funding. Stop wins if a bar touches both.")
    ap("Fee mixes: T = taker 0.05% per side (market entry, market/taker exits as in round 2);")
    ap("M = resting limit entry + limit take at maker 0.02% per side, stop at taker 0.05%, END close taker.")
    ap("Position sizing keeps the 0.05%/side fee buffer, so loss at stop never exceeds 2% of balance.")
    ap("No parameter was tuned. 24 variants were fixed before the run.")
    ap("")
    # A. fee in R table
    ap("A. Fee in R by stop size and fee mix (fee_rate x 2 / stop_distance; measured = total fees / price risk)")
    ap("| TF / stop | Median stop % of price | T: fee R win = loss | M: fee R win | M: fee R loss | T measured fee R | M measured fee R |")
    ap("|---|---|---|---|---|---|---|")
    for tf, sm in (("4h", 2.0), ("4h", 3.0), ("1d", 1.5)):
        stag = f"S{int(round(sm * 10)):02d}"
        keys = [v.vid for v in VARIANTS if v.timeframe == tf and abs(v.stop_atr - sm) < 1e-9]
        tkeys = [k for k in keys if VMAP[k].maker_fees is False]
        mkeys = [k for k in keys if VMAP[k].maker_fees is True]
        stop_vals = [summary["fee_audit"].get(f"{k}|OOS", {}).get("median_stop_pct", 0.0) for k in keys]
        stop_pos = [x for x in stop_vals if x > 0]
        med_stop = statistics.median(stop_pos) if stop_pos else 0.0
        t_vals = [summary["fee_audit"][f"{k}|OOS"]["fee_in_r_measured"] for k in tkeys if f"{k}|OOS" in summary["fee_audit"]]
        m_vals = [summary["fee_audit"][f"{k}|OOS"]["fee_in_r_measured"] for k in mkeys if f"{k}|OOS" in summary["fee_audit"]]
        t_meas = statistics.median(t_vals) if t_vals else 0.0
        m_meas = statistics.median(m_vals) if m_vals else 0.0
        ap(f"| {tf} stop {sm:g}xATR | {med_stop:.3f}% | {fee_r_from_stop(med_stop, False, True):.4f}R | "
           f"{fee_r_from_stop(med_stop, True, True):.4f}R | {fee_r_from_stop(med_stop, True, False):.4f}R | "
           f"{t_meas:.4f}R | {m_meas:.4f}R |")
    ap("")
    # B. main OOS table
    ap("B. Out-of-sample 2024-2026 (35 months): reward, risk, win rate, return, drawdown")
    ap("| Variant | Entry | TF | Fee | Stop | Take | Trades/mo | Win % | Exp R | Fee R | Monthly % | Return % | Max DD % | Years + | Break-even % | Headroom pp |")
    ap("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for v in VARIANTS:
        o = summary["oos"].get(v.vid)
        if not o:
            continue
        ms = o["months_summary"]
        ap(
            f"| {v.vid} | {v.signal_key.replace('pa20_daily200', 'EMA20 PB').replace('don20', 'Donchian20')} | {v.timeframe} | "
            f"{'M' if v.maker_fees else 'T'} | {v.stop_atr:g}xATR | 1:{v.take_mult:g} | {ms['avg_trades']:.1f} | "
            f"{ms['win_rate_pooled_pct']:.1f} | {o['expectancy_r']:.4f} | {o['fee_in_r']:.4f} | {o['monthly_pct']:.3f} | "
            f"{o['return_pct']:.2f} | {o['max_drawdown_pct']:.1f} | {o['years_positive']}/3 | "
            f"{o['breakeven_win_pct']:.2f} | {o['headroom_pp']:+.2f} |"
        )
    ap("Note: Fee R in this table is measured = total fees / sum(qty x stop distance) over OOS trades.")
    ap("Headroom pp = pooled win rate minus break-even win rate (positive = above break-even).")
    ap("")
    # C. per-year
    ap("C. Per-year OOS detail: trades / win % / return % / max DD % (fresh 1000 USDT each year)")
    ap("| Variant | 2024 | 2025 | 2026 (Jan-Nov) |")
    ap("|---|---|---|---|")
    for v in VARIANTS:
        cells = []
        for pname, _, _ in PERIODS[1:]:
            m = summary["runs"].get(f"{v.vid}|{pname}")
            if not m:
                cells.append("-")
                continue
            ms = m["months_summary"]
            cells.append(
                f"{m['trades']} / {ms['win_rate_pooled_pct']:.1f} / {m['return_pct']:.2f} / {m['max_drawdown_pct']:.1f}"
            )
        ap(f"| {v.vid} | " + " | ".join(cells) + " |")
    ap("")
    # D. break-even table
    ap("D. Break-even win rate for each fee mix and target (asymmetric fees: p = (1+fl)/(1+take+fl-fw))")
    ap("| TF / stop / fee mix | Median stop % | Fee win R | Fee loss R | Break-even 1:0.5 | Break-even 1:1 |")
    ap("|---|---|---|---|---|---|")
    for tf, sm in (("4h", 2.0), ("4h", 3.0), ("1d", 1.5)):
        keys = [
            v.vid for v in VARIANTS
            if v.timeframe == tf and abs(v.stop_atr - sm) < 1e-9 and v.take_mult == 0.5
        ]
        for maker in (False, True):
            sub = [k for k in keys if VMAP[k].maker_fees is maker]
            vals = [summary["fee_audit"][f"{k}|OOS"]["median_stop_pct"] for k in sub
                    if f"{k}|OOS" in summary["fee_audit"] and summary["fee_audit"][f"{k}|OOS"]["median_stop_pct"] > 0]
            med_stop = statistics.median(vals) if vals else 0.0
            fw = fee_r_from_stop(med_stop, maker, True)
            fl = fee_r_from_stop(med_stop, maker, False)
            be05 = breakeven_win_rate_asym(0.5, fw, fl)
            be10 = breakeven_win_rate_asym(1.0, fw, fl)
            ap(f"| {tf} stop {sm:g}xATR, {'M maker' if maker else 'T taker'} | {med_stop:.3f}% | {fw:.4f}R | "
               f"{fl:.4f}R | {be05:.2f}% | {be10:.2f}% |")
    ap("")
    # E. Questions
    q = summary.get("questions", {})
    ap("E. Plain answers")
    h70 = q.get("reaches_70", [])
    if h70:
        ap("Settings with OOS win rate >= 70%: " + ", ".join(
            f"{h['vid']} ({h['win_rate_pct']:.1f}%, {'PROFITABLE' if h['profitable'] else 'loses'} "
            f"{h['monthly_pct']:+.3f}%/mo, years {h['years_positive']}/3, BE {h['breakeven_win_pct']:.2f}%)"
            for h in h70
        ))
    else:
        ap("Settings with OOS win rate >= 70%: NONE.")
    ap(f"1. Any setting with >=70% OOS wins AND profitable after fees? {q.get('answer_q1', 'NO')}")
    if q.get("best_70_profitable"):
        b = q["best_70_profitable"]
        ap(f"   Best: {b['vid']} = {b['win_rate_pct']:.1f}% wins, {b['monthly_pct']:+.3f}%/month, "
           f"OOS return {b['return_pct']:+.2f}%, DD {b['max_drawdown_pct']:.1f}%, years {b['years_positive']}/3.")
    if q.get("best_profitable"):
        b = q["best_profitable"]
        ap(f"2. Highest OOS win rate that is profitable after fees: {b['vid']} = {b['win_rate_pct']:.1f}% wins, "
           f"{b['monthly_pct']:+.3f}%/month, OOS return {b['return_pct']:+.2f}%, DD {b['max_drawdown_pct']:.1f}%, "
           f"years {b['years_positive']}/3, trades/mo {b['trades_per_month']:.1f}, BE {b['breakeven_win_pct']:.2f}%, "
           f"headroom {b['headroom_pp']:+.2f}pp.")
    else:
        ap("2. Highest OOS win rate that is profitable after fees: NONE.")
    if q.get("best_survived"):
        b = q["best_survived"]
        ap(f"   Best that also passes the full checklist (IS positive, OOS positive, >=2/3 years positive, "
           f">50% pairs positive, >=30 trades): {b['vid']} = {b['win_rate_pct']:.1f}% wins, {b['monthly_pct']:+.3f}%/month, "
           f"OOS return {b['return_pct']:+.2f}%, DD {b['max_drawdown_pct']:.1f}%, years {b['years_positive']}/3, "
           f"pairs {b['pairs_positive']}/{b['pairs_traded']}, BE {b['breakeven_win_pct']:.2f}%, headroom {b['headroom_pp']:+.2f}pp.")
    if q.get("highest_win_any"):
        b = q["highest_win_any"]
        ap(f"3. Highest OOS win rate anywhere: {b['vid']} = {b['win_rate_pct']:.2f}% wins, {b['monthly_pct']:+.3f}%/month "
           f"({'profitable' if b['profitable'] else 'NOT profitable'}), BE {b['breakeven_win_pct']:.2f}%, "
           f"headroom {b['headroom_pp']:+.2f}pp, years {b['years_positive']}/3.")
    passing = summary.get("passing", [])
    ap("Variants that pass the full checklist: " + (", ".join(passing) if passing else "NONE"))
    verdicts = summary.get("verdicts", {})
    if verdicts:
        bad = [f"{k}: {v}" for k, v in verdicts.items() if v != "promising"]
        ap("Failures of the checklist:")
        for x in bad:
            ap("  " + x)
    ap("")
    ap("F. Study guard: risk <= 2% of balance at entry, reward = chosen take ratio, fees = chosen fee mix")
    g = summary.get("study_guard", {})
    ap(f"Trades checked: {g.get('checked', 0)}, risk failures: {g.get('risk_failures', 0)}, "
       f"ratio failures: {g.get('ratio_failures', 0)}, fee failures: {g.get('fee_failures', 0)}, "
       f"max risk {g.get('max_risk_pct_of_balance', 0):.4f}% of balance, "
       f"max ratio deviation {g.get('max_ratio_deviation_r', 0):.5f}R.")
    ap("")
    return "\n".join(lines)


def run_analytics_like(run: PortfolioRun):
    rows = month_rows(run.trades, run.monthly)
    return rows, summarize_months(rows, run.max_drawdown_pct, run.max_consecutive_losses)


def save_run(run: PortfolioRun) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"fw_{run.vid}_{run.period}_{run.timeframe}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "metrics": run.metrics(),
            "settings": run.settings,
            "trades": [t.to_dict() for t in run.trades],
        }, fh)
    return path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fee-wall study: maker limits + wide stops + close targets")
    parser.add_argument("--skip-fetch", action="store_true")
    parser.add_argument("--timeframes", default="4h,1d")
    parser.add_argument("--variants", default=None)
    parser.add_argument("--limit-pairs", type=int, default=None)
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args(argv)

    summary_path = os.path.join(OUT_DIR, "summary.json")
    if args.report_only:
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        report = build_report(summary)
        with open(os.path.join(LOG_DIR, "fee_wall_report.txt"), "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
        print(report)
        return 0

    tfs = [t.strip() for t in args.timeframes.split(",") if t.strip()]
    variants = list(VARIANTS)
    if args.variants:
        want = {v.strip().upper() for v in args.variants.split(",")}
        variants = [v for v in VARIANTS if v.vid.upper() in want]
    if not args.skip_fetch and not args.limit_pairs:
        fetch_all()

    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    full_run = (not args.limit_pairs and not args.variants and args.timeframes == "4h,1d")
    summary = {
        "runs": {}, "year_rows": {}, "oos": {}, "study_guard_runs": {}, "fee_audit": {},
        "pairs": {}, "dropped": {}, "gap_filled": {}, "pair_rows": {},
    }
    if not full_run and os.path.exists(summary_path):
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)

    runs: Dict[str, PortfolioRun] = {}
    all_trades = []
    all_pairs: Dict[str, List[dict]] = {}
    all_year: Dict[str, Dict[str, List[dict]]] = {}
    for tf in tfs:
        tv = [v for v in variants if v.timeframe == tf]
        if not tv:
            continue
        keys = sorted({v.signal_key for v in tv} | set(SIGNAL_KEYS))
        print(f"[{tf}] loading + indicators for 38 pairs, keys={keys}", flush=True)
        t0 = time.time()
        pairs, dropped, gaps = prepare_timeframe(tf, keys, args.limit_pairs)
        summary["pairs"][tf] = [p.symbol for p in pairs]
        summary["dropped"][tf] = dropped
        summary["gap_filled"][tf] = gaps
        print(f"[{tf}] pairs ready: {len(pairs)} (dropped {dropped}), {time.time() - t0:.0f}s", flush=True)
        for v in tv:
            all_year.setdefault(v.vid, {})
            for pname, ps, pe in PERIODS:
                t1 = time.time()
                run = simulate_portfolio(
                    pairs, v, TF_MS[tf], GRID_START_MS, ps, pe, period=pname,
                    max_positions=MAX_POSITIONS,
                )
                runs[f"{v.vid}|{pname}"] = run
                m = run.metrics()
                yrows, ysumm = run_analytics_like(run)
                m["months_summary"] = ysumm
                fa = fee_audit(run.trades, v.maker_fees)
                m["fee_in_r"] = fa["fee_in_r_measured"]
                m["median_stop_pct"] = fa["median_stop_pct"]
                summary["fee_audit"][f"{v.vid}|{pname}"] = fa
                summary["runs"][f"{v.vid}|{pname}"] = m
                summary["year_rows"][f"{v.vid}|{pname}"] = yrows
                save_run(run)
                g = study_guard(run.trades, v.take_mult)
                g["fee_failures"] = fa["fee_failures"]
                summary.setdefault("study_guard_runs", {})[f"{v.vid}|{pname}"] = g
                all_trades.extend(run.trades)
                all_year[v.vid][pname] = yrows
                print(
                    f"[{tf}] {v.vid} {pname}: trades={m['trades']} win={ysumm['win_rate_pooled_pct']:.1f}% "
                    f"ret={m['return_pct']:.2f}% monthly={m['monthly_pct']:.3f}% exp={m['expectancy_r']:.4f} "
                    f"feeR={fa['fee_in_r_measured']:.4f} stop%={fa['median_stop_pct']:.2f} "
                    f"dd={m['max_drawdown_pct']:.1f}% guard={g['risk_failures']}/{g['ratio_failures']}/{fa['fee_failures']} "
                    f"({time.time() - t1:.0f}s)",
                    flush=True,
                )
            oos_runs = [runs[f"{v.vid}|{p[0]}"] for p in PERIODS[1:] if f"{v.vid}|{p[0]}" in runs]
            if len(oos_runs) == 3:
                oc = combine_oos(oos_runs)
                tr = oc.pop("trades_list")
                mrows = oc.pop("monthly_rows")
                oc["months_summary"] = summarize_months(
                    mrows, oc["max_drawdown_pct"], oc["max_consecutive_losses"]
                )
                # aggregate fee audit over OOS years
                fa_oos = fee_audit(tr, v.maker_fees)
                summary["fee_audit"][f"{v.vid}|OOS"] = fa_oos
                med_stop = fa_oos["median_stop_pct"]
                fw = fee_r_from_stop(med_stop, v.maker_fees, True)
                fl = fee_r_from_stop(med_stop, v.maker_fees, False)
                wr = oc["months_summary"]["win_rate_pooled_pct"]
                be = breakeven_win_rate_asym(v.take_mult, fw, fl)
                oc["fee_in_r"] = fa_oos["fee_in_r_measured"]
                oc["median_stop_pct"] = med_stop
                oc["fee_win_r"] = round(fw, 4)
                oc["fee_loss_r"] = round(fl, 4)
                oc["breakeven_win_pct"] = round(be, 2)
                oc["headroom_pp"] = round(wr - be, 2)
                oc["expectancy_r_asym"] = round(expectancy_r_asym(wr, v.take_mult, fw, fl), 4)
                summary["oos"][v.vid] = oc
                prs = pair_rows(tr)
                summary["pair_rows"][v.vid] = prs
                all_pairs[v.vid] = prs
        del pairs
        gc.collect()

    if summary["oos"]:
        verdicts = {}
        for k, o in summary["oos"].items():
            im = summary["runs"].get(f"{k}|IS_2021_2023")
            reasons = []
            if not im or im["return_pct"] <= 0:
                reasons.append("IS not profitable")
            if o["return_pct"] <= 0 or o["total_r"] <= 0:
                reasons.append("OOS not profitable after fees")
            if o["years_positive"] < 2:
                reasons.append(f"only {o['years_positive']}/3 OOS years positive")
            if o["pairs_positive_pct"] <= 50.0:
                reasons.append(f"only {o['pairs_positive_pct']:.0f}% of pairs positive OOS")
            if o["trades"] < 30:
                reasons.append(f"too few OOS trades ({o['trades']})")
            verdicts[k] = "promising" if not reasons else "; ".join(reasons)
        summary["verdicts"] = verdicts
        summary["passing"] = [k for k, v in verdicts.items() if v == "promising"]

        def row(k: str) -> dict:
            o = summary["oos"][k]
            v = VMAP[k]
            ms = o["months_summary"]
            return {
                "vid": k,
                "label": v.label,
                "timeframe": v.timeframe,
                "entry": "A" if v.signal_key.startswith("pa20") else "B",
                "stop_atr": v.stop_atr,
                "take_mult": v.take_mult,
                "maker_fees": v.maker_fees,
                "win_rate_pct": ms["win_rate_pooled_pct"],
                "trades_per_month": o["trades_per_month"],
                "expectancy_r": o["expectancy_r"],
                "fee_in_r": o["fee_in_r"],
                "fee_win_r": o["fee_win_r"],
                "fee_loss_r": o["fee_loss_r"],
                "breakeven_win_pct": o["breakeven_win_pct"],
                "headroom_pp": o["headroom_pp"],
                "monthly_pct": o["monthly_pct"],
                "return_pct": o["return_pct"],
                "max_drawdown_pct": o["max_drawdown_pct"],
                "years_positive": o["years_positive"],
                "pairs_positive": o["pairs_positive"],
                "pairs_traded": o["pairs_traded"],
                "pairs_positive_pct": o["pairs_positive_pct"],
                "profitable": bool(o["total_r"] > 0 and o["return_pct"] > 0),
                "checklist": verdicts.get(k, ""),
            }
        all_rows = {k: row(k) for k in summary["oos"]}
        hits = [all_rows[k] for k in all_rows if all_rows[k]["win_rate_pct"] >= 70.0]
        hits.sort(key=lambda r: r["win_rate_pct"], reverse=True)
        profitable = [r for r in all_rows.values() if r["profitable"]]
        profitable.sort(key=lambda r: r["win_rate_pct"], reverse=True)
        survived = [r for r in all_rows.values() if r["checklist"] == "promising"]
        survived.sort(key=lambda r: r["win_rate_pct"], reverse=True)
        hits_prof = [r for r in hits if r["profitable"]]
        highest_win = max(all_rows.values(), key=lambda r: r["win_rate_pct"])
        q = {
            "reaches_70": hits,
            "best_70_profitable": max(hits_prof, key=lambda r: r["win_rate_pct"]) if hits_prof else None,
            "best_profitable": profitable[0] if profitable else None,
            "best_survived": survived[0] if survived else None,
            "highest_win_any": highest_win,
            "answer_q1": "YES" if hits_prof else "NO",
        }
        summary["questions"] = q
        summary["all_rows"] = all_rows

    gruns = summary.get("study_guard_runs", {})
    summary["study_guard"] = {
        "checked": sum(g["checked"] for g in gruns.values()),
        "risk_failures": sum(g["risk_failures"] for g in gruns.values()),
        "ratio_failures": sum(g["ratio_failures"] for g in gruns.values()),
        "fee_failures": sum(g.get("fee_failures", 0) for g in gruns.values()),
        "max_risk_pct_of_balance": max(
            (g["max_risk_pct_of_balance"] for g in gruns.values()), default=0.0
        ),
        "max_ratio_deviation_r": max(
            (g["max_ratio_deviation_r"] for g in gruns.values()), default=0.0
        ),
    }

    # CSV outputs
    fields = [
        "variant", "timeframe", "take_mult", "scope", "month", "return_pct", "trades", "wins", "losses",
        "win_rate_pct", "avg_win_r", "avg_loss_r", "avg_win_pct", "avg_loss_pct",
        "profitable_days", "losing_days", "worst_streak",
    ]
    with open(os.path.join(LOG_DIR, "fee_wall_monthly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for vid in sorted(all_year):
            for scope in sorted(all_year[vid]):
                for r in all_year[vid][scope]:
                    w.writerow({
                        "variant": vid, "timeframe": VMAP[vid].timeframe,
                        "take_mult": VMAP[vid].take_mult, "scope": scope,
                        **{k: r[k] for k in ("month", "return_pct", "trades", "wins", "losses",
                                              "win_rate_pct", "avg_win_r", "avg_loss_r", "avg_win_pct",
                                              "avg_loss_pct", "profitable_days", "losing_days", "worst_streak")},
                    })
    with open(os.path.join(LOG_DIR, "fee_wall_yearly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "timeframe", "take_mult", "stop_atr", "fee_mode", "period", "trades",
                    "trades_per_month", "win_rate_pct", "expectancy_r", "fee_in_r", "median_stop_pct",
                    "breakeven_win_pct", "headroom_pp", "return_pct", "monthly_pct", "max_drawdown_pct"])
        for v in VARIANTS:
            for pname, _, _ in PERIODS:
                m = summary["runs"].get(f"{v.vid}|{pname}")
                if not m:
                    continue
                ms = m["months_summary"]
                fa = summary["fee_audit"].get(f"{v.vid}|{pname}", {})
                med = fa.get("median_stop_pct", 0.0)
                fw = fee_r_from_stop(med, v.maker_fees, True)
                fl = fee_r_from_stop(med, v.maker_fees, False)
                w.writerow([v.vid, v.timeframe, v.take_mult, v.stop_atr, "M" if v.maker_fees else "T",
                            pname, m["trades"], ms["avg_trades"], ms["win_rate_pooled_pct"],
                            m["expectancy_r"], fa.get("fee_in_r_measured", 0.0), med,
                            round(breakeven_win_rate_asym(v.take_mult, fw, fl), 2),
                            round(ms["win_rate_pooled_pct"] - breakeven_win_rate_asym(v.take_mult, fw, fl), 2),
                            m["return_pct"], m["monthly_pct"], m["max_drawdown_pct"]])
    with open(os.path.join(LOG_DIR, "fee_wall_pairs.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "timeframe", "take_mult", "stop_atr", "fee_mode", "symbol", "trades",
                    "wins", "losses", "win_rate_pct", "total_r", "net_pnl"])
        for v in VARIANTS:
            for r in summary.get("pair_rows", {}).get(v.vid, []):
                w.writerow([v.vid, v.timeframe, v.take_mult, v.stop_atr, "M" if v.maker_fees else "T",
                            r["symbol"], r["trades"], r["wins"], r["losses"], r["win_rate_pct"],
                            r["total_r"], r["net_pnl"]])

    report = build_report(summary)
    report_path = os.path.join(LOG_DIR, "fee_wall_report.txt")
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(report + "\n")
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)
    print("\n" + report)
    print(f"\nSaved: {report_path}")
    print(f"Saved: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
