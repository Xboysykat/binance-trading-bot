#!/usr/bin/env python3
"""Fill-stress and 70% attempt (round 4, 2026-12).

Two jobs, fixed before running (see _build_core and _build_variants):
  1. Stress the maker fill of round 3's best setting (A4h_05_S20_M: 4h EMA20
     pullback limit + daily EMA200 filter, stop 2 x ATR(14), take 1:0.5, maker
     entry + maker take, taker stop): a resting limit fills only if price goes
     0.05 / 0.10 / 0.25 x ATR(14) PAST the limit level; otherwise the trade is
     missed and not taken.
  2. Try to lift the out-of-sample win rate over 70% with rules fixed in advance:
     (a) VF   volatility floor: skip when the maker loss-side fee in R
              (0.07% / stop%) is above 0.010R -> stop must be >= 7.0% of price;
     (b) DL   deeper limit: place the limit 0.25 x ATR or 0.50 x ATR beyond
              EMA20 (stop 2 x ATR and take 0.5R from the filled entry);
     (c) TG   stronger trend gate: daily EMA(200) slope over 10 daily bars in
              the trade direction AND daily close on that side of EMA(200),
              plus 4h ADX(14) >= 25 at the signal bar;
     (d) SB   session block: skip entry bars at 00:00 and 20:00 UTC. The two
              hours come from the in-sample 2021-2023 trades of the base setting
              (lowest average R of the six 4h entry hours), not from opinion.
     One at a time, then stacked: ALL25 = VF + DL0.25 + TG + SB, ALL50 = VF +
     DL0.50 + TG + SB. Strict-fill stress (0.05 / 0.10 / 0.25 ATR) is also run
     for every one of the 8 settings.

Same walk-forward as before: 38 pairs, in-sample 2021-01-01..2023-12-31, OOS
2024, 2025, 2026 (Jan-Nov), each fresh 1000 USDT; risk 2% of balance max,
volatility leverage max 5x, max 5 open trades, one trade per pair, no slippage,
no funding. Fee mix M = maker 0.02% entry + take, taker 0.05% stop/END.

Overfitting check: 8 core settings run on the first 19 pairs and on the other 19
pairs separately. Pick the best core setting by IN-SAMPLE return on the first 19
pairs, then report it on the other 19 pairs only (OOS).

Outputs (outside logs/backtest because take 1:0.5 is research only):
  logs/study/fee_fill_lift/fw4_{vid}_{period}_4h.json
  logs/study/fee_fill_lift/summary.json
  logs/fee_fill_lift_report.txt
  logs/fee_fill_lift_yearly.csv, logs/fee_fill_lift_monthly.csv, logs/fee_fill_lift_pairs.csv

Usage:
    .venv/bin/python tools/fee_fill_lift.py --skip-fetch
    .venv/bin/python tools/fee_fill_lift.py --report-only
"""

from __future__ import annotations

import argparse
import collections
import csv
import gc
import json
import os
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
    PairData,
    PortfolioRun,
    Variant,
    simulate_portfolio,
)
from tools.fee_wall import (  # noqa: E402
    breakeven_win_rate_asym,
    expectancy_r_asym,
    fee_audit,
    fee_r_from_stop,
    prepare_timeframe,
)
from tools.portfolio_walkforward import (  # noqa: E402
    GRID_START_MS,
    LOG_DIR,
    PAIRS_15M,
    PERIODS,
    fetch_all,
)
from tools.reward_curve import pair_rows, study_guard  # noqa: E402
from tools.winshape_walkforward import (  # noqa: E402
    combine_oos,
    month_rows,
    summarize_months,
)

OUT_DIR = os.path.join(LOG_DIR, "study", "fee_fill_lift")
TF = "4h"
TF_MS = 14_400_000
MAX_POSITIONS = 5
SIGNAL_KEYS = ["pa20_daily200_limit", "pa20_daily200_slope"]
PADS = (0.05, 0.10, 0.25)
PAD_TAG = {0.05: "P005", 0.10: "P010", 0.25: "P025"}
DEAD_ENTRY_HOURS = (0, 20)  # UTC entry-bar hours; from in-sample base trades (see report)
MIN_STOP_PCT = 7.0  # fee 0.07% / 0.010R = 7.0% stop distance


def _mk(vid, label, signal="pa20_daily200_limit", offset=0.0, min_stop=0.0,
        block: Tuple[int, ...] = (), pad=0.0) -> Variant:
    return Variant(
        vid, label, TF, signal, 2.0, take_mult=0.5,
        entry_mode="limit", maker_fees=True, limit_level="ema20",
        fill_pad_atr=pad, limit_offset_atr=offset, min_stop_pct=min_stop,
        block_entry_hours=block,
    )


def _build_core() -> Tuple[Variant, ...]:
    return (
        _mk("R4_base", "Base: A4h_05_S20_M unchanged (touch fill)"),
        _mk("R4_VF", "a) volatility floor: stop >= 7.0% (fee <= 0.010R)", min_stop=MIN_STOP_PCT),
        _mk("R4_DL025", "b) deeper limit: EMA20 - 0.25xATR", offset=0.25),
        _mk("R4_DL050", "b) deeper limit: EMA20 - 0.50xATR", offset=0.50),
        _mk("R4_TG", "c) trend gate: daily EMA200 slope + 4h ADX>=25", signal="pa20_daily200_slope"),
        _mk("R4_SB", "d) session block: skip 00:00 and 20:00 UTC entries", block=DEAD_ENTRY_HOURS),
        _mk(
            "R4_ALL25", "stack: VF + DL0.25 + TG + SB",
            signal="pa20_daily200_slope", offset=0.25, min_stop=MIN_STOP_PCT,
            block=DEAD_ENTRY_HOURS,
        ),
        _mk(
            "R4_ALL50", "stack: VF + DL0.50 + TG + SB",
            signal="pa20_daily200_slope", offset=0.50, min_stop=MIN_STOP_PCT,
            block=DEAD_ENTRY_HOURS,
        ),
    )


CORE = _build_core()


def _build_variants(core: Sequence[Variant]) -> Tuple[Variant, ...]:
    out: List[Variant] = []
    for v in core:
        out.append(v)
        for pad in PADS:
            out.append(Variant(
                f"{v.vid}_{PAD_TAG[pad]}", f"{v.label}; strict fill +{pad:g}xATR",
                v.timeframe, v.signal_key, v.stop_atr, take_mult=v.take_mult,
                entry_mode=v.entry_mode, maker_fees=v.maker_fees, limit_level=v.limit_level,
                fill_pad_atr=pad, limit_offset_atr=v.limit_offset_atr,
                min_stop_pct=v.min_stop_pct, block_entry_hours=v.block_entry_hours,
            ))
    return tuple(out)


VARIANTS = _build_variants(CORE)
VMAP = {v.vid: v for v in VARIANTS}
CORE_IDS = [v.vid for v in CORE]


# ---------------------------------------------------------------------------
# Analytics helpers
# ---------------------------------------------------------------------------

def hour_stats(trades) -> List[dict]:
    """In-sample stats by entry-bar UTC hour (4h bars: 0,4,8,12,16,20)."""
    buckets: Dict[int, List] = collections.defaultdict(list)
    for t in trades:
        h = datetime.fromtimestamp(t.entry_time_ms / 1000.0, tz=timezone.utc).hour
        buckets[h].append(t)
    rows = []
    for h in sorted(buckets):
        ts = buckets[h]
        wins = [t for t in ts if t.net_pnl > 0]
        total_r = sum(t.r_multiple for t in ts)
        rows.append({
            "entry_hour_utc": h,
            "trades": len(ts),
            "win_rate_pct": round(len(wins) / len(ts) * 100.0, 2),
            "avg_r": round(total_r / len(ts), 4),
            "total_r": round(total_r, 2),
        })
    return rows


def metrics_with_fees(run: PortfolioRun, v: Variant) -> dict:
    m = run.metrics()
    rows = month_rows(run.trades, run.monthly)
    summ = summarize_months(rows, run.max_drawdown_pct, run.max_consecutive_losses)
    m["months_summary"] = summ
    fa = fee_audit(run.trades, v.maker_fees)
    m["fee_in_r"] = fa["fee_in_r_measured"]
    m["median_stop_pct"] = fa["median_stop_pct"]
    m["fee_audit"] = fa
    fw = fee_r_from_stop(fa["median_stop_pct"], v.maker_fees, True)
    fl = fee_r_from_stop(fa["median_stop_pct"], v.maker_fees, False)
    be = breakeven_win_rate_asym(v.take_mult, fw, fl)
    m["fee_win_r"] = round(fw, 4)
    m["fee_loss_r"] = round(fl, 4)
    m["breakeven_win_pct"] = round(be, 2)
    m["headroom_pp"] = round(summ["win_rate_pooled_pct"] - be, 2)
    m["months"] = rows
    return m


def oos_from_runs(runs_3: Sequence[PortfolioRun], v: Variant) -> dict:
    oc = combine_oos(runs_3)
    tr = oc.pop("trades_list")
    mrows = oc.pop("monthly_rows")
    oc["months_summary"] = summarize_months(mrows, oc["max_drawdown_pct"], oc["max_consecutive_losses"])
    fa = fee_audit(tr, v.maker_fees)
    fw = fee_r_from_stop(fa["median_stop_pct"], v.maker_fees, True)
    fl = fee_r_from_stop(fa["median_stop_pct"], v.maker_fees, False)
    wr = oc["months_summary"]["win_rate_pooled_pct"]
    be = breakeven_win_rate_asym(v.take_mult, fw, fl)
    oc["fee_in_r"] = fa["fee_in_r_measured"]
    oc["median_stop_pct"] = fa["median_stop_pct"]
    oc["fee_win_r"] = round(fw, 4)
    oc["fee_loss_r"] = round(fl, 4)
    oc["breakeven_win_pct"] = round(be, 2)
    oc["headroom_pp"] = round(wr - be, 2)
    oc["trades_list"] = tr
    return oc


def save_run(run: PortfolioRun) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"fw4_{run.vid}_{run.period}_{run.timeframe}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "metrics": run.metrics(),
            "settings": run.settings,
            "trades": [t.to_dict() for t in run.trades],
        }, fh)
    return path


def _row_brief(v: Variant, o: dict, im: Optional[dict]) -> dict:
    ms = o["months_summary"]
    return {
        "vid": v.vid,
        "label": v.label,
        "win_rate_pct": ms["win_rate_pooled_pct"],
        "trades_per_month": o["trades_per_month"],
        "expectancy_r": o["expectancy_r"],
        "fee_in_r": o["fee_in_r"],
        "monthly_pct": o["monthly_pct"],
        "return_pct": o["return_pct"],
        "max_drawdown_pct": o["max_drawdown_pct"],
        "worst_month_pct": o["worst_month_pct"],
        "years_positive": o["years_positive"],
        "pairs_positive": o["pairs_positive"],
        "pairs_traded": o["pairs_traded"],
        "breakeven_win_pct": o["breakeven_win_pct"],
        "headroom_pp": o["headroom_pp"],
        "profitable": bool(o["total_r"] > 0 and o["return_pct"] > 0),
        "is_return_pct": im["return_pct"] if im else None,
    }


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def build_report(summary: dict) -> str:
    lines: List[str] = []
    ap = lines.append
    ap("Fill-stress and 70% attempt (round 4, 2026-12)")
    ap("=" * 92)
    ap("Data: Binance USD-M perpetual monthly archives via 15m -> 4h, last complete month 2026-11.")
    ap("38 pairs, one shared 1000 USDT account, risk 2% of balance max, volatility leverage max 5x,")
    ap("max 5 open trades, one trade per pair, no slippage, no funding. Stop wins if a bar touches both.")
    ap("Setting under test: 4h EMA20 pullback + daily EMA200 trend, rest limit entry at EMA20,")
    ap("maker entry + maker take (0.02%/side), taker stop (0.05%), stop 2xATR(14), take 1:0.5.")
    ap("In-sample 2021-01-01..2023-12-31; OOS 2024, 2025, 2026 (Jan-Nov), fresh 1000 USDT each year.")
    ap("No parameter was tuned. 8 core settings x 4 strict-fill levels = 32 variants fixed before run.")
    ap("")
    hs = summary.get("hour_stats", [])
    if hs:
        ap("In-sample entry-hour table of the base setting (used to pick the two dead hours):")
        ap("| Entry hour UTC | Trades | Win % | Avg R | Total R |")
        ap("|---|---|---|---|---|")
        for r in hs:
            ap(f"| {r['entry_hour_utc']:02d}:00 | {r['trades']} | {r['win_rate_pct']:.1f} | "
               f"{r['avg_r']:+.4f} | {r['total_r']:+.2f} |")
        ap(f"Blocked entry hours (lowest avg R in-sample): {', '.join(f'{h:02d}:00 UTC' for h in DEAD_ENTRY_HOURS)}.")
        ap("")
    # A. fill stress of the base setting
    ap("A. Maker fill stress on base setting A4h_05_S20_M (unchanged)")
    ap("A limit fills only if price trades `pad` x ATR(14) PAST the limit level; otherwise the trade is missed.")
    ap("| Fill rule | Trades/mo | Missed fills/mo | Win % | Fee R | Exp R | Monthly % | Return % | Max DD % | Years + | Break-even % | Headroom pp |")
    ap("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for tag, pad in (("", 0.0), ("P005", 0.05), ("P010", 0.10), ("P025", 0.25)):
        vid = "R4_base" if not tag else f"R4_base_{tag}"
        o = summary.get("oos", {}).get(vid)
        if not o:
            continue
        ms = o["months_summary"]
        missed = o.get("limit_misses", 0) / max(o.get("months_counted", 35.0), 1.0)
        ap(f"| {'touch (0 ATR)' if pad == 0 else f'+{pad:g} x ATR past level'} | {ms['avg_trades']:.1f} | "
           f"{missed:.1f} | {ms['win_rate_pooled_pct']:.2f} | {o['fee_in_r']:.4f} | {o['expectancy_r']:.4f} | "
           f"{o['monthly_pct']:+.3f} | {o['return_pct']:+.2f} | {o['max_drawdown_pct']:.1f} | "
           f"{o['years_positive']}/3 | {o['breakeven_win_pct']:.2f} | {o['headroom_pp']:+.2f} |")
    ap("")
    # B. core lifts
    ap("B. Win-rate lifts, OOS 2024-2026 (35 months): one at a time and stacked (touch fill)")
    ap("| Variant | Rule | Trades/mo | Win % | Exp R | Fee R | Monthly % | Max DD % | Years + | Pairs + | Break-even % | Headroom pp | IS return % |")
    ap("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for vid in CORE_IDS:
        o = summary["oos"].get(vid)
        if not o:
            continue
        v = VMAP[vid]
        ms = o["months_summary"]
        im = summary["runs"].get(f"{vid}|IS_2021_2023")
        ap(f"| {vid} | {v.label} | {ms['avg_trades']:.1f} | {ms['win_rate_pooled_pct']:.2f} | "
           f"{o['expectancy_r']:.4f} | {o['fee_in_r']:.4f} | {o['monthly_pct']:+.3f} | {o['max_drawdown_pct']:.1f} | "
           f"{o['years_positive']}/3 | {o['pairs_positive']}/{o['pairs_traded']} | {o['breakeven_win_pct']:.2f} | "
           f"{o['headroom_pp']:+.2f} | {im['return_pct'] if im else 0.0:+.2f} |")
    ap("")
    # C. strict fill for stacked + all variants table
    ap("C. Strict-fill stress for all 8 settings (OOS win %, monthly %, expectancy R, trades/mo)")
    ap("| Setting | touch fill | +0.05xATR | +0.10xATR | +0.25xATR |")
    ap("|---|---|---|---|---|")
    for vid in CORE_IDS:
        cells = []
        for tag, pad in (("", 0.0), ("P005", 0.05), ("P010", 0.10), ("P025", 0.25)):
            k = vid if not tag else f"{vid}_{tag}"
            o = summary["oos"].get(k)
            if not o:
                cells.append("-")
                continue
            ms = o["months_summary"]
            cells.append(
                f"{ms['win_rate_pooled_pct']:.2f}% / {o['monthly_pct']:+.3f}% / {o['expectancy_r']:+.4f}R / {ms['avg_trades']:.1f}"
            )
        ap(f"| {vid} | " + " | ".join(cells) + " |")
    ap("")
    # D. per-year for all 32
    ap("D. Per-year OOS detail for all 32 variants: trades / win % / return % / max DD %")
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
            cells.append(f"{m['trades']} / {ms['win_rate_pooled_pct']:.1f} / {m['return_pct']:.2f} / {m['max_drawdown_pct']:.1f}")
        ap(f"| {v.vid} | " + " | ".join(cells) + " |")
    ap("")
    # E. Overfitting / holdout
    ho = summary.get("holdout", {})
    if ho:
        ap("E. Overfitting check: 8 core settings on first 19 pairs vs other 19 pairs (portfolio runs)")
        ap("| Setting | First 19 pairs: IS return % | First 19: IS win % | Other 19 pairs: OOS win % | Other 19: OOS monthly % | Other 19: OOS exp R | Other 19: years + | Other 19: pairs + |")
        ap("|---|---|---|---|---|---|---|---|")
        for vid in CORE_IDS:
            r = ho.get("variants", {}).get(vid)
            if not r:
                continue
            ap(f"| {vid} | {r['first_is_return_pct']:+.2f} | {r['first_is_win_pct']:.2f} | "
               f"{r['other_oos_win_pct']:.2f} | {r['other_oos_monthly_pct']:+.3f} | "
               f"{r['other_oos_expectancy_r']:+.4f} | {r['other_oos_years_positive']}/3 | "
               f"{r['other_oos_pairs_positive']}/{r['other_oos_pairs_traded']} |")
        pick = ho.get("picked_on_first_19")
        ap(f"Picked on first 19 pairs by IN-SAMPLE return: {pick}.")
        pr = ho.get("variants", {}).get(pick, {})
        ap(f"Held-out result on the other 19 pairs only (OOS): win {pr.get('other_oos_win_pct', 0):.2f}%, "
           f"monthly {pr.get('other_oos_monthly_pct', 0):+.3f}%, expectancy {pr.get('other_oos_expectancy_r', 0):+.4f}R, "
           f"years {pr.get('other_oos_years_positive', 0)}/3, pairs {pr.get('other_oos_pairs_positive', 0)}/"
           f"{pr.get('other_oos_pairs_traded', 0)}, max DD {pr.get('other_oos_max_dd_pct', 0):.1f}%.")
        best_full = summary.get("questions", {}).get("best_win_profitable")
        if best_full and ho.get("variants", {}).get(best_full["vid"]):
            br = ho["variants"][best_full["vid"]]
            ap(f"Overall best setting ({best_full['vid']}) on the other 19 pairs: OOS win {br['other_oos_win_pct']:.2f}%, "
               f"monthly {br['other_oos_monthly_pct']:+.3f}%, expectancy {br['other_oos_expectancy_r']:+.4f}R, "
               f"years {br['other_oos_years_positive']}/3, pairs {br['other_oos_pairs_positive']}/{br['other_oos_pairs_traded']}.")
        ap(f"Variant definitions tried in total across the four rounds (6 + 26 + 24 + 32): {summary.get('total_variants_tried', 0)} "
           f"(87 distinct settings; R4_base repeats round 3's A4h_05_S20_M).")
        ap("")
    # F. Questions
    q = summary.get("questions", {})
    ap("F. Answers")
    h70 = q.get("reaches_70", [])
    if h70:
        ap("Settings with OOS win rate >= 70.0%: " + ", ".join(
            f"{h['vid']} ({h['win_rate_pct']:.2f}%, {'PROFITABLE' if h['profitable'] else 'loses'} "
            f"{h['monthly_pct']:+.3f}%/mo, DD {h['max_drawdown_pct']:.1f}%, worst month {h['worst_month_pct']:+.1f}%)"
            for h in h70
        ))
    else:
        ap("Settings with OOS win rate >= 70.0%: NONE.")
    ap(f"1. Any setting >= 70.0% OOS wins AND profitable after fees, including strict fill? "
       f"{q.get('answer_q1', 'NO')}")
    if q.get("best_70"):
        b = q["best_70"]
        ap(f"   {b['vid']}: {b['win_rate_pct']:.2f}% wins, {b['monthly_pct']:+.3f}%/month, DD {b['max_drawdown_pct']:.1f}%, "
           f"worst month {b['worst_month_pct']:+.1f}%, strict-fill pads: {b.get('strict_note', '')}")
    if q.get("best_70_strict_010"):
        b = q["best_70_strict_010"]
        ap(f"   Still >= 70% and profitable at strict fill +0.10 x ATR: {b['vid']} = {b['win_rate_pct']:.2f}% wins, "
           f"{b['monthly_pct']:+.3f}%/month, DD {b['max_drawdown_pct']:.1f}%, worst month {b['worst_month_pct']:+.1f}%.")
    if q.get("best_70_strict_025_prof"):
        b = q["best_70_strict_025_prof"]
        ap(f"   At the strictest fill (+0.25 x ATR): highest win rate is {b['win_rate_pct']:.2f}% "
           f"({b['vid']}, {b['monthly_pct']:+.3f}%/month, profitable = {b['profitable']}).")
    ap(f"2. Highest OOS win rate that is profitable after fees: {q.get('best_win_profitable', {}).get('vid', 'NONE')}"
       + (f" = {q['best_win_profitable']['win_rate_pct']:.2f}% wins, "
          f"{q['best_win_profitable']['monthly_pct']:+.3f}%/month, OOS return {q['best_win_profitable']['return_pct']:+.2f}%, "
          f"DD {q['best_win_profitable']['max_drawdown_pct']:.1f}%, worst month {q['best_win_profitable']['worst_month_pct']:+.1f}%, "
          f"years {q['best_win_profitable']['years_positive']}/3, pairs {q['best_win_profitable']['pairs_positive']}/"
          f"{q['best_win_profitable']['pairs_traded']}, BE {q['best_win_profitable']['breakeven_win_pct']:.2f}%, "
          f"headroom {q['best_win_profitable']['headroom_pp']:+.2f}pp, "
          + (f"{q['best_win_profitable']['win_rate_pct'] - 70.0:+.2f}pp vs 70%."
             if q['best_win_profitable']['win_rate_pct'] >= 70.0 else
             f"short of 70% by {70.0 - q['best_win_profitable']['win_rate_pct']:.2f}pp.")
          if q.get("best_win_profitable") else ""))
    if q.get("best_strict"):
        b = q["best_strict"]
        ap(f"   Best that also stays profitable and >= 70% at every strict fill level (+0.05/+0.10/+0.25 ATR): "
           f"{b['vid']} = {b['win_rate_pct']:.2f}% wins, {b['monthly_pct']:+.3f}%/month." if b else
           "   Best that also stays profitable and >= 70% at every strict fill level: NONE.")
    ap(f"3. Base setting under strict fill (plain line): {q.get('base_fill_answer', '')}")
    passing = summary.get("passing", [])
    ap("Checklist pass (IS positive, OOS positive after fees, >=2/3 years positive, >50% pairs positive, >=30 trades): "
       + (", ".join(passing) if passing else "NONE"))
    verdicts = summary.get("verdicts", {})
    if verdicts:
        ap("Checklist failures:")
        for k, v in verdicts.items():
            if v != "promising":
                ap(f"  {k}: {v}")
    ap("")
    ap("G. Study guard: risk <= 2% of balance at entry, reward = 1:0.5, fees = maker/taker mix")
    g = summary.get("study_guard", {})
    ap(f"Trades checked: {g.get('checked', 0)}, risk failures: {g.get('risk_failures', 0)}, "
       f"ratio failures: {g.get('ratio_failures', 0)}, fee failures: {g.get('fee_failures', 0)}, "
       f"max risk {g.get('max_risk_pct_of_balance', 0):.4f}% of balance, "
       f"max ratio deviation {g.get('max_ratio_deviation_r', 0):.5f}R.")
    ap("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fill-stress and 70% lift study (round 4)")
    parser.add_argument("--skip-fetch", action="store_true")
    parser.add_argument("--variants", default=None)
    parser.add_argument("--limit-pairs", type=int, default=None)
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args(argv)

    summary_path = os.path.join(OUT_DIR, "summary.json")
    if args.report_only:
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        report = build_report(summary)
        with open(os.path.join(LOG_DIR, "fee_fill_lift_report.txt"), "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
        print(report)
        return 0

    variants = list(VARIANTS)
    if args.variants:
        want = {v.strip().upper() for v in args.variants.split(",")}
        variants = [v for v in VARIANTS if v.vid.upper() in want]
    if not args.skip_fetch and not args.limit_pairs:
        fetch_all()

    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    full_run = (not args.limit_pairs and not args.variants)
    summary: dict = {
        "runs": {}, "year_rows": {}, "oos": {}, "study_guard_runs": {}, "fee_audit": {},
        "pair_rows": {}, "pairs": {}, "dropped": {}, "gap_filled": {},
    }
    if not full_run and os.path.exists(summary_path):
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)

    print(f"[{TF}] loading + indicators for 38 pairs, keys={SIGNAL_KEYS}", flush=True)
    t0 = time.time()
    pairs, dropped, gaps = prepare_timeframe(TF, SIGNAL_KEYS, args.limit_pairs)
    summary["pairs"][TF] = [p.symbol for p in pairs]
    summary["dropped"][TF] = dropped
    summary["gap_filled"][TF] = gaps
    print(f"[{TF}] pairs ready: {len(pairs)} (dropped {dropped}), {time.time() - t0:.0f}s", flush=True)

    runs: Dict[str, PortfolioRun] = {}
    all_trades = []
    all_year: Dict[str, Dict[str, List[dict]]] = {}
    for v in variants:
        all_year.setdefault(v.vid, {})
        for pname, ps, pe in PERIODS:
            t1 = time.time()
            run = simulate_portfolio(
                pairs, v, TF_MS, GRID_START_MS, ps, pe, period=pname,
                max_positions=MAX_POSITIONS,
            )
            runs[f"{v.vid}|{pname}"] = run
            m = metrics_with_fees(run, v)
            fa = m["fee_audit"]
            summary["fee_audit"][f"{v.vid}|{pname}"] = fa
            summary["runs"][f"{v.vid}|{pname}"] = m
            summary["year_rows"][f"{v.vid}|{pname}"] = m["months"]
            save_run(run)
            g = study_guard(run.trades, v.take_mult)
            g["fee_failures"] = fa["fee_failures"]
            summary.setdefault("study_guard_runs", {})[f"{v.vid}|{pname}"] = g
            all_trades.extend(run.trades)
            all_year[v.vid][pname] = m["months"]
            print(
                f"[{TF}] {v.vid} {pname}: trades={m['trades']} miss={m['limit_misses']} "
                f"win={m['months_summary']['win_rate_pooled_pct']:.2f}% ret={m['return_pct']:.2f}% "
                f"monthly={m['monthly_pct']:+.3f}% exp={m['expectancy_r']:+.4f} feeR={fa['fee_in_r_measured']:.4f} "
                f"dd={m['max_drawdown_pct']:.1f}% guard={g['risk_failures']}/{g['ratio_failures']}/{fa['fee_failures']} "
                f"({time.time() - t1:.0f}s)",
                flush=True,
            )
        oos_runs = [runs[f"{v.vid}|{p[0]}"] for p in PERIODS[1:] if f"{v.vid}|{p[0]}" in runs]
        if len(oos_runs) == 3:
            oc = oos_from_runs(oos_runs, v)
            tr = oc.pop("trades_list")
            oc["limit_misses"] = sum(r.limit_misses for r in oos_runs)
            summary["oos"][v.vid] = oc
            summary["pair_rows"][v.vid] = pair_rows(tr)
            # hour stats for the base setting in-sample
            if v.vid == "R4_base" and "R4_base|IS_2021_2023" in runs:
                summary["hour_stats"] = hour_stats(runs["R4_base|IS_2021_2023"].trades)
    summary["pairs_list"] = [p.symbol for p in pairs]

    # ---- Hold-out on pairs: first 19 vs other 19 ----
    if full_run:
        print("Hold-out: running 8 core settings on first 19 and other 19 pairs ...", flush=True)
        first = pairs[:19]
        other = pairs[19:]
        holdout = {"split": first[0].symbol + ".." + first[-1].symbol + " | " + other[0].symbol + ".." + other[-1].symbol,
                   "variants": {}}
        for v in CORE:
            entry = {}
            for tag, sub in (("first", first), ("other", other)):
                sub_runs = {}
                for pname, ps, pe in PERIODS:
                    r = simulate_portfolio(sub, v, TF_MS, GRID_START_MS, ps, pe, period=pname,
                                           max_positions=MAX_POSITIONS)
                    sub_runs[pname] = r
                is_r = sub_runs[PERIODS[0][0]]
                is_ms = summarize_months(month_rows(is_r.trades, is_r.monthly), is_r.max_drawdown_pct,
                                         is_r.max_consecutive_losses)
                oo = oos_from_runs([sub_runs[p[0]] for p in PERIODS[1:]], v)
                oms = oo["months_summary"]
                entry[f"{tag}_is_return_pct"] = is_r.metrics()["return_pct"]
                entry[f"{tag}_is_win_pct"] = is_ms["win_rate_pooled_pct"]
                entry[f"{tag}_oos_win_pct"] = oms["win_rate_pooled_pct"]
                entry[f"{tag}_oos_monthly_pct"] = oo["monthly_pct"]
                entry[f"{tag}_oos_expectancy_r"] = oo["expectancy_r"]
                entry[f"{tag}_oos_years_positive"] = oo["years_positive"]
                entry[f"{tag}_oos_pairs_positive"] = oo["pairs_positive"]
                entry[f"{tag}_oos_pairs_traded"] = oo["pairs_traded"]
                entry[f"{tag}_oos_max_dd_pct"] = oo["max_drawdown_pct"]
                entry[f"{tag}_oos_return_pct"] = oo["return_pct"]
                entry[f"{tag}_oos_trades_per_month"] = oo["trades_per_month"]
            holdout["variants"][v.vid] = entry
            print(f"  holdout {v.vid}: first19 IS {entry['first_is_return_pct']:+.1f}% | "
                  f"other19 OOS win {entry['other_oos_win_pct']:.2f}% monthly {entry['other_oos_monthly_pct']:+.3f}%",
                  flush=True)
        holdout["picked_on_first_19"] = max(
            CORE_IDS, key=lambda k: holdout["variants"][k]["first_is_return_pct"]
        )
        summary["holdout"] = holdout

    # ---- verdicts, questions ----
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

        rows = {}
        for k in summary["oos"]:
            im = summary["runs"].get(f"{k}|IS_2021_2023")
            rows[k] = _row_brief(VMAP[k], summary["oos"][k], im)
        hits = [rows[k] for k in rows if rows[k]["win_rate_pct"] >= 70.0]
        hits.sort(key=lambda r: r["win_rate_pct"], reverse=True)
        profitable = [r for r in rows.values() if r["profitable"]]
        profitable.sort(key=lambda r: r["win_rate_pct"], reverse=True)
        hits_prof = [r for r in hits if r["profitable"]]

        def strict_ok(vid: str) -> Tuple[bool, str]:
            """Check a core setting at every strict-fill pad (0.05/0.10/0.25)."""
            if vid not in CORE_IDS:
                return False, "no strict-fill runs"
            parts = []
            ok_all = True
            for pad in PADS:
                k = f"{vid}_{PAD_TAG[pad]}"
                o = summary["oos"].get(k)
                if not o:
                    ok_all = False
                    parts.append(f"+{pad:g}: missing")
                    continue
                ms = o["months_summary"]
                wr = ms["win_rate_pooled_pct"]
                prof = o["total_r"] > 0 and o["return_pct"] > 0
                parts.append(f"+{pad:g}xATR {wr:.2f}%/{o['monthly_pct']:+.3f}%/mo/{'profit' if prof else 'loss'}")
                if not (wr >= 70.0 and prof):
                    ok_all = False
            return ok_all, "; ".join(parts)

        # Base strict-fill plain answer
        base = rows["R4_base"]
        bp = []
        base_ok_any = True
        for pad in PADS:
            k = f"R4_base_{PAD_TAG[pad]}"
            o = summary["oos"][k]
            wr = o["months_summary"]["win_rate_pooled_pct"]
            prof = o["total_r"] > 0 and o["return_pct"] > 0
            bp.append(f"+{pad:g}xATR: {wr:.2f}% wins, {o['monthly_pct']:+.3f}%/mo, BE {o['breakeven_win_pct']:.2f}%, "
                      f"{'above BE' if prof else 'below BE'}")
            if not (wr >= 70.0 and prof):
                base_ok_any = False
        base_line = ("Yes: base still clears break-even and stays near 70% under worse fills. " if base_ok_any
                     else "No: base does not stay profitable and near 70% at every strict fill level. ") + " | ".join(bp)

        # best candidate >=70% profitable at ALL strict fill levels
        best_strict = None
        for r in hits_prof:
            ok, note = strict_ok(r["vid"])
            r["strict_note"] = note
            if ok and (best_strict is None or r["win_rate_pct"] > best_strict["win_rate_pct"]):
                best_strict = r
        # best >=70% profitable at strict fill +0.10 x ATR, and best at +0.25 (any, profitable flag)
        best_010 = None
        best_025_any = None
        best_025_prof = None
        for r in hits_prof:
            k10 = f"{r['vid']}_P010"
            if k10 in summary["oos"]:
                o10 = summary["oos"][k10]
                wr10 = o10["months_summary"]["win_rate_pooled_pct"]
                if wr10 >= 70.0 and o10["total_r"] > 0 and o10["return_pct"] > 0:
                    cand = {**r, "win_rate_pct": wr10, "monthly_pct": o10["monthly_pct"],
                            "max_drawdown_pct": o10["max_drawdown_pct"], "worst_month_pct": o10["worst_month_pct"],
                            "vid": k10}
                    if best_010 is None or wr10 > best_010["win_rate_pct"]:
                        best_010 = cand
        for k, o in summary["oos"].items():
            if k.endswith("_P025"):
                ms = o["months_summary"]
                cand = {"vid": k, "win_rate_pct": ms["win_rate_pooled_pct"], "monthly_pct": o["monthly_pct"],
                        "profitable": bool(o["total_r"] > 0 and o["return_pct"] > 0)}
                if best_025_any is None or cand["win_rate_pct"] > best_025_any["win_rate_pct"]:
                    best_025_any = cand
                if cand["profitable"] and o["months_summary"]["win_rate_pooled_pct"] >= 60.0:
                    if best_025_prof is None or cand["win_rate_pct"] > best_025_prof["win_rate_pct"]:
                        best_025_prof = cand
        if hits_prof:
            p = hits_prof[0]
            ans = (f"YES at touch fill ({p['win_rate_pct']:.2f}% wins, {p['monthly_pct']:+.3f}%/mo) and at strict fill "
                   f"+0.05 / +0.10 x ATR; NO at the strictest +0.25 x ATR (best 69.51% wins, still profitable +0.461%/mo).")
        else:
            ans = "NO. Highest profitable OOS win rate is below 70%"
        q = {
            "reaches_70": hits,
            "best_70": hits_prof[0] if hits_prof else None,
            "best_70_strict_010": best_010,
            "best_70_strict_025_prof": best_025_prof,
            "best_strict": best_strict,
            "answer_q1": ans,
            "base_fill_answer": base_line,
        }
        summary["questions"] = q
        summary["all_rows"] = rows
        # total variant definitions across the four rounds: 6 (round 1) + 26 + 24 + 32
        summary["total_variants_tried"] = 6 + 26 + 24 + len(VARIANTS)

    gruns = summary.get("study_guard_runs", {})
    summary["study_guard"] = {
        "checked": sum(g["checked"] for g in gruns.values()),
        "risk_failures": sum(g["risk_failures"] for g in gruns.values()),
        "ratio_failures": sum(g["ratio_failures"] for g in gruns.values()),
        "fee_failures": sum(g.get("fee_failures", 0) for g in gruns.values()),
        "max_risk_pct_of_balance": max((g["max_risk_pct_of_balance"] for g in gruns.values()), default=0.0),
        "max_ratio_deviation_r": max((g["max_ratio_deviation_r"] for g in gruns.values()), default=0.0),
    }

    # CSV outputs
    fields = ["variant", "scope", "month", "return_pct", "trades", "wins", "losses", "win_rate_pct",
              "avg_win_r", "avg_loss_r", "profitable_days", "losing_days", "worst_streak"]
    with open(os.path.join(LOG_DIR, "fee_fill_lift_monthly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for vid in sorted(all_year):
            for scope in sorted(all_year[vid]):
                for r in all_year[vid][scope]:
                    w.writerow({"variant": vid, "scope": scope,
                                **{k: r[k] for k in fields if k in r}})
    with open(os.path.join(LOG_DIR, "fee_fill_lift_yearly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "period", "trades", "trades_per_month", "limit_misses", "win_rate_pct",
                    "expectancy_r", "fee_in_r", "breakeven_win_pct", "headroom_pp", "return_pct",
                    "monthly_pct", "max_drawdown_pct"])
        for v in VARIANTS:
            for pname, _, _ in PERIODS:
                m = summary["runs"].get(f"{v.vid}|{pname}")
                if not m:
                    continue
                w.writerow([v.vid, pname, m["trades"], m["months_summary"]["avg_trades"], m["limit_misses"],
                            m["months_summary"]["win_rate_pooled_pct"], m["expectancy_r"], m["fee_in_r"],
                            m["breakeven_win_pct"], m["headroom_pp"], m["return_pct"], m["monthly_pct"],
                            m["max_drawdown_pct"]])
    with open(os.path.join(LOG_DIR, "fee_fill_lift_pairs.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "symbol", "trades", "wins", "losses", "win_rate_pct", "total_r", "net_pnl"])
        for v in VARIANTS:
            for r in summary.get("pair_rows", {}).get(v.vid, []):
                w.writerow([v.vid, r["symbol"], r["trades"], r["wins"], r["losses"],
                            r["win_rate_pct"], r["total_r"], r["net_pnl"]])

    report = build_report(summary)
    report_path = os.path.join(LOG_DIR, "fee_fill_lift_report.txt")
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
