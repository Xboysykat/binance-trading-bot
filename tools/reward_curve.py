#!/usr/bin/env python3
"""Reward-ratio curve and win-rate lift study (round 2, 2026-12).

One question: where does a 70% win rate actually exist, and what does it earn?

Fixed before running (see VARIANTS):
  * Reward-ratio curve: two simple entries on 1h and 4h over the same 38 pairs:
      A = EMA(20) pullback reclaim + daily EMA(200) trend filter
      B = plain Donchian(20) close breakout
    with the same stop (2 x ATR(14)) and take profit at 0.5, 1.0, 1.5, 2.0, 3.0 R.
  * Three lift attempts on entry A, all keeping 1:2:
      L1a limit entry at EMA(20) of the signal bar (stop 1 x ATR, 1:2)
      L1b half position out at +0.5R, rest to the 1:2 target ("green trade" win rate)
      L1c regime filter: daily EMA(50)/EMA(200) aligned + daily ADX(14) >= 25
          + entry-timeframe ATR(14) above its prior 50-bar average
  * No parameter is tuned. Same risk rules as the main bot: risk 2% of current
    balance max, volatility leverage max 5x, fee 0.05% per side.

Walk-forward: in-sample 2021-01-01..2023-12-31; out-of-sample 2024, 2025 and
2026 (Jan-Nov) separately, each starting again from 1000 USDT.

Outputs (kept outside logs/backtest because take ratios below 1:2 are research
only and must not be mixed with the main bot's 1:2 guard):
  logs/study/reward_curve/rc_{vid}_{period}_{tf}.json
  logs/study/reward_curve/summary.json
  logs/reward_curve_report.txt
  logs/reward_curve_yearly.csv, logs/reward_curve_pairs.csv, logs/reward_curve_monthly.csv

Usage:
    .venv/bin/python tools/reward_curve.py --skip-fetch
    .venv/bin/python tools/reward_curve.py --report-only
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import math
import os
import sys
import time
from array import array
from bisect import bisect_left
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from futures_bot.portfolio_sim import (  # noqa: E402
    DAY_MS,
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
from tools.winshape_walkforward import (  # noqa: E402
    align_arrays_vol,
    combine_oos,
    load_arrays_vol,
    month_rows,
    summarize_months,
)

OUT_DIR = os.path.join(LOG_DIR, "study", "reward_curve")
TF_MS = {"1h": 3_600_000, "4h": 14_400_000}
STOP_MULTS = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0)
ROUND_TRIP_FEE = 0.001
MAX_POSITIONS = 5
SIGNAL_KEYS = ["pa20_daily200", "don20", "pa20_daily200_limit", "pa20_daily200_regime"]

ENTRIES = (
    ("A", "EMA20 pullback + daily EMA200", "pa20_daily200"),
    ("B", "Donchian(20) breakout", "don20"),
)
RATIOS = (("0.5", 0.5), ("1.0", 1.0), ("1.5", 1.5), ("2.0", 2.0), ("3.0", 3.0))


def _build_variants() -> Tuple[Variant, ...]:
    out: List[Variant] = []
    for tf in ("1h", "4h"):
        for eid, elabel, key in ENTRIES:
            for rl, rv in RATIOS:
                out.append(Variant(
                    f"{eid}{tf}_{rl}",
                    f"{elabel}, {tf}, stop 2xATR, take {rv:g}R",
                    tf, key, 2.0, take_mult=rv,
                ))
    for tf in ("1h", "4h"):
        out.append(Variant(
            f"L1a_{tf}", f"Lift a: limit at EMA20, stop 1xATR, 1:2, {tf}",
            tf, "pa20_daily200_limit", 1.0, take_mult=2.0, entry_mode="limit",
        ))
        out.append(Variant(
            f"L1b_{tf}", f"Lift b: half out at +0.5R, rest 1:2, {tf}",
            tf, "pa20_daily200", 2.0, take_mult=2.0, partial_at=0.5,
        ))
        out.append(Variant(
            f"L1c_{tf}", f"Lift c: strong daily trend + ADX + high ATR regime, {tf}",
            tf, "pa20_daily200_regime", 2.0, take_mult=2.0,
        ))
    return tuple(out)


VARIANTS = _build_variants()


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


def resample_with_volume(t, o, h, l, c, v, dst_ms: int):
    ot = array("q"); oo = array("d"); oh = array("d"); ol = array("d"); oc = array("d"); ov = array("d")
    cur = -1
    for i in range(len(t)):
        b = t[i] // dst_ms
        if b != cur:
            cur = b
            ot.append(t[i]); oo.append(o[i]); oh.append(h[i]); ol.append(l[i]); oc.append(c[i]); ov.append(v[i])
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
    atr_medians: Dict[str, float] = {}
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
        sample = [c[off + r] for r in range(0, n_rel, 97)]
        med = sorted(sample)[len(sample) // 2]
        rules = _rules_for(sym, med)
        pd = build_pair_data(
            sym, tf, tf_ms, rules, t, h, l, c, o, GRID_START_MS, n_rel, signal_keys, volumes=v
        )
        is_end = (PERIODS[0][2] - GRID_START_MS) // tf_ms
        step = max(1, is_end // 300)
        atrs = []
        for r in range(0, is_end, step):
            k = off + r
            a = pd.atr[k]
            if a == a and c[k] > 0:
                atrs.append(a / c[k] * 100.0)
        if atrs:
            atrs.sort()
            atr_medians[pd.symbol] = atrs[len(atrs) // 2]
        pairs.append(pd)
        if (idx + 1) % 5 == 0 or idx + 1 == len(symbols):
            print(f"[{tf}] prepared {idx + 1}/{len(symbols)} pairs ({time.time() - t0:.0f}s)", flush=True)
    return pairs, dropped, atr_medians, gaps


# ---------------------------------------------------------------------------
# Study guard (2% risk cap on every trade; reward exactly the chosen ratio)
# ---------------------------------------------------------------------------


def study_guard(trades, take_mult: float) -> dict:
    risk_fail = 0
    ratio_fail = 0
    max_risk_pct = 0.0
    max_ratio_dev = 0.0
    for t in trades:
        if t.risk_at_stop > t.balance_before * 0.02 + 1e-7 or t.risk_pct_of_balance > 2.0 + 1e-7:
            risk_fail += 1
        if t.risk_pct_of_balance > max_risk_pct:
            max_risk_pct = t.risk_pct_of_balance
        if t.stop_distance <= 0:
            ratio_fail += 1
            continue
        target = take_mult * t.stop_distance
        dev = abs(t.reward_distance - target) / t.stop_distance
        if dev > max_ratio_dev:
            max_ratio_dev = dev
        # tick rounding can only round the take away from entry; allow one small tick band
        if t.reward_distance < target - 1e-9 or dev > 0.01:
            ratio_fail += 1
        sign = 1.0 if t.direction == "LONG" else -1.0
        if (t.stop_price - t.entry_price) * sign >= 0 or (t.take_price - t.entry_price) * sign <= 0:
            ratio_fail += 1
    return {
        "checked": len(trades),
        "risk_failures": risk_fail,
        "ratio_failures": ratio_fail,
        "max_risk_pct_of_balance": round(max_risk_pct, 4),
        "max_ratio_deviation_r": round(max_ratio_dev, 5),
    }


def pair_rows(trades) -> List[dict]:
    by: Dict[str, list] = {}
    for t in trades:
        by.setdefault(t.symbol, []).append(t)
    rows = []
    for sym in sorted(by):
        ts = by[sym]
        wins = [t for t in ts if t.net_pnl > 0]
        rows.append({
            "symbol": sym,
            "trades": len(ts),
            "wins": len(wins),
            "losses": len(ts) - len(wins),
            "win_rate_pct": round(len(wins) / len(ts) * 100.0, 2) if ts else 0.0,
            "total_r": round(sum(t.r_multiple for t in ts), 3),
            "net_pnl": round(sum(t.net_pnl for t in ts), 2),
        })
    return rows


# ---------------------------------------------------------------------------
# Math: break-even win rate and compounding at a chosen reward ratio
# ---------------------------------------------------------------------------


def breakeven_win_rate(take_mult: float, fee_r: float) -> float:
    """p*(take - fee) = (1-p)*(1 + fee) -> p = (1 + fee) / (1 + take)."""
    return (1.0 + fee_r) / (1.0 + take_mult) * 100.0


def expectancy_r(win_rate_pct: float, take_mult: float, fee_r: float) -> float:
    p = win_rate_pct / 100.0
    return p * (take_mult - fee_r) - (1.0 - p) * (1.0 + fee_r)


def compound_month_pct(win_rate_pct: float, take_mult: float, fee_r: float, trades_per_month: float) -> float:
    p = win_rate_pct / 100.0
    w = 1.0 + 0.02 * (take_mult - fee_r)
    l = 1.0 - 0.02 * (1.0 + fee_r)
    per = (w ** p) * (l ** (1.0 - p))
    return (per ** trades_per_month - 1.0) * 100.0


def ratio_math() -> dict:
    fees = [0.0, 0.035, 0.071, 0.138]
    rows = []
    for r in (0.5, 1.0, 1.5, 2.0, 3.0):
        rows.append({
            "take_mult": r,
            "breakeven_win_rate_by_fee": {
                str(f): round(breakeven_win_rate(r, f), 2) for f in fees
            },
        })
    return {"breakeven": rows, "fees": fees}


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _row_text(v: Variant) -> str:
    return v.vid


def build_report(summary: dict) -> str:
    lines: List[str] = []
    ap = lines.append
    ap("Reward-ratio curve and win-rate lift study (70% question)")
    ap("=" * 78)
    ap("Data: Binance USD-M perpetual monthly archives, last complete month 2026-11.")
    ap("In-sample 2021-01-01..2023-12-31 | OOS years 2024, 2025, 2026 (Jan-Nov 2026).")
    ap("38 pairs, one shared 1000 USDT account per period, risk 2% per trade (cap), volatility leverage max 5x,")
    ap("fee 0.05% per side, max 5 open trades, one trade per pair, entry at next bar open (or limit),")
    ap("no slippage, no funding. Stop = 2 x ATR(14) for the curve (1 x ATR for lift a).")
    ap("")
    if summary.get("atr_medians"):
        ap("A. Fee in R (round-trip fee / stop distance), fixed 2 x ATR stop = 1h 0.035R, 4h 0.010R.")
        ap("| Timeframe | Median ATR% | " + " | ".join(f"stop {m:g}xATR" for m in STOP_MULTS) + " |")
        ap("|---|---|" + "---|" * len(STOP_MULTS))
        for tf in ("1h", "4h"):
            entry = summary["atr_medians"].get(tf)
            if not entry:
                continue
            atr = entry[0]
            cells = []
            for m in STOP_MULTS:
                stop_pct = m * atr
                cells.append(f"{stop_pct:.2f}% / {ROUND_TRIP_FEE / (stop_pct / 100.0):.3f}R")
            ap(f"| {tf} | {atr:.3f}% | " + " | ".join(cells) + " |")
        ap("")
    ap("B. Out-of-sample win rate, expectancy and return by reward ratio (35 OOS months)")
    ap("| Variant | Entry | TF | Take | Trades/mo | Win % | Avg win R | Avg loss R | Expectancy R | Fee R | Return % | Monthly % | Max DD % |")
    ap("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for v in VARIANTS:
        o = summary["oos"].get(v.vid)
        if not o:
            continue
        ms = o["months_summary"]
        ap(
            f"| {v.vid} | {v.signal_key} | {v.timeframe} | 1:{v.take_mult:g} | {ms['avg_trades']:.1f} | "
            f"{ms['win_rate_pooled_pct']:.1f} | {ms['avg_win_r']:.3f} | {ms['avg_loss_r']:.3f} | "
            f"{o['expectancy_r']:.3f} | {o['fee_in_r']:.3f} | {o['return_pct']:.2f} | "
            f"{o['monthly_pct']:.3f} | {o['max_drawdown_pct']:.1f} |"
        )
    ap("")
    ap("C. Per-year OOS detail (trades, win %, return %, max DD % for 2024 / 2025 / 2026)")
    ap("| Variant | 2024 trades / win% / ret% / DD% | 2025 trades / win% / ret% / DD% | 2026 trades / win% / ret% / DD% |")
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
    ap("D. Three lift attempts (keeping 1:2), compared with entry A at 1:2")
    ap("| Variant | Lift | TF | Trades/mo | Trades vs baseline | Win % | Avg win R | Avg loss R | Expectancy R | Fee R | Return % | Monthly % | Max DD % |")
    ap("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for tf in ("1h", "4h"):
        base = summary["oos"].get(f"A{tf}_2.0")
        for vid, label in ((f"L1a_{tf}", "limit at EMA20, stop 1xATR"), (f"L1b_{tf}", "half out at +0.5R"), (f"L1c_{tf}", "strong trend+ADX+ATR regime")):
            o = summary["oos"].get(vid)
            if not o:
                continue
            ms = o["months_summary"]
            fall = ""
            if base:
                bm = base["months_summary"]["avg_trades"]
                fall = f"{(ms['avg_trades'] / bm - 1.0) * 100.0:+.1f}%" if bm > 0 else ""
            ap(
                f"| {vid} | {label} | {tf} | {ms['avg_trades']:.1f} | {fall} | {ms['win_rate_pooled_pct']:.1f} | "
                f"{ms['avg_win_r']:.3f} | {ms['avg_loss_r']:.3f} | {o['expectancy_r']:.3f} | {o['fee_in_r']:.3f} | "
                f"{o['return_pct']:.2f} | {o['monthly_pct']:.3f} | {o['max_drawdown_pct']:.1f} |"
            )
    ap("Note: lift b win % counts trades that ended green (net PnL > 0) after half was closed at +0.5R.")
    ap("")
    ap("E. Verdict: where is 70%?")
    ap("Checklist (fixed): IS positive, OOS positive after fees, >=2/3 OOS years positive, >50% pairs positive,")
    ap(">=30 OOS trades.")
    passing = summary.get("passing", [])
    ap(f"Variants that pass the checklist: {', '.join(passing) if passing else 'NONE'}")
    for k in passing:
        o = summary["oos"][k]
        ms = o["months_summary"]
        im = summary["runs"].get(f"{k}|IS_2021_2023", {})
        ap(f"  {k}: IS {im.get('return_pct', 0):.1f}% | OOS {o['return_pct']:.1f}% ({o['monthly_pct']:.2f}%/mo, "
           f"years {o['years_positive']}/3, pairs {o['pairs_positive']}/{o['pairs_traded']}, win {ms['win_rate_pooled_pct']:.1f}%, "
           f"DD {o['max_drawdown_pct']:.1f}%)")
    best12 = summary.get("best_1to2_vid")
    if best12:
        o = summary["oos"][best12]
        ms = o["months_summary"]
        ap(f"Best OOS win rate at 1:2 (any entry or lift): {best12} = {ms['win_rate_pooled_pct']:.1f}% "
           f"({ms['avg_wins']:.1f} wins / {ms['avg_losses']:.1f} losses per month, {ms['avg_trades']:.1f} trades/month), "
           f"expectancy {o['expectancy_r']:.3f}R, return {o['return_pct']:.2f}% ({o['monthly_pct']:.3f}%/month), "
           f"max DD {o['max_drawdown_pct']:.1f}%, verdict: {summary.get('verdicts', {}).get(best12, ['?', '?'])[1]}.")
    surv = summary.get("best_1to2_survived")
    if surv:
        o = summary["oos"][surv]
        ms = o["months_summary"]
        ap(f"Best OOS win rate at 1:2 that survives the checklist: {surv} = {ms['win_rate_pooled_pct']:.1f}% "
           f"({ms['avg_wins']:.1f} wins / {ms['avg_losses']:.1f} losses per month, {ms['avg_trades']:.1f} trades/month), "
           f"expectancy {o['expectancy_r']:.3f}R, return {o['return_pct']:.2f}% ({o['monthly_pct']:.3f}%/month), "
           f"max DD {o['max_drawdown_pct']:.1f}%.")
    c70 = summary.get("closest_70")
    if c70:
        ap(f"Closest OOS win rate to 70%: {c70['vid']} (take 1:{c70['take_mult']:g}) = {c70['win_rate_pct']:.1f}% "
           f"({c70['trades_per_month']:.1f} trades/month, fee {c70['fee_r']:.3f}R), expectancy {c70['expectancy_r']:.4f}R, "
           f"return {c70['return_pct']:.2f}% ({c70['monthly_pct']:.3f}%/month), max DD {c70['max_drawdown_pct']:.1f}%.")
        ap(f"  Break-even at this ratio and fee: {c70['breakeven_win_pct']:.1f}%.")
        ap(f"  If it had reached exactly 70%: expectancy {c70['at_70_expectancy_r']:.4f}R/trade, maths monthly "
           f"{c70['at_70_maths_monthly_pct']:.3f}% (2% risk, exact compounding at {c70['trades_per_month']:.1f} trades/month), "
           f"1000 USDT after 12 months {c70['at_70_end_1000_12m']:,.2f}.")
        if c70.get("year_2026_win_pct") is not None:
            ap(f"  Single-year note: in 2026 alone {c70['vid']} had {c70['year_2026_win_pct']:.1f}% win rate and "
               f"{c70['year_2026_return_pct']:.2f}% return; pooled over 35 months it is {c70['win_rate_pct']:.1f}%.")
    hits = summary.get("reaches_70", [])
    if hits:
        ap(f"Settings with OOS win rate >= 70%: {', '.join(h['vid'] for h in hits)}")
        ap("| Variant | TF | Take | Win % | Trades/mo | Fee R | Expectancy R | Monthly % | Return % | Max DD % | Break-even win % | Profitable after fees? |")
        ap("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for h in hits:
            ap(
                f"| {h['vid']} | {h['timeframe']} | 1:{h['take_mult']:g} | {h['win_rate_pct']:.1f} | "
                f"{h['trades_per_month']:.1f} | {h['fee_r']:.3f} | {h['expectancy_r']:.3f} | "
                f"{h['monthly_pct']:.3f} | {h['return_pct']:.2f} | {h['max_drawdown_pct']:.1f} | "
                f"{h['breakeven_win_pct']:.1f} | {'YES' if h['profitable'] else 'NO'} |"
            )
        ap("")
        ap("Compounding math at the measured win rate and trade count for the 70% settings:")
        ap("| Variant | Measured win % | Expectancy R/trade | Maths monthly % (2% risk, exact compounding) | 1000 USDT after 12 months |")
        ap("|---|---|---|---|---|")
        for h in hits:
            ap(
                f"| {h['vid']} | {h['win_rate_pct']:.1f} | {h['expectancy_r']:.3f} | "
                f"{h['maths_monthly_pct']:.3f} | {h['maths_end_1000_12m']:,.2f} |"
            )
    else:
        ap("No tested setting reaches 70% out of sample.")
    ap("")
    ap("Break-even win rate by reward ratio (after fees = (1+fee)/(1+take)):")
    ap("| Take | No fee | 0.035R (1h) | 0.071R (15m) | 0.138R (5m) |")
    ap("|---|---|---|---|---|")
    for row in summary["math"]["breakeven"]:
        bf = row["breakeven_win_rate_by_fee"]
        ap(f"| 1:{row['take_mult']:g} | {bf['0.0']:.1f}% | {bf['0.035']:.1f}% | {bf['0.071']:.1f}% | {bf['0.138']:.1f}% |")
    ap("")
    ap("F. Study guard (every simulated trade: risk <= 2% of balance at entry and reward exactly the chosen ratio)")
    g = summary.get("study_guard", {})
    ap(f"Trades checked: {g.get('checked', 0)}, risk failures: {g.get('risk_failures', 0)}, "
       f"ratio failures: {g.get('ratio_failures', 0)}, max risk {g.get('max_risk_pct_of_balance', 0):.4f}% of balance, "
       f"max ratio deviation {g.get('max_ratio_deviation_r', 0):.5f}R.")
    ap("")
    return "\n".join(lines)


def save_run(run: PortfolioRun) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"rc_{run.vid}_{run.period}_{run.timeframe}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "metrics": run.metrics(),
            "settings": run.settings,
            "trades": [t.to_dict() for t in run.trades],
        }, fh)
    return path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Reward-ratio curve and lift study")
    parser.add_argument("--skip-fetch", action="store_true")
    parser.add_argument("--timeframes", default="1h,4h")
    parser.add_argument("--variants", default=None)
    parser.add_argument("--limit-pairs", type=int, default=None)
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args(argv)

    summary_path = os.path.join(OUT_DIR, "summary.json")
    if args.report_only:
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        report = build_report(summary)
        with open(os.path.join(LOG_DIR, "reward_curve_report.txt"), "w", encoding="utf-8") as fh:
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
    full_run = (not args.limit_pairs and not args.variants and args.timeframes == "1h,4h")
    summary = {
        "runs": {}, "year_rows": {}, "oos": {}, "study_guard_runs": {}, "study_guard": {},
        "atr_medians": {}, "pairs": {}, "dropped": {}, "gap_filled": {}, "pair_rows": {},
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
        pairs, dropped, atr_medians, gaps = prepare_timeframe(tf, keys, args.limit_pairs)
        summary["pairs"][tf] = [p.symbol for p in pairs]
        summary["dropped"][tf] = dropped
        summary["gap_filled"][tf] = gaps
        if atr_medians:
            vals = sorted(atr_medians.values())
            summary["atr_medians"][tf] = [vals[len(vals) // 2], len(pairs), dropped]
        print(f"[{tf}] pairs ready: {len(pairs)} (dropped {dropped}), {time.time() - t0:.0f}s", flush=True)
        for v in tv:
            all_year.setdefault(v.vid, {})
            g_risk = 0
            g_ratio = 0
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
                m["months"] = yrows
                summary["runs"][f"{v.vid}|{pname}"] = m
                summary["year_rows"][f"{v.vid}|{pname}"] = yrows
                save_run(run)
                g = study_guard(run.trades, v.take_mult)
                summary.setdefault("study_guard_runs", {})[f"{v.vid}|{pname}"] = g
                g_risk += g["risk_failures"]
                g_ratio += g["ratio_failures"]
                all_trades.extend(run.trades)
                all_year[v.vid][pname] = yrows
                print(
                    f"[{tf}] {v.vid} {pname}: trades={m['trades']} win={ysumm['win_rate_pooled_pct']:.1f}% "
                    f"ret={m['return_pct']:.2f}% monthly={m['monthly_pct']:.3f}% exp={m['expectancy_r']:.3f} "
                    f"dd={m['max_drawdown_pct']:.1f}% guard={g['risk_failures']}/{g['ratio_failures']} "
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
                summary["oos"][v.vid] = oc
                prs = pair_rows(tr)
                summary["pair_rows"][v.vid] = prs
                all_pairs[v.vid] = prs
        del pairs
        gc.collect()

    if summary["oos"]:
        take_by_vid = {v.vid: v.take_mult for v in VARIANTS}
        vmap = {v.vid: v for v in VARIANTS}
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
            verdicts[k] = [not reasons, "; ".join(reasons) if reasons else "promising"]
        summary["verdicts"] = verdicts
        passing = [k for k, (ok, _) in verdicts.items() if ok]
        summary["passing"] = passing
        one_two = [k for k in summary["oos"] if abs(take_by_vid.get(k, 2.0) - 2.0) < 1e-12]
        if one_two:
            summary["best_1to2_vid"] = max(
                one_two, key=lambda k: summary["oos"][k]["months_summary"]["win_rate_pooled_pct"]
            )
        one_two_pass = [k for k in one_two if verdicts.get(k, [False])[0]]
        if one_two_pass:
            summary["best_1to2_survived"] = max(
                one_two_pass,
                key=lambda k: summary["oos"][k]["months_summary"]["win_rate_pooled_pct"],
            )
        top = max(summary["oos"], key=lambda k: summary["oos"][k]["months_summary"]["win_rate_pooled_pct"])
        ot = summary["oos"][top]
        vt = vmap[top]
        tpm_top = ot["trades_per_month"]
        fee_top = ot["fee_in_r"]
        m70 = compound_month_pct(70.0, vt.take_mult, fee_top, tpm_top)
        y26 = summary["runs"].get(f"{top}|OOS_2026", {})
        summary["closest_70"] = {
            "vid": top,
            "label": vt.label,
            "timeframe": vt.timeframe,
            "take_mult": vt.take_mult,
            "win_rate_pct": ot["months_summary"]["win_rate_pooled_pct"],
            "trades_per_month": tpm_top,
            "fee_r": fee_top,
            "expectancy_r": ot["expectancy_r"],
            "return_pct": ot["return_pct"],
            "monthly_pct": ot["monthly_pct"],
            "max_drawdown_pct": ot["max_drawdown_pct"],
            "breakeven_win_pct": round(breakeven_win_rate(vt.take_mult, fee_top), 2),
            "at_70_expectancy_r": round(expectancy_r(70.0, vt.take_mult, fee_top), 4),
            "at_70_maths_monthly_pct": round(m70, 3),
            "at_70_end_1000_12m": round(1000.0 * (1.0 + m70 / 100.0) ** 12, 2),
            "year_2026_win_pct": y26.get("months_summary", {}).get("win_rate_pooled_pct"),
            "year_2026_return_pct": y26.get("return_pct"),
        }
        hits = []
        for k, o in summary["oos"].items():
            ms = o["months_summary"]
            wr = ms["win_rate_pooled_pct"]
            if wr >= 70.0:
                v = vmap[k]
                fee_r = o["fee_in_r"]
                tpm = o["trades_per_month"]
                exp = expectancy_r(wr, v.take_mult, fee_r)
                mmath = compound_month_pct(wr, v.take_mult, fee_r, tpm)
                hits.append({
                    "vid": k,
                    "timeframe": v.timeframe,
                    "take_mult": v.take_mult,
                    "win_rate_pct": wr,
                    "trades_per_month": tpm,
                    "fee_r": fee_r,
                    "expectancy_r": round(exp, 4),
                    "monthly_pct": o["monthly_pct"],
                    "return_pct": o["return_pct"],
                    "max_drawdown_pct": o["max_drawdown_pct"],
                    "breakeven_win_pct": round(breakeven_win_rate(v.take_mult, fee_r), 2),
                    "profitable": bool(o["total_r"] > 0 and o["return_pct"] > 0),
                    "maths_monthly_pct": round(mmath, 3),
                    "maths_end_1000_12m": round(1000.0 * (1.0 + mmath / 100.0) ** 12, 2),
                })
        hits.sort(key=lambda h: h["win_rate_pct"], reverse=True)
        summary["reaches_70"] = hits
    summary["math"] = ratio_math()
    gruns = summary.get("study_guard_runs", {})
    summary["study_guard"] = {
        "checked": sum(g["checked"] for g in gruns.values()),
        "risk_failures": sum(g["risk_failures"] for g in gruns.values()),
        "ratio_failures": sum(g["ratio_failures"] for g in gruns.values()),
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
    vmap = {v.vid: v for v in VARIANTS}
    with open(os.path.join(LOG_DIR, "reward_curve_monthly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for vid in sorted(all_year):
            for scope in sorted(all_year[vid]):
                for r in all_year[vid][scope]:
                    w.writerow({
                        "variant": vid, "timeframe": vmap[vid].timeframe,
                        "take_mult": vmap[vid].take_mult, "scope": scope,
                        **{k: r[k] for k in ("month", "return_pct", "trades", "wins", "losses",
                                              "win_rate_pct", "avg_win_r", "avg_loss_r", "avg_win_pct",
                                              "avg_loss_pct", "profitable_days", "losing_days", "worst_streak")},
                    })
    with open(os.path.join(LOG_DIR, "reward_curve_yearly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "timeframe", "take_mult", "period", "trades", "trades_per_month",
                    "win_rate_pct", "expectancy_r", "fee_in_r", "return_pct", "monthly_pct", "max_drawdown_pct"])
        for v in VARIANTS:
            for pname, _, _ in PERIODS:
                m = summary["runs"].get(f"{v.vid}|{pname}")
                if not m:
                    continue
                ms = m["months_summary"]
                w.writerow([v.vid, v.timeframe, v.take_mult, pname, m["trades"], ms["avg_trades"],
                            ms["win_rate_pooled_pct"], m["expectancy_r"], m["fee_in_r"], m["return_pct"],
                            m["monthly_pct"], m["max_drawdown_pct"]])
    with open(os.path.join(LOG_DIR, "reward_curve_pairs.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "timeframe", "take_mult", "symbol", "trades", "wins", "losses",
                    "win_rate_pct", "total_r", "net_pnl"])
        for v in VARIANTS:
            for row in summary.get("pair_rows", {}).get(v.vid, []):
                w.writerow([v.vid, v.timeframe, v.take_mult, row["symbol"], row["trades"], row["wins"],
                            row["losses"], row["win_rate_pct"], row["total_r"], row["net_pnl"]])

    report = build_report(summary)
    report_path = os.path.join(LOG_DIR, "reward_curve_report.txt")
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(report + "\n")
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)
    print("\n" + report)
    print(f"\nSaved: {report_path}")
    print(f"Saved: {summary_path}")
    return 0


def run_analytics_like(run: PortfolioRun):
    rows = month_rows(run.trades, run.monthly)
    return rows, summarize_months(rows, run.max_drawdown_pct, run.max_consecutive_losses)


if __name__ == "__main__":
    raise SystemExit(main())
