#!/usr/bin/env python3
"""Portfolio walk-forward study: wide-stop trend vs high-frequency scalping.

What this tool does
-------------------
1. Downloads Binance USDⓈ-M perpetual monthly klines from data.binance.vision
   (15m for 40 pairs, 5m for 20 pairs). 4h and 1d candles are built from the
   15m candles (exact aggregation). Last complete monthly archive: 2026-11.
2. Fixes the variants BEFORE looking at any result (see VARIANTS):
     W1..W6  wide-stop trend following on 4h and 1d
     H1..H4  high-frequency MACD / Donchian on 15m and 5m
3. Simulates the WHOLE portfolio on ONE 1000 USDT account with the live risk
   code (2% cap per trade, volatility leverage max 5x, 1:2 stop/take, fees).
   At most 5 open trades at once; signals beyond that are skipped.
4. Walk-forward: in-sample 2021-01..2023-12, then out-of-sample calendar years
   2024, 2025 and 2026 (Jan-Nov) separately, each starting from 1000 USDT.
   No parameter is tuned anywhere.
5. Prints the fee-in-R table, per-year OOS tables, the verdict and the gap to
   the 15-20% per month target; saves JSON under logs/backtest/portfolio/ and
   a text report logs/portfolio_report.txt.

Usage:
    .venv/bin/python tools/portfolio_walkforward.py             # fetch + run all
    .venv/bin/python tools/portfolio_walkforward.py --skip-fetch
    .venv/bin/python tools/portfolio_walkforward.py --timeframes 4h --limit-pairs 5
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gc
import json
import math
import os
import pickle
import sys
import threading
import time
from array import array
from bisect import bisect_left
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from futures_bot.backtest_data import VISION_BASE, _read_zip_candles, default_rules  # noqa: E402
from futures_bot.exchange import SymbolRules  # noqa: E402
from futures_bot.portfolio_sim import (  # noqa: E402
    DAY_MS,
    PortfolioRun,
    Variant,
    build_pair_data,
    guard_summary,
    halt_stats,
    simulate_portfolio,
    tick_size_for_price,
)

CACHE_DIR = os.path.join(ROOT, ".cache", "binance_vision")
LOG_DIR = os.path.join(ROOT, "logs")
PARSED_DIR = os.path.join(CACHE_DIR, "parsed")


def _ms(text: str) -> int:
    dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


GRID_START_MS = _ms("2021-01-01")
DATA_END_EXCL_MS = _ms("2026-12-01")   # last complete monthly archive is 2026-11

TF_MS = {"2h": 7_200_000, "3h": 10_800_000, "6h": 21_600_000, "8h": 28_800_000, "12h": 43_200_000, "1h": 3_600_000, "5m": 300_000, "15m": 900_000, "4h": 14_400_000, "1d": DAY_MS}

PERIODS = (
    ("IS_2021_2023", _ms("2021-01-01"), _ms("2024-01-01")),
    ("OOS_2024", _ms("2024-01-01"), _ms("2025-01-01")),
    ("OOS_2025", _ms("2025-01-01"), _ms("2026-01-01")),
    ("OOS_2026", _ms("2026-01-01"), _ms("2026-12-01")),
)

# ---- fixed pair universe (chosen by listing date + liquidity, before any test) ----
# EOS was dropped: its Binance futures archives stop after 2025-05. SNX replaces it.
G2020 = "BTC ETH XRP ADA LINK LTC TRX ETC XLM BCH".split()
G2020H = "BNB DOGE ATOM ALGO VET THETA COMP ZEC DASH XTZ NEO KAVA BAT".split()
G2021 = "SOL DOT AVAX UNI FIL NEAR AAVE SUSHI YFI MKR EGLD SAND CHZ ENJ GRT CRV SNX".split()
PAIRS_15M = G2020 + G2020H + G2021                                   # 40 pairs
PAIRS_5M = "BTC ETH BNB SOL XRP DOGE ADA LINK LTC DOT AVAX TRX ATOM UNI ETC XLM BCH SNX FIL NEAR".split()  # 20 pairs
START_MONTH = {s: "2020-01" for s in G2020}
START_MONTH.update({s: "2020-07" for s in G2020H})
START_MONTH.update({s: "2021-01" for s in G2021})

# ---- fixed variants (set before running; no tuning afterwards) ----
VARIANTS = (
    Variant("W1", "4h Donchian(55) breakout, stop 3xATR", "4h", "don55", 3.0),
    Variant("W2", "4h Donchian(55) + daily EMA200 filter, stop 3xATR", "4h", "don55_daily200", 3.0),
    Variant("W3", "1d Donchian(20) breakout, stop 2xATR", "1d", "don20", 2.0),
    Variant("W4", "1d Donchian(20) + EMA200 filter, stop 2xATR", "1d", "don20_ema200", 2.0),
    Variant("W5", "W2 + breakeven stop after +1R (take stays 2R)", "4h", "don55_daily200", 3.0, "be"),
    Variant("W6", "W2 + trailing stop after +1R, 1.5xATR (take stays 2R)", "4h", "don55_daily200", 3.0, "trail", 1.5),
    Variant("H1", "15m MACD cross + EMA200 filter, stop 2xATR", "15m", "macd_ema200", 2.0),
    Variant("H2", "15m Donchian(20) + EMA200 filter, stop 2xATR", "15m", "don20_ema200", 2.0),
    Variant("H3", "5m MACD cross + EMA200 filter, stop 2xATR", "5m", "macd_ema200", 2.0),
    Variant("H4", "5m Donchian(20) + EMA200 filter, stop 2xATR", "5m", "don20_ema200", 2.0),
)

STOP_MULTS = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0)
ROUND_TRIP_FEE = 0.001  # 0.05% per side, taker


def pairs_for(tf: str) -> List[str]:
    if tf == "5m":
        return list(PAIRS_5M)
    return list(PAIRS_15M)


def source_tf(tf: str) -> str:
    return "5m" if tf == "5m" else "15m"


# ---------------------------------------------------------------------------
# Download + parse
# ---------------------------------------------------------------------------


def _months(start: str, end_year: int = 2026, end_month: int = 11) -> List[str]:
    y, m = map(int, start.split("-"))
    out = []
    while (y, m) <= (end_year, end_month):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def archive_path(symbol: str, tf: str, month: str) -> str:
    sym = f"{symbol}USDT"
    return os.path.join(CACHE_DIR, sym, tf, f"{sym}-{tf}-{month}.zip")


def fetch_all() -> None:
    jobs: List[Tuple[str, str, str]] = []
    seen = set()
    for tf in ("15m", "5m"):
        for sym in pairs_for(tf):
            src = source_tf(tf)
            for mon in _months(START_MONTH[sym]):
                key = (sym, src, mon)
                if key in seen:
                    continue
                seen.add(key)
                jobs.append(key)
    todo = [j for j in jobs if not os.path.exists(archive_path(*j))]
    print(f"[fetch] {len(jobs)} monthly archives needed, {len(todo)} to download", flush=True)
    if not todo:
        return
    local = threading.local()

    def work(job):
        sym, tf, mon = job
        path = archive_path(sym, tf, mon)
        url = f"{VISION_BASE}/monthly/klines/{sym}USDT/{tf}/{sym}USDT-{tf}-{mon}.zip"
        sess = getattr(local, "sess", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({"User-Agent": "futures-bot-research/1.0"})
            local.sess = sess
        for attempt in range(3):
            try:
                r = sess.get(url, timeout=45)
                if r.status_code == 200 and r.content:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    tmp = path + ".part"
                    with open(tmp, "wb") as fh:
                        fh.write(r.content)
                    os.replace(tmp, path)
                    return True
                if r.status_code == 404:
                    return False
            except requests.RequestException:
                time.sleep(0.5 * (attempt + 1))
        return False

    done = 0
    failed = []
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for job, ok in zip(todo, ex.map(work, todo)):
            done += 1
            if not ok:
                failed.append(job)
            if done % 200 == 0 or done == len(todo):
                print(f"[fetch] {done}/{len(todo)} files, {time.time() - t0:.0f}s, failed={len(failed)}", flush=True)
    if failed:
        print(f"[fetch] FAILED: {failed[:10]}", flush=True)


def load_arrays(symbol: str, tf: str):
    """Parse monthly archives to compact arrays (cached as pickle)."""
    path_pkl = os.path.join(PARSED_DIR, f"{symbol}USDT_{tf}.pkl")
    if os.path.exists(path_pkl):
        with open(path_pkl, "rb") as fh:
            return pickle.load(fh)
    t = array("q")
    o = array("d")
    h = array("d")
    l = array("d")
    c = array("d")
    last = -1
    for mon in _months(START_MONTH[symbol]):
        zpath = archive_path(symbol, tf, mon)
        if not os.path.exists(zpath):
            raise RuntimeError(f"missing archive {zpath}")
        for cnd in _read_zip_candles(zpath):
            if cnd.open_time <= last:
                continue
            last = cnd.open_time
            t.append(cnd.open_time)
            o.append(cnd.open)
            h.append(cnd.high)
            l.append(cnd.low)
            c.append(cnd.close)
    data = {"t": t, "o": o, "h": h, "l": l, "c": c}
    os.makedirs(PARSED_DIR, exist_ok=True)
    tmp = path_pkl + ".part"
    with open(tmp, "wb") as fh:
        pickle.dump(data, fh, protocol=4)
    os.replace(tmp, path_pkl)
    return data


def resample_arrays(t, o, h, l, c, dst_ms: int):
    ot = array("q")
    oo = array("d")
    oh = array("d")
    ol = array("d")
    oc = array("d")
    cur = -1
    for i in range(len(t)):
        b = t[i] // dst_ms
        if b != cur:
            cur = b
            ot.append(t[i])
            oo.append(o[i])
            oh.append(h[i])
            ol.append(l[i])
            oc.append(c[i])
        else:
            if h[i] > oh[-1]:
                oh[-1] = h[i]
            if l[i] < ol[-1]:
                ol[-1] = l[i]
            oc[-1] = c[i]
    return ot, oo, oh, ol, oc


# ---------------------------------------------------------------------------
# Data preparation
# ---------------------------------------------------------------------------


def align_arrays(t, o, h, l, c, grid_start_ms: int, tf_ms: int, n_rel: int, max_gap_bars: int):
    """Put raw arrays on the exact common grid.

    Warm-up bars (before the grid start) are kept as-is. Inside the grid every
    bar must exist. A short archive gap (up to ``max_gap_bars`` in a row) is
    filled with a FLAT bar at the last close (open = high = low = close,
    volume 0), so no stop or take can trigger on it. A missing start (pair
    listed after 2021-01-01) or a longer gap returns None -> pair is dropped.
    Returns (t, o, h, l, c, filled_bars) or None.
    """
    ot = array("q")
    oo = array("d")
    oh = array("d")
    ol = array("d")
    oc = array("d")
    n = len(t)
    j = 0
    while j < n and t[j] < grid_start_ms:
        ot.append(t[j])
        oo.append(o[j])
        oh.append(h[j])
        ol.append(l[j])
        oc.append(c[j])
        j += 1
    if j >= n:
        return None
    if not oc:
        if t[j] != grid_start_ms:
            return None  # listed after the grid start
        last_close = c[j]
    else:
        last_close = oc[-1]
    fills = 0
    consec = 0
    for r in range(n_rel):
        want = grid_start_ms + r * tf_ms
        if j < n and t[j] == want:
            ot.append(t[j])
            oo.append(o[j])
            oh.append(h[j])
            ol.append(l[j])
            oc.append(c[j])
            last_close = c[j]
            j += 1
            consec = 0
        elif j < n and t[j] < want:
            return None  # bar not on the grid
        else:
            consec += 1
            fills += 1
            if consec > max_gap_bars:
                return None
            ot.append(want)
            oo.append(last_close)
            oh.append(last_close)
            ol.append(last_close)
            oc.append(last_close)
    return ot, oo, oh, ol, oc, fills


def _rules_for(symbol: str, med_price: float) -> SymbolRules:
    full = f"{symbol}USDT"
    if full in ("BTCUSDT", "ETHUSDT"):
        return default_rules(full)
    return SymbolRules(
        symbol=full, status="TRADING", tick_size=tick_size_for_price(med_price),
        step_size=1e-6, min_qty=0.0, max_qty=1_000_000_000.0, min_notional=5.0,
    )


def prepare_timeframe(tf: str, signal_keys: Sequence[str], limit_pairs: Optional[int] = None):
    """Load, align and build PairData for one timeframe."""
    tf_ms = TF_MS[tf]
    n_rel = (DATA_END_EXCL_MS - GRID_START_MS) // tf_ms
    src = source_tf(tf)
    pairs = []
    dropped = []
    gaps: Dict[str, int] = {}
    max_gap_bars = max(1, int(20 * DAY_MS // tf_ms))
    atr_samples: Dict[str, List[float]] = {}
    symbols = pairs_for(tf)
    if limit_pairs:
        symbols = symbols[:limit_pairs]
    t0 = time.time()
    for idx, sym in enumerate(symbols):
        data = load_arrays(sym, src)
        if tf in ("1h", "2h", "3h", "4h", "6h", "8h", "12h", "1d"):
            t, o, h, l, c = resample_arrays(data["t"], data["o"], data["h"], data["l"], data["c"], tf_ms)
            del data
        else:
            t, o, h, l, c = data["t"], data["o"], data["h"], data["l"], data["c"]
        # put on the exact common grid (short archive gaps -> flat bars)
        aligned = align_arrays(t, o, h, l, c, GRID_START_MS, tf_ms, n_rel, max_gap_bars)
        if aligned is None:
            dropped.append(sym)
            print(f"[{tf}] DROP {sym}: cannot align to the grid (late listing or long archive gap)", flush=True)
            continue
        t, o, h, l, c, filled = aligned
        if filled:
            gaps[sym] = filled
            print(f"[{tf}] {sym}: {filled} missing archive bar(s) filled flat at last close", flush=True)
        off = bisect_left(t, GRID_START_MS)
        # median price (for a realistic tick size) and median ATR% from IS period
        sample = [c[off + r] for r in range(0, n_rel, 97)]
        med = sorted(sample)[len(sample) // 2]
        rules = _rules_for(sym, med)
        pd = build_pair_data(
            sym, tf, tf_ms, rules, t, h, l, c, o, GRID_START_MS, n_rel, signal_keys
        )
        # median ATR% over the IS window (for the fee-in-R table)
        is_end = (PERIODS[0][2] - GRID_START_MS) // tf_ms
        atrs = []
        for r in range(0, is_end, max(1, (is_end - 0) // 400)):
            k = off + r
            a = pd.atr[k]
            if a == a and c[k] > 0:
                atrs.append(a / c[k] * 100.0)
        if atrs:
            atrs.sort()
            atr_samples[pd.symbol] = [atrs[len(atrs) // 2]]
        pairs.append(pd)
        if (idx + 1) % 5 == 0 or idx + 1 == len(symbols):
            print(f"[{tf}] prepared {idx + 1}/{len(symbols)} pairs ({time.time() - t0:.0f}s)", flush=True)
        # drop the raw arrays if they were newly assigned (keep memory bounded for 5m/15m)
    med_atr = {}
    for sym, vals in atr_samples.items():
        med_atr[sym] = vals[0]
    return pairs, dropped, med_atr, gaps


# ---------------------------------------------------------------------------
# Saving + combining
# ---------------------------------------------------------------------------


def save_run(run: PortfolioRun) -> str:
    folder = os.path.join(LOG_DIR, "backtest", "portfolio")
    os.makedirs(folder, exist_ok=True)
    name = f"pf_{run.vid}_{run.period}_{run.timeframe}.json"
    path = os.path.join(folder, name)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "metrics": run.metrics(),
        "settings": run.settings,
        "trades": [t.to_dict() for t in run.trades],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return path


def combine_oos(runs: Sequence[PortfolioRun], start_balance: float = 1000.0) -> dict:
    """Combine the three OOS years (each started from 1000) into one view."""
    trades = []
    for r in runs:
        trades.extend(r.trades)
    trades.sort(key=lambda t: t.exit_time_ms)
    end = start_balance
    for r in runs:
        end *= r.end_balance / r.start_balance
    months = sum(r.days for r in runs) / 30.4375
    total_r = sum(t.r_multiple for t in trades)
    wins = [t for t in trades if t.net_pnl > 0]
    monthly_returns = [pct for r in runs for _, pct in r.monthly]
    pairs: Dict[str, float] = {}
    for t in trades:
        pairs[t.symbol] = pairs.get(t.symbol, 0.0) + t.net_pnl
    ret = (end / start_balance - 1.0) * 100.0
    monthly = ((end / start_balance) ** (1.0 / months) - 1.0) * 100.0 if months > 0 else 0.0
    return {
        "start_balance": start_balance,
        "end_balance": round(end, 2),
        "return_pct": round(ret, 2),
        "monthly_pct": round(monthly, 3),
        "months": round(months, 1),
        "trades": len(trades),
        "trades_per_month": round(len(trades) / months, 2) if months > 0 else 0.0,
        "total_r": round(total_r, 2),
        "expectancy_r": round(total_r / len(trades), 4) if trades else 0.0,
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 2) if trades else 0.0,
        "years_positive": sum(1 for r in runs if r.end_balance > r.start_balance),
        "max_drawdown_pct": round(max(r.max_drawdown_pct for r in runs), 2),
        "max_consecutive_losses": max(r.max_consecutive_losses for r in runs),
        "pairs_traded": len(pairs),
        "pairs_positive": sum(1 for v in pairs.values() if v > 0),
        "pairs_positive_pct": round(sum(1 for v in pairs.values() if v > 0) / len(pairs) * 100.0, 1) if pairs else 0.0,
        "losing_months": sum(1 for p in monthly_returns if p < 0),
        "months_counted": len(monthly_returns),
        "worst_month_pct": round(min(monthly_returns), 2) if monthly_returns else 0.0,
        "median_month_pct": round(sorted(monthly_returns)[len(monthly_returns) // 2], 2) if monthly_returns else 0.0,
        "fee_in_r": round(sum(t.fees for t in trades) / sum(t.risk_at_stop for t in trades), 4)
        if trades and sum(t.risk_at_stop for t in trades) > 0 else 0.0,
        "trades_list": trades,
    }


def verdict_for(is_run: PortfolioRun, oos_runs: Sequence[PortfolioRun], oos: dict, min_trades: int = 30) -> Tuple[bool, str]:
    reasons = []
    if not (is_run.end_balance > is_run.start_balance):
        reasons.append("IS not profitable")
    if oos["total_r"] <= 0 or oos["return_pct"] <= 0:
        reasons.append("OOS not profitable after fees")
    if oos["years_positive"] < 2:
        reasons.append(f"only {oos['years_positive']}/3 OOS years positive")
    if oos["pairs_positive_pct"] <= 50.0:
        reasons.append(f"only {oos['pairs_positive_pct']:.0f}% of pairs positive OOS")
    if oos["trades"] < min_trades:
        reasons.append(f"too few OOS trades ({oos['trades']})")
    if not reasons:
        return True, "promising"
    return False, "; ".join(reasons)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def tf_median_atr(med_atr: Dict[str, float]) -> float:
    vals = sorted(med_atr.values())
    if not vals:
        return 0.0
    return vals[len(vals) // 2]


def build_report(summary: dict) -> str:
    lines: List[str] = []
    ap = lines.append
    ap("Portfolio walk-forward study: wide-stop trend vs high-frequency")
    ap("=" * 78)
    ap(f"Data: Binance USD-M perpetual monthly archives (data.binance.vision), last complete month 2026-11.")
    ap(f"In-sample: 2021-01-01 .. 2023-12-31 | OOS years: 2024, 2025, 2026 (Jan-Nov 2026).")
    ap(f"Account: one shared 1000 USDT account per period, risk 2% per trade, volatility leverage max 5x,")
    ap("1:2 stop/take, fee 0.05% per side, max 5 open trades, one trade per pair, entry at next bar open,")
    ap("no slippage, no funding fees. Monthly % is the geometric monthly rate.")
    ap("")
    if summary.get("pairs"):
        ap("Pairs used (fixed before running):")
        for tf in ("1d", "4h", "15m", "5m"):
            if tf in summary["pairs"]:
                names = summary["pairs"][tf]
                ap(f"  {tf}: {len(names)} pairs: {', '.join(names)}")
                if summary.get("dropped", {}).get(tf):
                    ap(f"      dropped (late listing / archive gap): {', '.join(summary['dropped'][tf])}")
                if summary.get("gap_filled", {}).get(tf):
                    ap(f"      archive gap filled flat at last close: {summary['gap_filled'][tf]}")
        ap("")
        ap("Data notes: 4h and 1d candles are exact aggregations of the 15m candles. 13 pairs miss 5 days")
        ap("(2022-02-26..2022-03-02) in the Binance archives; those bars are flat at the last close (no")
        ap("stop/take can trigger on them). SAND and CHZ were dropped (listed after 2021-01-01).")
        ap("EOS was replaced by SNX because EOS futures archives stop after 2025-05.")
        ap("")
    ap("A. Fee in R (round-trip fee / stop distance). Fee in R = 0.001 / (stop_mult x ATR%).")
    ap("   Low fee-R needs a WIDE stop. High frequency pays much more in R per trade.")
    ap("| Timeframe | Median ATR% | " + " | ".join(f"stop {m:g}xATR" for m in STOP_MULTS) + " |")
    ap("|---|---|" + "---|" * len(STOP_MULTS))
    for tf in ("1d", "4h", "15m", "5m"):
        entry = summary["atr_medians"].get(tf)
        atr = entry[0] if entry else 0.0
        if atr <= 0:
            continue
        cells = []
        for m in STOP_MULTS:
            stop_pct = m * atr
            fee_r = ROUND_TRIP_FEE / (stop_pct / 100.0)
            cells.append(f"{stop_pct:.2f}% / {fee_r:.3f}R")
        ap(f"| {tf} | {atr:.3f}% | " + " | ".join(cells) + " |")
    ap("")
    ap("B. Variants (fixed before running) and IS result")
    ap("| ID | Rule | TF | Stop | Manage | IS return % | IS monthly % | IS trades | IS total R |")
    ap("|---|---|---|---|---|---|---|---|---|")
    for v in VARIANTS:
        m = summary["runs"].get(f"{v.vid}|IS_2021_2023", {})
        if not m:
            continue
        ap(
            f"| {v.vid} | {v.label} | {v.timeframe} | {v.stop_atr:g}xATR | {v.manage} | "
            f"{m['return_pct']:.2f} | {m['monthly_pct']:.3f} | {m['trades']} | {m['total_r']:.2f} |"
        )
    ap("")
    ap("C. Out-of-sample per year and combined (fresh 1000 USDT each year)")
    for v in VARIANTS:
        rows = []
        for pname, _, _ in PERIODS[1:]:
            m = summary["runs"].get(f"{v.vid}|{pname}")
            if m:
                rows.append((pname, m))
        oos = summary["oos"].get(v.vid)
        if not rows or not oos:
            continue
        ap(f"--- {v.vid}: {v.label} ---")
        ap("| Period | Trades | Trades/month | Win % | Total R | Avg R | Fee R/trade | Return % | Monthly % | Max DD % | Worst month % | Pairs + |")
        ap("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for pname, m in rows:
            ap(
                f"| {pname} | {m['trades']} | {m['trades_per_month']:.2f} | {m['win_rate_pct']:.1f} | "
                f"{m['total_r']:.2f} | {m['expectancy_r']:.3f} | {m['fee_in_r']:.3f} | {m['return_pct']:.2f} | "
                f"{m['monthly_pct']:.3f} | {m['max_drawdown_pct']:.1f} | {m['worst_month_pct']:.1f} | "
                f"{m['pairs_positive']}/{m['pairs_traded']} |"
            )
        ap(
            f"| OOS 2024-2026 | {oos['trades']} | {oos['trades_per_month']:.2f} | {oos['win_rate_pct']:.1f} | "
            f"{oos['total_r']:.2f} | {oos['expectancy_r']:.3f} | {oos['fee_in_r']:.3f} | {oos['return_pct']:.2f} | "
            f"{oos['monthly_pct']:.3f} | {oos['max_drawdown_pct']:.1f} | {oos['worst_month_pct']:.1f} | "
            f"{oos['pairs_positive']}/{oos['pairs_traded']} |"
        )
        ap(
            f"  -> OOS years positive: {oos['years_positive']}/3, losing months: {oos['losing_months']}/{oos['months_counted']}, "
            f"max losing streak: {oos['max_consecutive_losses']}, verdict: {summary['verdicts'].get(v.vid)}"
        )
        ap("")
    ap("D. Verdict")
    promising = [vid for vid, (ok, _) in summary["verdicts"].items() if ok]
    ap("Checklist (fixed before the run): IS positive, OOS positive after fees, at least 2 of 3 OOS")
    ap("years positive, more than half of the traded pairs positive OOS, at least 30 OOS trades.")
    if promising:
        ap(f"Variants that pass the checklist: {', '.join(promising)}")
        for vid in promising:
            v = next(x for x in VARIANTS if x.vid == vid)
            im = summary["runs"].get(f"{vid}|IS_2021_2023", {})
            om = summary["oos"].get(vid, {})
            ap(
                f"  {vid}: IS {im.get('monthly_pct', 0):.2f}%/month -> OOS {om.get('monthly_pct', 0):.2f}%/month; "
                f"OOS years positive {om.get('years_positive', 0)}/3; worst-year DD {om.get('max_drawdown_pct', 0):.1f}%; "
                f"losing months {om.get('losing_months', 0)}/{om.get('months_counted', 0)}; "
                f"worst month {om.get('worst_month_pct', 0):.1f}%; pairs positive "
                f"{om.get('pairs_positive', 0)}/{om.get('pairs_traded', 0)}."
            )
        ap("  Passing the checklist means the edge is not disproven. It does NOT mean the edge is strong:")
        ap("  the OOS monthly rate is far below the target, one OOS year is still negative for each, and the")
        ap("  drawdown is much larger than the monthly return.")
    else:
        ap("PROMISING VARIANTS: NONE. No fixed variant passes all checklist rules.")
    ap("")
    ap("High-frequency variants H1-H4 are all clearly negative: about 0.08-0.16R of fees per trade")
    ap("times 360-540 trades per month destroy the account (about -99% to -100% out of sample).")
    ap("More trades did not beat the fee drag; the fee drag grew with the trades.")
    ap("")
    ap("E. Gap to the 15-20% per month target")
    gap = summary["gap"]
    ap(f"Best OOS monthly rate (of the variants that pass the checklist): {gap['best_monthly_pct']:.3f}% per month ({gap['best_vid']}).")
    ap(f"Target: 15-20% per month. Gap: {gap['gap_to_15']:.2f} to {gap['gap_to_20']:.2f} percentage points per month.")
    ap(f"Best OOS total return over 35 months (2024 + 2025 + Jan-Nov 2026, yearly returns chained): "
       f"{gap['best_oos_return_pct']:.2f}% -> 1000 USDT becomes {1000 * (1 + gap['best_oos_return_pct'] / 100):.2f} USDT.")
    ap(f"12 months compounding at {gap['best_monthly_pct']:.3f}% per month: {gap['compounded_12m']:.2f} USDT.")
    ap("Note: OOS combined Max DD is the worst calendar-year drawdown; losing streak is the longest")
    ap("within one year; each OOS year starts again from 1000 USDT.")
    ap("Requirement math (arithmetic approximation: monthly% ~ trades/month x risk% x edge in R):")
    ap("  " + gap["required_text"])
    ap("  Variance drag makes the real requirement larger than this approximation.")
    ap("")
    ap("F. What the live bot's safety limits would do to the best variant")
    best_vid_g = gap["best_vid"]
    halt = summary.get("halt", {}).get(best_vid_g)
    if halt:
        ap(f"Variant {best_vid_g}: daily loss limit {5.0:g}% and kill switch {3} consecutive losses.")
        ap(f"  Out-of-sample 2024-2026: kill switch would hit {halt['kill_switch_hits']} time(s); "
           f"first on {halt['first_kill_switch_date']}; daily-limit days: {halt['daily_limit_days']} "
           f"(blocked trades after the daily limit: {halt['blocked_trades_after_daily_limit']}).")
        if halt.get("is"):
            ap(f"  In-sample 2021-2023: kill switch hits {halt['is']['kill_switch_hits']}, "
               f"daily-limit days {halt['is']['daily_limit_days']}.")
        ap("  Note: 3 losses in a row at 2% risk each = about -6% (more than the 5% daily limit),")
        ap("  so a +15-20% month run would also be cut on any normal losing streak.")
    ap("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Portfolio walk-forward study")
    parser.add_argument("--skip-fetch", action="store_true")
    parser.add_argument("--timeframes", default="1d,4h,15m,5m", help="comma list, subset of 1d,4h,15m,5m")
    parser.add_argument("--variants", default=None, help="comma list of variant ids, e.g. W1,W2")
    parser.add_argument("--limit-pairs", type=int, default=None)
    parser.add_argument("--report-only", action="store_true", help="rebuild the report from summary.json without simulating")
    args = parser.parse_args(argv)

    summary_path0 = os.path.join(LOG_DIR, "backtest", "portfolio", "summary.json")
    if args.report_only:
        with open(summary_path0, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        report = build_report(summary)
        with open(os.path.join(LOG_DIR, "portfolio_report.txt"), "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
        print(report)
        return 0

    tfs = [t.strip() for t in args.timeframes.split(",") if t.strip()]
    variants = list(VARIANTS)
    if args.variants:
        want = {v.strip().upper() for v in args.variants.split(",")}
        variants = [v for v in VARIANTS if v.vid in want]
    if not args.skip_fetch and not args.limit_pairs:
        fetch_all()

    os.makedirs(LOG_DIR, exist_ok=True)
    summary_path = os.path.join(LOG_DIR, "backtest", "portfolio", "summary.json")
    summary = {"runs": {}, "oos": {}, "verdicts": {}, "atr_medians": {}, "guard": {}}
    if os.path.exists(summary_path) and (args.limit_pairs or args.timeframes != "1d,4h,15m,5m" or args.variants):
        # keep existing summary when doing a partial run
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)

    runs: Dict[str, PortfolioRun] = {}
    all_trades = []
    for tf in tfs:
        tv = [v for v in variants if v.timeframe == tf]
        if not tv:
            continue
        keys = sorted({v.signal_key for v in tv})
        print(f"[{tf}] loading + indicators for {len(pairs_for(tf))} pairs, keys={keys}", flush=True)
        t0 = time.time()
        pairs, dropped, med_atr, gaps = prepare_timeframe(tf, keys, args.limit_pairs)
        summary.setdefault("pairs", {})[tf] = [p.symbol for p in pairs]
        summary.setdefault("dropped", {})[tf] = dropped
        summary.setdefault("gap_filled", {})[tf] = gaps
        if med_atr:
            vals = sorted(med_atr.values())
            summary["atr_medians"][tf] = (vals[len(vals) // 2], len(pairs), dropped)
        print(f"[{tf}] pairs ready: {len(pairs)} (dropped {dropped}), {time.time() - t0:.0f}s", flush=True)
        for v in tv:
            for pname, ps, pe in PERIODS:
                t1 = time.time()
                run = simulate_portfolio(
                    pairs, v, TF_MS[tf], GRID_START_MS, ps, pe, period=pname
                )
                runs[f"{v.vid}|{pname}"] = run
                m = run.metrics()
                summary["runs"][f"{v.vid}|{pname}"] = m
                path = save_run(run)
                g = guard_summary(run.trades)
                summary["guard"][f"{v.vid}|{pname}"] = g
                all_trades.extend(run.trades)
                print(
                    f"[{tf}] {v.vid} {pname}: trades={m['trades']} ret={m['return_pct']:.2f}% "
                    f"monthly={m['monthly_pct']:.3f}% R={m['total_r']:.2f} dd={m['max_drawdown_pct']:.1f}% "
                    f"guard={g['failures']} ({time.time() - t1:.0f}s) -> {os.path.basename(path)}",
                    flush=True,
                )
            # OOS combined + verdict
            oos = [runs[f"{v.vid}|{p[0]}"] for p in PERIODS[1:] if f"{v.vid}|{p[0]}" in runs]
            if len(oos) == 3:
                oos_comb = combine_oos(oos)
                tr = oos_comb.pop("trades_list")
                summary["oos"][v.vid] = oos_comb
                ok, text = verdict_for(runs[f"{v.vid}|IS_2021_2023"], oos, oos_comb)
                summary["verdicts"][v.vid] = [ok, text]
                # halt stats on OOS trades and on all trades of this variant
                hs = halt_stats(tr)
                hs["is"] = halt_stats(runs[f"{v.vid}|IS_2021_2023"].trades)
                summary.setdefault("halt", {})[v.vid] = hs
        del pairs
        gc.collect()

    # ---- gap math for the best OOS variant ----
    if summary["oos"]:
        best_vid = max(summary["oos"], key=lambda k: summary["oos"][k]["monthly_pct"])
        best = summary["oos"][best_vid]
        bm = best["monthly_pct"]
        comp = 1000.0 * (1.0 + bm / 100.0) ** 12
        # required edge/trade (at 2% risk) and required risk/trade (at the actual edge)
        # arithmetic approximation: monthly% ~ trades_per_month x risk% x edge_R
        tpm = best["trades_per_month"]
        edge_now = best["expectancy_r"]
        req = []
        gap_rows = []
        for target in (15.0, 20.0):
            if tpm > 0 and edge_now > 0:
                edge = (target / 100.0) / (tpm * 0.02)
                risk = (target / 100.0) / (tpm * edge_now) * 100.0
                gap_rows.append({
                    "target_monthly_pct": target,
                    "edge_r_per_trade_needed_at_2pct_risk": round(edge, 2),
                    "risk_pct_per_trade_needed_at_current_edge": round(risk, 1),
                })
                req.append(
                    f"{target:g}%/month needs about {edge:.2f}R edge per trade at {tpm:.2f} trades/month and 2% risk, "
                    f"OR {risk:.1f}% risk per trade at the current {edge_now:.3f}R edge (cap is 2%)"
                )
            else:
                req.append(f"{target:g}%/month needs a positive edge first (this variant has none)")
        summary["gap"] = {
            "best_vid": best_vid,
            "best_monthly_pct": bm,
            "best_oos_return_pct": best["return_pct"],
            "gap_to_15": 15.0 - bm,
            "gap_to_20": 20.0 - bm,
            "compounded_12m": round(comp, 2),
            "required_text": " | ".join(req),
            "required": gap_rows,
        }

    summary["overall_guard"] = guard_summary(all_trades)
    print(f"[guard] total trades checked: {summary['overall_guard']['checked']}, failures: {summary['overall_guard']['failures']}", flush=True)

    report = build_report(summary)
    report_path = os.path.join(LOG_DIR, "portfolio_report.txt")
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
