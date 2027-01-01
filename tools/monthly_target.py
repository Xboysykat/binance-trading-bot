#!/usr/bin/env python3
"""What does 15-20% profit per month require, with 2% risk per trade and 1:2 reward?

Math only, no market data. Risk is 2% of the CURRENT balance on every trade.
A losing trade loses about 1.00R (the stop plus fees is the risk budget).
A winning trade wins less than 2R because fees are charged on a larger notional
than the risk amount; the backtests show about 1.55R .. 1.90R depending on the
stop distance. Use --avg-win-r to change it (default 1.85, the 4h stop).

Usage:
    python tools/monthly_target.py
    python tools/monthly_target.py --avg-win-r 1.70
"""

from __future__ import annotations

import argparse

RISK_FRACTION = 0.02  # 2% of balance per trade (hard rule)
AVG_LOSS_R = 1.0


def required_avg_r(monthly_pct: float, trades_per_month: int, risk_fraction: float = RISK_FRACTION) -> float:
    """Average net R per trade needed to compound ``monthly_pct`` in ``trades_per_month`` trades."""
    growth_per_trade = (1.0 + monthly_pct / 100.0) ** (1.0 / trades_per_month)
    return (growth_per_trade - 1.0) / risk_fraction


def required_win_rate(avg_r: float, avg_win_r: float, avg_loss_r: float = AVG_LOSS_R) -> float:
    """Win rate W with avg_r = W * avg_win_r - (1 - W) * avg_loss_r  (in percent)."""
    return (avg_r + avg_loss_r) / (avg_win_r + avg_loss_r) * 100.0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--avg-win-r", type=float, default=1.85, help="average R of a winning trade (default 1.85)")
    parser.add_argument("--monthly", type=float, nargs="+", default=[15.0, 20.0])
    args = parser.parse_args(argv)

    avg_win = args.avg_win_r
    breakeven = required_win_rate(0.0, avg_win)
    print(
        f"Risk per trade: 2% of current balance | reward:risk 1:2 | average win {avg_win:.2f}R "
        f"(2R minus fees) | average loss -{AVG_LOSS_R:.2f}R"
    )
    print(f"Break-even win rate (0% per month): {breakeven:.1f}%")
    print()
    for monthly in args.monthly:
        yearly = ((1.0 + monthly / 100.0) ** 12 - 1.0) * 100.0
        print(f"Target {monthly:.0f}% per month (compounded = {yearly:+.0f}% per year, 1000 USDT -> {1000 * (1 + monthly / 100) ** 12:,.0f} USDT):")
        print()
        print("| Trades per month | R needed per month | Avg R per trade | Win rate needed |")
        print("|---|---|---|---|")
        for n in (5, 10, 15, 20, 30, 40, 60, 100):
            e = required_avg_r(monthly, n)
            w = required_win_rate(e, avg_win)
            print(f"| {n} | {e * n:.2f}R | {e:+.3f}R | {w:.1f}% |")
        print()

    print("How many trades per month happen in the backtests (10 pairs, combined):")
    print("  - 4h trend/breakout systems: about 1-6 trades per pair per month")
    print("  - 1h systems: about 3-12 trades per pair per month")
    print("  - more trades per pair also means more fees and more losing streaks; the live kill switch")
    print("    stops the bot after 3 losses in a row, and 3 losses = about -6% (the daily limit is 5%).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
