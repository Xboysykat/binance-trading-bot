#!/usr/bin/env python3
"""Short-timeframe win-rate study under fixed 1:2 / 2% risk rules.

Question from the user: can a short-timeframe rule (15m / 5m, 1h as middle case)
reach about one trade a day with roughly 20 wins and 10 losses per month
(66.7% win rate at 1:2 reward)?

Fixed before running (see VARIANTS): six well-known ideas on top of a plain
Donchian/EMA structure, all with the same exit rule: stop = 2 x ATR(14),
take profit = 2 x stop distance (1:2). No parameter is tuned.

Data: the same Binance USD-M perpetual monthly archives used in the portfolio
study (data.binance.vision), last complete month 2026-11. 38 liquid pairs on
15m and 1h, 20 pairs on 5m. 1h and 15m come from 15m archives; 5m from 5m.

One shared 1000 USDT account per period, risk 2% of current balance at entry,
volatility leverage max 5x, fee 0.05% per side, at most 5 open trades, one
trade per pair, entry at the next bar open, stop wins if a bar touches both
stop and take, no slippage, no funding. In-sample 2021-01-01..2023-12-31;
out-of-sample calendar years 2024, 2025 and 2026 (Jan-Nov), each starting
from 1000 USDT.

Outputs:
  logs/backtest/winshape/ws_{vid}_{period}_{tf}.json   every run + every trade
  logs/backtest/winshape/summary.json                  metrics + per-month tables
  logs/winshape_monthly.csv                            per-month table for all variants
  logs/winshape_report.txt                             readable report

Usage:
    .venv/bin/python tools/winshape_walkforward.py --skip-fetch
    .venv/bin/python tools/winshape_walkforward.py --report-only
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import math
import os
import pickle
import sys
import time
from array import array
from bisect import bisect_left
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from futures_bot.backtest_data import VISION_BASE, _read_zip_candles, default_rules  # noqa: E402
from futures_bot.exchange import SymbolRules  # noqa: E402
from futures_bot.portfolio_sim import (  # noqa: E402
    DAY_MS,
    PairData,
    PortfolioRun,
    Variant,
    build_pair_data,
    guard_summary,
    halt_stats,
    simulate_portfolio,
    tick_size_for_price,
)
from tools.portfolio_walkforward import (  # noqa: E402
    DATA_END_EXCL_MS,
    GRID_START_MS,
    LOG_DIR,
    PAIRS_15M,
    PAIRS_5M,
    PARSED_DIR,
    PERIODS,
    START_MONTH,
    _ms,
    _months,
    _rules_for,
    archive_path,
    fetch_all,
    resample_arrays,
)

OUT_DIR = os.path.join(LOG_DIR, "backtest", "winshape")
TF_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}
STOP_MULTS = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0)
ROUND_TRIP_FEE = 0.001  # 0.05% per side, taker
MAX_POSITIONS = 5

# ---- fixed variants (written down before running; no tuning afterwards) ----
# All stop = 2 x ATR(14), take = 2 x stop (1:2).
VARIANTS = (
    Variant(
        "N1", "15m EMA20 pullback reclaim + daily EMA200 trend filter",
        "15m", "pa20_daily200", 2.0,
    ),
    Variant(
        "N2", "1h EMA20 pullback reclaim + daily EMA200 trend filter",
        "1h", "pa20_daily200", 2.0,
    ),
    Variant(
        "N3", "15m volatility squeeze (20-bar low Bollinger width) then Donchian(20) breakout + daily EMA200 trend",
        "15m", "sq_bo_daily200", 2.0,
    ),
    Variant(
        "N4", "15m Donchian(20) breakout + volume > 1.5x 20-bar average + session 07:00-16:00 UTC",
        "15m", "vol_bo_sess", 2.0,
    ),
    Variant(
        "N5", "5m range mean reversion (ADX<20, Bollinger(20,2), RSI 30/70) + daily EMA200 trend",
        "5m", "range_mr_daily200", 2.0,
    ),
    Variant(
        "N6", "5m EMA20 pullback reclaim + daily EMA200 trend + session 07:00-16:00 UTC",
        "5m", "pa20_daily200_sess", 2.0,
    ),
)


def pairs_for(tf: str) -> List[str]:
    return list(PAIRS_5M) if tf == "5m" else list(PAIRS_15M)


# ---------------------------------------------------------------------------
# Data load (with volume) + alignment
# ---------------------------------------------------------------------------


def load_arrays_vol(symbol: str, tf: str):
    """Parse monthly archives to compact arrays including volume (cached)."""
    path_pkl = os.path.join(PARSED_DIR, f"{symbol}USDT_{tf}_vol.pkl")
    if os.path.exists(path_pkl):
        with open(path_pkl, "rb") as fh:
            return pickle.load(fh)
    t = array("q")
    o = array("d")
    h = array("d")
    l = array("d")
    c = array("d")
    v = array("d")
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
            v.append(cnd.volume)
    data = {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}
    os.makedirs(PARSED_DIR, exist_ok=True)
    tmp = path_pkl + ".part"
    with open(tmp, "wb") as fh:
        pickle.dump(data, fh, protocol=4)
    os.replace(tmp, path_pkl)
    return data


def align_arrays_vol(t, o, h, l, c, v, grid_start_ms: int, tf_ms: int, n_rel: int, max_gap_bars: int):
    """Same grid rule as align_arrays, with volume (gap bars get volume 0)."""
    ot = array("q")
    oo = array("d")
    oh = array("d")
    ol = array("d")
    oc = array("d")
    ov = array("d")
    n = len(t)
    j = 0
    while j < n and t[j] < grid_start_ms:
        ot.append(t[j]); oo.append(o[j]); oh.append(h[j]); ol.append(l[j]); oc.append(c[j]); ov.append(v[j])
        j += 1
    if j >= n:
        return None
    if not oc:
        if t[j] != grid_start_ms:
            return None
        last_close = c[j]
    else:
        last_close = oc[-1]
    fills = 0
    consec = 0
    for r in range(n_rel):
        want = grid_start_ms + r * tf_ms
        if j < n and t[j] == want:
            ot.append(t[j]); oo.append(o[j]); oh.append(h[j]); ol.append(l[j]); oc.append(c[j]); ov.append(v[j])
            last_close = c[j]
            j += 1
            consec = 0
        elif j < n and t[j] < want:
            return None
        else:
            consec += 1
            fills += 1
            if consec > max_gap_bars:
                return None
            ot.append(want)
            oo.append(last_close); oh.append(last_close); ol.append(last_close); oc.append(last_close)
            ov.append(0.0)
    return ot, oo, oh, ol, oc, ov, fills


def prepare_timeframe(tf: str, signal_keys: Sequence[str], limit_pairs: Optional[int] = None):
    tf_ms = TF_MS[tf]
    n_rel = (DATA_END_EXCL_MS - GRID_START_MS) // tf_ms
    src = "5m" if tf == "5m" else "15m"
    symbols = pairs_for(tf)
    if limit_pairs:
        symbols = symbols[:limit_pairs]
    max_gap_bars = max(1, int(20 * DAY_MS // tf_ms))
    pairs: List[PairData] = []
    dropped: List[str] = []
    gaps: Dict[str, int] = {}
    atr_medians: Dict[str, float] = {}
    t0 = time.time()
    for idx, sym in enumerate(symbols):
        data = load_arrays_vol(sym, src)
        if tf == "1h":
            t, o, h, l, c = resample_arrays(data["t"], data["o"], data["h"], data["l"], data["c"], tf_ms)
            # aggregate volume into the same 1h bars
            v = array("d")
            cur = -1
            for i in range(len(data["t"])):
                b = data["t"][i] // tf_ms
                if b != cur:
                    cur = b
                    v.append(data["v"][i])
                else:
                    v[-1] += data["v"][i]
        else:
            t, o, h, l, c, v = data["t"], data["o"], data["h"], data["l"], data["c"], data["v"]
        del data
        aligned = align_arrays_vol(t, o, h, l, c, v, GRID_START_MS, tf_ms, n_rel, max_gap_bars)
        if aligned is None:
            dropped.append(sym)
            print(f"[{tf}] DROP {sym}: cannot align to the grid", flush=True)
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
        atrs = []
        step = max(1, is_end // 300)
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
# Per-month / per-year analytics
# ---------------------------------------------------------------------------


def month_key(ms: int) -> int:
    dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    return dt.year * 12 + dt.month - 1


def month_label(key: int) -> str:
    return f"{key // 12:04d}-{key % 12 + 1:02d}"


def month_rows(trades, monthly: Sequence[Tuple[int, float]]) -> List[dict]:
    """One row per calendar month: trades, wins, losses, win rate, averages, days."""
    ordered = sorted(trades, key=lambda t: t.exit_time_ms)
    by_month: Dict[int, list] = {}
    for t in ordered:
        by_month.setdefault(month_key(t.exit_time_ms), []).append(t)
    rows = []
    for key, ret_pct in monthly:
        ts = by_month.get(key, [])
        wins = [t for t in ts if t.net_pnl > 0]
        losses = [t for t in ts if t.net_pnl <= 0]
        days: Dict[int, float] = {}
        for t in ts:
            day = int(t.exit_time_ms // DAY_MS)
            days[day] = days.get(day, 0.0) + t.net_pnl
        prof_days = sum(1 for v in days.values() if v > 0)
        loss_days = sum(1 for v in days.values() if v < 0)
        streak = 0
        worst_streak = 0
        for t in ts:
            if t.net_pnl <= 0:
                streak += 1
                if streak > worst_streak:
                    worst_streak = streak
            else:
                streak = 0
        avg_win_r = sum(t.r_multiple for t in wins) / len(wins) if wins else 0.0
        avg_loss_r = sum(t.r_multiple for t in losses) / len(losses) if losses else 0.0
        avg_win_pct = sum(t.net_pnl / t.balance_before * 100.0 for t in wins) / len(wins) if wins else 0.0
        avg_loss_pct = sum(t.net_pnl / t.balance_before * 100.0 for t in losses) / len(losses) if losses else 0.0
        n = len(ts)
        rows.append({
            "month": month_label(key),
            "month_key": key,
            "return_pct": round(ret_pct, 3),
            "trades": n,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(len(wins) / n * 100.0, 2) if n else 0.0,
            "avg_win_r": round(avg_win_r, 3),
            "avg_loss_r": round(avg_loss_r, 3),
            "avg_win_pct": round(avg_win_pct, 3),
            "avg_loss_pct": round(avg_loss_pct, 3),
            "profitable_days": prof_days,
            "losing_days": loss_days,
            "traded_days": len(days),
            "worst_streak": worst_streak,
            "hit_shape": len(wins) >= 20 and len(losses) <= 10,
            "hit_20w": len(wins) >= 20,
        })
    return rows


def distribution(rows: Sequence[dict]) -> dict:
    rets = [r["return_pct"] for r in rows]
    buckets = {"<-20": 0, "-20..-10": 0, "-10..0": 0, "0..10": 0, "10..20": 0, "20..40": 0, ">40": 0}
    for x in rets:
        if x < -20:
            buckets["<-20"] += 1
        elif x < -10:
            buckets["-20..-10"] += 1
        elif x < 0:
            buckets["-10..0"] += 1
        elif x < 10:
            buckets["0..10"] += 1
        elif x < 20:
            buckets["10..20"] += 1
        elif x < 40:
            buckets["20..40"] += 1
        else:
            buckets[">40"] += 1
    return {
        "months": len(rows),
        "positive": sum(1 for x in rets if x > 0),
        "negative": sum(1 for x in rets if x < 0),
        "zero": sum(1 for x in rets if x == 0),
        "hit_shape": sum(1 for r in rows if r["hit_shape"]),
        "hit_20w": sum(1 for r in rows if r["hit_20w"]),
        "win_rate_ge_66_7_with_30_trades": sum(
            1 for r in rows if r["trades"] >= 30 and r["win_rate_pct"] >= 66.67
        ),
        "buckets": buckets,
    }


def summarize_months(rows: Sequence[dict], max_dd: float, worst_streak: float) -> dict:
    m = len(rows)
    trades = [r["trades"] for r in rows]
    wins = [r["wins"] for r in rows]
    losses = [r["losses"] for r in rows]
    wr = [r["win_rate_pct"] for r in rows if r["trades"] > 0]
    total_w = sum(wins)
    total_l = sum(losses)
    total_t = total_w + total_l
    return {
        "months": m,
        "avg_trades": round(sum(trades) / m, 2) if m else 0.0,
        "avg_wins": round(sum(wins) / m, 2) if m else 0.0,
        "avg_losses": round(sum(losses) / m, 2) if m else 0.0,
        "max_wins": max(wins) if wins else 0,
        "max_losses": max(losses) if losses else 0,
        "win_rate_pooled_pct": round(total_w / total_t * 100.0, 2) if total_t else 0.0,
        "win_rate_avg_month_pct": round(sum(wr) / len(wr), 2) if wr else 0.0,
        "avg_win_r": round(
            sum(r["avg_win_r"] * r["wins"] for r in rows) / total_w, 3
        ) if total_w else 0.0,
        "avg_loss_r": round(
            sum(r["avg_loss_r"] * r["losses"] for r in rows) / total_l, 3
        ) if total_l else 0.0,
        "avg_win_pct": round(
            sum(r["avg_win_pct"] * r["wins"] for r in rows) / total_w, 3
        ) if total_w else 0.0,
        "avg_loss_pct": round(
            sum(r["avg_loss_pct"] * r["losses"] for r in rows) / total_l, 3
        ) if total_l else 0.0,
        "profitable_days_total": sum(r["profitable_days"] for r in rows),
        "losing_days_total": sum(r["losing_days"] for r in rows),
        "traded_days_total": sum(r["traded_days"] for r in rows),
        "avg_profitable_days": round(sum(r["profitable_days"] for r in rows) / m, 2) if m else 0.0,
        "avg_losing_days": round(sum(r["losing_days"] for r in rows) / m, 2) if m else 0.0,
        "worst_streak": worst_streak,
        "worst_streak_in_month": max((r["worst_streak"] for r in rows), default=0),
        "max_drawdown_pct": round(max_dd, 2),
        "distribution": distribution(rows),
    }


def run_analytics(run: PortfolioRun) -> Tuple[List[dict], dict]:
    rows = month_rows(run.trades, run.monthly)
    summ = summarize_months(rows, run.max_drawdown_pct, run.max_consecutive_losses)
    return rows, summ


def combine_oos(runs: Sequence[PortfolioRun], start_balance: float = 1000.0) -> dict:
    trades = []
    for r in runs:
        trades.extend(r.trades)
    trades.sort(key=lambda t: t.exit_time_ms)
    end = start_balance
    for r in runs:
        end *= r.end_balance / r.start_balance
    months = sum(r.days for r in runs) / 30.4375
    wins = [t for t in trades if t.net_pnl > 0]
    pairs: Dict[str, float] = {}
    for t in trades:
        pairs[t.symbol] = pairs.get(t.symbol, 0.0) + t.net_pnl
    monthly: List[Tuple[int, float]] = []
    for r in runs:
        monthly.extend(r.monthly)
    monthly.sort(key=lambda x: x[0])
    max_dd = max(r.max_drawdown_pct for r in runs)
    max_streak = max(r.max_consecutive_losses for r in runs)
    rows = month_rows(trades, monthly)
    summ = summarize_months(rows, max_dd, max_streak)
    total_r = sum(t.r_multiple for t in trades)
    ret = (end / start_balance - 1.0) * 100.0
    monthly_geom = ((end / start_balance) ** (1.0 / months) - 1.0) * 100.0 if months > 0 else 0.0
    monthly_returns = [pct for _, pct in monthly]
    out = {
        "start_balance": start_balance,
        "end_balance": round(end, 2),
        "return_pct": round(ret, 2),
        "monthly_pct": round(monthly_geom, 3),
        "months": round(months, 1),
        "trades": len(trades),
        "trades_per_month": round(len(trades) / months, 2) if months > 0 else 0.0,
        "total_r": round(total_r, 2),
        "expectancy_r": round(total_r / len(trades), 4) if trades else 0.0,
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 2) if trades else 0.0,
        "years_positive": sum(1 for r in runs if r.end_balance > r.start_balance),
        "max_drawdown_pct": round(max_dd, 2),
        "max_consecutive_losses": max_streak,
        "pairs_traded": len(pairs),
        "pairs_positive": sum(1 for v in pairs.values() if v > 0),
        "pairs_positive_pct": round(sum(1 for v in pairs.values() if v > 0) / len(pairs) * 100.0, 1) if pairs else 0.0,
        "losing_months": sum(1 for p in monthly_returns if p < 0),
        "months_counted": len(monthly_returns),
        "worst_month_pct": round(min(monthly_returns), 2) if monthly_returns else 0.0,
        "best_month_pct": round(max(monthly_returns), 2) if monthly_returns else 0.0,
        "median_month_pct": round(sorted(monthly_returns)[len(monthly_returns) // 2], 2) if monthly_returns else 0.0,
        "fee_in_r": round(sum(t.fees for t in trades) / sum(t.risk_at_stop for t in trades), 4)
        if trades and sum(t.risk_at_stop for t in trades) > 0 else 0.0,
        "months_summary": summ,
        "months": rows,
    }
    out["trades_list"] = trades
    out["monthly_rows"] = rows
    out["monthly_period_count"] = round(months, 1)
    # remove key collision: "months" is the geometric-period count in the old report; keep rows under monthly_rows
    out.pop("months")
    out["months_counted"] = len(monthly_returns)
    return out


def verdict_for(is_run: PortfolioRun, oos: dict, min_trades: int = 30) -> Tuple[bool, str]:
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
# Math: the requested shape, and what 15-20%/month needs at one trade a day
# ---------------------------------------------------------------------------


def shape_math(fee_r: float) -> dict:
    """20 wins (+2R) and 10 losses (-1R) per month at 2% risk of current balance."""
    w = 1.0 + 0.02 * (2.0 - fee_r)
    l = 1.0 - 0.02 * (1.0 + fee_r)
    comp = (w ** 20) * (l ** 10) - 1.0
    arith = (20 * 2.0 - 10 * 1.0 - 30 * fee_r) * 0.02
    yearly = (1.0 + comp) ** 12
    return {
        "fee_r": fee_r,
        "win_mult": round(w - 1.0, 5),
        "loss_mult": round(l - 1.0, 5),
        "arith_month_pct": round(arith * 100.0, 2),
        "compound_month_pct": round(comp * 100.0, 2),
        "year_multiple": yearly,
        "end_1000_after_12m": round(1000.0 * yearly, 2),
    }


def required_winrate(target_month_pct: float, fee_r: float, trades_per_month: int = 30) -> float:
    """Win rate needed for a monthly target at 1:2, 2% risk, fee in R, N trades/month."""
    w = 1.0 + 0.02 * (2.0 - fee_r)
    l = 1.0 - 0.02 * (1.0 + fee_r)
    log_need = math.log(1.0 + target_month_pct / 100.0) / trades_per_month
    p = (log_need - math.log(l)) / (math.log(w) - math.log(l))
    return p * 100.0


def math_summary() -> dict:
    fees = [0.0, 0.03, 0.07, 0.14]
    shape = [shape_math(f) for f in fees]
    req = []
    for f in fees:
        req.append({
            "fee_r": f,
            "win_rate_for_15pct_at_30_trades": round(required_winrate(15.0, f, 30), 2),
            "win_rate_for_20pct_at_30_trades": round(required_winrate(20.0, f, 30), 2),
            "win_rate_for_60pct_at_30_trades": round(required_winrate(60.0, f, 30), 2),
        })
    return {"shape": shape, "required": req}


# ---------------------------------------------------------------------------
# Saving + report
# ---------------------------------------------------------------------------


def save_run(run: PortfolioRun) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    name = f"ws_{run.vid}_{run.period}_{run.timeframe}.json"
    path = os.path.join(OUT_DIR, name)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "metrics": run.metrics(),
        "settings": run.settings,
        "trades": [t.to_dict() for t in run.trades],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return path


def build_report(summary: dict) -> str:
    lines: List[str] = []
    ap = lines.append
    ap("Short-timeframe win-rate study under fixed 1:2 / 2% risk rules")
    ap("=" * 78)
    ap("Data: Binance USD-M perpetual monthly archives (data.binance.vision), last complete month 2026-11.")
    ap("In-sample: 2021-01-01..2023-12-31 | OOS years: 2024, 2025, 2026 (Jan-Nov 2026).")
    ap("Account: one shared 1000 USDT account per period, risk 2% per trade (cap), volatility leverage max 5x,")
    ap("1:2 stop/take, fee 0.05% per side, max 5 open trades, one trade per pair, entry at next bar open,")
    ap("no slippage, no funding. Monthly % is the geometric monthly rate.")
    ap("")
    ap("Variants (fixed before running; all stop = 2 x ATR(14), take = 2 x stop distance):")
    for v in VARIANTS:
        ap(f"  {v.vid} [{v.timeframe}] {v.label}")
    ap("  Idea reasons: pullback = better entry price inside a trend; squeeze breakout = enter after")
    ap("  volatility contraction, when expansion tends to follow; session 07:00-16:00 UTC = London")
    ap("  open + London/New York overlap, the most liquid hours; volume breakout = fewer false breaks;")
    ap("  range mean reversion + trend = fade extremes only with the main trend; daily EMA(200) filter")
    ap("  = trade only with the higher-timeframe trend.")
    ap("")
    if summary.get("atr_medians"):
        ap("A. Fee in R (round-trip fee / stop distance). Fee in R = 0.001 / (stop_mult x ATR%).")
        ap("| Timeframe | Median ATR% | " + " | ".join(f"stop {m:g}xATR" for m in STOP_MULTS) + " |")
        ap("|---|---|" + "---|" * len(STOP_MULTS))
        for tf in ("1h", "15m", "5m"):
            entry = summary["atr_medians"].get(tf)
            if not entry:
                continue
            atr = entry[0]
            cells = []
            for m in STOP_MULTS:
                stop_pct = m * atr
                fee_r = ROUND_TRIP_FEE / (stop_pct / 100.0)
                cells.append(f"{stop_pct:.2f}% / {fee_r:.3f}R")
            ap(f"| {tf} | {atr:.3f}% | " + " | ".join(cells) + " |")
        ap("")
    ap("B. Out-of-sample per year (each year starts at 1000 USDT)")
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
        ap("| Period | Trades | Trades/mo | Wins/mo | Losses/mo | Win % | Avg win R | Avg loss R | Avg win % | Avg loss % | Profitable days/mo | Losing days/mo | Worst streak | Max DD % | Return % | Monthly % |")
        ap("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for pname, m in rows:
            ms = m["months_summary"]
            ap(
                f"| {pname} | {m['trades']} | {ms['avg_trades']:.1f} | {ms['avg_wins']:.1f} | {ms['avg_losses']:.1f} | "
                f"{ms['win_rate_pooled_pct']:.1f} | {ms['avg_win_r']:.3f} | {ms['avg_loss_r']:.3f} | "
                f"{ms['avg_win_pct']:.2f} | {ms['avg_loss_pct']:.2f} | {ms['avg_profitable_days']:.1f} | "
                f"{ms['avg_losing_days']:.1f} | {ms['worst_streak_in_month']} | {m['max_drawdown_pct']:.1f} | "
                f"{m['return_pct']:.2f} | {m['monthly_pct']:.3f} |"
            )
        om = oos["months_summary"]
        ap(
            f"| OOS 2024-2026 | {oos['trades']} | {om['avg_trades']:.1f} | {om['avg_wins']:.1f} | {om['avg_losses']:.1f} | "
            f"{om['win_rate_pooled_pct']:.1f} | {om['avg_win_r']:.3f} | {om['avg_loss_r']:.3f} | "
            f"{om['avg_win_pct']:.2f} | {om['avg_loss_pct']:.2f} | {om['avg_profitable_days']:.1f} | "
            f"{om['avg_losing_days']:.1f} | {om['worst_streak']} | {oos['max_drawdown_pct']:.1f} | "
            f"{oos['return_pct']:.2f} | {oos['monthly_pct']:.3f} |"
        )
        dist = om["distribution"]
        ap(
            f"  -> OOS years positive {oos['years_positive']}/3; losing months {oos['losing_months']}/{oos['months_counted']}; "
            f"positive months {dist['positive']}, negative {dist['negative']}; "
            f"months with >=20 wins and <=10 losses: {dist['hit_shape']}/{dist['months']}; "
            f"months with >=20 wins: {dist['hit_20w']}; max wins in a month {om['max_wins']}, max losses {om['max_losses']}; "
            f"worst month {oos['worst_month_pct']:.1f}%; pairs positive {oos['pairs_positive']}/{oos['pairs_traded']}; "
            f"verdict: {'PASS' if summary['verdicts'][v.vid][0] else 'FAIL'} ({summary['verdicts'][v.vid][1]})"
        )
        ap(
            "  monthly return buckets: "
            + ", ".join(f"{k}: {n}" for k, n in dist["buckets"].items())
        )
        ap("")
    ap("C. Verdict")
    passing = [vid for vid, (ok, _) in summary["verdicts"].items() if ok]
    ap("Checklist (fixed before the run): IS positive, OOS positive after fees, at least 2 of 3 OOS")
    ap("years positive, more than half of the traded pairs positive OOS, at least 30 OOS trades.")
    if passing:
        ap(f"Variants that pass the checklist: {', '.join(passing)}")
    else:
        ap("PROMISING VARIANTS: NONE. No fixed variant passes all checklist rules.")
    best_vid = summary.get("best_winrate_vid")
    if best_vid:
        bo = summary["oos"][best_vid]
        bs = bo["months_summary"]
        ap("")
        ap(f"Highest OOS win rate: {best_vid} = {bs['win_rate_pooled_pct']:.1f}% "
           f"({bs['avg_wins']:.1f} wins / {bs['avg_losses']:.1f} losses per month, {bs['avg_trades']:.1f} trades/month), "
           f"OOS return {bo['return_pct']:.2f}% ({bo['monthly_pct']:.3f}%/month), "
           f"passes checklist: {'yes' if summary['verdicts'][best_vid][0] else 'no'}.")
    best_pass = summary.get("best_passing_winrate_vid")
    if best_pass:
        bo = summary["oos"][best_pass]
        bs = bo["months_summary"]
        ap(f"Highest OOS win rate among checklist-passing variants: {best_pass} = {bs['win_rate_pooled_pct']:.1f}% "
           f"({bs['avg_wins']:.1f} wins / {bs['avg_losses']:.1f} losses per month), "
           f"OOS return {bo['return_pct']:.2f}% ({bo['monthly_pct']:.3f}%/month).")
    ap("")
    ap("D. Math: the requested shape (20 wins and 10 losses per month)")
    ms = summary["math"]
    ap("20 wins at +2R and 10 losses at -1R = 30 trades/month, win rate 66.7%.")
    ap("| Fee in R | Net win | Net loss | Arithmetic month % | Compounded month % | 1000 USDT after 12 months |")
    ap("|---|---|---|---|---|---|")
    for s in ms["shape"]:
        ap(
            f"| {s['fee_r']:.2f}R | {s['win_mult']*100:.2f}% | {s['loss_mult']*100:.2f}% | "
            f"{s['arith_month_pct']:.2f} | {s['compound_month_pct']:.2f} | {s['end_1000_after_12m']:,.2f} |"
        )
    ap("Arithmetic month % = sum of the 30 trade results at 2% risk. Compounded month % = 2% of the")
    ap("current balance each trade (20 wins, 10 losses), which is how the fixed rules size trades.")
    ap("No fee: arithmetic +60%/month, compounded +79.0%/month. The 12-month number uses the compounded rate.")
    ap("")
    ap("What 15-20% per month needs at one trade a day (30 trades/month), after fees:")
    ap("| Fee in R | Win rate for +15%/month | Win rate for +20%/month | Win rate for +60%/month |")
    ap("|---|---|---|---|")
    for r in ms["required"]:
        ap(
            f"| {r['fee_r']:.2f}R | {r['win_rate_for_15pct_at_30_trades']:.1f}% | "
            f"{r['win_rate_for_20pct_at_30_trades']:.1f}% | {r['win_rate_for_60pct_at_30_trades']:.1f}% |"
        )
    ap("")
    ap("E. What the live bot's safety limits would do to the best OOS win-rate variant")
    if best_vid:
        halt = summary.get("halt", {}).get(best_vid)
        if halt:
            ap(f"Variant {best_vid}: daily loss limit 5%, kill switch 3 consecutive losses (about -6% at 2% risk).")
            ap(f"  OOS 2024-2026: kill-switch hits {halt['kill_switch_hits']} (first on {halt['first_kill_switch_date']}); "
               f"daily-limit days {halt['daily_limit_days']} (blocked trades {halt['blocked_trades_after_daily_limit']}).")
            if halt.get("is"):
                ap(f"  In-sample 2021-2023: kill-switch hits {halt['is']['kill_switch_hits']}, "
                   f"daily-limit days {halt['is']['daily_limit_days']}.")
    ap("")
    ap("F. Guard check")
    g = summary.get("overall_guard", {})
    ap(f"Trades checked: {g.get('checked', 0)}, failures: {g.get('failures', 0)} "
       f"(2% risk cap and 1:2 reward checked on every trade).")
    ap("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Short-timeframe win-rate study")
    parser.add_argument("--skip-fetch", action="store_true")
    parser.add_argument("--timeframes", default="1h,15m,5m")
    parser.add_argument("--variants", default=None)
    parser.add_argument("--limit-pairs", type=int, default=None)
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args(argv)

    summary_path = os.path.join(OUT_DIR, "summary.json")
    if args.report_only:
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        report = build_report(summary)
        with open(os.path.join(LOG_DIR, "winshape_report.txt"), "w", encoding="utf-8") as fh:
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

    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    full_run = (not args.limit_pairs and not args.variants and args.timeframes == "1h,15m,5m")
    summary = {
        "runs": {}, "year_rows": {}, "oos": {}, "verdicts": {}, "atr_medians": {},
        "guard": {}, "halt": {}, "pairs": {}, "dropped": {}, "gap_filled": {},
    }
    if not full_run and os.path.exists(summary_path):
        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)

    runs: Dict[str, PortfolioRun] = {}
    all_trades = []
    all_monthly: Dict[str, Dict[str, List[dict]]] = {}
    for tf in tfs:
        tv = [v for v in variants if v.timeframe == tf]
        if not tv:
            continue
        keys = sorted({v.signal_key for v in tv})
        print(f"[{tf}] loading + indicators for {len(pairs_for(tf))} pairs, keys={keys}", flush=True)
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
            all_monthly.setdefault(v.vid, {})
            for pname, ps, pe in PERIODS:
                t1 = time.time()
                run = simulate_portfolio(
                    pairs, v, TF_MS[tf], GRID_START_MS, ps, pe, period=pname,
                    max_positions=MAX_POSITIONS,
                )
                runs[f"{v.vid}|{pname}"] = run
                m = run.metrics()
                yrows, ysumm = run_analytics(run)
                m["months_summary"] = ysumm
                m["months"] = yrows
                summary["runs"][f"{v.vid}|{pname}"] = m
                summary["year_rows"][f"{v.vid}|{pname}"] = yrows
                path = save_run(run)
                g = guard_summary(run.trades)
                summary["guard"][f"{v.vid}|{pname}"] = g
                all_trades.extend(run.trades)
                all_monthly[v.vid][pname] = yrows
                print(
                    f"[{tf}] {v.vid} {pname}: trades={m['trades']} win={ysumm['win_rate_pooled_pct']:.1f}% "
                    f"ret={m['return_pct']:.2f}% monthly={m['monthly_pct']:.3f}% R={m['total_r']:.2f} "
                    f"dd={m['max_drawdown_pct']:.1f}% guard={g['failures']} ({time.time() - t1:.0f}s) -> {os.path.basename(path)}",
                    flush=True,
                )
            oos_runs = [runs[f"{v.vid}|{p[0]}"] for p in PERIODS[1:] if f"{v.vid}|{p[0]}" in runs]
            if len(oos_runs) == 3:
                oc = combine_oos(oos_runs)
                tr = oc.pop("trades_list")
                mrows = oc.pop("monthly_rows")
                all_monthly[v.vid]["OOS_2024_2026"] = mrows
                oc["months_summary"] = summarize_months(
                    mrows, oc["max_drawdown_pct"], oc["max_consecutive_losses"]
                )
                summary["oos"][v.vid] = oc
                ok, text = verdict_for(runs[f"{v.vid}|IS_2021_2023"], oc)
                summary["verdicts"][v.vid] = [ok, text]
                hs = halt_stats(tr)
                hs["is"] = halt_stats(runs[f"{v.vid}|IS_2021_2023"].trades)
                summary["halt"][v.vid] = hs
        del pairs
        gc.collect()

    if summary["oos"]:
        best_vid = max(summary["oos"], key=lambda k: summary["oos"][k]["months_summary"]["win_rate_pooled_pct"])
        summary["best_winrate_vid"] = best_vid
        passing = [k for k, (ok, _) in summary["verdicts"].items() if ok]
        summary["best_passing_winrate_vid"] = (
            max(passing, key=lambda k: summary["oos"][k]["months_summary"]["win_rate_pooled_pct"])
            if passing else None
        )
    summary["math"] = math_summary()
    summary["overall_guard"] = guard_summary(all_trades)
    print(f"[guard] total trades checked: {summary['overall_guard']['checked']}, "
          f"failures: {summary['overall_guard']['failures']}", flush=True)

    # CSV: variant/timeframe/scope/month rows
    csv_path = os.path.join(LOG_DIR, "winshape_monthly.csv")
    fields = [
        "variant", "timeframe", "scope", "month", "return_pct", "trades", "wins", "losses",
        "win_rate_pct", "avg_win_r", "avg_loss_r", "avg_win_pct", "avg_loss_pct",
        "profitable_days", "losing_days", "traded_days", "worst_streak", "hit_shape",
    ]
    vtf = {v.vid: v.timeframe for v in VARIANTS}
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for vid in sorted(all_monthly):
            for scope in sorted(all_monthly[vid]):
                for r in all_monthly[vid][scope]:
                    row = {
                        "variant": vid, "timeframe": vtf.get(vid, ""), "scope": scope,
                        "month": r["month"], "return_pct": r["return_pct"],
                        "trades": r["trades"], "wins": r["wins"], "losses": r["losses"],
                        "win_rate_pct": r["win_rate_pct"], "avg_win_r": r["avg_win_r"],
                        "avg_loss_r": r["avg_loss_r"], "avg_win_pct": r["avg_win_pct"],
                        "avg_loss_pct": r["avg_loss_pct"], "profitable_days": r["profitable_days"],
                        "losing_days": r["losing_days"], "traded_days": r["traded_days"],
                        "worst_streak": r["worst_streak"], "hit_shape": r["hit_shape"],
                    }
                    w.writerow(row)

    report = build_report(summary)
    report_path = os.path.join(LOG_DIR, "winshape_report.txt")
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(report + "\n")
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)
    print("\n" + report)
    print(f"\nSaved: {report_path}")
    print(f"Saved: {summary_path}")
    print(f"Saved: {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
