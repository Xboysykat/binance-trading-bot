#!/usr/bin/env python3
"""Raise the monthly return: mid timeframes, rule ensemble, honesty check (round 6)."""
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
from tools.portfolio_walkforward import GRID_START_MS, PERIODS, prepare_timeframe, fetch_all
from tools.fee_fill_lift import metrics_with_fees, oos_from_runs

LOG_DIR = os.path.join(ROOT, "logs")
OUT_DIR = os.path.join(LOG_DIR, "study", "raise_return")
TF_MS = {"2h": 7200000, "3h": 10800000, "4h": 14400000, "6h": 21600000,
         "8h": 28800000, "12h": 43200000}
SIGNAL_KEYS = ["pa20_daily200_slope", "pa50_daily200_slope", "bb_touch_daily200",
               "don20_pb_daily200", "ib2_daily200", "ens_all"]

R4_BASE = dict(take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
               fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
               block_entry_hours=(0, 20))


def mk(vid, tf, signal, limit_level="ema20", extra=None):
    kw = dict(R4_BASE)
    kw["limit_level"] = limit_level
    if extra:
        kw.update(extra)
    return Variant(vid, vid, tf, signal, 2.0, **kw)


def run_one(tf, variant, pairs, max_pos=5, risk_cap=0.0):
    tf_ms = TF_MS[tf]
    runs = {}
    for pname, ps, pe in PERIODS:
        t1 = time.time()
        run = simulate_portfolio(pairs, variant, tf_ms, GRID_START_MS, ps, pe,
                                 period=pname, max_positions=max_pos,
                                 max_open_risk_pct=risk_cap)
        runs[pname] = run
        m = metrics_with_fees(run, variant)
        print(f"[{tf}] {variant.vid} mp={max_pos} {pname}: trades={m['trades']} "
              f"win={m['months_summary']['win_rate_pooled_pct']:.2f}% "
              f"monthly={m['monthly_pct']:+.3f}% dd={m['max_drawdown_pct']:.1f}% "
              f"peakpos={run.peak_open_positions} peakrisk={run.peak_open_risk_pct:.1f}% "
              f"({time.time()-t1:.0f}s)", flush=True)
    oos_runs = [runs[p[0]] for p in PERIODS[1:]]
    oc = oos_from_runs(oos_runs, variant)
    tr = oc.pop("trades_list")
    oc["limit_misses"] = sum(r.limit_misses for r in oos_runs)
    oc["peak_open_positions"] = max(r.peak_open_positions for r in oos_runs)
    oc["peak_open_risk_pct"] = max(r.peak_open_risk_pct for r in oos_runs)
    return oc, runs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fetch", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args(argv)

    summary_path = os.path.join(OUT_DIR, "summary.json")
    if args.report_only:
        with open(summary_path) as fh:
            print(json.dumps(json.load(fh), indent=2, default=str)[:6000])
        return 0

    if not args.skip_fetch:
        fetch_all()

    os.makedirs(OUT_DIR, exist_ok=True)
    # load pairs for each needed tf
    needed_tfs = ["2h", "3h", "4h", "6h", "8h", "12h"]
    pairs_by_tf = {}
    for tf in needed_tfs:
        pairs, dropped, _, gaps = prepare_timeframe(tf, SIGNAL_KEYS)
        pairs_by_tf[tf] = pairs
        print(f"[{tf}] pairs={len(pairs)} dropped={dropped}", flush=True)

    summary = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "results": {}, "honesty": {}}

    # Step 1: mid timeframes, base R4 rules (pa20 slope)
    for tf in needed_tfs:
        v = mk(f"RR_{tf}_base", tf, "pa20_daily200_slope", "ema20")
        oc, runs = run_one(tf, v, pairs_by_tf[tf], max_pos=5)
        summary["results"][f"{tf}_base"] = oc

    # Step 2: ensemble on 4h and best mid tf (pick best by monthly among mid)
    mid_results = {tf: summary["results"][f"{tf}_base"]["monthly_pct"] for tf in ["2h","3h","6h","8h","12h"]}
    best_mid = max(mid_results, key=lambda t: mid_results[t])
    print("best mid tf:", best_mid, mid_results, flush=True)
    summary["best_mid_tf"] = best_mid

    limit_map = {"pa20_daily200_slope": "ema20", "pa50_daily200_slope": "ema50",
                 "bb_touch_daily200": "bb_lower", "don20_pb_daily200": "don20_lo",
                 "ib2_daily200": "ema20", "ens_all": "ema20"}
    for tf in ["4h", best_mid]:
        for sig in ["pa20_daily200_slope", "pa50_daily200_slope", "bb_touch_daily200",
                    "don20_pb_daily200", "ib2_daily200", "ens_all"]:
            ll = limit_map[sig]
            v = mk(f"RR_{tf}_{sig}", tf, sig, ll)
            oc, runs = run_one(tf, v, pairs_by_tf[tf], max_pos=5)
            summary["results"][f"{tf}_{sig}"] = oc

    # Step 4 honesty: ens_all on 4h with risk cap 10%, and uncapped for peak
    v = mk("RR_4h_ens_capped", "4h", "ens_all", "ema20")
    oc, runs = run_one("4h", v, pairs_by_tf["4h"], max_pos=5, risk_cap=10.0)
    summary["honesty"]["ens_capped_10pct"] = oc
    v2 = mk("RR_4h_ens_uncapped", "4h", "ens_all", "ema20")
    oc2, runs2 = run_one("4h", v2, pairs_by_tf["4h"], max_pos=5, risk_cap=0.0)
    summary["honesty"]["ens_uncapped"] = oc2

    with open(summary_path, "w") as fh:
        json.dump(summary, fh, indent=2, default=str)
    print(f"\nSaved {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF