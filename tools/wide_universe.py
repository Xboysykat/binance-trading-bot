#!/usr/bin/env python3
"""Wide-universe and frequency-step study for the 150% profit target (round 5).

Reuses the portfolio simulator. Runs the R4_ALL50 rule (high_win_rate strategy
settings) on the widest available universe (40 liquid pairs with 5-year history)
with max open positions 5, 10 and 20, plus the same rule on 1h (maker entry +
maker take, volatility floor keeping fee in R under 0.010R).

Usage:
    .venv/bin/python tools/wide_universe.py --skip-fetch
    .venv/bin/python tools/wide_universe.py --report-only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from futures_bot.portfolio_sim import Variant, simulate_portfolio
from tools.portfolio_walkforward import combine_oos
from tools.fee_fill_lift import _mk, CORE  # noqa: E402
from tools.portfolio_walkforward import (  # noqa: E402
    GRID_START_MS, PERIODS, prepare_timeframe, fetch_all,
)
from tools.winshape_walkforward import (  # noqa: E402
    combine_oos as combine_oos2, month_rows, summarize_months,
)
from tools.fee_fill_lift import metrics_with_fees, oos_from_runs  # noqa: E402

LOG_DIR = os.path.join(ROOT, "logs")
OUT_DIR = os.path.join(LOG_DIR, "study", "wide_universe")
TF_4H = "4h"
TF_1H = "1h"
TF_MS = {"4h": 14_400_000, "1h": 3_600_000}
SIGNAL_KEYS = ["pa20_daily200_slope"]

# R4_ALL50 settings
R4_4H = _mk("RU_R4", "R4_ALL50 on 4h", signal="pa20_daily200_slope", offset=0.5,
             min_stop=7.0, block=(0, 20))
# 1h: wider stop via min_stop floor (skip stops < 7%); same maker settings
R4_1H = Variant("RU_R4_1h", "R4_ALL50 on 1h", "1h", "pa20_daily200_slope", 2.0,
                take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
                fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
                block_entry_hours=(0, 20))


def run_one(tf, variant, max_pos, pairs):
    tf_ms = TF_MS[tf]
    runs = {}
    for pname, ps, pe in PERIODS:
        t1 = time.time()
        run = simulate_portfolio(pairs, variant, tf_ms, GRID_START_MS, ps, pe,
                                 period=pname, max_positions=max_pos)
        runs[pname] = run
        m = metrics_with_fees(run, variant)
        print(f"[{tf}] {variant.vid} maxpos={max_pos} {pname}: trades={m['trades']} "
              f"win={m['months_summary']['win_rate_pooled_pct']:.2f}% "
              f"monthly={m['monthly_pct']:+.3f}% dd={m['max_drawdown_pct']:.1f}% "
              f"({time.time()-t1:.0f}s)", flush=True)
    oos_runs = [runs[p[0]] for p in PERIODS[1:]]
    oc = oos_from_runs(oos_runs, variant)
    tr = oc.pop("trades_list")
    oc["limit_misses"] = sum(r.limit_misses for r in oos_runs)
    return oc, runs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fetch", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args(argv)

    summary_path = os.path.join(OUT_DIR, "summary.json")
    if args.report_only:
        with open(summary_path) as fh:
            s = json.load(fh)
        print(json.dumps(s, indent=2, default=str)[:4000])
        return 0

    if not args.skip_fetch:
        fetch_all()

    os.makedirs(OUT_DIR, exist_ok=True)

    # Load 4h and 1h data
    pairs_4h, dropped_4h, _, gaps_4h = prepare_timeframe(TF_4H, SIGNAL_KEYS)
    pairs_1h, dropped_1h, _, gaps_1h = prepare_timeframe(TF_1H, SIGNAL_KEYS)

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pairs_4h": [p.symbol for p in pairs_4h],
        "pairs_1h": [p.symbol for p in pairs_1h],
        "dropped_4h": dropped_4h,
        "dropped_1h": dropped_1h,
        "results": {},
    }

    # 4h: max_pos 5,10,20
    for mp in (5, 10, 20):
        vid = f"RU_4h_mp{mp}"
        v = Variant(vid, f"R4_ALL50 4h maxpos={mp}", "4h", "pa20_daily200_slope", 2.0,
                    take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
                    fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
                    block_entry_hours=(0, 20))
        oc, runs = run_one(TF_4H, v, mp, pairs_4h)
        summary["results"][vid] = oc

    # 1h: max_pos 5 (and 10,20)
    for mp in (5, 10, 20):
        vid = f"RU_1h_mp{mp}"
        v = Variant(vid, f"R4_ALL50 1h maxpos={mp}", "1h", "pa20_daily200_slope", 2.0,
                    take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
                    fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
                    block_entry_hours=(0, 20))
        oc, runs = run_one(TF_1H, v, mp, pairs_1h)
        summary["results"][vid] = oc

    with open(summary_path, "w") as fh:
        json.dump(summary, fh, indent=2, default=str)
    print(f"\nSaved {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
