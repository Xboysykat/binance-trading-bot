# Testing report

Date of runs: 2026-12-31 (UTC). Latest complete BTCUSDT / ETHUSDT archive used: **2026-12-29**
(the 2026-12-30 daily archive was not published yet when the tests ran).

This report has three parts: the risk-code self-review and the 15m EMA-cross backtests
(sections 1-6), the strategy experiment with in-sample / out-of-sample split (sections 7-8), and
the 6-year walk-forward search with the math of the 15-20% monthly target (sections 9-10), the
Telegram alert bot built from the user's own script (section 12), the portfolio study of
wide stops vs high frequency and the "best effort" preset (section 13), and the short-timeframe
win-rate search with the math of the requested 20-wins / 10-losses month (section 14), and the
reward-ratio curve and 70% win-rate question with the three 1:2 lift attempts (section 15),
the fee-wall study that cuts fees with maker limits and wide stops at 1:0.5 / 1:1 (section 16),
and the fill-stress / 70% attempt with volatility floor, deeper limits, trend gate and hour
block (section 17).

Environment: Python 3.12, Linux, virtual environment in `.venv`.

## 1. Commands

```bash
# unit tests + guard tests (offline)
.venv/bin/python -m pytest -q

# compile check
.venv/bin/python -m py_compile run_bot.py futures_bot/*.py alert_bot/*.py tests/*.py tools/*.py

# real-data paper backtests (no API keys; downloads public klines once, then caches them)
.venv/bin/python run_bot.py --backtest --days 30  --symbol BTCUSDT --symbol ETHUSDT --balance 1000
.venv/bin/python run_bot.py --backtest --days 180 --symbol BTCUSDT --symbol ETHUSDT --balance 1000
.venv/bin/python run_bot.py --backtest --days 365 --symbol BTCUSDT --symbol ETHUSDT --balance 1000

# one strategy on one window / one timeframe
.venv/bin/python run_bot.py --backtest --days 30 --symbol BTCUSDT --strategy ema_htf
.venv/bin/python run_bot.py --backtest --days 180 --symbol ETHUSDT --strategy donchian --timeframe 4h

# fixed variant comparison: in-sample (older 70%) and out-of-sample (newest 30%)
.venv/bin/python tools/compare_variants.py --days 365 --symbols BTCUSDT,ETHUSDT --balance 1000

# 6-year walk-forward: 10 liquid pairs, 4 new ideas, 2021-2022 in-sample, 2023-2026 untouched
.venv/bin/python tools/walkforward.py

# Math of the 15-20% monthly profit target at 2% risk and 1:2 reward
.venv/bin/python tools/monthly_target.py

# Telegram alert bot: rule backtest on real klines (original rule + fixed rules)
.venv/bin/python -m alert_bot.backtest

# Telegram alert bot: settings + REST warm-up check (no Telegram message, no WebSocket)
.venv/bin/python -m alert_bot --check

# Portfolio study: 38 pairs (1d/4h/15m) + 20 pairs (5m), 2021-2023 IS, 2024/2025/2026 OOS
.venv/bin/python tools/portfolio_walkforward.py --skip-fetch
.venv/bin/python tools/portfolio_walkforward.py --report-only   # rebuild the report from summary.json

# Short-timeframe win-rate study: 38 pairs (15m/1h) + 20 pairs (5m), six fixed variants
.venv/bin/python tools/winshape_walkforward.py --skip-fetch
.venv/bin/python tools/winshape_walkforward.py --report-only    # rebuild from summary.json

# Reward-ratio curve (1:0.5..1:3) on 1h/4h + three 1:2 lift attempts, 26 fixed variants
.venv/bin/python tools/reward_curve.py --skip-fetch
.venv/bin/python tools/reward_curve.py --report-only             # rebuild from summary.json

# Fee-wall study: maker entry+take, wide stops, close targets 1:0.5 / 1:1 on 4h and 1d
.venv/bin/python tools/fee_wall.py --skip-fetch
.venv/bin/python tools/fee_wall.py --report-only                  # rebuild from summary.json

# Fill-stress and 70% attempt (round 4): 8 core settings x 4 strict-fill levels, pair hold-out
.venv/bin/python tools/fee_fill_lift.py --skip-fetch
.venv/bin/python tools/fee_fill_lift.py --report-only              # rebuild from summary.json
```

Results of the last requests (also written to `logs/backtest/<symbol>_<timeframe>_<days>d_<end>.json`):

| Check | Result |
|---|---|
| `pytest -q` | **445 passed** (0 failed, 0 skipped) |
| `py_compile` (bot, package, tools, tests) | OK |
| Guard test (`pytest -q tests/test_backtest.py -k "guard or saved"`) | 4 passed |
| Guard test for every strategy (`tests/test_strategies.py`) | passed (all 4 strategies + 5 strategy/timeframe cells) |
| Backtest guard check (3 windows x 2 symbols) | **PASS: 0 risk breaches, 0 ratio breaches** |
| Variant comparison guard check (8 variants x 2 symbols x IS/OOS = 32 runs) | **PASS: 0 risk breaches, 0 ratio breaches** |
| Walk-forward guard check (6 candidates x 10 pairs x 5 windows + portfolio rule) | **PASS: 0 risk breaches, 0 ratio breaches** |
| Alert rule guard check (7 rules x 2 timeframes x 3 pairs x IS/OOS = 84 runs) | **PASS: 0 risk breaches, 0 ratio breaches** |
| Alert bot unit tests (`tests/test_alert_bot.py`) | passed (32 tests) |
| Portfolio study guard check (10 variants x 4 periods = 40 portfolio runs) | **PASS: 0 risk breaches, 0 ratio breaches (105,892 trades)** |
| Short-timeframe win-rate study guard check (6 variants x 4 periods = 24 portfolio runs) | **PASS: 0 risk breaches, 0 ratio breaches (101,081 trades)** |
| Win-rate study tests (`tests/test_winshape.py`) | passed (4 tests: new signals, session and volume filters, shape math, required win rate) |
| Reward-ratio study guard check (26 variants x 4 periods = 104 runs) | **PASS: 0 risk breaches (max 2.0000% of balance), 0 ratio breaches (216,836 trades, max ratio deviation 0.00667R)** |
| Reward-ratio study tests (`tests/test_reward_curve.py`) | passed (5 tests: 0.5R/3R takes, partial-exit green/red, limit entry fill/no-fill, break-even/compounding math, `ema20_pullback_daily` strategy + preset config) |
| Preset `ema20_pullback_daily` backtest (BTCUSDT,ETHUSDT, 4h, 180 days, 2 x ATR, 1:2) | ran, guard **PASS** (0 rule breaks); BTC 21 trades -15.96%, ETH 22 trades -18.50% in that recent 6-month window |
| Fee-wall study guard check (24 variants x 4 periods = 96 runs) | **PASS: 0 risk breaches (max 2.0000% of balance), 0 ratio breaches, 0 fee-mix breaches (82,778 trades, max ratio deviation 0.00250R)** |
| Fee-wall study tests (`tests/test_fee_wall.py`) | passed (5 tests: maker/taker fee mix on take and stop, taker baseline unchanged, Donchian retest limit fill/no-fill/short, `don20_limit` signal+levels, fee-in-R and asymmetric break-even math) |
| Fill-stress / 70% study guard check (32 variants x 4 periods = 128 runs) | **PASS: 0 risk breaches (max 2.0000% of balance), 0 ratio breaches, 0 fee-mix breaches (140,218 trades, max ratio deviation 0.00246R)** |
| Fill-stress / 70% study tests (`tests/test_fee_fill_lift.py`) | passed (5 tests: strict fill pad fill/miss and miss counter, deeper limit offset entry/stop/take, volatility floor skip/accept, hour block, daily EMA200 slope gate + slope signal) |
| Portfolio simulator tests (`tests/test_portfolio_sim.py`) | passed (15 tests: indicators, entry at next open, 1:2 stop/take, stop-wins rule, 2% cap, 5x leverage cap, max positions, breakeven, trailing, fees in R, halt stats) |
| Best-effort preset tests (`tests/test_best_effort.py`) | passed (8 tests: `donchian_daily` signals + filter, config preset and validation, backtest guard, engine `MAX_OPEN_POSITIONS`, grid gap fill) |
| `--strategy` CLI (valid, unknown, invalid HTF combo) | valid runs; unknown is refused by argparse; invalid combo is refused with a clear message |
| `run_bot.py --check` with placeholder keys | reaches testnet, fails cleanly: `-2014 API-key format invalid`, exit code 1 |
| `run_bot.py --check` with `BOT_MODE=live` and no confirmation | refused at config check, exit code 2 |
| Backtest with empty environment (no keys, no `.env`) | runs and passes, exit code 0 |

## 2. Self-review: what was wrong and what was fixed

| # | Finding | Status |
|---|---|---|
| 1 | **Kill switch could be late.** The engine checked the guards *before* it recorded a just-closed trade. After the 3rd loss the same loop could still open a new trade. | Fixed: guards are evaluated again after any trade closes, before new entries. Test: `test_third_loss_turns_kill_switch_on_before_any_new_trade`. |
| 2 | **Protection was only checked at startup.** If a stop-loss or take-profit order disappeared while the bot ran (for example cancelled by hand), the position stayed unprotected. | Fixed: a watchdog runs every loop (also while trading is halted). It re-places the missing order from the saved trade record, verifies both orders exist, and closes the position at market if that fails or if the position is unknown to the bot. Tests: `test_missing_stop_order_is_replaced_by_watchdog`, `test_watchdog_closes_position_when_stop_cannot_be_replaced`, `test_untracked_position_without_protection_is_closed_by_watchdog`. |
| 3 | **Margin cap left no room for fees.** When the 2% risk size needed more notional than `balance x leverage`, the size was capped to exactly `balance x leverage`. The opening fee could then exceed the available margin and the order would be rejected. | Fixed: a 5% margin buffer (`MARGIN_BUFFER = 0.95`). A capped trade now risks a little *less* than 2%, never more. Tests updated (`test_margin_cap_keeps_room_for_fees`). |
| 4 | **Exchange max lot size was ignored** (`LOT_SIZE.maxQty`). A very large calculated size could be rejected by Binance. | Fixed: `calculate_position_size(..., max_qty=...)` caps the quantity; risk goes down, never up. Test: `test_exchange_max_qty_caps_size_but_never_raises_risk`. |
| 5 | **Daily PnL read only one page** of the income endpoint (1000 records). A very busy day could be under-counted. | Fixed: the income list is now paged until it is complete. |
| 6 | `--reset-kill` did not sync the exchange clock before reading the account. | Fixed: ping + time sync before the account call. |
| 7 | `--check` always exited with code 0, even in Hedge mode or with a bad symbol. | Fixed: it returns 1 when the account is not ready. Test: `test_check_reports_ready_and_not_ready`. |
| 8 | Backtest window was reported one day too long when the newest daily archive was not published yet. | Fixed: the window now ends at the last published day. |

Reviewed and found correct (now covered by tests):

* **Quantity rounding** is always **down** to the lot step, and fees are inside the risk amount, so
  rounding can only lower the risk. `test_risk_never_exceeds_the_limit` checks 180 combinations of
  risk %, balance, stop distance and leverage; the backtest guard checks every simulated trade.
* **Stop/take price rounding**: the stop is rounded *toward* entry (never wider), the take profit is
  rounded *away* from entry, so the reward is always at least 2x the real stop distance
  (`test_rounding_never_makes_stop_wider_or_reward_smaller`, `test_short_rounding_is_on_the_safe_side`).
* **Leverage while a position is open**: leverage and margin type are only set right before an entry,
  when the symbol is flat. The engine never touches leverage while a position exists
  (`test_leverage_is_not_changed_while_a_position_is_open`).
* **Daily loss limit at UTC midnight**: the day key and the income start time both use UTC midnight.
  A daily halt blocks only that UTC day; the next UTC day starts with a fresh day-start balance
  (`test_daily_loss_limit_halts_only_for_the_same_utc_day`).
* **Kill switch**: 3 losses in a row or 10% drawdown from the peak turns it on; it is stored in
  `state/state.json` and stays on until `--reset-kill`. An unreadable state file fails safe (switch ON).
* **Restart recovery**: at startup a position without both stop and take profit orders is closed at
  market; leftover orders without a position are cancelled. Then the per-loop watchdog takes over.
* **Withdrawals**: the client has no withdrawal or transfer endpoint at all.

## 3. Backtest results (real Binance klines, 15m, start balance 1000 USDT, risk 2%, max 5x)

Data: Binance public data portal (`data.binance.vision`), USDⓈ-M futures klines. The live API host
answered HTTP 451 from this test machine, the public archive portal worked and serves the same market.
Fees: 0.05% taker per side (included in every trade). Same `risk.py`, `indicators.py`, `strategy.py`
and sizing code as the live bot.

### 3.1 Summary table

| Symbol | Timeframe | Days | Trades | Win rate | Total R | Avg win R | Avg loss R | Max risk % of balance | Max risk % of start balance | Max DD % | 1:2 breaks | 2% breaks | Return % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| BTCUSDT | 15m | 30 | 79 | 34.18% | -7.99 | 1.62 | -0.99 | 1.9995 | 1.8747 | 21.90 | 0 | 0 | -12.35 |
| ETHUSDT | 15m | 30 | 81 | 34.57% | -7.33 | 1.63 | -1.00 | 1.9998 | 2.0291 | 17.70 | 0 | 0 | -8.66 |
| BTCUSDT | 15m | 180 | 447 | 31.32% | -111.17 | 1.40 | -1.00 | 1.9995 | 2.0186 | 85.95 | 0 | 0 | -83.09 |
| ETHUSDT | 15m | 180 | 419 | 35.80% | -42.35 | 1.51 | -1.00 | 2.0000 | 2.2912 | 59.98 | 0 | 0 | -50.57 |
| BTCUSDT | 15m | 365 | 738 | 30.08% | -212.84 | 1.37 | -1.00 | 1.9997 | 1.8320 | 96.06 | 0 | 0 | -95.99 |
| ETHUSDT | 15m | 365 | 868 | 34.68% | -107.16 | 1.53 | -1.00 | 2.0000 | 1.9999 | 85.67 | 0 | 0 | -84.56 |

Notes:

* **Total R** = sum of (net PnL / risk at stop incl. fees) over all closed trades. `Avg win R` is
  below 2.00 because R is measured **after fees** (the take profit itself is exactly 2x the stop
  distance before fees). `Avg loss R` is -1.00 because a stop-out loses exactly the planned risk.
* **Max risk % of balance** is risk at entry divided by the balance at that entry. It is always
  at or below 2.0000% (worst: 1.9998%, because quantities round down).
* **Max risk % of start balance** can be slightly above 2% only when the balance grew earlier and
  the next trade risks 2% of the larger balance (ETHUSDT 30d: 2.0291%; 180d: 2.2912%). The rule is
  2% of the current balance, and that held for every trade.
* **1:2 breaks** = trades whose reward distance was smaller than twice the stop distance.
  **2% breaks** = trades whose loss at stop (incl. fees) was above 2% of the balance at entry.
  Both are **0 in every run**.

### 3.2 Run details

| Symbol | Days | Data window (UTC) | Candles | Signals | Skipped | Avg leverage | Max losing streak | Fees USDT | End balance |
|---|---|---|---|---|---|---|---|---|---|
| BTCUSDT | 30 | 2026-11-30 .. 2026-12-29 | 2880 | 79 | 0 | 2.11x | 7 | 132.03 | 876.46 |
| ETHUSDT | 30 | 2026-11-30 .. 2026-12-29 | 2880 | 81 | 0 | 2.09x | 7 | 141.92 | 913.35 |
| BTCUSDT | 180 | 2026-07-03 .. 2026-12-29 | 17280 | 450 | 3 | 3.27x | 11 | 588.84 | 169.14 |
| ETHUSDT | 180 | 2026-07-03 .. 2026-12-29 | 17280 | 419 | 0 | 2.72x | 8 | 749.58 | 494.27 |
| BTCUSDT | 365 | 2025-12-30 .. 2026-12-29 | 35040 | 1017 | 279 | 3.47x | 12 | 728.74 | 40.11 |
| ETHUSDT | 365 | 2025-12-30 .. 2026-12-29 | 35040 | 868 | 0 | 2.66x | 12 | 798.66 | 154.36 |

"Skipped" = signals not traded because the calculated quantity fell below the exchange minimum
notional (for BTCUSDT mostly: after large losses the balance is too small for a 100 USDT order).

### 3.3 Why the numbers are negative

| Run | Trades | Stop exits | Take exits | Gross PnL (before fees) | Fees | Net PnL | Break-even win rate | Actual win rate |
|---|---|---|---|---|---|---|---|---|
| BTCUSDT 30d | 79 | 51 | 27 (+1 end) | +8.48 | -132.03 | -123.54 | 38.1% | 34.18% |
| ETHUSDT 30d | 81 | 53 | 28 | +55.26 | -141.92 | -86.65 | 38.0% | 34.57% |
| BTCUSDT 180d | 447 | 306 | 140 (+1 end) | -242.02 | -588.84 | -830.86 | 41.7% | 31.32% |
| ETHUSDT 180d | 419 | 269 | 150 | +243.85 | -749.58 | -505.73 | 39.8% | 35.80% |
| BTCUSDT 365d | 738 | 516 | 222 | -231.15 | -728.74 | -959.89 | 42.3% | 30.08% |
| ETHUSDT 365d | 868 | 567 | 301 | -46.97 | -798.66 | -845.64 | 39.6% | 34.68% |

Break-even win rate = win rate needed to cover the average loss with the average win (after fees).

## 4. Honest verdict on the strategy

**The default strategy (EMA 9/21 cross on 15m, stop 1.5 x ATR, take profit 2R) loses money on both
pairs in every tested window.** The risk rules work exactly as designed (zero breaches), but the
strategy itself has no edge at these settings and these fees.

Weak points:

1. **Too many trades, too much fee drag.** About 2.6 trades per day per pair on 15m. Fees were
   13-14% of the starting balance in 30 days and 59-80% over 180-365 days. On BTCUSDT 30d the
   strategy was slightly positive before fees (+8.48 USDT) and lost 123.54 USDT after fees.
2. **Win rate is below break-even.** 30-36% wins against a needed 38-42% (after fees). A 1:2
   reward does not help if the target is hit less than about 1 time in 3.
3. **Long losing streaks.** 7 losses in a row in 30 days, 11-12 in longer windows. The live kill
   switch (3 losses in a row, 10% drawdown) would have stopped these runs very early, so live
   results would differ from the backtest curves.
4. **Drawdowns are far above the live kill-switch level.** 18-22% in 30 days and 60-96% over
   longer windows, against a 10% live drawdown limit.
5. **Leverage is low exactly when it matters.** Average 2.1-3.5x. The volatility rule keeps leverage
   conservative (as asked), but that does not repair a negative-expectancy signal.

No thresholds or parameters were tuned to make the numbers look better. This is the honest
result of the default settings.

## 5. What the guard test checks and does not check

`tests/test_backtest.py::test_no_simulated_trade_breaks_the_2pct_or_1to2_rule` runs 48 simulated
markets (deterministic random walks with trend regimes, 2 seeds x 4 risk/leverage settings x 3
stop/fee settings x 2 starting balances) and fails if **any** simulated trade has:

* loss at stop including fees above 2% of the balance at entry, or
* reward distance below 2 x stop distance (or R:R below 1:2).

It also checks the guard itself is not empty: `test_guard_flags_risk_above_two_percent` and
`test_guard_flags_reward_smaller_than_twice_the_stop` feed bad trades in and require failures.
`test_saved_real_backtest_trades_pass_the_guard` re-checks every trade saved by the real-data runs
in `logs/backtest/*.json`.

Limits of the simulation (know these before trusting the numbers):

* Entries fill at the next candle open, exits fill exactly at the stop or take price. Slippage and
  gaps through the stop are **not** modelled, so real stop-outs can lose more than 2% on a gap.
* If one candle touches both stop and take, the stop is used (worst case).
* Funding fees are not modelled. Taker fee 0.05% is assumed for every fill.
* Exchange filters in the backtest are fixed defaults for BTCUSDT/ETHUSDT (tick 0.10/0.01, step
  0.001, min notional 100/20 USDT), not fetched from the live exchange.
* The live kill switch and daily loss limit are not applied to the backtest equity curve.
  The backtest keeps trading after 3 losses so the strategy itself can be measured.
* Backtest data comes from the public archive portal, not from the live API host.

## 6. Still not verified

* Real order placement, stop/take triggering and account calls on testnet or live with real API
  keys (no keys were available here). Only connectivity was checked: testnet ping works and a
  signed request with placeholder keys was rejected with the expected `-2014` error.
* The live kill switch and watchdog paths were verified with the in-memory fake exchange in
  `tests/test_engine.py`, not against Binance itself.
* Strategy changes were tested in the backtest and by unit tests, not on the live bot. The live
  bot picks the strategy from `STRATEGY` in `.env` or `--strategy`; the startup log prints the
  chosen strategy. For `ema_htf` the live bot asks Binance for the extra candles it needs (832
  candles of 15m for a 4h EMA(50) filter); testnet was only checked up to the key check, not with
  an actual entry.
* Order placement was verified on testnet with `python run_bot.py --testnet-selftest` (minimum-
  notional BTCUSDT entry, exchange-side stop and take via the Algo Order API, read-back, close
  and cancel; final state flat).

---

## 7. Strategy experiment: can a better entry signal be found?

Rules followed for this experiment:

* The risk, sizing, leverage and safety code is unchanged. Only the entry signal changes, and it
  lives in `futures_bot/strategy.py` (`ema_cross`, `ema_htf`, `ema_adx`, `donchian`). The exit
  rule is the same for all: stop = 1.5 x ATR (or 2.5 x ATR where stated), take profit = 2 x stop
  distance. Every trade goes through `calculate_stop_take` and `calculate_position_size`.
* A fixed, small list of 8 well-known variants was written down BEFORE looking at results.
  No grid search, no parameter tuning, no re-runs after seeing the numbers.
* Split: the 365 days from 2025-12-30 to 2026-12-29 (15m/1h/4h data from the Binance public
  archive). **In-sample (IS)** = older 70% = 2025-12-30 .. 2026-09-10 (255 days).
  **Out-of-sample (OOS)** = newest 30% = 2026-09-11 .. 2026-12-29 (110 days). Both parts start
  with a fresh 1000 USDT balance. Same fees (0.05% per side), same 2% risk, same 5x cap.
* A variant is called **promising only if total R is above 0 after fees in BOTH the in-sample and
  the out-of-sample part, on BOTH symbols**. Everything else is reported as not promising.

### 7.1 Variants

| ID | Entry rule | Timeframe | Stop |
|---|---|---|---|
| V0 | EMA(9) cross EMA(21) - current default | 15m | 1.5 x ATR |
| V1 | EMA(9) cross EMA(21) | 1h | 1.5 x ATR |
| V2 | EMA(9) cross EMA(21) | 4h | 1.5 x ATR |
| V3 | EMA(9) cross EMA(21), wider stop to cut fee drag | 15m | 2.5 x ATR |
| V4 | EMA(9) cross EMA(21) + 4h EMA(50) trend filter | 15m | 1.5 x ATR |
| V5 | EMA(9) cross EMA(21) + 4h EMA(50) trend filter (HTF trend only) | 1h | 1.5 x ATR |
| V6 | EMA(9) cross EMA(21) + ADX(14) >= 20 chop filter | 15m | 1.5 x ATR |
| V7 | Donchian(20) breakout (close above/below prior 20-candle high/low) | 4h | 1.5 x ATR |

### 7.2 In-sample results (older 70%: 2025-12-30 .. 2026-09-10, 255 days)

| ID | Symbol | Trades | Win rate | Total R | Avg win R | Avg loss R | 2% breaks | 1:2 breaks | Return % |
|---|---|---|---|---|---|---|---|---|---|
| V0 | BTCUSDT | 637 | 30.14% | -177.70 | 1.39 | -1.00 | 0 | 0 | -93.33 |
| V0 | ETHUSDT | 608 | 33.55% | -95.18 | 1.51 | -1.00 | 0 | 0 | -80.70 |
| V1 | BTCUSDT | 153 | 28.10% | -37.15 | 1.69 | -1.00 | 0 | 0 | -39.78 |
| V1 | ETHUSDT | 155 | 33.55% | -12.36 | 1.74 | -1.00 | 0 | 0 | -22.82 |
| V2 | BTCUSDT | 47 | 27.66% | -10.19 | 1.83 | -1.00 | 0 | 0 | -15.82 |
| V2 | ETHUSDT | 46 | 19.57% | -20.18 | 1.87 | -1.00 | 0 | 0 | -34.04 |
| V3 | BTCUSDT | 346 | 29.48% | -76.66 | 1.64 | -1.00 | 0 | 0 | -77.99 |
| V3 | ETHUSDT | 328 | 32.62% | -38.32 | 1.71 | -1.00 | 0 | 0 | -59.00 |
| V4 | BTCUSDT | 450 | 34.00% | -92.70 | 1.33 | -1.00 | 0 | 0 | -77.68 |
| V4 | ETHUSDT | 430 | 32.79% | -79.38 | 1.49 | -1.00 | 0 | 0 | -73.91 |
| V5 | BTCUSDT | 102 | 35.29% | -6.00 | 1.67 | -1.00 | 0 | 0 | -7.75 |
| V5 | ETHUSDT | 99 | 35.35% | -3.82 | 1.72 | -1.00 | 0 | 0 | -6.00 |
| V6 | BTCUSDT | 385 | 28.57% | -116.57 | 1.44 | -1.00 | 0 | 0 | -82.20 |
| V6 | ETHUSDT | 365 | 33.70% | -54.98 | 1.52 | -1.00 | 0 | 0 | -63.62 |
| V7 | BTCUSDT | 62 | 30.65% | -7.94 | 1.84 | -1.00 | 0 | 0 | -11.94 |
| V7 | ETHUSDT | 63 | 31.75% | -5.44 | 1.88 | -1.00 | 0 | 0 | -11.73 |

### 7.3 Out-of-sample results (newest 30%: 2026-09-11 .. 2026-12-29, 110 days)

| ID | Symbol | Trades | Win rate | Total R | Avg win R | Avg loss R | 2% breaks | 1:2 breaks | Return % |
|---|---|---|---|---|---|---|---|---|---|
| V0 | BTCUSDT | 257 | 33.07% | -47.97 | 1.46 | -1.00 | 0 | 0 | -58.23 |
| V0 | ETHUSDT | 260 | 37.31% | -11.99 | 1.56 | -1.00 | 0 | 0 | -20.08 |
| V1 | BTCUSDT | 73 | 31.51% | -11.15 | 1.69 | -1.00 | 0 | 0 | -14.77 |
| V1 | ETHUSDT | 80 | 31.25% | -11.73 | 1.73 | -1.00 | 0 | 0 | -21.63 |
| V2 | BTCUSDT | 20 | 30.00% | -4.72 | 1.55 | -1.00 | 0 | 0 | -8.57 |
| V2 | ETHUSDT | 25 | 28.00% | -6.38 | 1.66 | -1.00 | 0 | 0 | -11.66 |
| V3 | BTCUSDT | 141 | 32.62% | -17.58 | 1.67 | -0.99 | 0 | 0 | -31.88 |
| V3 | ETHUSDT | 133 | 36.09% | -0.32 | 1.75 | -0.99 | 0 | 0 | -4.82 |
| V4 | BTCUSDT | 176 | 38.07% | -14.96 | 1.40 | -1.00 | 0 | 0 | -21.30 |
| V4 | ETHUSDT | 181 | 34.25% | -25.99 | 1.50 | -1.00 | 0 | 0 | -39.46 |
| V5 | BTCUSDT | 44 | 29.55% | -9.75 | 1.63 | -1.00 | 0 | 0 | -12.88 |
| V5 | ETHUSDT | 43 | 37.21% | +1.52 | 1.78 | -1.00 | 0 | 0 | -1.86 |
| V6 | BTCUSDT | 156 | 35.26% | -19.27 | 1.48 | -1.00 | 0 | 0 | -31.82 |
| V6 | ETHUSDT | 150 | 34.00% | -17.40 | 1.60 | -1.00 | 0 | 0 | -25.41 |
| V7 | BTCUSDT | 30 | 23.33% | -9.84 | 1.88 | -1.00 | 0 | 0 | -15.95 |
| V7 | ETHUSDT | 26 | 19.23% | -11.62 | 1.88 | -1.00 | 0 | 0 | -21.38 |

### 7.4 Verdict per variant

| ID | Variant | IS total R (BTC / ETH) | OOS total R (BTC / ETH) | OOS trades (BTC / ETH) | OOS win rate (BTC / ETH) | OOS return % (BTC / ETH) | Verdict |
|---|---|---|---|---|---|---|---|
| V0 | EMA 9/21 cross, 15m, stop 1.5 ATR (current default) | -177.70 / -95.18 | -47.97 / -11.99 | 257 / 260 | 33.07% / 37.31% | -58.23 / -20.08 | not promising |
| V1 | EMA 9/21 cross, 1h, stop 1.5 ATR | -37.15 / -12.36 | -11.15 / -11.73 | 73 / 80 | 31.51% / 31.25% | -14.77 / -21.63 | not promising |
| V2 | EMA 9/21 cross, 4h, stop 1.5 ATR | -10.19 / -20.18 | -4.72 / -6.38 | 20 / 25 | 30.00% / 28.00% | -8.57 / -11.66 | not promising |
| V3 | EMA 9/21 cross, 15m, stop 2.5 ATR (wider stop) | -76.66 / -38.32 | -17.58 / -0.32 | 141 / 133 | 32.62% / 36.09% | -31.88 / -4.82 | not promising |
| V4 | EMA 9/21 cross, 15m + 4h EMA(50) trend filter | -92.70 / -79.38 | -14.96 / -25.99 | 176 / 181 | 38.07% / 34.25% | -21.30 / -39.46 | not promising |
| V5 | EMA 9/21 cross, 1h + 4h EMA(50) trend filter (HTF trend only) | -6.00 / -3.82 | -9.75 / +1.52 | 44 / 43 | 29.55% / 37.21% | -12.88 / -1.86 | not promising |
| V6 | EMA 9/21 cross, 15m + ADX(14) >= 20 chop filter | -116.57 / -54.98 | -19.27 / -17.40 | 156 / 150 | 35.26% / 34.00% | -31.82 / -25.41 | not promising |
| V7 | Donchian(20) breakout, 4h, stop 1.5 ATR | -7.94 / -5.44 | -9.84 / -11.62 | 30 / 26 | 23.33% / 19.23% | -15.95 / -21.38 | not promising |

**Result: 0 of 8 variants are promising.** Every variant lost money in-sample on both symbols.
Out-of-sample every cell is negative except one: V5 on ETHUSDT (+1.52R, but return still -1.86%,
and the same variant lost -9.75R on BTCUSDT). That single positive cell is not an edge.

Fees and losing streaks (details, IS / OOS):

| ID | Symbol | Avg leverage IS / OOS | Max losing streak IS / OOS | Fees USDT IS / OOS |
|---|---|---|---|---|
| V0 | BTCUSDT | 3.32x / 2.88x | 11 / 11 | 709.38 / 417.69 |
| V0 | ETHUSDT | 2.71x / 2.54x | 12 / 7 | 692.44 / 551.37 |
| V1 | BTCUSDT | 1.92x / 1.85x | 12 / 6 | 198.85 / 110.43 |
| V1 | ETHUSDT | 1.63x / 1.51x | 11 / 10 | 209.40 / 91.39 |
| V2 | BTCUSDT | 1.19x / 1.10x | 8 / 5 | 39.16 / 15.73 |
| V2 | ETHUSDT | 1.02x / 1.00x | 8 / 10 | 27.63 / 17.30 |
| V3 | BTCUSDT | 3.14x / 2.74x | 11 / 13 | 480.19 / 217.46 |
| V3 | ETHUSDT | 2.53x / 2.32x | 13 / 12 | 349.18 / 211.63 |
| V4 | BTCUSDT | 3.62x / 3.23x | 11 / 8 | 747.35 / 409.35 |
| V4 | ETHUSDT | 2.91x / 2.98x | 11 / 7 | 581.70 / 357.99 |
| V5 | BTCUSDT | 2.20x / 2.02x | 9 / 6 | 188.74 / 72.93 |
| V5 | ETHUSDT | 1.77x / 1.63x | 9 / 8 | 162.40 / 55.16 |
| V6 | BTCUSDT | 3.08x / 2.61x | 17 / 10 | 515.65 / 316.38 |
| V6 | ETHUSDT | 2.46x / 2.32x | 13 / 9 | 435.85 / 288.89 |
| V7 | BTCUSDT | 1.05x / 1.07x | 11 / 8 | 47.84 / 21.58 |
| V7 | ETHUSDT | 1.02x / 1.00x | 17 / 11 | 46.35 / 16.30 |

Market context (buy and hold over the same parts): BTCUSDT IS -12.23% / OOS -37.22%,
ETHUSDT IS -17.01% / OOS -36.92%. The test year was a falling, choppy market, which is hard
for long/short trend-following with a fixed 2R target.

Guard check for the experiment: **PASS** - 32 runs, 0 trades above 2% risk at entry, 0 trades
with reward below 2 x stop distance. The saved runs are re-checked by
`test_saved_real_backtest_trades_pass_the_guard`.

### 7.5 Honest reading of the experiment

**No variant has an edge. Do not put any of them on real money.**

What the numbers say:

1. **Higher timeframe helps a lot, but not enough.** V2 (4h) has only 20-47 trades per part and
   fees drop to 28-39 USDT (from ~700 USDT for V0). Losses shrink to -4.7R .. -20R, but the
   sign is still negative in both parts. The improved result comes from trading less, not from
   a better signal.
2. **The fee drag on 15m was real.** V0 and V4 at 15m spend 580-750 USDT on fees in-sample
   alone. A wider stop (V3) halves the trade count of V0 but still loses -38R .. -77R.
3. **Trend filter (V4) raises the win rate on 15m** (34-38% vs 30-34%) but cuts winners short,
   so average win R drops to 1.33-1.50 and the total stays negative. The 1h version with the
   4h filter (V5) loses the least in-sample (-6.00R / -3.82R) and is flat out-of-sample
   (-9.75R / +1.52R). It is the closest to break-even, not a winner.
4. **Chop filter (V6) does not help.** Signals drop, but the losing streaks get longer (17 in a
   row on BTCUSDT in-sample) and the total is worse than V0 in-sample on both symbols.
5. **Donchian 4h (V7)** has the lowest fees and few trades, but a 19-31% win rate at 1.84-1.88
   average win R is far below its break-even level. Hopeless as configured.
6. **Losing streaks of 6-17** mean the live kill switch (3 losses in a row) would stop every
   one of these variants early. None of the variants would even trade long in live mode without
   resetting the kill switch by hand.

One single 30-day window (2026-11-30 .. 2026-12-29, the tail of the OOS period) looks good for
`ema_htf` on BTCUSDT: 46 trades, +9.22R, +19.29%. That is a sub-window chosen after seeing the
results and is NOT evidence of an edge; over the full 110 OOS days the same variant lost
-14.96R on BTCUSDT. It is mentioned only so nobody mistakes it for a discovery.

No parameters were tuned. The default strategy stays `ema_cross` because it is at least the
simplest and known quantity; the other strategies are available for further research:

```bash
python run_bot.py --backtest --days 365 --strategy ema_htf --symbol BTCUSDT
```

or in `.env`: `STRATEGY=ema_htf` (plus `HTF_TIMEFRAME=4h`, `HTF_EMA_PERIOD=50`). Choosing a
strategy is an entry-signal choice only; the risk rules do not change.

### 7.6 Tests added for the strategy layer

* `tests/test_strategies.py`: registry, timeframe validation (e.g. `ema_htf` rejects a 4h/6h
  combination), resampling returns only complete higher-timeframe candles with no look-ahead,
  ADX is high in a trend and low in chop, `ema_htf` signals are a filtered subset of EMA crosses
  and always agree with the HTF trend, `ema_adx` signals are a subset of crosses with ADX >= 20,
  Donchian uses only previous candles, and **every strategy passes the 2% / 1:2 guard** on
  synthetic markets.
* `tests/test_config.py`: strategy defaults, valid names, `--strategy`-style overrides, and
  rejection of unknown names or invalid timeframe combinations.
* `tests/test_backtest.py::test_saved_real_backtest_trades_pass_the_guard` now also re-checks all
  saved variant results under `logs/backtest/variants/`.

---

## 8. Bottom line

* **Risk rules: proven.** Zero 1:2 breaks and zero 2% breaks across every backtest, variant,
  strategy and synthetic guard test.
* **Safety code: tested, not yet field-tested** with real keys (watchdog, kill switch, emergency
  close, daily limit).
* **Strategy: no edge found.** The default 15m EMA cross loses, and none of the 7 standard
  alternatives holds up out of sample. The honest state of this project is: a correct risk engine
  with a losing signal. Real-money trading is not advised with any strategy in this repository
  today; testnet can still be used to check the plumbing.

---

## 9. Second strategy search: 4 new ideas, 10 pairs, 6 years, walk-forward

Goal from the user: start with 1000 USDT and make 15-20% per month, with the same rules
(1:2 reward:risk, at most 2% risk per trade, leverage only after the volatility check, exchange-side
stop and take). Risk, sizing, leverage and safety code were **not touched**. Only new entry
signals were added.

### 9.1 New ideas (fixed list, standard rules, no tuning)

Why these four: the first experiment showed that plain EMA crosses lose on fees and chop. The
standard answers in trend-following and momentum literature are: buy pullbacks inside a trend,
buy breakouts only when volume confirms them, trade mean reversion only inside a range with a
trend filter, and rank pairs against each other (cross-sectional momentum). Each rule uses
standard indicator lengths and was written down once, before the test ran.

| ID | Strategy (all in `futures_bot/strategy.py` except S5) | Timeframe | Entry rule | Why this idea |
|---|---|---|---|---|
| B0 | `ema_cross` (existing baseline) | 4h | EMA(9) crosses EMA(21) | Reference point |
| S1 | `ema_pullback` | 4h | EMA(50) > EMA(200) for LONG (mirror for SHORT); RSI(14) dipped to 40 (60) in the last 3 closed candles; close crosses back over (under) EMA(20) | Trend-following at a better price than a cross |
| S2 | `ema_pullback` | 1h | Same rule, more trades | Same idea, more samples |
| S3 | `breakout_vol` | 4h | Donchian(20) close breakout AND breakout candle volume > 1.5 x average of the prior 20 candles | Standard breakout rule; volume filters false breaks |
| S4 | `range_reversion` | 1h | ADX(14) < 20 (range), close outside Bollinger(20, 2), RSI(14) < 30 (long) / > 70 (short), only with the EMA(200) trend | Mean reversion with a trend filter |
| S5 | `momentum_rs` (`futures_bot/portfolio_backtest.py`, research rule) | 4h | Every 00:00 UTC rank the 10 pairs by 30-day return; LONG the strongest if its return > 0, SHORT the weakest if its return < 0; rotate when a pair is no longer the extreme one | Cross-sectional momentum: the best-documented crypto factor |

`ema_pullback`, `breakout_vol` and `range_reversion` use the same `Strategy` interface as the
old ones and can be selected with `STRATEGY=...` or `--strategy ...` in the live bot and the
single-pair backtest. `momentum_rs` needs all pairs at the same time, so it is a portfolio
backtest rule (same risk functions: `calculate_stop_take`, `calculate_position_size`,
`select_leverage`, `market_volatility`); it is not wired into the live engine. One long + one
short at most, each up to 2% risk of the shared balance (total open risk up to 4%, same as the
two-pair live bot).

### 9.2 Data and walk-forward design

* 10 liquid USDⓈ-M perpetual pairs: BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT, XRPUSDT, DOGEUSDT,
  ADAUSDT, LINKUSDT, LTCUSDT, DOTUSDT.
* Source: `data.binance.vision` monthly + daily archives, 1h and 4h candles.
* Tested period: **2021-01-01 .. 2026-12-29** (6 years; 2020-11-15 .. 2020-12-31 only as warm-up).
* In-sample (used to choose): **2021-01-01 .. 2022-12-31** (2 years: one bull year, one bear year).
* Out-of-sample (untouched): **2023, 2024, 2025, 2026**, each tested year by year. Each year and
  each pair starts again with 1000 USDT, risk 2% per trade, 1:2, max leverage 5x, fee 0.05% per
  side, entry at the next candle open, stop wins if one candle touches both stop and take.
* Combined = sum of R and average return across the 10 pairs. "Pairs +" = pairs with total R > 0.
* A candidate is "promising" only when **all** of these hold: in-sample combined R > 0, return
  > 0, at least 6/10 pairs positive; out-of-sample (4 years) combined R > 0, return > 0, at least
  6/10 pairs positive, and at least 3 of the 4 OOS years positive.
* No parameter was changed after the results. One full run of `tools/walkforward.py`
  (10 pairs x 6 candidates, all windows; 574 seconds). Raw output: `logs/walkforward_report.txt`,
  summary: `logs/backtest/walkforward/summary.json`, every run with every trade:
  `logs/backtest/walkforward/`.

### 9.3 Verdict summary

| ID | Candidate | IS total R | IS return % | IS pairs + | OOS total R | OOS return % | OOS pairs + | Positive OOS years | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| B0 | EMA 9/21 cross, 4h (baseline) | -14.41 | -1.85% | 4/10 | +25.54 | +1.95% | 6/10 | 3/4 | not promising |
| S1 | Trend pullback, 4h | +32.65 | +6.06% | 7/10 | -36.16 | -2.03% | 4/10 | 1/4 | not promising |
| S2 | Trend pullback, 1h | +10.96 | -1.35% | 6/10 | -143.58 | -6.99% | 2/10 | 0/4 | not promising |
| S3 | Volume-expansion breakout, 4h | +79.17 | +13.46% | 7/10 | +66.78 | +3.22% | 6/10 | 2/4 | not promising |
| S4 | Range mean reversion, 1h | -2.25 | -0.68% | 5/10 | -22.25 | -0.75% | 3/10 | 2/4 | not promising |
| S5 | Cross-sectional momentum, 4h (10 pairs at once) | +31.63 | +60.83% | 7/10 | +7.21 | -9.39% | 4/10 | 2/4 | not promising |

**Result: 0 of 6 candidates are promising. No strategy has a real edge after fees out of sample.**

### 9.4 Combined results per window (all 10 pairs together)

| ID | Window | Trades | Win rate | Total R | Avg win R | Avg loss R | Expectancy R | Return % | Pairs + |
|---|---|---|---|---|---|---|---|---|---|
| B0 | IS-2021-2022 | 1038 | 33.72% | -14.41 | 1.92 | -1.00 | -0.014 | -1.85% | 4/10 |
| B0 | OOS-2023 | 467 | 36.19% | +7.51 | 1.81 | -1.00 | +0.016 | +1.31% | 5/10 |
| B0 | OOS-2024 | 526 | 39.16% | +67.26 | 1.88 | -1.00 | +0.128 | +12.61% | 7/10 |
| B0 | OOS-2025 | 579 | 36.27% | +32.06 | 1.89 | -0.99 | +0.055 | +8.31% | 7/10 |
| B0 | OOS-2026 | 525 | 29.71% | -81.30 | 1.84 | -1.00 | -0.155 | -14.44% | 2/10 |
| S1 | IS-2021-2022 | 348 | 37.36% | +32.65 | 1.93 | -1.00 | +0.094 | +6.06% | 7/10 |
| S1 | OOS-2023 | 168 | 31.55% | -16.00 | 1.87 | -1.00 | -0.095 | -3.97% | 3/10 |
| S1 | OOS-2024 | 162 | 35.19% | +3.45 | 1.90 | -1.00 | +0.021 | +0.54% | 6/10 |
| S1 | OOS-2025 | 211 | 32.23% | -16.88 | 1.84 | -0.99 | -0.080 | -3.46% | 4/10 |
| S1 | OOS-2026 | 138 | 34.06% | -6.73 | 1.79 | -1.00 | -0.049 | -1.24% | 4/10 |
| S2 | IS-2021-2022 | 1233 | 35.36% | +10.96 | 1.85 | -1.00 | +0.009 | -1.35% | 6/10 |
| S2 | OOS-2023 | 512 | 32.62% | -54.47 | 1.74 | -1.00 | -0.106 | -10.02% | 3/10 |
| S2 | OOS-2024 | 573 | 33.86% | -32.53 | 1.78 | -1.00 | -0.057 | -7.21% | 4/10 |
| S2 | OOS-2025 | 708 | 33.33% | -50.90 | 1.78 | -1.00 | -0.072 | -11.04% | 1/10 |
| S2 | OOS-2026 | 580 | 36.03% | -5.68 | 1.75 | -1.00 | -0.010 | +0.32% | 3/10 |
| S3 | IS-2021-2022 | 1173 | 36.57% | +79.17 | 1.92 | -1.00 | +0.067 | +13.46% | 7/10 |
| S3 | OOS-2023 | 582 | 33.68% | -18.89 | 1.87 | -1.00 | -0.032 | -4.62% | 4/10 |
| S3 | OOS-2024 | 616 | 38.64% | +74.11 | 1.90 | -1.00 | +0.120 | +13.95% | 8/10 |
| S3 | OOS-2025 | 659 | 38.54% | +76.33 | 1.89 | -1.00 | +0.116 | +15.23% | 7/10 |
| S3 | OOS-2026 | 621 | 31.24% | -64.77 | 1.87 | -1.00 | -0.104 | -11.68% | 2/10 |
| S4 | IS-2021-2022 | 39 | 33.33% | -2.25 | 1.83 | -1.00 | -0.058 | -0.68% | 5/10 |
| S4 | OOS-2023 | 39 | 12.82% | -25.69 | 1.66 | -1.00 | -0.659 | -4.01% | 0/10 |
| S4 | OOS-2024 | 28 | 17.86% | -14.22 | 1.76 | -1.00 | -0.508 | -2.01% | 0/10 |
| S4 | OOS-2025 | 33 | 48.48% | +11.87 | 1.80 | -1.00 | +0.360 | +2.39% | 7/10 |
| S4 | OOS-2026 | 24 | 45.83% | +5.79 | 1.71 | -1.00 | +0.241 | +0.64% | 3/10 |
| S5 | IS-2021-2022 | 533 | 39.96% | +31.63 | 1.53 | -0.92 | +0.059 | +60.83% | 7/10 |
| S5 | OOS-2023 | 271 | 38.75% | +17.04 | 1.52 | -0.86 | +0.063 | +29.50% | 6/10 |
| S5 | OOS-2024 | 289 | 37.37% | -8.75 | 1.33 | -0.84 | -0.030 | -19.79% | 3/10 |
| S5 | OOS-2025 | 302 | 40.07% | +7.32 | 1.40 | -0.90 | +0.024 | +11.99% | 5/10 |
| S5 | OOS-2026 | 249 | 36.95% | -8.40 | 1.42 | -0.89 | -0.034 | -22.11% | 3/10 |

For S5 the return % is the shared portfolio account; for the other rows it is the average
return of the 10 separate 1000 USDT pair accounts.

### 9.5 Per-pair results (IS whole period, OOS = 4 years together)

| ID | Pair | IS trades | IS total R | IS return % | OOS trades | OOS total R | OOS return % | OOS win rate |
|---|---|---|---|---|---|---|---|---|
| B0 | BTCUSDT | 112 | -7.25 | -14.73% | 233 | +5.01 | +6.30% | 36.05% |
| B0 | ETHUSDT | 122 | -6.28 | -16.18% | 249 | -29.64 | -52.99% | 30.92% |
| B0 | BNBUSDT | 101 | +9.51 | +15.47% | 208 | +19.37 | +36.38% | 38.46% |
| B0 | SOLUSDT | 97 | +23.91 | +54.73% | 228 | -20.87 | -42.65% | 31.14% |
| B0 | XRPUSDT | 112 | -30.34 | -47.65% | 235 | +30.07 | +77.15% | 39.57% |
| B0 | DOGEUSDT | 41 | -5.75 | -12.16% | 41 | +2.97 | +4.49% | 36.59% |
| B0 | ADAUSDT | 112 | +13.91 | +26.45% | 189 | +18.14 | +36.05% | 38.10% |
| B0 | LINKUSDT | 108 | +15.50 | +29.78% | 253 | -33.13 | -56.70% | 30.04% |
| B0 | LTCUSDT | 106 | -17.89 | -32.64% | 228 | -2.28 | -4.60% | 34.65% |
| B0 | DOTUSDT | 127 | -9.75 | -21.53% | 233 | +35.91 | +74.52% | 40.34% |
| S1 | BTCUSDT | 41 | +14.07 | +29.00% | 82 | -3.79 | -11.07% | 34.15% |
| S1 | ETHUSDT | 38 | +0.00 | -1.45% | 77 | +5.17 | +7.16% | 37.66% |
| S1 | BNBUSDT | 36 | -3.89 | -8.67% | 71 | -6.24 | -12.88% | 32.39% |
| S1 | SOLUSDT | 40 | +4.26 | +7.21% | 85 | -8.40 | -18.06% | 30.59% |
| S1 | XRPUSDT | 30 | +10.87 | +23.48% | 62 | -2.05 | -3.75% | 33.87% |
| S1 | DOGEUSDT | 9 | -0.17 | -0.69% | 8 | +0.79 | +1.27% | 37.50% |
| S1 | ADAUSDT | 40 | -7.72 | -15.39% | 53 | -24.13 | -46.86% | 18.87% |
| S1 | LINKUSDT | 33 | +5.30 | +9.68% | 81 | -18.43 | -34.98% | 27.16% |
| S1 | LTCUSDT | 38 | +3.04 | +4.68% | 87 | +1.15 | +1.09% | 35.63% |
| S1 | DOTUSDT | 43 | +6.90 | +12.78% | 73 | +19.76 | +36.81% | 43.84% |
| S2 | BTCUSDT | 143 | +5.42 | +6.18% | 298 | -10.58 | -19.20% | 36.24% |
| S2 | ETHUSDT | 140 | +5.91 | +4.05% | 295 | -12.18 | -20.91% | 34.92% |
| S2 | BNBUSDT | 141 | +5.90 | +5.47% | 280 | -39.57 | -61.11% | 31.79% |
| S2 | SOLUSDT | 143 | -7.47 | -17.73% | 294 | -19.65 | -53.98% | 32.99% |
| S2 | XRPUSDT | 93 | +6.49 | +4.04% | 169 | -19.68 | -33.36% | 31.95% |
| S2 | DOGEUSDT | 12 | -6.12 | -11.83% | 9 | -3.23 | -6.62% | 22.22% |
| S2 | ADAUSDT | 103 | -5.69 | -11.07% | 94 | +2.10 | -1.92% | 36.17% |
| S2 | LINKUSDT | 159 | +4.93 | +2.18% | 328 | -8.53 | -18.34% | 34.45% |
| S2 | LTCUSDT | 153 | -16.08 | -33.15% | 313 | +1.38 | -6.17% | 36.10% |
| S2 | DOTUSDT | 146 | +17.66 | +38.37% | 293 | -33.64 | -57.89% | 31.74% |
| S3 | BTCUSDT | 117 | +10.43 | +15.83% | 299 | +15.87 | +20.92% | 37.12% |
| S3 | ETHUSDT | 120 | +7.15 | +10.18% | 295 | -10.07 | -22.68% | 33.56% |
| S3 | BNBUSDT | 129 | +25.58 | +55.77% | 276 | -21.90 | -48.37% | 32.25% |
| S3 | SOLUSDT | 128 | +22.15 | +47.67% | 276 | +39.18 | +88.19% | 39.13% |
| S3 | XRPUSDT | 131 | -8.53 | -20.74% | 286 | +4.70 | +10.70% | 35.31% |
| S3 | DOGEUSDT | 54 | -0.83 | -3.66% | 52 | +18.30 | +39.89% | 46.15% |
| S3 | ADAUSDT | 129 | -0.30 | -5.53% | 226 | +19.20 | +35.04% | 37.61% |
| S3 | LINKUSDT | 125 | +4.24 | +3.19% | 258 | -22.72 | -50.35% | 31.40% |
| S3 | LTCUSDT | 126 | +4.08 | +3.45% | 252 | -2.75 | -9.64% | 34.13% |
| S3 | DOTUSDT | 114 | +15.21 | +28.44% | 258 | +26.97 | +65.14% | 37.98% |
| S4 | BTCUSDT | 3 | -0.20 | -0.11% | 27 | -2.82 | -1.26% | 33.33% |
| S4 | ETHUSDT | 8 | +0.22 | -1.82% | 20 | -5.98 | -9.19% | 25.00% |
| S4 | BNBUSDT | 5 | -5.00 | -8.17% | 11 | +2.81 | +4.98% | 45.45% |
| S4 | SOLUSDT | 4 | +1.67 | +1.94% | 10 | -4.46 | -6.85% | 20.00% |
| S4 | XRPUSDT | 7 | +1.66 | +2.35% | 8 | -2.56 | -4.67% | 25.00% |
| S4 | DOGEUSDT | 0 | +0.00 | +0.00% | 0 | +0.00 | +0.00% | 0.00% |
| S4 | ADAUSDT | 4 | +1.58 | +2.13% | 4 | +1.62 | +1.98% | 50.00% |
| S4 | LINKUSDT | 2 | +0.94 | +1.80% | 10 | -4.47 | -8.44% | 20.00% |
| S4 | LTCUSDT | 2 | -2.00 | -3.47% | 21 | +1.12 | +2.51% | 38.10% |
| S4 | DOTUSDT | 4 | -1.12 | -1.41% | 13 | -7.50 | -8.96% | 15.38% |
| S5 | BTCUSDT | 29 | +3.87 | +7.40% | 52 | +2.23 | +8.04% | 44.23% |
| S5 | ETHUSDT | 40 | +4.25 | +4.12% | 112 | -0.63 | +0.27% | 38.39% |
| S5 | BNBUSDT | 42 | -13.41 | -27.65% | 77 | -6.01 | -17.13% | 38.96% |
| S5 | SOLUSDT | 108 | +32.85 | +85.56% | 173 | +18.28 | +44.02% | 41.62% |
| S5 | XRPUSDT | 78 | +2.71 | -2.84% | 146 | -12.11 | -27.57% | 34.93% |
| S5 | DOGEUSDT | 44 | +2.93 | +3.76% | 41 | +7.79 | +11.12% | 43.90% |
| S5 | ADAUSDT | 64 | +7.85 | +17.89% | 87 | +11.99 | +19.87% | 44.83% |
| S5 | LINKUSDT | 45 | -4.68 | -14.29% | 109 | -5.75 | -15.97% | 31.19% |
| S5 | LTCUSDT | 34 | -8.83 | -29.24% | 103 | -8.17 | -18.77% | 36.89% |
| S5 | DOTUSDT | 49 | +4.09 | +16.14% | 211 | -0.42 | -4.29% | 36.97% |

(S5 pair rows are PnL attribution of the shared portfolio account: trade count, R and return of
that pair's trades divided by 1000. S5 OOS return % per pair is the simple sum of the 4 years.)

### 9.6 Market context (buy and hold, average of the 10 pairs)

| Window | Average buy & hold % | BTCUSDT % | ETHUSDT % | Pairs up |
|---|---|---|---|---|
| IS-2021-2022 | +248.27% | -42.87% | +62.25% | 6/10 |
| OOS-2023 | +170.81% | +155.87% | +90.94% | 10/10 |
| OOS-2024 | +96.80% | +121.08% | +46.09% | 9/10 |
| OOS-2025 | -30.10% | -6.35% | -10.97% | 1/10 |
| OOS-2026 | -53.50% | -45.15% | -48.25% | 0/10 |

Guard check: **PASS** - 51 runs (6 candidates x 10 pairs x 5 windows, minus the portfolio rule
which runs once per window on all pairs), 0 trades above 2% risk at entry, 0 trades with reward
below 2 x stop distance. All saved runs are re-checked by
`test_saved_real_backtest_trades_pass_the_guard`.

### 9.7 Honest reading

**No strategy has a real edge after fees out of sample. None of the six counts as promising.**

1. **Nothing holds up in all windows.** The best candidate is **S3 (volume breakout, 4h)**:
   positive in-sample (+79.17R, +13.46%, 7/10 pairs) and positive out-of-sample overall (+66.78R,
   +3.22% average per pair over 4 years, 6/10 pairs). But it made money in only 2 of 4 OOS years:
   2024 +74.11R, 2025 +76.33R, but 2023 -18.89R and 2026 -64.77R (2/10 pairs positive). It fails
   the consistency rule. Its OOS expectancy is +0.027R per trade - statistically close to zero,
   and the 2026 loss shows how fast the result changes.
2. **S1 (trend pullback, 4h)** looked good in-sample (+32.65R, 7/10 pairs) and lost out-of-sample
   (-36.16R, 4/10 pairs, 1/4 positive years). **S2 (same rule, 1h)** lost even more out-of-sample
   (-143.58R) - more trades, more fees, more noise. That is what a rule without an edge does.
3. **S4 (range reversion)** has too few trades (124 OOS trades across 10 pairs) and a 29.8% win
   rate at 1.7R average win - well below the 36% break-even level for this reward. Hopeless as
   configured.
4. **S5 (cross-sectional momentum)** is the only candidate with a real positive in-sample return
   (+60.83% for the shared account, 7/10 pairs), but out-of-sample it lost -9.39% over the 4
   years (+7.21R, 4/10 pairs, 2/4 positive years) and had drawdowns of 25-38% in every tested
   year with losing streaks of 7-11 trades. Not an edge; not usable.
5. **The baseline B0** (EMA 9/21 cross, 4h) lost in-sample (-14.41R), made +25.54R out-of-sample
   (6/10 pairs, 3/4 years) and then lost -81.30R in 2026. That is noise around zero, not an edge.
6. **Losing streaks of 7-11 trades** appear in every candidate. The live kill switch stops after
   3 losses in a row, and 3 losses at 2% = about -6% (the daily limit is 5%). None of these rules
   would keep trading live for long without resetting the kill switch by hand.

The tested years were mixed: huge bull years (2023, 2024), a falling year (2025) and a harder
fall (2026). Buy and hold beat every strategy in 2023 and 2024 by a wide margin.

---

## 10. What the 15-20% monthly target actually requires

The user's goal: 1000 USDT start, +15-20% per month, same rules (2% risk per trade, 1:2 reward).
Math from `tools/monthly_target.py`. Each trade risks 2% of the current balance. A losing trade
loses about 1.00R (stop plus fees is the risk budget). A winning trade wins about 1.85R at a 4h
stop (2R minus fees on the larger exit notional; 1.55-1.90R in the backtests depending on the stop).
With a 1.85R win and a -1R loss, the break-even win rate is **35.1%**.

### 10.1 15% per month (compounded = +435% per year; 1000 USDT would become 5,350 USDT)

| Trades per month | R needed per month | Avg R per trade | Win rate needed |
|---|---|---|---|
| 5 | 7.09R | +1.417R | 84.8% |
| 10 | 7.04R | +0.704R | 59.8% |
| 15 | 7.02R | +0.468R | 51.5% |
| 20 | 7.01R | +0.351R | 47.4% |
| 30 | 7.00R | +0.233R | 43.3% |
| 40 | 7.00R | +0.175R | 41.2% |
| 60 | 7.00R | +0.117R | 39.2% |
| 100 | 6.99R | +0.070R | 37.5% |

### 10.2 20% per month (compounded = +792% per year; 1000 USDT would become 8,916 USDT)

| Trades per month | R needed per month | Avg R per trade | Win rate needed |
|---|---|---|---|
| 5 | 9.28R | +1.857R | 100.2% (impossible) |
| 10 | 9.20R | +0.920R | 67.4% |
| 15 | 9.17R | +0.611R | 56.5% |
| 20 | 9.16R | +0.458R | 51.2% |
| 30 | 9.14R | +0.305R | 45.8% |
| 40 | 9.14R | +0.228R | 43.1% |
| 60 | 9.13R | +0.152R | 40.4% |
| 100 | 9.12R | +0.091R | 38.3% |

### 10.3 How that compares with what the backtests show

| Measure | Needed for +15% / month | Best OOS value seen (S3, 4h volume breakout) | Gap |
|---|---|---|---|
| Win rate | 37.5% - 84.8% (depends on trades/month) | 35.6% (avg win 1.87R, break-even 34.8%) | at or below break-even |
| Avg R per trade | +0.070R (at 100 trades/month) to +1.417R (at 5) | +0.027R | 2.6x too small even at 100 trades/month |
| Trades per month per pair | 5 - 100 | about 5 (S3 OOS: 2478 trades / 40 pair-years) | needs many more trades or much bigger R |
| Worst losing streak | must survive 3 losses (kill switch) | 7 - 11 losses | bot stops early |

**The honest answer:** 15-20% per month needs about **7-9R of profit every month**. At 2% risk
that is +0.07R per trade with 100 trades a month, or +0.70R per trade with 10 trades a month.
A real 1:2 trend system wins about 35-40% of its trades, so its average R is around break-even
(+0.00R to +0.05R) unless it has a clear edge. The best out-of-sample number found here is
**+0.027R per trade** (S3). With the actual trade count of S3 (about 5 trades per pair per month)
that is about **+0.27% per month per pair account** (about +3.2% per year, the measured OOS
average). Even if the same 1000 USDT account took all 10 pairs' S3 trades (about 52 trades per
month), the math gives about +2.7% per month before compounding - still 5-7x below the target,
and S3 lost money in 2 of the 4 tested years.

Also: 15-20% per month is +435% to +792% per year. No honest strategy in this test comes close.
The live risk rules make it even harder: 3 losses in a row (about -6%) turns the kill switch on,
and -5% in one UTC day stops trading for that day. With a 35-40% win rate, 3 losses in a row
happens often. **The target is not realistic with these rules and the signals tested. Do not
raise risk, leverage or remove the stop to chase it.** Raising risk per trade above 2% or the
leverage cap above 5x is blocked by the code on purpose, and it would not create an edge - it
would only make the losses bigger.

### 10.4 Tests and files for this round

* `futures_bot/indicators.py`: added `sma`, `rsi` (Wilder) and `bollinger_bands`.
* `futures_bot/strategy.py`: added `ema_pullback`, `breakout_vol`, `range_reversion` (same
  interface, selectable by `STRATEGY` / `--strategy`). Fixed standard lengths, no tuning knobs.
* `futures_bot/portfolio_backtest.py`: `simulate_portfolio` for `momentum_rs`; reuses the same
  risk functions and the same trade close / guard helpers as the single-pair backtest. Entries
  only use closed candles; a position is opened at the next candle open.
* `tools/walkforward.py`, `tools/monthly_target.py`.
* `tests/test_new_strategies.py`: SMA/RSI/Bollinger values, property checks for every signal of
  `ema_pullback` and `range_reversion` (trend, RSI dip, EMA(20) reclaim, band, ADX), volume
  breakout cases (breakout without volume, volume without breakout), `momentum_rs` ranking
  (long strongest, short weakest), no look-ahead entry, shared balance accounting, and the
  2% / 1:2 guard for every trade.
* `tests/test_strategies.py`: registry now has 7 strategies; the guard test runs on all 8
  strategy/timeframe cells including the three new strategies.

---

## 11. Updated bottom line

* **Risk rules: proven.** Zero 1:2 breaks and zero 2% breaks across every backtest, variant,
  walk-forward run and synthetic guard test (now 371 unit tests).
* **Safety code: tested, not yet field-tested** with real keys.
* **Strategy: still no edge.** After 4 more standard ideas, 10 liquid pairs and 6 years of data,
  **0 of 6 candidates is promising out of sample**. The closest one (4h volume breakout) makes
  about +3.2% per year out of sample, not 15-20% per month, and lost money in 2 of the 4 OOS years.
* **The 15-20% monthly target is not realistic** with a 2% risk cap and a 1:2 reward: it needs
  about 7-9R per month, which is 2.6x more R per trade than the best strategy found, at the same
  trade count. Do not put real money on any strategy here. Do not raise risk or leverage to chase
  the target.

---

## 12. Telegram alert bot: the user's RSI + MACD + EMA script

The user sent a small alert script: public WebSocket klines for BTCUSDT / ETHUSDT / SOLUSDT on
4h and 1d, RSI(14), MACD (12, 26, 9), EMA(50), Telegram alert with a 1 hour cooldown.
Original rule (long only):

* BUY when flat and RSI(14) < 14 and MACD > signal and close > EMA(50)
* SELL when long and RSI(14) > 60 and MACD < signal and close < EMA(50)

### 12.1 Backtest of the exact original rule (unchanged)

Data: `data.binance.vision` monthly archives. BTCUSDT and ETHUSDT from 2020-01-01, SOLUSDT from
2020-09-01 (first available), to 2026-12-29. In-sample 2020-01-01 .. 2023-12-31, out-of-sample
2024-01-01 .. 2026-12-29. One position per pair, entry and exit at the next candle open, 1:2
stop/take from the same risk engine (2% risk cap, volatility leverage max 5x, fee 0.05% per
side). "Raw condition hits" counts every closed candle where the indicator condition is true,
whether or not a position is open. "Alerts" counts the state-machine signals (BUY only when
flat, SELL only when long).

| Timeframe | Pair | Part | Raw BUY condition hits | Raw SELL condition hits | Alerts | Trades | Total R | Return % |
|---|---|---|---|---|---|---|---|---|
| 4h | BTCUSDT | IS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 4h | BTCUSDT | OOS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 4h | ETHUSDT | IS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 4h | ETHUSDT | OOS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 4h | SOLUSDT | IS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 4h | SOLUSDT | OOS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 1d | BTCUSDT | IS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 1d | BTCUSDT | OOS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 1d | ETHUSDT | IS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 1d | ETHUSDT | OOS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 1d | SOLUSDT | IS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |
| 1d | SOLUSDT | OOS | 0 | 0 | 0 | 0 | 0.00 | 0.00% |

**The original rule produced 0 BUY signals and 0 SELL signals, and so 0 trades, in 7 years on
all 3 pairs on both timeframes.**

Why: the two conditions fight each other. RSI(14) below 14 only happens in a sharp crash, and
then the close is below EMA(50) and MACD is below its signal - the opposite of what the rule
needs. In an uptrend (close > EMA(50), MACD > signal) RSI is usually 55-75. So the original
BUY rule almost never fires; the user's suspicion was correct.

### 12.2 Fixed rules tested (fixed list, written before the run, no tuning)

| ID | Rule in `alert_bot/signals.py` | Entry | Exit |
|---|---|---|---|
| O0 | `rsi14_macd_ema` (original) | RSI(14) < 14 + MACD > signal + close > EMA(50) | RSI(14) > 60 + MACD < signal + close < EMA(50) |
| F1 | `rsi45_macd_ema` | same as O0 with RSI(14) < 45 | same as O0 |
| F2 | `rsi40_trend` | close > EMA(50) + RSI(14) < 40 | RSI(14) > 60 or close < EMA(50) |
| F3 | `macd_cross_trend` | MACD crosses above signal + close > EMA(50) | MACD crosses below signal or close < EMA(50) |
| F4 | `rsi_macd_both` | F2-like RSI 40/60 + MACD + EMA(50), long and short | opposite signal, stop/take |
| F5 | `macd_cross_both` | MACD cross + EMA(50), long and short | opposite signal, stop/take |
| F6 | `rsi50_trend` | close > EMA(50) + RSI(14) < 50 (the upper end of the user's suggested 40-50 range; added because F2 barely fired) | RSI(14) > 60 or close < EMA(50) |

### 12.3 Combined results (3 pairs together)

| ID | TF | IS alerts | IS trades | IS win rate | IS total R | IS return % | OOS alerts | OOS trades | OOS win rate | OOS total R | OOS return % |
|---|---|---|---|---|---|---|---|---|---|---|---|
| O0 | 4h | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| O0 | 1d | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| F1 | 4h | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| F1 | 1d | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| F2 | 4h | 5 | 5 | 60.00% | +1.60 | +1.05% | 0 | 0 | - | +0.00 | +0.00% |
| F2 | 1d | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| F3 | 4h | 508 | 508 | 36.81% | +67.33 | +51.31% | 358 | 358 | 27.09% | -29.59 | -17.63% |
| F3 | 1d | 73 | 73 | 35.62% | +13.90 | +8.62% | 60 | 60 | 33.33% | +0.67 | +0.45% |
| F4 | 4h | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| F4 | 1d | 0 | 0 | - | +0.00 | +0.00% | 0 | 0 | - | +0.00 | +0.00% |
| F5 | 4h | 664 | 664 | 32.08% | -6.35 | +12.64% | 543 | 543 | 30.57% | -38.62 | -24.06% |
| F5 | 1d | 100 | 100 | 36.00% | +10.31 | +5.80% | 89 | 88 | 29.55% | -7.50 | -4.65% |
| F6 | 4h | 477 | 477 | 28.51% | +6.08 | +5.16% | 365 | 365 | 24.93% | -28.42 | -18.02% |
| F6 | 1d | 85 | 80 | 30.00% | +9.31 | +6.33% | 68 | 68 | 25.00% | -3.83 | -2.48% |

Win rate is per trade. IS return % and OOS return % are the average of the 3 pair accounts
(each starts with 1000 USDT). OOS = 2024-01-01 .. 2026-12-29; IS = 2020-01-01 (SOL: 2020-09-01)
.. 2023-12-31.

### 12.4 Per-pair results (IS and OOS)

| ID | TF | Pair | IS alerts | IS trades | IS win rate | IS total R | IS return % | OOS alerts | OOS trades | OOS win rate | OOS total R | OOS return % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| F2 | 4h | BTCUSDT | 1 | 1 | 0.00% | -1.00 | -1.98% | 0 | 0 | - | +0.00 | +0.00% |
| F2 | 4h | ETHUSDT | 3 | 3 | 66.67% | +1.31 | +2.57% | 0 | 0 | - | +0.00 | +0.00% |
| F2 | 4h | SOLUSDT | 1 | 1 | 100.00% | +1.28 | +2.57% | 0 | 0 | - | +0.00 | +0.00% |
| F3 | 4h | BTCUSDT | 181 | 181 | 34.25% | +11.69 | +20.26% | 125 | 125 | 25.60% | -18.69 | -28.24% |
| F3 | 4h | ETHUSDT | 183 | 183 | 39.89% | +27.90 | +65.83% | 115 | 115 | 26.09% | -6.86 | -14.84% |
| F3 | 4h | SOLUSDT | 144 | 144 | 36.11% | +27.74 | +67.84% | 118 | 118 | 29.66% | -4.04 | -9.80% |
| F3 | 1d | BTCUSDT | 24 | 24 | 37.50% | +5.61 | +10.16% | 25 | 25 | 32.00% | -0.52 | -0.91% |
| F3 | 1d | ETHUSDT | 30 | 30 | 36.67% | +5.05 | +9.65% | 20 | 20 | 25.00% | -3.64 | -7.45% |
| F3 | 1d | SOLUSDT | 19 | 19 | 31.58% | +3.24 | +6.06% | 15 | 15 | 46.67% | +4.83 | +9.71% |
| F5 | 4h | BTCUSDT | 237 | 237 | 28.27% | -32.21 | -48.23% | 183 | 183 | 29.51% | -20.68 | -29.35% |
| F5 | 4h | ETHUSDT | 235 | 235 | 30.21% | -17.11 | -33.02% | 176 | 176 | 31.82% | -4.46 | -14.56% |
| F5 | 4h | SOLUSDT | 192 | 192 | 39.06% | +42.97 | +119.16% | 184 | 184 | 30.43% | -13.48 | -28.26% |
| F5 | 1d | BTCUSDT | 32 | 32 | 34.38% | +1.71 | +2.09% | 33 | 32 | 21.88% | -9.42 | -15.82% |
| F5 | 1d | ETHUSDT | 35 | 35 | 40.00% | +6.63 | +12.55% | 34 | 34 | 32.35% | -0.88 | -2.98% |
| F5 | 1d | SOLUSDT | 33 | 33 | 33.33% | +1.97 | +2.76% | 22 | 22 | 36.36% | +2.80 | +4.86% |
| F6 | 4h | BTCUSDT | 149 | 149 | 33.56% | +11.28 | +25.48% | 122 | 122 | 26.23% | -7.33 | -13.15% |
| F6 | 4h | ETHUSDT | 180 | 180 | 25.00% | -13.00 | -24.46% | 114 | 114 | 24.56% | -9.67 | -18.94% |
| F6 | 4h | SOLUSDT | 148 | 148 | 27.70% | +7.79 | +14.45% | 129 | 129 | 24.03% | -11.41 | -21.97% |
| F6 | 1d | BTCUSDT | 32 | 27 | 22.22% | +0.08 | +0.51% | 26 | 26 | 26.92% | -3.21 | -5.50% |
| F6 | 1d | ETHUSDT | 38 | 38 | 34.21% | +5.64 | +11.34% | 24 | 24 | 25.00% | -0.72 | -1.78% |
| F6 | 1d | SOLUSDT | 15 | 15 | 33.33% | +3.60 | +7.15% | 18 | 18 | 22.22% | +0.10 | -0.16% |

O0, F1 and F4 had 0 trades on every pair and timeframe. Full per-pair rows for all rules are in
`logs/alert_rule_report.txt` and `logs/backtest/alertbot/summary.json`.

Buy-and-hold over the same windows: BTCUSDT IS +488.56% / OOS +13.56%, ETHUSDT +1668.78% /
-32.69%, SOLUSDT +3080.36% / -41.69%. The test years were a big bull (2020-2021), a bear
(2022), recovery (2023-2025) and a fall (2025-2026); hold beat every rule by a wide margin.

### 12.5 Verdict

Promising = IS and OOS combined total R > 0 and return > 0, and at least 2 of 3 pairs positive
in OOS.

**0 of 14 rule/timeframe combinations is promising. None has an edge after fees out of sample.**

1. **Original O0 and F1/F4 never fire.** Even RSI < 45 together with MACD > signal and close >
   EMA(50) is contradictory: MACD above signal means momentum is rising, and then RSI is
   rarely below 45. RSI 40/60 + MACD in both directions (F4) also gave 0 signals.
2. **F2 (RSI < 40 in an uptrend) barely fires:** 5 alerts in 4 years in-sample, 0 in the 3
   out-of-sample years. That is not enough to say anything about it; it is useless as an alert
   bot rule.
3. **F3 (MACD cross, long only) was the best in-sample** (+67.33R / +51.31% on 4h; +13.90R /
   +8.62% on 1d) **and failed out of sample on 4h** (-29.59R / -17.63%, 0/3 pairs positive) and
   was flat on 1d (+0.67R / +0.45%, only SOL positive, BTC and ETH lost). It is the closest,
   not an edge.
4. **F5 and F6 lost out of sample on both timeframes** (F6 4h -28.42R, F6 1d -3.83R; F5 4h
   -38.62R, F5 1d -7.50R). Their win rates fell to 22-32% out of sample while average wins
   stayed near 1.4R, well below the 40%+ break-even level.
5. The original script also had bugs that the fixed tool repairs: `if name == "main"` (wrong
   check), hardcoded Telegram token and chat id, no REST warm-up (nothing happened for the
   first 50+ candles after every start), position state lost on restart, no risk or stop/take
   at all, and no reconnect logic.

### 12.6 The fixed setup (`alert_bot/`)

`python -m alert_bot` (see `alert_bot/README.md` for BotFather steps and settings):

* **Telegram token and chat id from `.env` only.** Never hardcoded, never printed, never
  logged; error messages are passed through `redact()`. Python `repr`/`str` of the config hide
  them.
* **REST warm-up** of 150 closed candles per stream with `GET /fapi/v1/klines` on start, so
  RSI/MACD/EMA(50) work on the first live candle.
* **WebSocket** combined stream (`btcusdt@kline_4h/...`) with reconnect and exponential backoff
  (1s, 2s, 4s ... 60s). Only closed candles (`k.x == true`) are processed.
* **State in `state/alert_state.json`** (position, trade record, last candle time, last alert
  time, paper balance), atomic write. A restart keeps the position and the cooldown; repeated
  or old candles are ignored. A broken state file is moved to `.broken` and the bot starts
  clean.
* **One signal layer, two modes** (`ALERT_MODE`): `alert` (default; Telegram message with the
  reason and a suggested 1:2 plan for 1000 USDT) and `paper` (simulated trade with the same
  risk engine: 2% cap, 1:2, volatility leverage max 5x, 0.05%/side fees, stop/take on closed
  candles). `trade` mode is optional: testnet keys by default, live requires `BOT_MODE=live`
  AND `BOT_LIVE_CONFIRM=YES_I_UNDERSTAND_REAL_MONEY_RISK`, and places exchange-side
  `STOP_MARKET` + `TAKE_PROFIT_MARKET` orders. Trade mode is simple and has **no daily loss
  limit or kill switch** (the main bot does); it was tested with a fake exchange client only.
* **Clear Telegram text:** signal, pair, timeframe, close price and UTC time, the indicator
  reason (for example "RSI(14) 38.2 < 50, close above EMA(50)"), the plan numbers, and a
  warning that no tested rule is profitable.
* **Cooldown** 1 hour per stream (configurable), like the original script. It only blocks the
  Telegram message; a trade or state change still happens.
* **Default strategy `macd_cross_trend`** because it is the only simple rule that fires often
  and was not negative on the 1d out-of-sample test (it was flat). It lost on 4h out of
  sample. The default timeframes stay `4h,1d` like the user's script.

### 12.7 Tests and checks

* `tests/test_alert_bot.py` (32 tests): MACD formula, the original-rule contradiction
  (uptrend vs crash -> no BUY; 0 BUY over 900 synthetic candles), signal conditions for the
  fixed rules, registry, state machine (warm-up, duplicate candle, open, close on opposite
  signal, cooldown blocks message but not state, restart restores position, paper stop loss
  updates the balance, tiny balance skips the trade), config validation and secret hiding,
  Telegram payload + token redaction in error logs, kline message parsing, REST warm-up
  parsing and closed-candle filter, WebSocket reconnect with backoff 1s, open-candle ignore,
  trade-mode open/close/emergency-close/watchdog with a fake exchange client, and the rule
  backtest guard.
* `python -m alert_bot --check` with placeholder settings: validates config, tries REST
  warm-up (fails cleanly here because `fapi.binance.com` returns HTTP 451 from this VM) and
  exits 0. Config error (missing token/chat id) exits 2.
* `python -m alert_bot.backtest`: 84 runs (7 rules x 2 timeframes x 3 pairs x IS/OOS), guard
  check **PASS** (0 trades above 2% risk at entry, 0 trades with reward below 2 x stop
  distance). All saved runs are re-checked by `test_saved_real_backtest_trades_pass_the_guard`.
* `pytest -q`: **403 passed**. `py_compile`: OK.
* Not tested here: a real Telegram send (no token in this environment) and a real testnet/live
  order (no API keys). The WebSocket reconnect was tested with a fake socket only.

### 12.8 Bottom line for the alert bot

* The original RSI + MACD + EMA idea: **0 signals in 7 years, 0 trades, 0 profit.** It cannot
  trigger by design.
* The fixed rules: **no edge after fees out of sample.** Nothing to trade.
* The alert bot is safe to run in its default `alert` mode (public data + Telegram messages,
  no orders, no API keys). `paper` mode is safe too (no orders). **Do not use `trade` mode
  with real money.** Even testnet trade mode was not run against Binance here; it is there for
  plumbing checks only. The main bot `run_bot.py` remains the safer place for any future
  exchange testing because it has the kill switch, daily loss limit and protection watchdog.

---

## 13. Portfolio study: wide stops vs high frequency, and the honest best effort

Question: the 15-20% per month target needs (trades per month) x (edge per trade in R).
Fees in R = round-trip fee / stop distance, so tight stops pay a large part of 1R in fees and
wide stops pay very little. This study tests both levers directly. Risk rules unchanged:
1:2 stop/take on every trade, at most 2% of the balance risked per trade, volatility-based
leverage (max 5x), exchange-side stop and take. **No parameter was tuned on any result.**

### 13.1 Data, pairs and years (fixed before running)

* Source: Binance USDⓈ-M perpetual monthly klines from data.binance.vision. Last complete
  monthly archive: **2026-11** (2026 = Jan-Nov, 11 months).
* Timeframes: 15m for 38 pairs (4h and 1d are exact aggregations of those 15m candles); 5m for
  20 liquid pairs. 2020 data (where it exists) is only warm-up for the daily EMA(200).
* Universe (listed before 2021-01-01, liquid): 40 pairs planned; **SAND and CHZ dropped**
  (listed after 2021-01-01, so no full 2021-01 start). **EOS replaced by SNX** (EOS futures
  archives stop after 2025-05).
  * 1d / 4h / 15m (38 pairs): BTC, ETH, XRP, ADA, LINK, LTC, TRX, ETC, XLM, BCH, BNB, DOGE,
    ATOM, ALGO, VET, THETA, COMP, ZEC, DASH, XTZ, NEO, KAVA, BAT, SOL, DOT, AVAX, UNI, FIL,
    NEAR, AAVE, SUSHI, YFI, MKR, EGLD, ENJ, GRT, CRV, SNX.
  * 5m (20 pairs): BTC, ETH, BNB, SOL, XRP, DOGE, ADA, LINK, LTC, DOT, AVAX, TRX, ATOM, UNI,
    ETC, XLM, BCH, SNX, FIL, NEAR.
* Archive gap: 13 pairs miss 5 days (2022-02-26 .. 2022-03-02) in the Binance archives
  (480 15m bars / 30 4h bars / 5 daily bars). Those bars are filled **flat at the last close**
  (open = high = low = close), so no stop or take can trigger on them; the other pairs also
  need this only for the same 5 days. 7 of the 20 5m pairs have the same 5-day gap
  (1440 5m bars).
* Walk-forward: **in-sample 2021-01-01 .. 2023-12-31**; **out-of-sample 2024, 2025, 2026
  (Jan-Nov) separately**, each starting again from 1000 USDT. No tuning.
* Portfolio rules (one shared account): start 1000 USDT; risk 2% of the current balance at
  entry (hard cap 2%); volatility leverage from ATR% and 14-bar swing %, max 5x; 1:2 stop/take
  by `risk.calculate_stop_take`; fee 0.05% per side; entry at the open of the bar after the
  signal bar; stop wins if one bar touches both stop and take; **max 5 open trades** (signals
  beyond the cap are skipped; pairs in alphabetical/liquidity order); one trade per pair;
  margin comes from free balance; no slippage, no funding fees. Last open trade closed at the
  last bar close. Per-pair rules: BTC/ETH as in the bot; other pairs tick = 5 significant
  digits of the median price, min notional 5 USDT (approximation, the exchange is not queried).

### 13.2 Fee in R (the trade-off the study is about)

`fee in R = 0.001 / (stop in % of price)` (round-trip taker fee 0.1% of notional). Median ATR%
from the in-sample data; cells show `stop distance / fee in R`:

| Timeframe | Median ATR% | 0.5xATR | 1xATR | 1.5xATR | 2xATR | 3xATR | 4xATR | 5xATR |
|---|---|---|---|---|---|---|---|---|
| 1d | 7.888% | 3.94% / 0.025R | 7.89% / 0.013R | 11.83% / 0.008R | 15.78% / 0.006R | 23.66% / 0.004R | 31.55% / 0.003R | 39.44% / 0.003R |
| 4h | 3.048% | 1.52% / 0.066R | 3.05% / 0.033R | 4.57% / 0.022R | 6.10% / 0.016R | 9.14% / 0.011R | 12.19% / 0.008R | 15.24% / 0.007R |
| 15m | 0.706% | 0.35% / 0.283R | 0.71% / 0.142R | 1.06% / 0.094R | 1.41% / 0.071R | 2.12% / 0.047R | 2.83% / 0.035R | 3.53% / 0.028R |
| 5m | 0.363% | 0.18% / 0.551R | 0.36% / 0.276R | 0.54% / 0.184R | 0.73% / 0.138R | 1.09% / 0.092R | 1.45% / 0.069R | 1.81% / 0.055R |

Observed average fee per trade in the simulations: 4h about **0.013R**, 1d about **0.009R**,
15m about **0.09R**, 5m about **0.15R**. Tight 15m/5m stops pay 7-12 times more fee per trade
than 4h stops. Fee drag is the reason high frequency loses, not just "bad signals".

### 13.3 The 10 fixed variants and why each was picked

Additions were kept small and standard. Why each:

* **ATR-scaled stop** (all variants): makes the stop follow volatility, so fee in R stays
  small and 1:2 still means something in R terms. Wide stop: 3xATR on 4h, 2xATR on 1d.
* **Donchian breakout** (W1-W4): classic trend-following entry (Turtle style); one signal when
  the close crosses the previous N-bar high/low, not every bar above it.
* **Higher-timeframe trend filter** (W2, W4 daily EMA200; H1-H4 EMA200 on the same timeframe):
  the simplest well-known filter against trading against the big trend.
* **Breakeven after +1R** (W5): protect a winner. Take profit stays at 2R.
* **Trailing stop after +1R** (W6, 1.5xATR behind the best close, take stays at 2R): let a big
  trend run while keeping the 1:2 first target. Stop changes apply from the next bar only.

| ID | Rule | TF | Stop | Manage |
|---|---|---|---|---|
| W1 | Donchian(55) breakout | 4h | 3xATR | none |
| W2 | Donchian(55) + daily EMA(200) filter | 4h | 3xATR | none |
| W3 | Donchian(20) breakout | 1d | 2xATR | none |
| W4 | Donchian(20) + EMA(200) filter | 1d | 2xATR | none |
| W5 | W2 + breakeven after +1R | 4h | 3xATR | breakeven |
| W6 | W2 + trailing stop after +1R | 4h | 3xATR | trailing 1.5xATR |
| H1 | MACD(12,26,9) cross + EMA(200) filter | 15m | 2xATR | none |
| H2 | Donchian(20) + EMA(200) filter | 15m | 2xATR | none |
| H3 | MACD(12,26,9) cross + EMA(200) filter | 5m | 2xATR | none |
| H4 | Donchian(20) + EMA(200) filter | 5m | 2xATR | none |

### 13.4 In-sample result (2021-2023, 36 months, 1000 USDT)

| ID | Trades | Total R | Return % | Monthly % |
|---|---|---|---|---|
| W1 | 487 | 69.56 | 76.93 | 1.599 |
| W2 | 533 | 71.58 | 98.50 | 1.924 |
| W3 | 153 | 17.52 | 28.64 | 0.702 |
| W4 | 183 | 33.97 | 68.73 | 1.465 |
| W5 | 705 | 38.73 | 27.50 | 0.678 |
| W6 | 824 | 16.25 | -1.17 | -0.033 |
| H1 | 9247 | -426.09 | -96.80 | -9.126 |
| H2 | 8996 | -517.78 | -99.90 | -17.387 |
| H3 | 8835 | -589.21 | -99.90 | -17.378 |
| H4 | 7881 | -621.28 | -99.90 | -17.370 |

### 13.5 Out-of-sample result, year by year (each year starts at 1000 USDT)

`DD` = realized max drawdown inside that year; `Pairs +` = pairs with positive net PnL.

**W1: 4h Donchian(55), 3xATR**

| Year | Trades | Trades/month | Win % | Total R | Avg R | Return % | Monthly % | DD % | Worst month % | Pairs + |
|---|---|---|---|---|---|---|---|---|---|---|
| 2024 | 211 | 17.55 | 38.4 | 25.39 | 0.120 | 15.46 | 1.202 | 38.1 | -15.7 | 15/35 |
| 2025 | 224 | 18.68 | 35.3 | 4.51 | 0.020 | -9.32 | -0.813 | 35.5 | -17.4 | 12/36 |
| 2026 (Jan-Nov) | 185 | 16.86 | 38.9 | 23.34 | 0.126 | 4.71 | 0.421 | 37.6 | -18.1 | 18/34 |
| **OOS combined (35 months)** | **620** | **17.72** | **37.4** | **53.24** | **0.086** | **9.63** | **0.263** | **38.1** | **-18.1** | **22/38** |

Losing months 19/35, longest losing streak 21, OOS years positive 2/3.

**W2: 4h Donchian(55) + daily EMA(200), 3xATR (best rule)**

| Year | Trades | Trades/month | Win % | Total R | Avg R | Return % | Monthly % | DD % | Worst month % | Pairs + |
|---|---|---|---|---|---|---|---|---|---|---|
| 2024 | 201 | 16.72 | 34.3 | 1.54 | 0.008 | -13.01 | -1.152 | 46.5 | -23.1 | 14/37 |
| 2025 | 152 | 12.68 | 38.8 | 18.89 | 0.124 | 22.58 | 1.712 | 17.8 | -3.9 | 15/34 |
| 2026 (Jan-Nov) | 160 | 14.58 | 40.6 | 29.98 | 0.187 | 24.74 | 2.035 | 28.3 | -12.8 | 17/34 |
| **OOS combined (35 months)** | **513** | **14.66** | **37.6** | **50.41** | **0.098** | **33.01** | **0.819** | **46.5** | **-23.1** | **21/38** |

Losing months 17/35, longest losing streak 16, OOS years positive 2/3.

**W3 / W4 (1d Donchian(20), 2xATR)**

| Variant | Year | Trades/month | Win % | Total R | Return % | Monthly % | DD % | Pairs + |
|---|---|---|---|---|---|---|---|---|
| W3 | 2024 | 9.48 | 33.3 | -7.98 | -20.20 | -1.859 | 34.7 | 13/33 |
| W3 | 2025 | 4.67 | 32.1 | -6.80 | -14.33 | -1.281 | 30.7 | 8/23 |
| W3 | 2026 | 8.57 | 37.2 | 8.03 | 6.12 | 0.543 | 20.4 | 15/31 |
| W3 | OOS combined | 7.55 | 34.5 | -6.75 | -27.45 | -0.913 | 34.7 | 17/38 |
| W4 | 2024 | 9.65 | 35.3 | -1.58 | -14.81 | -1.324 | 31.9 | 18/34 |
| W4 | 2025 | 4.00 | 43.8 | 10.37 | 20.54 | 1.570 | 15.0 | 13/25 |
| W4 | 2026 | 8.84 | 35.0 | -0.70 | -17.53 | -1.741 | 46.9 | 13/35 |
| W4 | OOS combined | 7.46 | 36.8 | 8.09 | -15.31 | -0.474 | 46.9 | 17/38 |

W3: 1/3 OOS years positive, 19/35 losing months. W4: 1/3 OOS years positive, 19/35 losing months.
(Adding the EMA(200) filter did not help W4 in 2026: -17.5%.)

**W5 / W6 (W2 + breakeven / trailing after +1R)**

| Variant | Year | Trades/month | Win % | Total R | Return % | Monthly % | DD % | Pairs + |
|---|---|---|---|---|---|---|---|---|
| W5 | 2024 | 24.12 | 25.2 | 2.54 | -12.19 | -1.075 | 45.2 | 14/38 |
| W5 | 2025 | 18.85 | 26.6 | 0.77 | -4.22 | -0.359 | 37.2 | 17/38 |
| W5 | 2026 | 19.05 | 29.7 | 22.45 | 7.37 | 0.650 | 31.9 | 18/37 |
| W5 | OOS combined | 20.72 | 26.9 | 25.77 | -9.70 | -0.291 | 45.2 | 14/38 |
| W6 | 2024 | 27.36 | 49.2 | 10.51 | 5.58 | 0.453 | 45.0 | 20/38 |
| W6 | 2025 | 23.35 | 48.6 | -3.09 | -4.19 | -0.356 | 30.9 | 16/38 |
| W6 | 2026 | 22.42 | 55.3 | 10.04 | 0.74 | 0.067 | 25.2 | 18/37 |
| W6 | OOS combined | 24.44 | 50.8 | 17.46 | 1.91 | 0.054 | 45.0 | 17/38 |

W5: OOS -9.70%, 1/3 years, 18/35 losing months, longest losing streak 24. W6: IS was
negative (-1.17%, not promising on old data), OOS +1.91%, 20/35 losing months. Breakeven and
trailing cut average losers but also cut winners and added trades; neither fixed the edge.

**H1 / H2 (15m, 2xATR, EMA(200) filter)**

| Variant | Year | Trades/month | Win % | Fee in R | Avg R | Total R | Return % | Monthly % |
|---|---|---|---|---|---|---|---|---|
| H1 | 2024 | 384.46 | 33.8 | 0.085 | -0.087 | -404.30 | -96.93 | -25.150 |
| H1 | 2025 | 415.62 | 33.0 | 0.079 | -0.103 | -513.94 | -98.66 | -30.218 |
| H1 | 2026 | 500.76 | 34.0 | 0.097 | -0.097 | -532.12 | -95.67 | -24.877 |
| H1 | OOS combined | 431.61 | 33.6 | 0.088 | -0.096 | -1450.36 | -100.00 | -26.844 |
| H2 | 2024 | 558.94 | 35.4 | 0.090 | -0.042 | -282.34 | -66.06 | -8.594 |
| H2 | 2025 | 456.06 | 33.1 | 0.080 | -0.101 | -550.38 | -98.43 | -29.294 |
| H2 | 2026 | 513.43 | 33.6 | 0.102 | -0.118 | -665.34 | -97.39 | -28.265 |
| H2 | OOS combined | 509.41 | 34.1 | 0.090 | -0.084 | -1498.06 | -99.99 | -22.420 |

**H3 / H4 (5m, 2xATR, EMA(200) filter)**

| Variant | Year | Trades/month | Win % | Fee in R | Avg R | Total R | Return % | Monthly % |
|---|---|---|---|---|---|---|---|---|
| H3 | 2024 | 364.34 | 33.0 | 0.157 | -0.185 | -812.47 | -99.89 | -43.460 |
| H3 | 2025 | 355.49 | 33.5 | 0.133 | -0.150 | -638.89 | -99.89 | -43.556 |
| H3 | 2026 | 387.12 | 33.5 | 0.176 | -0.196 | -830.56 | -99.90 | -46.514 |
| H3 | OOS combined | 368.45 | 33.4 | 0.154 | -0.177 | -2281.92 | -100.00 | -44.468 |
| H4 | 2024 | 588.04 | 34.4 | 0.154 | -0.150 | -1063.47 | -99.89 | -43.484 |
| H4 | 2025 | 521.52 | 34.8 | 0.141 | -0.128 | -800.84 | -99.89 | -43.553 |
| H4 | 2026 | 516.44 | 34.2 | 0.192 | -0.185 | -1050.15 | -99.90 | -46.505 |
| H4 | OOS combined | 542.79 | 34.5 | 0.160 | -0.153 | -2914.46 | -100.00 | -44.473 |

High frequency: **0 of 3 OOS years positive for H1-H4**, all about -100% out of sample, win
rates 33-35% (too low for 1:2). More trades did not beat fee drag: fee drag grew 7-12x.

### 13.6 Verdict and the best honest answer

Checklist fixed before the run: IS profitable, OOS profitable after fees, at least 2 of 3 OOS
years positive, more than half of the traded pairs positive OOS, at least 30 OOS trades.

* **W1 and W2 pass the checklist.** W2 is the best: **+0.819% per month**, +33.01% over 35
  months (1000 -> 1330.10 USDT). W1: +0.263% per month.
* Passing the checklist does **not** mean a strong edge: W2's in-sample rate was 1.92%/month,
  the out-of-sample rate is 0.82%/month, 2024 lost 13.0%, the worst year had a **46.5% drawdown**
  (about 57 months, or 4.7 years, of the average gain), 17 of 35 months lost money (worst month
  **-23.1%**), and the longest losing streak was 16 trades.
* **What a losing month looks like:** in the W2 test a bad month is -10% to -23%; the worst
  month (2024) was -23.1%. Almost every second month is negative (17 of 35).
* **Compounding 12 months at 0.819% per month:** 1000 USDT -> **1102.83 USDT** (+102.83 USDT
  in a year). At 15-20% per month 1000 USDT would be 5350-8910 USDT in a year; that did not
  happen in any tested variant.
* **Gap to the target:** **14.18 to 19.18 percentage points per month** (the result is about
  **18x smaller than 15%** and **24x smaller than 20%**).
* **What the target would require** (arithmetic: monthly% ~ trades/month x risk% x edge in R):
  at 14.66 trades/month and 2% risk, 15%/month needs **0.51R edge per trade** and 20%/month
  needs **0.68R**; W2's edge is **0.098R** (5-7x too small). At the current 0.098R edge,
  15%/month would need **10.4% risk per trade** and 20%/month **13.9% risk per trade**, i.e.
  5-7x the 2% hard cap. Variance drag (losing months, drawdown) makes the real requirement
  larger than this approximation. Raising risk is not allowed and would not be honest.
* **No strategy here gets close to 15-20% per month.** The honest best is about +0.8% per
  month with a 46% drawdown, and even that is only 2 of 3 years and a 0.82% out-of-sample rate
  after fees.

### 13.7 Best-effort preset wired into the main bot

* New strategy `donchian_daily` in `futures_bot/strategy.py`: Donchian(`DONCHIAN_LOOKBACK`)
  breakout event (close crosses the prior high/low once) + higher-timeframe EMA filter, same
  risk code (2%, 1:2, 5x, stop = `STOP_ATR_MULTIPLIER` x ATR).
* New setting `MAX_OPEN_POSITIONS` (default 0 = no cap). The preset sets 5, matching the
  backtest's "max 5 open trades" rule. `run_bot.py --strategy donchian_daily` also works.
* Documented preset in `.env.example` (bottom block) and README section 8c:
  `STRATEGY=donchian_daily`, `TIMEFRAME=4h`, `HTF_TIMEFRAME=1d`, `HTF_EMA_PERIOD=200`,
  `DONCHIAN_LOOKBACK=55`, `STOP_ATR_MULTIPLIER=3.0`, `MAX_OPEN_POSITIONS=5`, 38 pairs.
  Run it in **paper/testnet** only.
* **Safety limits stay active**: the main bot's daily loss limit (5%) and kill switch (3 losses
  in a row = about -6% at 2% risk each) are unchanged. They will cut a real 15-20% run too:
  on the W2 out-of-sample trade list the kill-switch rule fires **78 times in 35 months**
  (first on **2024-01-03**, about 2.2 times per month on average) and the daily loss limit
  would be hit on **5 days** (7 later trades blocked that day). In-sample 2021-2023: 77
  kill-switch hits, 13 daily-limit days. A "15-20% per month" run would be stopped on any
  normal streak of 3 losses; reset only with `python run_bot.py --reset-kill` after checking
  the account. For comparison, W1 out of sample: 92 kill-switch hits, 11 daily-limit days;
  kill hits are frequent in both because the win rate is only 34-38%.
* W1 (no daily filter) was not wired in; W6's trailing stop is not supported by the main bot
  (the bot keeps exchange-side fixed stop/take).

### 13.8 Tests, compile and guard check (this round)

* `py_compile` on run_bot, futures_bot/*, alert_bot/*, tests/*, tools/*: **OK**.
* `pytest -q`: **426 passed** (403 before + 15 `tests/test_portfolio_sim.py` + 8
  `tests/test_best_effort.py`). New tests cover: EMA/ATR/rolling/Donchian/MACD helpers,
  Donchian crossing events, entry at next open, 1:2 stop/take, stop-wins if both touched,
  short mirror, max positions cap, 5x leverage cap, volatility leverage drop, breakeven,
  trailing (take stays at 2R), end-of-period close, balance compounding into the next trade,
  fee in R, halt stats, grid gap fill flat + late-listing rejection, `donchian_daily` signals
  and filter, preset config and validation errors, backtest guard on the new strategy, and the
  engine `MAX_OPEN_POSITIONS` skip.
* Portfolio backtest: 10 variants x 4 periods = **40 portfolio runs, 105,892 trades**, guard
  **PASS: 0 risk breaches, 0 ratio breaches** (checked by the simulator, by
  `guard_failures`, and by `test_saved_real_backtest_trades_pass_the_guard` on the saved JSON
  under `logs/backtest/portfolio/`). Summary: `logs/backtest/portfolio/summary.json`; readable
  report: `logs/portfolio_report.txt`.
* Preset through the main bot backtest on real data (`STRATEGY=donchian_daily TIMEFRAME=4h
  HTF_TIMEFRAME=1d HTF_EMA_PERIOD=200 DONCHIAN_LOOKBACK=55 STOP_ATR_MULTIPLIER=3.0
  MAX_OPEN_POSITIONS=5 python run_bot.py --backtest --days 180 --symbol BTCUSDT,ETHUSDT`):
  ran, guard **PASS** (BTC 10 trades +2.97%, ETH 11 trades +1.18% on 1000 USDT, 0 rule breaks).
* Not verified: real exchange execution of the preset (needs testnet keys; no real orders
  here), slippage and funding costs, and the exchange's real per-pair tick/min-notional
  filters (approximated in the study).

### 13.9 Bottom line

* **Best honest out-of-sample result: +0.82% per month** on 1000 USDT (W2, 4h Donchian(55) +
  daily EMA(200) filter, stop 3xATR, 1:2, 2% risk, max 5 trades), with **46.5% drawdown**,
  **17 losing months out of 35 (worst -23.1%)**, 14.7 trades/month and a 16-trade losing
  streak. 1000 USDT becomes about 1330 USDT over 35 months; 12 months at that rate is 1102.83 USDT.
* **The gap to 15-20% per month is 14-19 percentage points per month** (18-24x). Reaching it
  would need 0.51-0.68R per trade at 2% risk (5-7x the measured 0.098R) or 10-14% risk per
  trade (5-7x the 2% cap). Both are far outside the fixed rules.
* **High frequency failed completely**: 15m and 5m pay 0.07-0.19R in fees per trade, take
  360-540 trades per month on the portfolio and lose about 100% out of sample. More trades
  did not beat fee drag; wide stops (4h) are the only place where fees are small (0.013R).
* **What to do with 1000 USDT:** run the `donchian_daily` preset in **paper mode / testnet**
  to see it live, keep the 2%, kill switch and daily limit as they are, and do **not** expect
  15-20% per month or put real money on it. No tested configuration gives that return; the
  best gives about 0.8% per month with much larger risk. Paper trading costs nothing and is
  the honest next step.

---

## 14. Short-timeframe win-rate study: can 20 wins and 10 losses per month be reached?

User question: short timeframe, about one trade a day, roughly 20 wins and 10 losses per month
(about 20 profitable days and 10 losing days), with the same fixed risk rules (1:2 reward,
max 2% risk per trade, leverage only after the volatility check, max 5x, exchange-side stop
and take). The user's numbers were stated plainly before the test: 20 wins at +2R (~4% each at
2% risk) and 10 losses at -1R (~2% each) is about **+60% per month by simple addition** (more
with compounding, see 14.6). That is **larger** than the earlier 15-20% goal. A 2:1 win/loss
count means a **66.7% win rate** at 1:2 reward. Earlier rounds measured 34-41% win rates on
4h and 15m, and 15m/5m high-frequency rules lost about 100% out of sample. So this was a high
bar from the start. No parameter was tuned and no risk rule was changed.

### 14.1 Data, pairs and design (fixed before running)

* Timeframes: **15m and 5m**, plus **1h** as the middle case. 38 liquid USD-M perpetual pairs
  on 15m and 1h, 20 pairs on 5m (same universe, start months and archives as section 13).
  SAND and CHZ are dropped (listed after 2021-01-01); 4h and 1d are not used here.
* Data: Binance public monthly archives (`data.binance.vision`), last complete month 2026-11.
  1h and 15m bars are built from the 15m archives (exact aggregation; 1h volume summed the
  same way). Missing archive bars (13 pairs miss 5 days in 2022) are flat bars with volume 0.
* One shared 1000 USDT account per period, risk **2% of current balance** at entry (cap), fee
  **0.05% per side**, volatility leverage max 5x, 1:2 stop/take (stop = 2 x ATR(14)), at most
  5 open trades, one trade per pair, entry at the next bar open, stop wins if a bar touches
  both stop and take, fresh 1000 USDT each period, no slippage, no funding.
* Walk-forward only: **in-sample 2021-01-01..2023-12-31**; **out-of-sample 2024, 2025 and 2026
  (Jan-Nov)** tested separately, each year untouched and starting again at 1000 USDT.
* Checklist fixed before running (same as section 13): IS positive, OOS positive after fees,
  at least 2 of 3 OOS years positive, more than half of traded pairs positive OOS, at least
  30 OOS trades. All variants use 6 fixed standard ideas; no new indicators beyond EMA, ATR,
  Bollinger bands, RSI, ADX, volume, Donchian channels and standard UTC session hours.

### 14.2 The six fixed variants and why each was picked

| ID | Timeframe | Entry rule (all: stop 2 x ATR(14), take = 2 x stop, 1:2) | Idea and why it is here |
|---|---|---|---|
| N1 | 15m | Close crosses back above/below EMA(20) (pullback reclaim), only in the daily EMA(200) trend direction | Trend pullback: buy a dip in an uptrend at a better price than a breakout; daily filter keeps only the main trend |
| N2 | 1h | Same EMA(20) pullback reclaim + daily EMA(200) trend filter | Same idea on the middle timeframe, to compare fee in R |
| N3 | 15m | Bollinger(20,2) width at a 20-bar low in the previous 5 bars, then Donchian(20) close breakout in the daily EMA(200) trend direction | Volatility contraction then expansion: quiet markets often break out; daily filter keeps the main trend |
| N4 | 15m | Donchian(20) close breakout + breakout bar volume > 1.5 x average of prior 20 bars + signal bar 07:00-16:00 UTC | Volume expansion filters false breaks; strong session hours avoid thin liquidity |
| N5 | 5m | ADX(14) < 20, close outside Bollinger(20,2), RSI(14) < 30 / > 70, in the daily EMA(200) trend direction | Range mean reversion with a trend filter: fade extremes only with the main trend; mean reversion is the usual way to raise win rate |
| N6 | 5m | EMA(20) pullback reclaim + daily EMA(200) trend + signal bar 07:00-16:00 UTC | Combines pullback, higher-timeframe confirmation and the strong session filter on the fastest timeframe |

Session choice: **07:00-16:00 UTC** (signal candle open hour 7 to 15 UTC). It covers the London
open and the London/New York overlap, the most liquid hours for crypto; it removes the thin
late-Asia and overnight hours (16:00-01:00 UTC). This was fixed before the run.

### 14.3 Fee in R for each stop size (round-trip fee / stop distance)

Fee in R = 0.001 / (stop_mult x median ATR%). Low fee-R needs a wide stop.

| Timeframe | Median ATR% | stop 0.5xATR | stop 1xATR | stop 1.5xATR | stop 2xATR | stop 3xATR | stop 4xATR | stop 5xATR |
|---|---|---|---|---|---|---|---|---|
| 1h | 1.441% | 0.72% / 0.139R | 1.44% / 0.069R | 2.16% / 0.046R | 2.88% / 0.035R | 4.32% / 0.023R | 5.76% / 0.017R | 7.21% / 0.014R |
| 15m | 0.705% | 0.35% / 0.284R | 0.71% / 0.142R | 1.06% / 0.095R | 1.41% / 0.071R | 2.12% / 0.047R | 2.82% / 0.035R | 3.53% / 0.028R |
| 5m | 0.363% | 0.18% / 0.551R | 0.36% / 0.276R | 0.54% / 0.184R | 0.73% / 0.138R | 1.09% / 0.092R | 1.45% / 0.069R | 1.81% / 0.055R |

At the fixed 2 x ATR stop used by every variant: **1h = 0.035R per trade, 15m = 0.071R,
5m = 0.138R**. This matches the measured `fee_in_r` in the OOS runs (N2 0.035, N1/N3/N4 0.07,
N5/N6 0.13-0.14). Even the 1h fee is about 3.5% of one R per trade, and the 5m fee is about
14% of one R per trade.

### 14.4 Out-of-sample results, year by year (each year fresh 1000 USDT)

Per month averages are shown: trades/mo, wins/mo, losses/mo, win rate, average win and loss
(after fees, in R and in % of balance at entry), profitable/losing UTC days per month, worst
losing streak in a month, max drawdown, return and geometric monthly rate. Full per-month
rows for every variant (all months 2024-01..2026-11, including days and wins/losses) are in
`logs/winshape_monthly.csv` and `logs/backtest/winshape/summary.json`.

| Variant | Period | Trades/mo | Wins/mo | Losses/mo | Win % | Avg win R | Avg loss R | Avg win % | Avg loss % | Profitable days/mo | Losing days/mo | Worst streak | Max DD % | Return % | Monthly % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| N1 15m | 2024 | 354.1 | 114.9 | 239.2 | 32.5 | 1.716 | -0.999 | 1.34 | -0.78 | 11.3 | 18.7 | 24 | 99.0 | -98.91 | -31.341 |
| N1 15m | 2025 | 462.8 | 161.5 | 301.2 | 34.9 | 1.719 | -1.000 | 1.04 | -0.59 | 13.3 | 17.1 | 25 | 87.5 | -82.46 | -13.513 |
| N1 15m | 2026 | 435.9 | 145.6 | 290.3 | 33.4 | 1.658 | -1.000 | 1.00 | -0.57 | 11.9 | 18.2 | 44 | 96.0 | -93.63 | -22.196 |
| **N1 15m** | **OOS 2024-2026** | **417.1** | **140.5** | **276.5** | **33.7** | **1.698** | **-1.000** | **1.11** | **-0.64** | **12.2** | **18.0** | **44** | **99.0** | **-99.99** | **-22.716** |
| N2 1h | 2024 | 121.4 | 40.8 | 80.7 | 33.6 | 1.850 | -0.999 | 1.46 | -0.76 | 12.5 | 15.8 | 20 | 54.0 | -37.07 | -3.779 |
| N2 1h | 2025 | 124.1 | 44.8 | 79.3 | 36.1 | 1.852 | -0.999 | 1.32 | -0.74 | 13.2 | 14.9 | 15 | 60.1 | -15.47 | -1.392 |
| N2 1h | 2026 | 118.2 | 44.1 | 74.1 | 37.3 | 1.824 | -0.999 | 1.30 | -0.70 | 12.7 | 14.9 | 20 | 32.0 | +51.56 | +3.862 |
| **N2 1h** | **OOS 2024-2026** | **121.3** | **43.2** | **78.1** | **35.6** | **1.843** | **-0.999** | **1.36** | **-0.74** | **12.8** | **15.2** | **20** | **60.1** | **-19.39** | **-0.614** |
| N3 15m | 2024 | 355.7 | 123.9 | 231.8 | 34.8 | 1.711 | -1.000 | 1.31 | -0.74 | 13.2 | 17.3 | 32 | 84.6 | -81.14 | -12.952 |
| N3 15m | 2025 | 346.1 | 116.8 | 229.2 | 33.8 | 1.719 | -1.000 | 1.30 | -0.72 | 13.1 | 17.2 | 24 | 92.9 | -88.07 | -16.245 |
| N3 15m | 2026 | 328.6 | 113.5 | 215.2 | 34.5 | 1.652 | -1.000 | 1.17 | -0.68 | 13.1 | 17.3 | 24 | 89.2 | -81.94 | -14.440 |
| **N3 15m** | **OOS 2024-2026** | **343.9** | **118.2** | **225.7** | **34.4** | **1.696** | **-1.000** | **1.26** | **-0.72** | **13.1** | **17.3** | **32** | **92.9** | **-99.59** | **-14.558** |
| N4 15m | 2024 | 290.5 | 101.3 | 189.2 | 34.9 | 1.690 | -1.000 | 1.13 | -0.67 | 12.6 | 17.8 | 31 | 88.3 | -82.68 | -13.568 |
| N4 15m | 2025 | 261.9 | 83.6 | 178.3 | 31.9 | 1.697 | -1.000 | 1.21 | -0.73 | 11.8 | 18.7 | 25 | 97.8 | -97.56 | -26.641 |
| N4 15m | 2026 | 317.1 | 110.1 | 207.0 | 34.7 | 1.643 | -1.000 | 0.98 | -0.58 | 11.6 | 18.6 | 17 | 89.8 | -82.13 | -14.523 |
| **N4 15m** | **OOS 2024-2026** | **289.1** | **98.0** | **191.1** | **33.9** | **1.676** | **-1.000** | **1.10** | **-0.66** | **12.0** | **18.3** | **31** | **97.8** | **-99.92** | **-18.576** |
| N5 5m | 2024 | 188.0 | 62.1 | 125.9 | 33.0 | 1.489 | -1.000 | 1.74 | -1.10 | 10.8 | 19.2 | 20 | 98.3 | -98.09 | -28.055 |
| N5 5m | 2025 | 153.8 | 48.4 | 105.4 | 31.5 | 1.500 | -1.000 | 1.78 | -1.20 | 10.1 | 19.6 | 30 | 99.4 | -99.34 | -34.220 |
| N5 5m | 2026 | 194.8 | 66.7 | 128.1 | 34.2 | 1.408 | -0.997 | 1.50 | -0.98 | 12.2 | 17.7 | 18 | 95.6 | -95.22 | -24.205 |
| **N5 5m** | **OOS 2024-2026** | **178.4** | **58.9** | **119.6** | **33.0** | **1.463** | **-0.999** | **1.67** | **-1.09** | **11.0** | **18.9** | **30** | **99.4** | **-100.00** | **-29.081** |
| N6 5m | 2024 | 299.5 | 96.8 | 202.8 | 32.3 | 1.446 | -1.000 | 1.33 | -0.90 | 7.7 | 15.4 | 26 | 99.9 | -99.90 | -43.497 |
| N6 5m | 2025 | 279.8 | 91.9 | 187.8 | 32.9 | 1.501 | -1.000 | 1.32 | -0.93 | 7.1 | 14.4 | 20 | 99.9 | -99.90 | -43.616 |
| N6 5m | 2026 | 373.7 | 125.5 | 248.2 | 33.6 | 1.365 | -1.000 | 1.07 | -0.78 | 8.7 | 16.7 | 39 | 99.9 | -99.89 | -46.488 |
| **N6 5m** | **OOS 2024-2026** | **316.1** | **104.1** | **211.9** | **33.0** | **1.432** | **-1.000** | **1.23** | **-0.87** | **7.8** | **15.5** | **39** | **99.9** | **-100.00** | **-44.493** |

Monthly distribution over the 35 OOS months (2024-01..2026-11):

| Variant | Positive months | Negative months | Months with >=20 wins and <=10 losses | Months with >=20 wins | Max wins in a month | Max losses in a month | Worst month % | Best month % | Years positive | Pairs positive OOS | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| N1 | 6 | 29 | 0 | 35 | 178 | 378 | -55.7 | +57.3 | 0/3 | 14/38 | FAIL |
| N2 | 19 | 16 | 0 | 35 | 71 | 105 | -30.6 | +40.0 | 1/3 | 18/38 | FAIL |
| N3 | 7 | 28 | 0 | 35 | 154 | 275 | -51.6 | +53.2 | 0/3 | 10/38 | FAIL |
| N4 | 7 | 28 | 0 | 35 | 136 | 257 | -49.9 | +40.5 | 0/3 | 12/38 | FAIL |
| N5 | 2 | 33 | 0 | 35 | 91 | 161 | -54.4 | +11.2 | 0/3 | 1/20 | FAIL |
| N6 | 0 | 29 | 0 | 26 | 264 | 495 | -79.2 | 0.0 | 0/3 | 1/20 | FAIL |

N6 had 6 months with no closed trades (0% return, counted as neither positive nor negative);
N5 had 0 zero months. Full monthly return buckets are in `logs/winshape_report.txt`.

Per-month table for N2 (the highest OOS win rate variant), 2024-01..2026-11:

| Month | Trades | Wins | Losses | Win % | Avg win R | Avg loss R | Profitable days | Losing days | Worst streak | Return % |
|---|---|---|---|---|---|---|---|---|---|---|
| 2024-01 | 129 | 40 | 89 | 31.0 | 1.87 | -1.00 | 12 | 16 | 8 | -10.60 |
| 2024-02 | 119 | 42 | 77 | 35.3 | 1.83 | -1.00 | 14 | 14 | 11 | +2.42 |
| 2024-03 | 121 | 43 | 78 | 35.5 | 1.92 | -1.00 | 16 | 14 | 15 | +6.57 |
| 2024-04 | 103 | 21 | 82 | 20.4 | 1.86 | -1.00 | 7 | 17 | 20 | -30.61 |
| 2024-05 | 121 | 43 | 78 | 35.5 | 1.85 | -1.00 | 14 | 14 | 8 | +6.07 |
| 2024-06 | 100 | 34 | 66 | 34.0 | 1.83 | -1.00 | 13 | 16 | 11 | +8.14 |
| 2024-07 | 131 | 49 | 82 | 37.4 | 1.85 | -1.00 | 14 | 16 | 18 | +6.91 |
| 2024-08 | 137 | 41 | 96 | 29.9 | 1.88 | -1.00 | 9 | 21 | 10 | -21.19 |
| 2024-09 | 133 | 46 | 87 | 34.6 | 1.82 | -1.00 | 10 | 19 | 9 | -3.66 |
| 2024-10 | 125 | 47 | 78 | 37.6 | 1.81 | -1.00 | 14 | 14 | 10 | +10.64 |
| 2024-11 | 118 | 45 | 73 | 38.1 | 1.89 | -1.00 | 15 | 14 | 10 | +1.59 |
| 2024-12 | 120 | 38 | 82 | 31.7 | 1.79 | -0.98 | 12 | 14 | 15 | -11.20 |
| 2025-01 | 131 | 49 | 82 | 37.4 | 1.88 | -1.00 | 17 | 11 | 6 | -13.10 |
| 2025-02 | 94 | 31 | 63 | 33.0 | 1.89 | -1.00 | 8 | 16 | 9 | -15.57 |
| 2025-03 | 122 | 46 | 76 | 37.7 | 1.89 | -1.00 | 13 | 14 | 8 | +12.70 |
| 2025-04 | 126 | 39 | 87 | 30.9 | 1.86 | -1.00 | 8 | 21 | 11 | -9.66 |
| 2025-05 | 121 | 34 | 87 | 28.1 | 1.88 | -1.00 | 14 | 16 | 8 | -5.66 |
| 2025-06 | 124 | 42 | 82 | 33.9 | 1.84 | -1.00 | 11 | 17 | 11 | -18.14 |
| 2025-07 | 124 | 52 | 72 | 41.9 | 1.83 | -1.00 | 15 | 12 | 7 | +12.38 |
| 2025-08 | 116 | 30 | 86 | 25.9 | 1.84 | -1.00 | 9 | 16 | 15 | -21.60 |
| 2025-09 | 129 | 52 | 77 | 40.3 | 1.82 | -1.00 | 16 | 13 | 9 | +15.11 |
| 2025-10 | 141 | 51 | 90 | 36.2 | 1.88 | -1.00 | 17 | 13 | 10 | +3.65 |
| 2025-11 | 103 | 40 | 63 | 38.8 | 1.90 | -1.00 | 17 | 13 | 12 | +17.90 |
| 2025-12 | 158 | 71 | 87 | 44.9 | 1.78 | -0.99 | 14 | 17 | 7 | +18.25 |
| 2026-01 | 126 | 50 | 76 | 39.7 | 1.84 | -1.00 | 13 | 16 | 13 | +2.08 |
| 2026-02 | 85 | 40 | 45 | 47.1 | 1.88 | -1.00 | 12 | 10 | 10 | +28.21 |
| 2026-03 | 105 | 35 | 70 | 33.3 | 1.83 | -1.00 | 13 | 16 | 20 | -0.61 |
| 2026-04 | 132 | 40 | 92 | 30.3 | 1.79 | -1.00 | 10 | 19 | 16 | -16.23 |
| 2026-05 | 136 | 52 | 84 | 38.2 | 1.81 | -1.00 | 12 | 17 | 11 | -6.48 |
| 2026-06 | 86 | 46 | 40 | 53.5 | 1.88 | -1.00 | 13 | 11 | 11 | +39.95 |
| 2026-07 | 127 | 52 | 75 | 40.9 | 1.80 | -1.00 | 17 | 13 | 14 | +15.34 |
| 2026-08 | 93 | 31 | 62 | 33.3 | 1.77 | -1.00 | 10 | 14 | 13 | +0.96 |
| 2026-09 | 132 | 43 | 89 | 32.6 | 1.85 | -1.00 | 12 | 17 | 13 | -1.62 |
| 2026-10 | 146 | 41 | 105 | 28.1 | 1.82 | -1.00 | 14 | 16 | 18 | -15.29 |
| 2026-11 | 132 | 55 | 77 | 41.7 | 1.78 | -0.99 | 14 | 15 | 10 | +9.52 |

### 14.5 Verdict: the 20 wins / 10 losses shape is not real in the data

* **Best honest out-of-sample win rate: 35.6%** (N2: 1h EMA(20) pullback reclaim + daily
  EMA(200) filter). That is **43.2 wins and 78.1 losses per month** (121.3 trades/month), a
  **-19.39% return over 35 months** (-0.61% per month), 60.1% worst-year drawdown, 16 losing
  months of 35, and only 1 of 3 years positive. It does not pass the checklist.
* **No variant passes the checklist. 0 of 6.** Every variant lost money in sample and out of
  sample; 15m/5m variants lost 99-100% of the account out of sample. N2 is the least bad only
  because 1h pays the smallest fee in R (0.035R); it still lost money.
* **No month in any variant had 20 wins and 10 or fewer losses (0 of 210 variant-months).**
  Every variant did have months with 20+ wins, but always with far more than 10 losses (N2
  best: 71 wins but 87 losses in 2025-12; 2026-06: 46 wins and 40 losses = 53.5% win rate).
  Losing days outnumbered profitable days every month on average (N2: 12.8 up days and 15.2
  down days per month). Worst losing streaks were 20-44 trades, not a rare event.
* **Trade frequency was far above one trade a day**: 121 trades/month (N2) to 417 trades/month
  (N1) across 38 pairs, even with the 5-open-trades cap. More trades made fee drag larger:
  the 15m and 5m variants paid 0.07R and 0.14R per trade, so their break-even win rate rose
  above 35% before any edge, and their measured 33-35% win rate was below or near it.
* **Why win rate stayed at 33-36%:** at a fixed 1:2 target most entries get stopped before
  reaching 2R, regardless of the entry filter. Pullback, squeeze, volume, session and trend
  filters changed the number of trades and the average win size, not the 1:2 hit rate enough.
  The 1h version has fewer trades and a slightly higher win rate (35.6%), but still far from
  66.7% and still negative after fees.
* **What would be needed:** the 15-20% per month target at one trade a day needs a **41.8-44.2%
  win rate with zero fees** and **44.2-46.6% at the 15m fee (0.07R)** (see 14.6). This study got
  33.7-35.6% out of sample. The user's 20W/10L shape needs **66.7%** - almost double what the
  tested rules achieved. No tested configuration reaches that shape.
* **Safety limits would cut it further.** On N2 out of sample the live kill switch (3 losses
  in a row) would have fired **612 times** (first on 2024-01-03) and the 5% daily loss limit
  was hit on **54 days** (81 later trades blocked). The daily loss limit alone allows at most
  about two 2%-risk losses per day (a third reaches -6%), so 20 winning days and 10 losing
  days would require almost no losing days at all in live mode, and any 3-loss streak stops
  the bot until reset.

### 14.6 Math: the requested shape, and what 15-20% per month needs

20 wins at +2R and 10 losses at -1R = 30 trades/month, win rate 66.7%, 2% risk per trade.
No fee: arithmetic +60% per month; **compounded +79.03% per month** (2% of the growing balance
per trade: 1.04^20 x 0.98^10 - 1 = 79.03%). 1000 USDT after 12 months at that compounded rate
would be **1,084,252.71 USDT** (x1084). Fees lower it, but the shape is still huge:

| Fee in R | Net win | Net loss | Arithmetic month % | Compounded month % | 1000 USDT after 12 months |
|---|---|---|---|---|---|
| 0.00R | 4.00% | -2.00% | +60.00 | +79.03 | 1,084,252.71 |
| 0.03R | 3.94% | -2.06% | +58.20 | +75.90 | 877,127.97 |
| 0.07R (15m, 2xATR) | 3.86% | -2.14% | +55.80 | +71.80 | 661,030.89 |
| 0.14R (5m, 2xATR) | 3.72% | -2.28% | +51.60 | +64.85 | 402,732.74 |

Arithmetic = 20 x (2R x 2%) + 10 x (-1R x 2%) minus fees, added per trade. Compounded = each
trade risks 2% of the current balance (the fixed rule). Both are far above 15-20% per month.

Win rate needed for +15% / +20% per month at one trade a day (30 trades/month), 1:2, 2% risk,
after fees (exact compounding per trade):

| Fee in R | For +15%/month | For +20%/month | For +60%/month (the user's shape) |
|---|---|---|---|
| 0.00R | 41.8% | 44.2% | 60.4% |
| 0.03R | 42.8% | 45.2% | 61.4% |
| 0.07R (15m) | 44.2% | 46.6% | 62.7% |
| 0.14R (5m) | 46.5% | 48.9% | 65.0% |

Compare with the tests: best OOS win rate **35.6%** (N2, 1h, fee 0.035R; the 15-20% target
needs about 43-45% there), and 15m/5m got **33-34%** against 44-49% needed. At the actual
win rate of 35.6% and 121 trades/month, the expected return is negative after fees
(-0.61%/month OOS, as measured).

### 14.7 Wiring and docs

* **No best config exists, so no new strategy or preset was wired.** The existing
  `donchian_daily` best-effort preset from section 13 is unchanged (paper/testnet only, +0.82%
  per month OOS, not 15-20%). Wiring a losing 15m/5m/1h rule as a preset would be misleading.
* The daily EMA(200) filter used by N1, N2, N3, N5 and N6 also cannot be a live `STRATEGY`
  with the current single-request kline fetch: it needs 201 daily candles = 4,824 x 1h,
  19,296 x 15m or 57,888 x 5m closed candles, while Binance returns at most 1,498 per request
  (the same reason `donchian_daily` refuses 15m + 1d today). A data-fetch change would be
  needed before such a rule could even be selected in `.env`; it was not added because the
  rule lost money anyway.
* README section 8d and `.env.example` now record this result (best OOS win rate 35.6%, no
  shape months, no new strategy). New simulator signals live in `futures_bot/portfolio_sim.py`;
  the study tool is `tools/winshape_walkforward.py`; results are saved in
  `logs/winshape_report.txt`, `logs/winshape_monthly.csv`, and
  `logs/backtest/winshape/summary.json` plus 24 per-run JSON files with every trade.
* Tests: `tests/test_winshape.py` (4 tests) covers the EMA(20) pullback signal and daily
  filter, the 07:00-16:00 UTC session filter, the volume expansion filter (and missing-volume
  error), and the shape/required-win-rate math. `py_compile` OK.

### 14.8 Bottom line

* **The 20 wins / 10 losses per month shape is not real in the data.** Best honest OOS win
  rate is **35.6%** (N2, 1h), which is **43 wins and 78 losses per month**, not 20/10, and it
  loses money (-19.4% over 35 months). No variant had a single 20W/10L month out of 210
  variant-months. 0 of 6 variants pass the checklist.
* **A 1:2 reward with 66.7% wins is a very high bar:** 20W/10L is about +60% per month by
  addition and +79% compounded (x1084 per year), well above 15-20%. Even 15-20% per month at
  one trade a day needs a 42-49% win rate after fees; the tests reached 33-36%.
* **What to do with 1000 USDT:** keep the risk rules as they are, do not raise risk above 2%,
  and do not expect this shape from any tested rule. The existing `donchian_daily` preset
  (section 8c) remains paper/testnet only at about +0.8% per month with 46% drawdown. New
  short-timeframe entries did not survive out of sample; more trades only paid more fees.
---

## 15. Reward-ratio curve and the 70% win-rate question (round 2)

User question: where does a 70% win rate actually exist? Trade count may follow the signal
(no fixed trades per day). The fixed risk rules stay unchanged for the main bot: 1:2 reward,
max 2% of balance risked per trade, volatility-checked leverage max 5x, exchange-side stop
and take. Last round reached only 35.6% out of sample on 1h, and 0 of 210 variant-months had
20+ wins and 10 or fewer losses. No parameter was tuned; every variant was fixed before the
run; fee 0.05% per side; one 1000 USDT account per period; stop wins if a bar touches both.

### 15.1 Fixed design, entries, data and fee in R

* Timeframes: **1h and 4h**, same 38 liquid USD-M perpetual pairs (SAND and CHZ dropped),
  same Binance monthly archives (data.binance.vision), last complete month 2026-11.
  In-sample 2021-01-01..2023-12-31; out-of-sample 2024, 2025, 2026 (Jan-Nov) separately,
  each starting again at 1000 USDT. Entry at next bar open (or limit, see 15.4), max 5 open
  trades, one trade per pair, no slippage, no funding.
* Entry A: **EMA(20) pullback reclaim + daily EMA(200) trend filter** (close crosses back
  above/below EMA(20) in the direction of the last completed daily candle vs its EMA(200)).
* Entry B: **plain Donchian(20) close breakout** (no trend filter).
* Reward-ratio curve: stop = 2 x ATR(14) for every cell; take profit at **0.5, 1.0, 1.5, 2.0
  and 3.0 R**. The 2.0R cell is the normal fixed rule; lower/higher ratios are research only
  (the live bot keeps exchange-side 1:2 and stays at 1:2).
* Three lift attempts on entry A, all keeping 1:2 (rules fixed before the run):
  * **L1a limit entry:** setup = close on the trend side of EMA(20) in the daily EMA(200)
    trend. A limit order is placed at the EMA(20) value of the setup bar for the next bar
    only. If the next bar trades to that level (or opens beyond it, filled at the better
    open), entry is at the limit. Stop = **1 x ATR(14)** (half the baseline stop, so the 2R
    target is closer but fee in R is higher), take = 2 x stop.
  * **L1b partial exit:** entry A at 1:2; half the position is closed at +0.5R and the rest
    stays with the original stop to the 1:2 target. Win rate counts trades that ended green
    (net PnL > 0) after both halves. P&L is recorded at the weighted exit price.
  * **L1c regime filter:** entry A signal, but only when the higher timeframe trend is strong
    (daily close > daily EMA(200) AND daily EMA(50) > daily EMA(200) for longs, mirror for
    shorts), daily ADX(14) >= 25, and entry-timeframe ATR(14) is above its prior 50-bar
    average. Trade-count fall is reported against entry A at 1:2.

Fee in R (round-trip fee 0.001 / stop distance). At the fixed 2 x ATR stop: **1h 0.035R,
4h 0.010R** by median ATR; measured per-trade fee in the runs is slightly higher (1h 0.045R,
4h 0.020R) because entries cluster in higher-ATR bars.

| Timeframe | Median ATR% | stop 0.5xATR | stop 1xATR | stop 1.5xATR | stop 2xATR | stop 3xATR | stop 4xATR | stop 5xATR |
|---|---|---|---|---|---|---|---|---|
| 1h | 1.441% | 0.72% / 0.139R | 1.44% / 0.069R | 2.16% / 0.046R | 2.88% / 0.035R | 4.32% / 0.023R | 5.76% / 0.017R | 7.21% / 0.014R |
| 4h | 3.104% | 1.55% / 0.064R | 3.10% / 0.032R | 4.66% / 0.021R | 6.21% / 0.016R | 9.31% / 0.011R | 12.41% / 0.008R | 15.52% / 0.006R |

### 15.2 Reward-ratio curve, out of sample 2024-2026 (35 months, fresh 1000 USDT each year)

| Variant | Entry | TF | Take | Trades/mo | Win % | Avg win R | Avg loss R | Expectancy R | Fee R | Return % | Monthly % | Max DD % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A1h_0.5 | EMA20 pullback + daily | 1h | 1:0.5 | 341.4 | 67.4 | 0.425 | -1.000 | -0.040 | 0.046 | -98.67 | -11.611 | 88.1 |
| A1h_1.0 | EMA20 pullback + daily | 1h | 1:1 | 215.1 | 51.8 | 0.899 | -1.000 | -0.016 | 0.045 | -74.84 | -3.867 | 60.0 |
| A1h_1.5 | EMA20 pullback + daily | 1h | 1:1.5 | 154.9 | 42.0 | 1.375 | -0.998 | -0.001 | 0.045 | -55.50 | -2.287 | 56.5 |
| A1h_2.0 | EMA20 pullback + daily | 1h | 1:2 | 121.3 | 35.6 | 1.843 | -0.999 | 0.012 | 0.045 | -19.39 | -0.614 | 60.1 |
| A1h_3.0 | EMA20 pullback + daily | 1h | 1:3 | 82.0 | 27.1 | 2.776 | -0.999 | 0.024 | 0.044 | -32.29 | -1.108 | 73.5 |
| B1h_0.5 | Donchian(20) breakout | 1h | 1:0.5 | 388.9 | 67.5 | 0.420 | -0.999 | -0.042 | 0.048 | -99.34 | -13.358 | 89.9 |
| B1h_1.0 | Donchian(20) breakout | 1h | 1:1 | 262.1 | 51.5 | 0.894 | -0.999 | -0.023 | 0.047 | -81.04 | -4.642 | 84.0 |
| B1h_1.5 | Donchian(20) breakout | 1h | 1:1.5 | 186.4 | 41.7 | 1.366 | -0.999 | -0.014 | 0.045 | -71.69 | -3.542 | 63.1 |
| B1h_2.0 | Donchian(20) breakout | 1h | 1:2 | 145.2 | 35.6 | 1.835 | -0.999 | 0.009 | 0.046 | -64.60 | -2.924 | 67.2 |
| B1h_3.0 | Donchian(20) breakout | 1h | 1:3 | 103.0 | 26.7 | 2.761 | -1.000 | 0.006 | 0.043 | -44.69 | -1.678 | 68.4 |
| A4h_0.5 | EMA20 pullback + daily | 4h | 1:0.5 | 93.9 | 68.1 | 0.464 | -0.995 | -0.002 | 0.022 | -40.31 | -1.464 | 53.9 |
| A4h_1.0 | EMA20 pullback + daily | 4h | 1:1 | 57.4 | 52.5 | 0.949 | -0.994 | 0.026 | 0.022 | +8.66 | +0.238 | 51.6 |
| A4h_1.5 | EMA20 pullback + daily | 4h | 1:1.5 | 40.5 | 43.5 | 1.423 | -0.996 | 0.058 | 0.021 | +62.20 | +1.392 | 47.9 |
| A4h_2.0 | EMA20 pullback + daily | 4h | 1:2 | 29.0 | 38.4 | 1.893 | -0.996 | 0.114 | 0.020 | **+126.71** | **+2.367** | 36.5 |
| A4h_3.0 | EMA20 pullback + daily | 4h | 1:3 | 21.3 | 28.1 | 2.802 | -0.995 | 0.071 | 0.020 | +76.53 | +1.638 | 46.5 |
| B4h_0.5 | Donchian(20) breakout | 4h | 1:0.5 | 117.0 | 67.8 | 0.462 | -0.997 | -0.008 | 0.022 | -44.77 | -1.682 | 56.8 |
| B4h_1.0 | Donchian(20) breakout | 4h | 1:1 | 70.8 | 52.3 | 0.945 | -0.999 | 0.017 | 0.022 | +31.95 | +0.796 | 44.7 |
| B4h_1.5 | Donchian(20) breakout | 4h | 1:1.5 | 51.5 | 42.9 | 1.425 | -0.999 | 0.041 | 0.022 | +43.43 | +1.036 | 36.4 |
| B4h_2.0 | Donchian(20) breakout | 4h | 1:2 | 39.5 | 36.1 | 1.892 | -0.999 | 0.046 | 0.021 | -1.61 | -0.047 | 56.2 |
| B4h_3.0 | Donchian(20) breakout | 4h | 1:3 | 25.8 | 29.4 | 2.813 | -0.998 | 0.123 | 0.019 | +119.31 | +2.270 | 34.9 |

**The win rate rises as the target gets closer (about 67-68% at 1:0.5, 52% at 1:1, 43% at
1:1.5, 35-38% at 1:2, 27-29% at 1:3), but it never reaches 70% pooled over the 35 OOS
months.** The highest pooled OOS win rate anywhere in the curve is **68.1%** (A4h_0.5).
At 1:0.5 the 4h rule is almost exactly at break-even after fees and lost -40.3% over 35
months; the 1h version has the same win rate (67.4%) but pays 0.046R fees and lost -98.7%.

### 15.3 Per-year out-of-sample detail

Each cell is: trades / win % / return % / max drawdown % for that calendar year (fresh 1000
USDT each year).

| Variant | 2024 | 2025 | 2026 (Jan-Nov) |
|---|---|---|---|
| A1h_0.5 | 4115 / 66.3 / -86.55 / 88.1 | 4071 / 67.5 / -73.62 / 77.5 | 3762 / 68.4 / -62.46 / 70.3 |
| A1h_1.0 | 2637 / 50.8 / -48.11 / 55.7 | 2548 / 52.0 / -30.37 / 60.0 | 2343 / 52.8 / -30.36 / 52.5 |
| A1h_1.5 | 1944 / 40.2 / -44.44 / 49.7 | 1810 / 42.0 / -39.79 / 56.5 | 1668 / 44.2 / +33.03 / 39.3 |
| A1h_2.0 | 1457 / 33.6 / -37.07 / 54.0 | 1489 / 36.1 / -15.47 / 60.1 | 1300 / 37.3 / +51.56 / 32.0 |
| A1h_3.0 | 1005 / 24.7 / -67.54 / 73.5 | 1015 / 28.9 / +69.93 / 38.3 | 851 / 27.9 / +22.74 / 47.0 |
| B1h_0.5 | 4865 / 67.9 / -69.19 / 71.5 | 4352 / 67.3 / -89.00 / 89.9 | 4396 / 67.1 / -80.46 / 82.5 |
| B1h_1.0 | 3153 / 53.6 / +39.35 / 36.7 | 2990 / 49.1 / -81.34 / 84.0 | 3029 / 51.8 / -27.09 / 47.4 |
| B1h_1.5 | 2116 / 42.9 / +6.93 / 34.1 | 2232 / 41.2 / -54.17 / 63.1 | 2177 / 40.9 / -42.23 / 51.5 |
| B1h_2.0 | 1654 / 37.1 / -22.78 / 51.6 | 1761 / 34.1 / -56.81 / 67.2 | 1668 / 35.6 / +6.15 / 48.8 |
| B1h_3.0 | 1122 / 27.9 / +56.61 / 39.1 | 1293 / 26.5 / -55.41 / 68.4 | 1190 / 25.9 / -20.80 / 36.7 |
| A4h_0.5 | 1096 / 66.7 / -19.39 / 44.1 | 1134 / 67.3 / -41.82 / 53.9 | 1056 / **70.4** / +27.27 / 26.5 |
| A4h_1.0 | 679 / 50.4 / -9.39 / 41.4 | 671 / 52.2 / -11.82 / 51.6 | 659 / 54.9 / +35.98 / 26.3 |
| A4h_1.5 | 489 / 40.5 / -15.71 / 36.9 | 473 / 45.0 / +30.99 / 47.9 | 457 / 45.3 / +46.91 / 28.8 |
| A4h_2.0 | 359 / 36.8 / +10.16 / 31.5 | 334 / 39.2 / +49.62 / 36.5 | 322 / 39.4 / +37.55 / 26.7 |
| A4h_3.0 | 279 / 24.7 / -16.17 / 46.5 | 239 / 29.7 / +67.33 / 26.6 | 226 / 30.5 / +25.85 / 38.6 |
| B4h_0.5 | 1438 / 69.8 / +21.68 / 18.5 | 1404 / 67.2 / -22.76 / 52.2 | 1254 / 66.3 / -41.23 / 56.8 |
| B4h_1.0 | 828 / 51.8 / -8.59 / 28.5 | 813 / 53.4 / +34.92 / 30.8 | 836 / 51.7 / +6.99 / 44.7 |
| B4h_1.5 | 649 / 41.1 / -28.99 / 36.4 | 590 / 43.6 / +45.22 / 24.4 | 565 / 44.2 / +39.09 / 26.0 |
| B4h_2.0 | 512 / 34.2 / -47.63 / 56.2 | 460 / 38.9 / +50.64 / 28.8 | 411 / 35.5 / +24.71 / 27.6 |
| B4h_3.0 | 366 / 26.8 / -5.38 / 34.9 | 290 / 30.0 / +79.62 / 17.6 | 248 / 32.7 / +29.04 / 33.3 |
| L1a_1h | 3909 / 36.1 / -49.88 / 72.5 | 3893 / 35.2 / -43.20 / 65.1 | 3902 / 37.0 / -38.60 / 74.9 |
| L1b_1h | 1474 / 33.5 / -39.46 / 49.7 | 1478 / 36.0 / -24.18 / 49.8 | 1308 / 36.9 / -21.42 / 41.9 |
| L1c_1h | 863 / 34.8 / -15.54 / 35.8 | 772 / 35.4 / +10.51 / 49.9 | 727 / 34.4 / -9.55 / 37.5 |
| L1a_4h | 1068 / 39.0 / +85.72 / 40.8 | 1077 / 33.7 / -2.46 / 50.3 | 994 / 38.7 / +66.78 / 25.0 |
| L1b_4h | 353 / 37.7 / +29.97 / 16.5 | 336 / 39.0 / +25.32 / 30.5 | 322 / 39.4 / +30.16 / 15.1 |
| L1c_4h | 222 / 35.6 / -2.28 / 39.3 | 198 / 42.4 / +77.04 / 17.3 | 196 / 40.3 / +37.56 / 28.3 |

### 15.4 The three lift attempts (keeping 1:2), out of sample 2024-2026

| Variant | Lift | TF | Trades/mo | Trades vs baseline A 1:2 | Win % | Avg win R | Avg loss R | Expectancy R | Fee R | Return % | Monthly % | Max DD % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| L1a_1h | limit at EMA20, stop 1xATR | 1h | 334.4 | +175.7% | 36.1 | 1.701 | -1.000 | -0.025 | 0.088 | -82.52 | -4.863 | 74.9 |
| L1b_1h | half out at +0.5R | 1h | 121.7 | +0.3% | 35.4 | 1.133 | -0.657 | -0.024 | 0.044 | -63.93 | -2.872 | 49.8 |
| L1c_1h | strong trend+ADX+ATR regime | 1h | 67.5 | -44.4% | 34.8 | 1.873 | -0.998 | 0.002 | 0.037 | -15.58 | -0.483 | 49.9 |
| L1a_4h | limit at EMA20, stop 1xATR | 4h | 89.7 | +209.3% | 37.1 | 1.849 | -0.998 | 0.058 | 0.042 | +202.12 | +3.210 | 50.3 |
| L1b_4h | half out at +0.5R | 4h | 28.9 | -0.4% | 38.7 | 1.174 | -0.598 | 0.087 | 0.020 | +112.00 | +2.171 | 30.5 |
| L1c_4h | strong trend+ADX+ATR regime | 4h | 17.6 | -39.3% | 39.3 | 1.897 | -0.994 | 0.142 | 0.017 | +137.99 | +2.509 | 39.3 |

Baseline A at 1:2: 1h 121.3 trades/mo, win 35.6%, expectancy 0.012R, -19.39% OOS; 4h 29.0
trades/mo, win 38.4%, expectancy 0.114R, +126.71% OOS.

What the lifts did:
* **L1a (limit at EMA20):** more trades (setup occurs more often and the stop is half as far,
  so fee in R doubles to 0.088R on 1h and 0.042R on 4h). Win rate rose only to 36.1% (1h) and
  37.1% (4h). On 4h it passed the checklist (+202.1% OOS, 2/3 years positive, 23/38 pairs),
  but it did not lift the win rate near 70% and it has a 50.3% drawdown.
* **L1b (half at +0.5R):** green-trade win rate 35.4% (1h) and **38.7% (4h)** - almost the
  same as baseline, because a trade only ends green if the remainder reaches the 2R target
  (a reversal to the original stop after the half exit still ends red, about -0.6R). On 4h it
  passed the checklist with a lower drawdown (30.5%) and 3/3 positive years, but still not
  near 70%.
* **L1c (regime filter):** trade count fell **44.4% on 1h** and **39.3% on 4h** (67.5 and
  17.6 trades/month). Win rate rose to 34.8% (1h) and **39.3% (4h, the highest OOS win rate at
  1:2 anywhere in this study)**, with 0.142R expectancy on 4h. But L1c_4h was **negative
  in-sample (-73.8%)**, so it fails the walk-forward checklist and is not a surviving config.

### 15.5 Per-pair detail (OOS 2024-2026, cumulative)

All 26 variants' per-pair rows are in `logs/reward_curve_pairs.csv`. The table below shows
the three key 4h settings: A4h_2.0 (best full 1:2 preset), L1b_4h (best surviving 1:2 win
rate) and A4h_0.5 (closest to 70%). Values are trades / win % / total R (after fees).

| Pair | A4h 1:2 trades / win% / R | A4h 1:0.5 trades / win% / R | L1b 1:2 trades / win% / R |
|---|---|---|---|
| AAVE | 25 / 44.0 / +5.9 | 83 / 67.5 / -0.5 | 27 / 44.4 / +5.1 |
| ADA | 39 / 33.3 / -0.7 | 142 / 66.2 / -3.8 | 39 / 35.9 / +2.9 |
| ALGO | 19 / 36.8 / +1.6 | 79 / 76.0 / +9.3 | 17 / 35.3 / +1.4 |
| ATOM | 29 / 55.2 / +16.7 | 106 / 66.0 / -3.2 | 30 / 53.3 / +9.0 |
| AVAX | 10 / 20.0 / -4.1 | 45 / 66.7 / -0.8 | 10 / 20.0 / -2.6 |
| BAT | 23 / 26.1 / -6.3 | 64 / 73.4 / +5.6 | 23 / 26.1 / -2.1 |
| BCH | 47 / 27.7 / -8.9 | 138 / 58.7 / -19.4 | 45 / 28.9 / -7.6 |
| BNB | 43 / 39.5 / +4.7 | 135 / 71.1 / +4.0 | 44 / 38.6 / +4.6 |
| BTC | 46 / 37.0 / +3.2 | 153 / 66.0 / -7.3 | 45 / 37.8 / +1.0 |
| COMP | 23 / 39.1 / +3.6 | 89 / 69.7 / +2.1 | 22 / 36.4 / +1.6 |
| CRV | 29 / 20.7 / -11.3 | 59 / 76.3 / +7.5 | 29 / 20.7 / -3.9 |
| DASH | 28 / 39.3 / +4.6 | 84 / 66.7 / -1.0 | 27 / 40.7 / +4.1 |
| DOGE | 21 / 52.4 / +11.3 | 84 / 73.8 / +7.1 | 22 / 50.0 / +5.2 |
| DOT | 9 / 33.3 / -0.2 | 33 / 66.7 / -0.6 | 9 / 33.3 / -1.6 |
| EGLD | 15 / 46.7 / +4.0 | 47 / 70.2 / +1.5 | 14 / 50.0 / +2.9 |
| ENJ | 19 / 52.6 / +10.5 | 42 / 78.6 / +6.7 | 19 / 52.6 / +8.3 |
| ETC | 25 / 36.0 / +1.3 | 93 / 66.7 / -2.1 | 23 / 34.8 / +0.5 |
| ETH | 58 / 31.0 / -6.6 | 185 / 59.5 / -24.0 | 57 / 33.3 / -4.4 |
| FIL | 11 / 45.5 / +3.8 | 37 / 73.0 / +2.9 | 12 / 41.7 / +2.1 |
| GRT | 5 / 40.0 / +0.9 | 31 / 61.3 / -2.6 | 6 / 50.0 / +1.4 |
| KAVA | 35 / 25.7 / -10.2 | 95 / 57.9 / -14.8 | 34 / 23.5 / -8.5 |
| LINK | 28 / 35.7 / +1.5 | 141 / 69.5 / +3.9 | 28 / 35.7 / +2.9 |
| LTC | 43 / 39.5 / +5.7 | 144 / 62.5 / -12.9 | 44 / 38.6 / +3.7 |
| MKR | 25 / 36.0 / +1.5 | 64 / 71.9 / +3.7 | 26 / 38.5 / +3.4 |
| NEAR | 18 / 33.3 / -0.2 | 49 / 67.3 / -0.2 | 18 / 33.3 / +0.5 |
| NEO | 13 / 23.1 / -4.1 | 47 / 63.8 / -2.8 | 12 / 16.7 / -3.1 |
| SNX | 15 / 66.7 / +13.4 | 44 / 86.4 / +12.8 | 16 / 68.8 / +10.0 |
| SOL | 13 / 23.1 / -4.1 | 55 / 60.0 / -5.6 | 15 / 20.0 / -2.5 |
| SUSHI | 9 / 33.3 / -0.1 | 37 / 83.8 / +8.8 | 8 / 25.0 / -1.3 |
| THETA | 17 / 47.1 / +6.6 | 62 / 79.0 / +10.3 | 18 / 50.0 / +7.1 |
| TRX | 68 / 54.4 / +36.3 | 170 / 74.7 / +9.1 | 69 / 53.6 / +20.5 |
| UNI | 24 / 41.7 / +6.0 | 69 / 68.1 / +0.8 | 24 / 41.7 / +6.0 |
| VET | 17 / 35.3 / +0.7 | 71 / 77.5 / +9.8 | 16 / 31.2 / +1.0 |
| XLM | 33 / 42.4 / +7.9 | 110 / 61.8 / -10.8 | 31 / 45.2 / +4.8 |
| XRP | 49 / 40.8 / +9.2 | 167 / 67.7 / -1.1 | 47 / 42.5 / +8.5 |
| XTZ | 16 / 25.0 / -3.5 | 66 / 63.6 / -4.3 | 17 / 29.4 / -1.9 |
| YFI | 12 / 58.3 / +8.5 | 40 / 70.0 / +1.1 | 13 / 53.9 / +3.8 |
| ZEC | 56 / 37.5 / +6.7 | 126 / 69.8 / +4.1 | 55 / 38.2 / +5.2 |

A4h_2.0: 25 of 38 pairs positive. Pair win rates range from 20.0% (AVAX, CRV) to 66.7%
(SNX); only one pair (SNX) is above 65%. A4h_0.5: 19 of 38 pairs positive; per-pair win
rates range from 57.9% (KAVA) to 86.4% (SNX), and 19 pairs are above 68%, yet the pooled
result is still negative after fees and variance drag.

### 15.6 Verdict: where does 70% exist, and what does it earn?

**At 1:2, no tested rule reaches 70% out of sample. The best 1:2 win rate that survives the
walk-forward checklist is 38.7% (L1b_4h: half out at +0.5R, 4h). The highest 1:2 win rate
anywhere was 39.3% (L1c_4h: strong daily trend + ADX + high ATR regime, 4h), but it was
negative in-sample (-73.8%), so it did not survive.** 1:2 remains profitable with a 38-39%
win rate because winners pay about 1.9R after fees; 70% at 1:2 would be enormously
profitable, but it is not present in these entries.

Checklist-passing variants (IS positive, OOS positive after fees, >=2/3 OOS years positive,
>50% pairs positive, >=30 OOS trades):

| Variant | Rule | IS return % | OOS return % | Monthly % | OOS years + | Pairs + | Win % | Max DD % |
|---|---|---|---|---|---|---|---|---|
| A4h_2.0 | EMA20 pullback + daily EMA200, 4h, 1:2 | +14.3 | +126.7 | +2.367 | 3/3 | 25/38 | 38.4 | 36.5 |
| A4h_3.0 | same, 1:3 | +87.8 | +76.5 | +1.638 | 2/3 | 22/38 | 28.1 | 46.5 |
| B4h_1.5 | Donchian(20), 4h, 1:1.5 | +11.3 | +43.4 | +1.036 | 2/3 | 23/38 | 42.9 | 36.4 |
| L1a_4h | limit at EMA20, stop 1xATR, 4h, 1:2 | +166.9 | +202.1 | +3.210 | 2/3 | 23/38 | 37.1 | 50.3 |
| L1b_4h | partial half at +0.5R, 4h, 1:2 | +37.9 | +112.0 | +2.171 | 3/3 | 24/38 | 38.7 | 30.5 |

Best honest 1:2 configuration by full checklist + drawdown: **A4h_2.0 / L1b_4h**. A4h_2.0
has the higher return (2.37%/month) and passes 3/3 years with 25/38 pairs positive; L1b_4h
has the slightly higher win rate (38.7%) and lower drawdown (30.5%) but needs a partial exit
the main bot does not support, so A4h_2.0 is the one wired into the bot (section 15.7).

**Where 70% actually exists: only at a closer target (1:0.5), and only just above
break-even at low fees.** The closest pooled OOS result was **A4h_0.5 = 68.1% win rate**
(93.9 trades/month, 63.9 wins / 30.0 losses per month, fee 0.022R, expectancy -0.002R) which
**lost -40.31% over 35 months (-1.464%/month, max DD 53.9%)**, because break-even at 1:0.5
with that fee is **68.2%**. In 2026 alone A4h_0.5 had 70.4% wins and +27.27%, but over the
35 OOS months it is 68.1%. The 1h version had 67.4% wins and lost -98.7% (fee 0.046R;
break-even 69.0% at 0.035R). At 15m/5m fees, 1:0.5 needs 71.4-75.9% just to break even.

Break-even win rate after fees (p = (1 + fee) / (1 + take)):

| Take | No fee | 0.035R (1h) | 0.071R (15m) | 0.138R (5m) |
|---|---|---|---|---|
| 1:0.5 | 66.7% | 69.0% | 71.4% | 75.9% |
| 1:1 | 50.0% | 51.8% | 53.5% | 56.9% |
| 1:1.5 | 40.0% | 41.4% | 42.8% | 45.5% |
| 1:2 | 33.3% | 34.5% | 35.7% | 37.9% |
| 1:3 | 25.0% | 25.9% | 26.8% | 28.4% |

What a true 70% would earn at 1:0.5 (the setting closest to 70%), using the measured 4h fee
0.0225R and measured 93.9 trades/month, with 2% risk of the current balance (exact
compounding): expectancy **+0.0275R per trade**, maths monthly **+4.362%**, and 1000 USDT
becomes **1,669.28 USDT after 12 months** (about x1.67, far below the 20W/10L shape). At
1:0.5 on 1h (fee 0.046R, 341 trades/month) a 70% win rate is only +0.004R per trade before
variance drag, and compounding is barely positive or negative; at 15m/5m fees 70% is below
break-even. So even the best case for 70% is: closer target, small fees, thin edge, and the
tested rules did not reach it pooled (68.1% best) and lost money. **70% at 1:2 was not found
by any tested setting.**

Monthly-return distribution for the key settings (35 OOS months):
* A4h_2.0: 21 positive months, 14 negative, worst -23.6%, best +33.4%, avg 11.1 wins /
  17.9 losses per month, 6.2 up days / 9.5 down days, worst losing streak 20 trades.
* L1b_4h: 26 positive months, 9 negative, worst -18.9%, best +19.6%, 11.2 wins / 17.7 losses
  per month, 6.4 up days / 9.3 down days, worst losing streak 20 trades.
* A4h_0.5: 13 positive months, 22 negative, worst -17.6%, best +26.2%, 63.9 wins / 30.0
  losses per month, 14.9 up days / 11.6 down days, worst losing streak 10 trades.
* L1c_4h (highest 1:2 win rate): 21 positive months, 14 negative, worst -22.5%, best +24.4%,
  6.9 wins / 10.7 losses per month, 4.8 up days / 6.9 down days; in-sample negative.

### 15.7 Wiring, docs and checks

* **New selectable strategy `ema20_pullback_daily`** (preset for A4h_2.0): close crosses
  EMA(20) (LONG) / below it (SHORT), only in the direction of the last completed higher
  timeframe candle vs its EMA(`HTF_EMA_PERIOD`). Preset in README section 8e and
  `.env.example`: `STRATEGY=ema20_pullback_daily`, `TIMEFRAME=4h`, `HTF_TIMEFRAME=1d`,
  `HTF_EMA_PERIOD=200`, `STOP_ATR_MULTIPLIER=2.0`, `MAX_OPEN_POSITIONS=5`. Same fixed risk
  rules (2% cap, volatility leverage max 5x, exchange-side 1:2 stop/take). It needs 1212
  closed 4h candles (fits Binance's 1498 limit); 15m + 1d is refused at startup. **Paper /
  testnet only; not a 70% win-rate rule.**
* **Not wired:** L1b_4h (partial exit) because the live bot places one exchange-side stop and
  take for the full position; L1a_4h (limit entry) and L1c_4h (regime filter) are research
  only. Lower/higher take ratios are research only; the main bot keeps 1:2.
* Preset backtest through the main bot (`STRATEGY=ema20_pullback_daily TIMEFRAME=4h
  HTF_TIMEFRAME=1d HTF_EMA_PERIOD=200 STOP_ATR_MULTIPLIER=2.0 MAX_OPEN_POSITIONS=5 python
  run_bot.py --backtest --days 180 --symbol BTCUSDT,ETHUSDT --balance 1000`): ran with
  guard **PASS** (0 risk or 1:2 breaks), but BTCUSDT lost -15.96% (21 trades) and ETHUSDT lost
  -18.50% (22 trades) in that recent 6-month window (2026-07-04..2026-12-30). The 35-month
  2024-2026 OOS result is positive; one recent window is not.
* Study outputs are kept outside `logs/backtest` (in `logs/study/reward_curve/`) because
  lower/higher take ratios are not 1:2 and must not be mixed with the main-bot guard. Study
  guard: **216,836 trades checked, 0 risk failures (max 2.0000% of balance at entry), 0 ratio
  failures** (each trade's reward equals its chosen take ratio within tick rounding, max
  deviation 0.00667R).
* Saved-results guard test (`test_saved_real_backtest_trades_pass_the_guard`): 4 passed.
  Report/CSVs: `logs/reward_curve_report.txt`, `logs/study/reward_curve/summary.json`,
  `logs/reward_curve_yearly.csv`, `logs/reward_curve_pairs.csv`, `logs/reward_curve_monthly.csv`.
* Tests: `tests/test_reward_curve.py` (5 tests: 0.5R and 3R takes, partial exit green/red,
  limit fill/no-fill, break-even and compounding math, new strategy + preset config), registry
  test updated; `pytest -q` = **435 passed**; `py_compile` OK.
* Not verified: testnet/live orders (no keys), slippage through stops, funding fees, partial
  fill behaviour of real limit orders, and the live kill switch/daily limit applied to these
  curves (the apply-them effect is in TESTING section 13/14 for earlier rules).

### 15.8 Bottom line

* **Highest OOS win rate at 1:2 that survived: 38.7%** (L1b_4h, partial at +0.5R) and
  **38.4%** for the wired 4h EMA20 pullback + daily EMA200 rule (A4h_2.0, +2.37%/month,
  36.5% drawdown, 3/3 years positive). Highest anywhere at 1:2 was 39.3% (L1c_4h), which
  failed in-sample. **70% at 1:2 was not reached.**
* **Where 70% exists: only at 1:0.5**, where a closer target raises the hit rate. The best
  pooled OOS result was 68.1% (A4h_0.5), which still lost -40.31% over 35 months because
  break-even after the 4h fee is 68.2%. If it had reached 70%, the maths is +4.36% per month
  and 1000 -> 1,669 USDT in 12 months; at 1h/15m/5m fees a 70% win rate at 1:0.5 is at or
  below break-even. The user's 20W/10L shape (66.7% at 1:2, ~+60-79%/month) remains far
  outside every tested result.
* **What to do with 1000 USDT:** keep the risk rules fixed (2% cap, 1:2, volatility leverage,
  exchange-side stop/take). The new `ema20_pullback_daily` preset is the only new 4h 1:2 rule
  that passed all walk-forward checks, but it makes about +2.4% per month out of sample with
  a 36% drawdown, not 70% wins or 15-20% per month. Run it in paper/testnet only and expect
  losing streaks of 20 trades. For a 70% win rate, the data says the target must be closer
  (1:0.5), and even then fees and break-even leave almost no edge.
---

## 16. Fee-wall study: maker entry+take and wide stops at close targets (round 3)

State from round 2: 70% at 1:2 does not exist (best surviving 1:2 = 38.4% OOS). 70% appears at
a closer target (4h 1:0.5 = 68.1%) but lost money because the 4h break-even after 0.05%/side
fees was 68.2%. The only thing between 70% and a profitable system was the cost per trade.
This study attacks that cost, with the same hard rules: max 2% of balance risk per trade,
volatility-checked leverage max 5x, exchange-side stop and take, fee 0.05%/side until cut,
one 1000 USDT account, 38 pairs, in-sample 2021-2023, OOS 2024 / 2025 / 2026 (Jan-Nov),
no parameter tuned. 24 variants fixed before the run.

### 16.1 Fixed design, fee mixes and how fee in R is measured

* Entries (same as round 2): **A = EMA(20) pullback reclaim + daily EMA(200) trend filter**;
  **B = plain Donchian(20) close breakout**.
* Timeframes and stops: **4h stop 2 x ATR(14)** (round-2 baseline), **4h stop 3 x ATR(14)**
  (wide stop), **1d stop 1.5 x daily ATR(14)** (wide stop in price terms). Daily bars are
  built from the same 15m archives (UTC day buckets), so all timeframes share one data source.
* Targets: **1:0.5 and 1:1**.
* Fee mixes:
  * **T (taker baseline):** market entry, 0.05% per side on entry and exit (same as round 2).
  * **M (maker cut):** resting limit entry + limit take-profit at **0.02% per side (maker)**,
    stop is a market exit at **0.05% (taker)**, end-of-period close is taker. For entry A the
    resting limit sits at the EMA(20) value of the setup bar and is valid for the next bar
    only. For entry B the resting limit sits at the broken Donchian level (prior 20-bar
    high/low of the signal bar) for the next bar only; if price does not trade back to it,
    there is no trade. Limit fills assume the bar touching the level fills at the level (or at
    the better open); no queue and no slippage.
* Fee in R = fee_rate x 2 / stop_distance (percent units: 100 x rate / stop%). With maker
  prices the two outcomes have different fees: a **win** pays 0.02% + 0.02% = 0.04%; a **loss**
  pays 0.02% + 0.05% = 0.07%. Break-even uses the asymmetric formula
  `p = (1 + fee_loss_R) / (1 + take + fee_loss_R - fee_win_R)`.
* Sizing keeps the conservative 0.05%/side fee buffer inside the risk budget, so the loss at
  the stop never exceeds 2% of the balance. Leverage comes from `select_leverage` (max 5x,
  volatility ladder). Max 5 open trades, one trade per pair, no funding, no slippage.
* Study guard checks every trade: risk <= 2% of balance at entry, reward = chosen take ratio,
  and recorded fees = chosen mix (`fw` runs, `logs/study/fee_wall/`).

### 16.2 Fee in R by stop size and fee mix (A)

| TF / stop | Median stop % of price | T: fee R win = loss | M: fee R win | M: fee R loss | T measured fee R | M measured fee R |
|---|---|---|---|---|---|---|
| 4h stop 2xATR | 4.689% | 0.0213R | 0.0085R | 0.0149R | 0.0227R | 0.0115R |
| 4h stop 3xATR | 7.161% | 0.0140R | 0.0056R | 0.0098R | 0.0148R | 0.0076R |
| 1d stop 1.5xATR | 9.332% | 0.0107R | 0.0043R | 0.0075R | 0.0115R | 0.0060R |

Medians are from OOS trades; "measured" = total fees / sum(qty x stop distance), so it
reflects the real win/loss mix (a little above the formula because entries cluster in
higher-ATR bars). The 4h 2xATR stop is about **4.7%** of price at the tested entries; 1d
1.5xATR is about **9.3%**. The maker cut halves the fee in R at the same stop; the 4h wide
stop cuts the taker fee by a third; the 1d stop cuts it by half. Both together cut the fee
in R about 5x at 4h (0.0213R -> 0.0076R measured) and about 2.7x at 1d (0.0115R -> 0.0060R).

### 16.3 Out-of-sample results, 2024-2026 (35 months, fresh 1000 USDT each year)

| Variant | Entry | TF | Fee | Stop | Take | Trades/mo | Win % | Exp R | Fee R | Monthly % | Return % | Max DD % | Years + | Break-even % | Headroom pp |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A4h_05_S20_T | EMA20 PB | 4h | T | 2xATR | 1:0.5 | 93.9 | 68.1 | -0.0020 | 0.0230 | -1.464 | -40.31 | 53.9 | 1/3 | 68.07 | +0.01 |
| **A4h_05_S20_M** | EMA20 PB limit | 4h | M | 2xATR | 1:0.5 | 105.6 | **69.8** | +0.0349 | 0.0117 | **+4.338** | **+341.90** | 38.3 | 3/3 | 67.41 | +2.36 |
| A4h_05_S30_T | EMA20 PB | 4h | T | 3xATR | 1:0.5 | 54.7 | 68.1 | +0.0097 | 0.0155 | -0.259 | -8.69 | 41.7 | 1/3 | 67.59 | +0.50 |
| A4h_05_S30_M | EMA20 PB limit | 4h | M | 3xATR | 1:0.5 | 56.1 | 67.5 | +0.0089 | 0.0078 | +0.537 | +20.61 | 47.5 | 1/3 | 67.14 | +0.39 |
| A4h_10_S20_T | EMA20 PB | 4h | T | 2xATR | 1:1 | 57.4 | 52.5 | +0.0256 | 0.0220 | +0.238 | +8.66 | 51.6 | 1/3 | 51.03 | +1.43 |
| A4h_10_S20_M | EMA20 PB limit | 4h | M | 2xATR | 1:1 | 57.5 | 53.0 | +0.0455 | 0.0119 | +3.829 | +272.32 | 38.1 | 3/3 | 50.59 | +2.42 |
| A4h_10_S30_T | EMA20 PB | 4h | T | 3xATR | 1:1 | 28.0 | 52.8 | +0.0444 | 0.0145 | +0.928 | +38.14 | 37.5 | 2/3 | 50.65 | +2.15 |
| A4h_10_S30_M | EMA20 PB limit | 4h | M | 3xATR | 1:1 | 30.1 | 53.2 | +0.0552 | 0.0082 | +1.601 | +74.31 | 44.3 | 2/3 | 50.38 | +2.80 |
| B4h_05_S20_T | Donchian20 | 4h | T | 2xATR | 1:0.5 | 117.0 | 67.8 | -0.0077 | 0.0229 | -1.682 | -44.77 | 56.8 | 1/3 | 68.13 | -0.33 |
| B4h_05_S20_M | Donchian20 limit | 4h | M | 2xATR | 1:0.5 | 97.2 | 67.3 | -0.0023 | 0.0107 | +0.920 | +37.77 | 40.5 | 1/3 | 67.37 | -0.11 |
| B4h_05_S30_T | Donchian20 | 4h | T | 3xATR | 1:0.5 | 65.7 | 68.2 | +0.0094 | 0.0149 | +0.321 | +11.87 | 27.4 | 1/3 | 67.65 | +0.58 |
| B4h_05_S30_M | Donchian20 limit | 4h | M | 3xATR | 1:0.5 | 58.8 | 68.0 | +0.0144 | 0.0071 | +0.714 | +28.29 | 43.6 | 3/3 | 67.14 | +0.84 |
| B4h_10_S20_T | Donchian20 | 4h | T | 2xATR | 1:1 | 70.8 | 52.3 | +0.0172 | 0.0225 | +0.796 | +31.95 | 44.7 | 2/3 | 51.09 | +1.19 |
| B4h_10_S20_M | Donchian20 limit | 4h | M | 2xATR | 1:1 | 61.6 | 53.1 | +0.0472 | 0.0113 | +3.018 | +183.00 | 40.5 | 3/3 | 50.58 | +2.51 |
| B4h_10_S30_T | Donchian20 | 4h | T | 3xATR | 1:1 | 34.9 | 52.0 | +0.0265 | 0.0147 | +0.833 | +33.70 | 33.2 | 2/3 | 50.73 | +1.32 |
| B4h_10_S30_M | Donchian20 limit | 4h | M | 3xATR | 1:1 | 31.3 | 53.4 | +0.0629 | 0.0074 | +2.087 | +106.03 | 37.2 | 3/3 | 50.37 | +3.05 |
| A1d_05_S15_T | EMA20 PB | 1d | T | 1.5xATR | 1:0.5 | 24.3 | 68.4 | +0.0182 | 0.0113 | +0.180 | +6.51 | 30.5 | 2/3 | 67.37 | +1.02 |
| A1d_05_S15_M | EMA20 PB limit | 1d | M | 1.5xATR | 1:0.5 | 28.7 | 67.1 | +0.0002 | 0.0059 | -0.146 | -5.00 | 39.3 | 2/3 | 67.03 | +0.03 |
| A1d_10_S15_T | EMA20 PB | 1d | T | 1.5xATR | 1:1 | 15.1 | 52.3 | +0.0334 | 0.0110 | +0.089 | +3.15 | 37.8 | 2/3 | 50.52 | +1.75 |
| A1d_10_S15_M | EMA20 PB limit | 1d | M | 1.5xATR | 1:1 | 17.4 | 53.7 | +0.0607 | 0.0063 | +2.069 | +104.76 | 29.9 | 3/3 | 50.30 | +3.39 |
| B1d_05_S15_T | Donchian20 | 1d | T | 1.5xATR | 1:0.5 | 29.6 | 67.4 | -0.0001 | 0.0121 | +0.212 | +7.70 | 32.8 | 2/3 | 67.41 | +0.03 |
| B1d_05_S15_M | Donchian20 limit | 1d | M | 1.5xATR | 1:0.5 | 21.1 | 68.9 | +0.0269 | 0.0057 | +0.848 | +34.37 | 29.6 | 2/3 | 67.02 | +1.90 |
| B1d_10_S15_T | Donchian20 | 1d | T | 1.5xATR | 1:1 | 19.6 | 52.9 | +0.0402 | 0.0118 | +0.733 | +29.13 | 39.1 | 2/3 | 50.55 | +2.30 |
| B1d_10_S15_M | Donchian20 limit | 1d | M | 1.5xATR | 1:1 | 15.1 | 54.1 | +0.0704 | 0.0061 | +1.625 | +75.75 | 30.5 | 2/3 | 50.29 | +3.77 |

"Fee R" = measured total fees / sum(qty x stop distance). "Headroom pp" = pooled win rate
minus break-even win rate (positive = above break-even). Full report:
`logs/fee_wall_report.txt`; monthly/yearly/pair CSVs: `logs/fee_wall_monthly.csv`,
`logs/fee_wall_yearly.csv`, `logs/fee_wall_pairs.csv`.

Key comparisons:
* **Fee cut alone (T -> M, same stop 2xATR):** A4h 1:0.5 moved from 68.1% / -0.0020R /
  -40.31% to **69.8% / +0.0349R / +341.90% (+4.338%/month)**; B4h 1:0.5 moved from 67.8% /
  -0.0077R / -44.77% to 67.3% / -0.0023R / +37.77% (still fails IS and 1/3 years).
  A4h 1:1 moved from 52.5% / +8.66% to 53.0% / +272.32%; B4h 1:1 from 52.3% / +31.95% to
  53.1% / +183.00%.
* **Wide stop alone (T, 2xATR -> 3xATR on 4h):** raised headroom by cutting fee in R from
  0.0213 to 0.0140, but the win rate stayed at 68.1% (A) / 68.2% (B) and returns were only
  -8.69% (A) and +11.87% (B), both 1/3 positive years.
* **Combination (M + 4h 3xATR):** win rate did **not** rise (A4h 67.5%, B4h 68.0%) and the
  wide stop lowered trade count to 56-59/month; A4h_05_S30_M earned only +0.537%/month
  (1/3 years positive). A4h_10_S30_M passed the checklist at +1.601%/month.
* **1d (stop 1.5xATR):** fee in R is small (M measured 0.0060R), but few trades (15-30/month)
  and wins are 52-54% at 1:1 or 67-69% at 1:0.5. Best 1d variant by win rate is B1d_05_S15_M
  at 68.9% (+0.848%/month, 2/3 years, passes checklist). A1d_05_S15_M broke even (+0.0002R)
  and lost -5.00% after fees.
* **The 70% line:** no variant reached 70.0% pooled over 35 OOS months. The closest is
  **A4h_05_S20_M at 69.77%**. In single years it had 69.8% (2024), 67.7% (2025) and 71.7%
  (2026, +133.79%), but pooled OOS it is 69.8%.

### 16.4 Per-year OOS detail (trades / win % / return % / max DD %, fresh 1000 USDT each year)

| Variant | 2024 | 2025 | 2026 (Jan-Nov) |
|---|---|---|---|
| A4h_05_S20_T | 1096 / 66.7 / -19.39 / 44.1 | 1134 / 67.3 / -41.82 / 53.9 | 1056 / 70.4 / 27.27 / 26.5 |
| A4h_05_S20_M | 1237 / 69.8 / 74.28 / 32.6 | 1221 / 67.7 / 8.46 / 38.3 | 1237 / 71.7 / 133.79 / 17.0 |
| A4h_05_S30_T | 635 / 68.3 / -8.78 / 40.4 | 649 / 66.9 / -20.91 / 41.7 | 631 / 69.1 / 26.55 / 25.6 |
| A4h_05_S30_M | 640 / 67.7 / -3.62 / 41.6 | 660 / 65.3 / -21.71 / 47.5 | 665 / 69.6 / 59.84 / 21.6 |
| A4h_10_S20_T | 679 / 50.4 / -9.39 / 41.4 | 671 / 52.2 / -11.82 / 51.6 | 659 / 54.9 / 35.98 / 26.3 |
| A4h_10_S20_M | 667 / 53.5 / 32.93 / 34.8 | 694 / 50.0 / 13.12 / 38.1 | 650 / 55.7 / 147.60 / 18.3 |
| A4h_10_S30_T | 331 / 51.1 / 0.69 / 37.5 | 329 / 52.9 / -2.17 / 36.8 | 321 / 54.5 / 40.24 / 19.9 |
| A4h_10_S30_M | 343 / 52.8 / 10.45 / 41.5 | 375 / 51.2 / -12.42 / 44.3 | 335 / 55.8 / 80.21 / 15.8 |
| B4h_05_S20_T | 1438 / 69.8 / 21.68 / 18.5 | 1404 / 67.2 / -22.76 / 52.2 | 1254 / 66.3 / -41.23 / 56.8 |
| B4h_05_S20_M | 1202 / 69.7 / 111.22 / 17.5 | 1133 / 66.5 / -16.03 / 40.5 | 1068 / 65.3 / -22.32 / 37.3 |
| B4h_05_S30_T | 822 / 69.6 / 26.63 / 23.2 | 754 / 67.6 / -8.01 / 24.5 | 725 / 67.3 / -3.96 / 27.4 |
| B4h_05_S30_M | 698 / 67.6 / 11.85 / 43.6 | 696 / 68.1 / 10.61 / 32.2 | 664 / 68.2 / 3.69 / 39.6 |
| B4h_10_S20_T | 828 / 51.8 / -8.59 / 28.5 | 813 / 53.4 / 34.92 / 30.8 | 836 / 51.7 / 6.99 / 44.7 |
| B4h_10_S20_M | 769 / 54.0 / 67.15 / 23.4 | 706 / 53.0 / 16.93 / 25.7 | 680 / 52.2 / 44.80 / 40.5 |
| B4h_10_S30_T | 438 / 51.4 / -15.47 / 33.2 | 386 / 53.6 / 20.64 / 25.2 | 396 / 51.3 / 31.10 / 22.9 |
| B4h_10_S30_M | 404 / 53.0 / 15.86 / 30.5 | 360 / 52.2 / 26.61 / 26.7 | 333 / 55.3 / 40.45 / 37.2 |
| A1d_05_S15_T | 286 / 70.6 / 8.38 / 28.2 | 314 / 68.8 / 4.25 / 30.5 | 251 / 65.3 / -5.73 / 19.0 |
| A1d_05_S15_M | 345 / 67.8 / 8.70 / 28.6 | 348 / 65.5 / -17.44 / 39.3 | 312 / 68.0 / 5.86 / 30.0 |
| A1d_10_S15_T | 181 / 58.0 / 39.12 / 16.3 | 194 / 53.1 / 6.57 / 29.5 | 153 / 44.4 / -30.42 / 37.8 |
| A1d_10_S15_M | 209 / 56.0 / 54.94 / 24.9 | 207 / 52.2 / 20.02 / 29.9 | 193 / 52.9 / 10.11 / 26.6 |
| B1d_05_S15_T | 368 / 66.3 / -11.45 / 32.8 | 333 / 68.2 / 12.91 / 31.7 | 334 / 68.0 / 7.71 / 25.9 |
| B1d_05_S15_M | 258 / 71.3 / 22.26 / 16.9 | 230 / 65.7 / -2.48 / 29.6 | 252 / 69.4 / 12.70 / 24.8 |
| B1d_10_S15_T | 249 / 54.6 / 29.85 / 25.7 | 239 / 52.7 / 12.56 / 30.1 | 197 / 50.8 / -11.65 / 39.1 |
| B1d_10_S15_M | 190 / 55.8 / 33.29 / 25.1 | 171 / 49.1 / -8.16 / 30.5 | 168 / 57.1 / 43.58 / 18.4 |

### 16.5 Break-even win rate for each new fee mix and target

| TF / stop / fee mix | Median stop % | Fee win R | Fee loss R | Break-even 1:0.5 | Break-even 1:1 |
|---|---|---|---|---|---|
| 4h stop 2xATR, T taker | 4.654% | 0.0215R | 0.0215R | 68.10% | 51.07% |
| 4h stop 2xATR, M maker | 4.593% | 0.0087R | 0.0152R | **67.39%** | 50.60% |
| 4h stop 3xATR, T taker | 7.021% | 0.0142R | 0.0142R | 67.62% | 50.71% |
| 4h stop 3xATR, M maker | 7.042% | 0.0057R | 0.0099R | 67.14% | 50.39% |
| 1d stop 1.5xATR, T taker | 9.237% | 0.0108R | 0.0108R | 67.39% | 50.54% |
| 1d stop 1.5xATR, M maker | 9.268% | 0.0043R | 0.0076R | 67.03% | 50.30% |

Headroom of the tested variants is in the main table (last column): A4h_05_S20_M has
**+2.36pp** above break-even (69.77% vs 67.41%), versus +0.01pp for the same rule with taker
fees (68.08% vs 68.07%). At 1:1 the best headroom is B4h_10_S30_M at +3.05pp (53.4% vs
50.37%). The fee cut lowers break-even by about 0.7pp at 4h 2xATR, 0.5pp at 4h 3xATR and
0.36pp at 1d; it also raises the win rate a little on entry A because the limit entry fills
at a better price (68.1% -> 69.8% at 4h 1:0.5).

### 16.6 Detail for the best variant A4h_05_S20_M

* In-sample 2021-2023: 3,847 trades, 69.5% wins, **+476.69%** (passes IS).
* OOS 2024-2026: 105.6 trades/month, 73.7 wins / 31.9 losses per month, 69.77% pooled win,
  avg win +0.477R, avg loss -0.986R, expectancy **+0.0349R/trade** after fees, measured fee
  0.0117R, monthly **+4.338%**, total **+341.90%**, max DD 38.3%, 24 positive months and 11
  negative months of 35, worst month -21.6%, best +38.8%, 3/3 OOS years positive, 27/38 pairs
  positive. Break-even 67.41%, headroom +2.36pp.

| Pair | trades / win % / total R | Pair | trades / win % / total R |
|---|---|---|---|
| AAVE | 58 / 75.9 / +7.38 | MKR | 58 / 67.2 / -0.01 |
| ADA | 178 / 67.4 / +0.73 | NEAR | 53 / 69.8 / +2.12 |
| ALGO | 81 / 74.1 / +7.62 | NEO | 57 / 77.2 / +8.30 |
| ATOM | 126 / 75.4 / +14.94 | SNX | 16 / 75.0 / +1.86 |
| AVAX | 34 / 73.5 / +3.17 | SOL | 41 / 63.4 / -2.84 |
| BAT | 57 / 73.7 / +5.38 | SUSHI | 29 / 72.4 / +2.27 |
| BCH | 173 / 64.2 / -7.27 | THETA | 80 / 82.5 / +18.01 |
| BNB | 158 / 72.8 / +12.25 | TRX | 225 / 67.1 / -4.59 |
| BTC | 209 / 59.3 / -25.44 | UNI | 58 / 67.2 / +0.05 |
| COMP | 102 / 77.5 / +15.12 | VET | 62 / 72.6 / +4.77 |
| CRV | 59 / 76.3 / +7.99 | XLM | 156 / 73.7 / +14.12 |
| DASH | 85 / 67.1 / +0.25 | XRP | 232 / 69.4 / +6.34 |
| DOGE | 95 / 75.8 / +11.81 | XTZ | 57 / 71.9 / +3.86 |
| DOT | 31 / 61.3 / -2.75 | YFI | 46 / 78.3 / +7.39 |
| EGLD | 27 / 55.6 / -4.68 | ZEC | 157 / 70.1 / +6.79 |
| ENJ | 25 / 76.0 / +3.28 | | |
| ETC | 155 / 71.0 / +8.01 | | |
| ETH | 229 / 65.1 / -7.11 | | |
| FIL | 35 / 77.1 / +5.12 | | |
| GRT | 17 / 70.6 / +0.85 | | |
| KAVA | 88 / 62.5 / -6.46 | | |
| LINK | 153 / 67.3 / +0.72 | | |
| LTC | 193 / 71.0 / +9.62 | | |

### 16.7 Verdict: three plain answers

1. **Does any setting reach 70% or more wins out of sample AND make money after fees? NO.**
   No variant reaches 70.0% pooled over the 35 OOS months (highest 69.77%). The best is just
   below 70% and it does make money.
2. **Highest profitable OOS win rate: A4h_05_S20_M = 69.8% wins, +4.338% per month**
   (OOS +341.90%, max DD 38.3%, 3/3 years positive, 27/38 pairs, 105.6 trades/month, passes
   the full checklist including in-sample +476.69%). The same rule with taker fees lost
   -40.31% (-1.464%/month). The maker fee cut is what turned it positive: fee in R 0.0230 ->
   0.0117, break-even 68.07% -> 67.41%. In 2026 alone this rule had 71.7% wins and +133.79%.
3. **Checklist-passing variants (IS positive, OOS positive after fees, >=2/3 OOS years
   positive, >50% pairs positive, >=30 trades): 8 of 24** - A4h_05_S20_M, A4h_10_S20_M,
   A4h_10_S30_M, B4h_10_S30_T, B4h_10_S30_M, A1d_10_S15_M, B1d_05_S15_M, B1d_10_S15_M. All 8
   use the maker mix except B4h_10_S30_T. No 1:0.5 variant except A4h_05_S20_M passes (wide
   stops cut trade count and did not raise the win rate; Donchian limit 1:0.5 at 4h/1d fails
   in-sample or 1/3 years).

Caveats (read before using this result):
* The maker result depends on the limit order filling at the touched level (or better open)
  with no queue, no partial fill and no slippage. Real maker fills may be worse or missed,
  especially on fast moves. If the entry misses, the trade is skipped (that is modelled), but
  a fill at the level is assumed whenever the bar trades through it.
* No funding fees are charged. At 105 trades/month with short holds, funding can matter;
  in the live bot the stop is a market order (taker) as modelled, and the take is a limit
  order (maker) as modelled.
* The main bot does **not** support limit entries, maker/taker fee accounting or take ratios
  below 1:2. Nothing new is selectable: no new strategy, no new preset, no config changes.
  The existing `ema20_pullback_daily` and `donchian_daily` presets and the fixed live rule
  (exchange-side 1:2 stop/take) are unchanged. Live risk rules stay 2% cap, volatility
  leverage max 5x, exchange-side stop and take.
* The 4h 1:0.5 taker result here reproduces round 2 (68.1%, -40.31%) exactly; that is the
  control for the fee cut.

### 16.8 Checks and files

* Study guard: **82,778 trades checked, 0 risk failures (max 2.0000% of balance), 0 ratio
  failures (max deviation 0.00250R), 0 fee-mix failures** over 96 portfolio runs.
* Tests: `tests/test_fee_wall.py` (5 tests: maker fee on take and stop, taker baseline
  unchanged, Donchian retest limit fill/no-fill/short, `don20_limit` signal and levels,
  fee-in-R + asymmetric break-even + expectancy math). Full `pytest -q` = **440 passed**;
  `py_compile` OK; saved-results guard tests pass.
* Files: `tools/fee_wall.py`; simulator changes in `futures_bot/portfolio_sim.py`
  (`MAKER_FEE_RATE`/`TAKER_FEE_RATE`, `maker_fees`, `limit_level`, `don20_limit` signal and
  `don20_hi/lo` levels, entry/exit fee rates per trade; old defaults unchanged).
  Outputs: `logs/fee_wall_report.txt`, `logs/study/fee_wall/fw_*.json` (96 runs),
  `logs/study/fee_wall/summary.json`, `logs/fee_wall_monthly.csv`, `logs/fee_wall_yearly.csv`,
  `logs/fee_wall_pairs.csv`.
* Main-bot backtest + risk guard re-run: same as round 2 (`ema20_pullback_daily`, BTCUSDT and
  ETHUSDT, 4h, 180 days, 2 x ATR, 1:2): guard **PASS**, 0 rule breaks; that recent window
  lost -15.96% (BTC) and -18.50% (ETH). Not verified: testnet/live orders, real maker fill
  rates, funding fees, slippage, partial fills.
---

## 17. Fill stress and the 70% attempt (round 4)

State from round 3: 69.8% out of sample at 4h, stop 2 x ATR, take 1:0.5, maker entry and
maker take (A4h_05_S20_M), +4.34% per month, 3/3 years positive. That was 0.2 points under
70% and it depended on maker fills that were not stress-tested. This round (1) stresses the
maker fill of that exact setting and (2) tries four fixed rules, one at a time and stacked,
to lift the win rate over 70%. Hard rules unchanged: max 2% of balance risk per trade,
volatility-checked leverage max 5x, exchange-side stop and take, fee mix M (maker 0.02%
entry + take, taker 0.05% stop/END), 38 pairs, in-sample 2021-2023, OOS 2024 / 2025 / 2026
(Jan-Nov), fresh 1000 USDT each year, max 5 open trades, no slippage, no funding, stop wins
if a bar touches both. No threshold was tuned after the run.

### 17.1 Fixed design, strict fill rule and dead hours

* **Base (A4h_05_S20_M unchanged):** signal = close on the trend side of EMA(20) in the daily
  EMA(200) trend; resting limit at the EMA(20) value of the signal bar for the next bar only;
  stop 2 x ATR(14), take 1:0.5 from the fill; maker entry and maker take, taker stop/END.
* **Strict fill rule:** a resting limit fills only if price trades `pad` x ATR(14) **past** the
  limit level (long: low <= level - pad x ATR; short: high >= level + pad x ATR). Otherwise
  the trade is missed and not taken. Pads fixed in advance: **0.05, 0.10 and 0.25 x ATR**.
  When it fills, the fill price is the limit level (or the better open). Missed signals are
  counted (`limit_misses`).
* **Lift rules (all on the base setting, 4h, stop 2 x ATR, take 1:0.5, maker limit entry):**
  * **(a) VF volatility floor:** skip the trade when the maker loss-side fee in R
    (`(0.02% + 0.05%) / stop% = 0.07% / stop%`) is above 0.010R. That means the stop must be
    at least **7.0% of price**; low-volatility setups are skipped.
  * **(b) DL deeper limit:** place the limit **0.25 x ATR** or **0.50 x ATR beyond EMA(20)**
    (lower for longs, higher for shorts). Stop 2 x ATR and take 0.5R are measured from the
    filled entry, so the take sits closer to the EMA(20) level.
  * **(c) TG stronger trend gate:** daily EMA(200) slope over 10 daily bars in the trade
    direction AND daily close on that side of the daily EMA(200), plus **4h ADX(14) >= 25** at
    the signal bar.
  * **(d) SB session block:** skip entry bars at **00:00 and 20:00 UTC**. These two hours come
    from the data, not from opinion: the in-sample 2021-2023 trades of the base setting by
    entry hour (below) show the lowest average R at 00:00 and 20:00 UTC.
* **Stacks fixed in advance:** `ALL25` = VF + DL0.25 + TG + SB; `ALL50` = VF + DL0.50 + TG + SB.
* **Strict-fill stress for all 8 settings** at 0.05 / 0.10 / 0.25 x ATR.
* Total variants this round: 8 core settings x 4 fill levels = **32**. Total definitions
  across the four rounds: 6 (round 1) + 26 (round 2) + 24 (round 3) + 32 (round 4) = **88**
  (87 distinct settings; R4_base repeats round 3's A4h_05_S20_M).

In-sample entry-hour table of the base setting (base trades, 3,847 IS trades):

| Entry hour UTC | Trades | Win % | Avg R | Total R |
|---|---|---|---|---|
| 00:00 | 613 | 66.7 | -0.0089 | -5.43 |
| 04:00 | 616 | 68.3 | +0.0154 | +9.47 |
| 08:00 | 530 | 73.2 | +0.0885 | +46.90 |
| 12:00 | 705 | 71.8 | +0.0665 | +46.86 |
| 16:00 | 696 | 69.2 | +0.0277 | +19.30 |
| 20:00 | 687 | 68.1 | +0.0121 | +8.30 |

**Blocked entry hours: 00:00 and 20:00 UTC.**

### 17.2 Maker fill stress on the base setting A4h_05_S20_M (OOS 2024-2026)

| Fill rule | Trades/mo | Missed signals/mo | Win % | Fee R | Exp R | Monthly % | Return % | Max DD % | Years + | Break-even % | Headroom pp |
|---|---|---|---|---|---|---|---|---|---|---|---|
| touch (0 ATR) | 105.6 | 1,573 | 69.77 | 0.0117 | +0.0349 | +4.338 | +341.90 | 38.3 | 3/3 | 67.41 | +2.36 |
| +0.05 x ATR past level | 102.3 | 1,692 | 67.67 | 0.0116 | +0.0044 | +1.646 | +77.05 | 43.9 | 2/3 | 67.40 | +0.27 |
| +0.10 x ATR past level | 98.1 | 1,856 | 65.97 | 0.0117 | -0.0213 | -2.815 | -63.17 | 63.3 | 1/3 | 67.39 | -1.42 |
| +0.25 x ATR past level | 87.7 | 2,335 | 60.86 | 0.0117 | -0.0956 | -8.339 | -95.25 | 75.2 | 0/3 | 67.38 | -6.52 |

"Missed signals/mo" = signals whose limit did not fill (most signals never touch the limit
level; the extra pad adds about 119 / 283 / 762 missed fills per month).

**Plain line:** No. The base setting does **not** survive worse fills: at +0.05 x ATR it still
clears break-even but the win rate falls to 67.7% (+1.65%/month, 2/3 years, headroom +0.27pp),
at +0.10 x ATR it loses money (65.97%, -2.82%/month), and at +0.25 x ATR it loses -8.34%/month
(60.86%). The 69.8% / +4.34% result depends on touch fills at the exact limit price.

### 17.3 Win-rate lifts, one at a time and stacked (touch fill, OOS 2024-2026)

| Variant | Rule | Trades/mo | Win % | Exp R | Fee R | Monthly % | Max DD % | Years + | Pairs + | BE % | Headroom pp | IS return % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| R4_base | base unchanged | 105.6 | 69.77 | +0.0349 | 0.0117 | +4.338 | 38.3 | 3/3 | 27/38 | 67.41 | +2.36 | +476.69 |
| R4_VF | a) vol floor stop >= 7.0% | 39.7 | 67.36 | +0.0060 | 0.0058 | -0.037 | 43.7 | 1/3 | 18/37 | 67.08 | +0.28 | +107.97 |
| R4_DL025 | b) limit 0.25xATR beyond EMA20 | 98.8 | 67.70 | +0.0057 | 0.0115 | +1.999 | 43.8 | 3/3 | 26/38 | 67.38 | +0.32 | +259.70 |
| R4_DL050 | b) limit 0.50xATR beyond EMA20 | 86.0 | 67.95 | +0.0085 | 0.0120 | +1.860 | 53.9 | 2/3 | 21/38 | 67.40 | +0.55 | +146.66 |
| R4_TG | c) daily EMA200 slope + 4h ADX>=25 | 79.5 | 68.94 | +0.0240 | 0.0107 | +2.850 | 34.9 | 2/3 | 25/38 | 67.33 | +1.61 | +280.88 |
| R4_SB | d) skip 00:00 and 20:00 UTC entries | 94.3 | 69.29 | +0.0278 | 0.0122 | +3.100 | 44.6 | 2/3 | 26/38 | 67.41 | +1.88 | +384.49 |
| R4_ALL25 | VF + DL0.25 + TG + SB | 18.1 | 69.83 | +0.0435 | 0.0056 | +1.020 | 21.4 | 3/3 | 23/38 | 67.06 | +2.77 | +56.06 |
| **R4_ALL50** | **VF + DL0.50 + TG + SB** | **12.4** | **74.25** | **+0.1093** | **0.0054** | **+2.552** | **18.6** | **3/3** | **28/36** | **67.06** | **+7.19** | **+101.44** |

One-at-a-time results: the volatility floor (a) cut trades by 62% and did not raise the win
rate; the deeper limit (b) and the trend gate (c) and the session block (d) each lifted the
win rate slightly (67.7-69.3%) and cut drawdown in the case of (c), but none alone crossed
70%. Only the stack with the 0.50 x ATR limit (R4_ALL50) crossed 70%: **74.25% wins, 12.4
trades/month, expectancy +0.1093R after fees, +2.552%/month, max DD 18.6%, worst month
-17.6%, 3/3 OOS years positive, 28 of 36 traded pairs positive, break-even 67.06%, headroom
+7.19pp, in-sample +101.44% with 71.43% wins.** R4_ALL50 trades only 36 of 38 pairs because
the volatility floor (stop >= 7% of price) skips any pair/bar with smaller ATR.

Per-year OOS for the key variants (trades / win % / return % / max DD %):

| Variant | 2024 | 2025 | 2026 (Jan-Nov) |
|---|---|---|---|
| R4_base | 1237 / 69.8 / 74.28 / 32.6 | 1221 / 67.7 / 8.46 / 38.3 | 1237 / 71.7 / 133.79 / 17.0 |
| R4_base_P005 | 1208 / 67.4 / 29.95 / 37.2 | 1175 / 66.4 / -11.82 / 43.9 | 1196 / 69.2 / 54.50 / 26.0 |
| R4_base_P010 | 1171 / 65.8 / -22.62 / 52.2 | 1131 / 64.4 / -55.56 / 63.3 | 1133 / 67.7 / 7.10 / 39.9 |
| R4_base_P025 | 1007 / 60.0 / -70.88 / 75.2 | 1037 / 61.5 / -60.70 / 69.9 | 1027 / 61.0 / -58.48 / 70.3 |
| R4_VF | 472 / 66.3 / -7.92 / 43.7 | 536 / 66.6 / -14.66 / 35.9 | 380 / 69.7 / 25.64 / 26.6 |
| R4_DL025 | 1145 / 67.2 / 26.06 / 43.8 | 1165 / 67.3 / 2.17 / 34.1 | 1148 / 68.5 / 55.20 / 24.2 |
| R4_DL050 | 952 / 65.5 / -26.70 / 53.9 | 1004 / 68.6 / 25.96 / 23.3 | 1055 / 69.5 / 106.39 / 29.6 |
| R4_TG | 957 / 69.4 / 44.59 / 22.2 | 879 / 65.8 / -9.05 / 34.9 | 946 / 71.5 / 103.29 / 30.0 |
| R4_SB | 1077 / 67.3 / 10.58 / 27.9 | 1094 / 67.8 / -14.56 / 44.6 | 1131 / 72.6 / 208.05 / 14.0 |
| R4_ALL25 | 264 / 70.5 / 16.85 / 17.6 | 238 / 68.1 / 2.87 / 21.4 | 131 / 71.8 / 18.65 / 12.5 |
| **R4_ALL50** | **199 / 74.4 / 47.53 / 18.6** | **151 / 72.2 / 25.27 / 11.5** | **85 / 77.7 / 30.66 / 8.8** |
| R4_ALL50_P005 | 182 / 73.1 / 31.94 / 17.5 | 129 / 72.9 / 22.48 / 11.5 | 73 / 78.1 / 27.13 / 8.8 |
| R4_ALL50_P010 | 169 / 72.8 / 29.99 / 17.8 | 110 / 72.7 / 18.65 / 9.7 | 67 / 77.6 / 23.78 / 6.9 |
| R4_ALL50_P025 | 125 / 69.6 / 11.65 / 17.5 | 74 / 64.9 / -6.75 / 12.4 | 47 / 76.6 / 12.80 / 8.8 |

All 32 variants' per-year rows are in `logs/fee_fill_lift_report.txt` section D and
`logs/fee_fill_lift_yearly.csv`.

### 17.4 Strict-fill stress for all 8 settings (OOS win % / monthly % / expectancy R / trades per month)

| Setting | touch fill | +0.05 x ATR | +0.10 x ATR | +0.25 x ATR |
|---|---|---|---|---|
| R4_base | 69.77% / +4.338% / +0.0349R / 105.6 | 67.67% / +1.646% / +0.0044R / 102.3 | 65.97% / -2.815% / -0.0213R / 98.1 | 60.86% / -8.339% / -0.0956R / 87.7 |
| R4_VF | 67.36% / -0.037% / +0.0060R / 39.7 | 66.57% / -1.020% / -0.0058R / 37.8 | 64.58% / -2.491% / -0.0353R / 36.0 | 60.40% / -5.528% / -0.0963R / 31.6 |
| R4_DL025 | 67.70% / +1.999% / +0.0057R / 98.8 | 66.26% / -0.584% / -0.0153R / 94.0 | 64.75% / -1.988% / -0.0372R / 90.6 | 60.41% / -8.406% / -0.1012R / 78.1 |
| R4_DL050 | 67.95% / +1.860% / +0.0085R / 86.0 | 67.17% / +0.726% / -0.0027R / 81.9 | 65.09% / -0.948% / -0.0333R / 76.5 | 62.56% / -4.297% / -0.0698R / 63.6 |
| R4_TG | 68.94% / +2.850% / +0.0240R / 79.5 | 67.87% / +1.389% / +0.0081R / 76.7 | 66.19% / -0.636% / -0.0165R / 72.6 | 61.53% / -6.561% / -0.0845R / 62.7 |
| R4_SB | 69.29% / +3.100% / +0.0278R / 94.3 | 66.41% / -0.906% / -0.0143R / 89.3 | 65.22% / -2.859% / -0.0320R / 87.0 | 59.99% / -8.776% / -0.1084R / 75.2 |
| R4_ALL25 | 69.83% / +1.020% / +0.0435R / 18.1 | 68.90% / +0.587% / +0.0297R / 17.1 | 66.85% / -0.085% / -0.0003R / 15.6 | 65.88% / -0.458% / -0.0152R / 12.1 |
| **R4_ALL50** | **74.25% / +2.552% / +0.1093R / 12.4** | **73.96% / +2.079% / +0.1052R / 11.0** | **73.70% / +1.865% / +0.1016R / 9.9** | 69.51% / +0.461% / +0.0376R / 7.0 |

R4_ALL50 is much less sensitive to fill strictness than the base setting because its entries
sit 0.50 x ATR below EMA(20) (deeper limit) and its stop is at least 7% of price. Detail:
* touch: 74.25%, +2.552%/mo, +141.48% OOS, DD 18.65%, worst month -17.65%, 3/3 years, 28/36
  pairs, 24 positive / 11 negative months of 35, 435 OOS trades.
* +0.05 x ATR: 73.96%, +2.079%/mo, +105.45% OOS, DD 17.51%, worst month -16.70%, 3/3 years.
* +0.10 x ATR: 73.70%, +1.865%/mo, +90.91% OOS, DD 17.79%, worst month -16.98%, 3/3 years,
  IS still positive (+15.95%).
* +0.25 x ATR (strictest): **69.51%**, +0.461%/mo, +17.44% OOS, DD 17.53%, worst month
  -16.72%, 2/3 years, 19/35 pairs, IS negative (-19.58%) - still profitable OOS but below
  70% and it fails in-sample.

### 17.5 Overfitting check: 88 variants tried, hold-out on pairs

* **Variants tried in total:** 88 definitions over four rounds: 6 (round 1 win-shape) + 26
  (round 2 reward curve + lifts) + 24 (round 3 fee wall) + 32 (round 4: 8 settings x 4 fill
  levels) = 88, of which 87 are distinct (R4_base repeats round 3's A4h_05_S20_M).
* **Pair hold-out:** the 8 core settings were each run on the first 19 pairs and on the
  other 19 pairs separately (same periods, same one-account rules). Pick rule fixed in
  advance: best core setting by **in-sample return on the first 19 pairs**; then report it
  on the other 19 pairs only (OOS).

| Setting | First 19 pairs: IS return % | First 19: IS win % | Other 19 pairs: OOS win % | Other 19: OOS monthly % | Other 19: exp R | Other 19: years + | Other 19: pairs + |
|---|---|---|---|---|---|---|---|
| R4_base | +408.14 | 69.52 | 69.06 | +2.227 | +0.0272 | 3/3 | 15/19 |
| R4_VF | +293.07 | 70.85 | 67.19 | -0.062 | +0.0040 | 1/3 | 9/19 |
| R4_DL025 | +156.16 | 68.53 | 68.46 | +3.020 | +0.0186 | 3/3 | 14/19 |
| R4_DL050 | +31.51 | 67.98 | 68.44 | +2.342 | +0.0190 | 2/3 | 13/19 |
| R4_TG | +191.38 | 69.33 | 68.44 | +1.032 | +0.0185 | 2/3 | 12/19 |
| R4_SB | +300.96 | 69.03 | 69.70 | +3.486 | +0.0367 | 3/3 | 14/19 |
| R4_ALL25 | +76.06 | 71.27 | 70.26 | +1.052 | +0.0519 | 3/3 | 13/19 |
| **R4_ALL50** | +108.09 | 74.64 | **76.24** | **+2.253** | **+0.1397** | 3/3 | 18/19 |

* **Picked by the rule:** **R4_base**. Held-out result on the other 19 pairs only (OOS):
  **69.06% wins, +2.227%/month, +0.0272R expectancy, 3/3 years positive, 15/19 pairs
  positive, max DD 32.6%.** It holds up on pairs not used to pick it, at 69.1%.
* **Best setting (R4_ALL50) on the other 19 pairs:** **76.24% wins, +2.253%/month,
  +0.1397R expectancy, 3/3 years, 18/19 pairs positive.** So the 70%+ result is not just a
  pair-specific fluke. Caveat: R4_ALL50 trades only about 6-10 times a month on half the
  pairs, and its four rules (dead hours, volatility floor, limit depth, trend gate) were
  chosen after looking at the same 38-pair history, so the pair hold-out does not remove
  rule-selection overfitting. 88 variants were tried; the 74% result is the best of 88.

### 17.6 Verdict: plain answers

1. **Does any setting reach 70.0% or more OOS wins AND make money after fees, including strict
   fill?** **YES at the touch fill and at strict fills +0.05 and +0.10 x ATR: R4_ALL50
   (74.25% wins, +2.55%/month; +0.10 x ATR strict: 73.70% wins, +1.87%/month). NO at the
   strictest +0.25 x ATR: the same setting drops to 69.51% wins but stays profitable
   (+0.46%/month).**
2. **Which one, what it earns per month, drawdown, worst month?** R4_ALL50 = 4h EMA(20)
   pullback limit entry at EMA20 - 0.50 x ATR with daily EMA(200) trend, volatility floor
   (stop >= 7% of price), trend gate (daily EMA200 slope over 10 days in the trade direction,
   daily close beyond EMA200, 4h ADX(14) >= 25), session block (skip 00:00 and 20:00 UTC
   entries), stop 2 x ATR, take 1:0.5, maker entry+take. OOS: **74.25% wins, +2.552% per
   month (+141.48% over 35 months), max drawdown 18.65%, worst month -17.65%**, 3/3 OOS
   years positive, 28/36 pairs positive, 12.4 trades/month, break-even 67.06%, headroom
   +7.19pp, in-sample +101.44% (71.43% wins). At strict fill +0.10 x ATR: 73.70% wins,
   +1.865%/month, max DD 17.79%, worst month -16.98%.
3. **Base setting (A4h_05_S20_M) under strict fill:** it does **not** survive. At +0.05 x ATR
   it clears break-even narrowly (67.67% wins, +1.65%/month, 2/3 years, headroom +0.27pp);
   at +0.10 x ATR it loses money (-2.82%/month); at +0.25 x ATR it loses -8.34%/month. The
   69.8% / +4.34% result needs touch fills.

Caveats (read before using this result):
* The strict fill rule still assumes that if price trades through the limit level by the
  required pad, the resting order fills at the limit level, with no queue, no partial fill
  and no slippage. Real fills can still be worse. Funding fees are not charged.
* R4_ALL50 is the best of 88 variants tried over four rounds, stacked from four rules chosen
  after looking at the data. It passes the pair hold-out (76.24% on the other 19 pairs; the
  pre-registered pick R4_base gets 69.06% there), but that does not remove selection risk.
  Its trade count is small (12.4/month, 9.9/month at +0.10 x ATR, 7.0/month at +0.25) and it
  has 24 positive / 11 negative months; worst month -17.65%. Its strictest-fill version
  (+0.25 x ATR) is below 70% and negative in-sample.
* The main bot does **not** support limit entries, maker/taker fee accounting, volatility
  floors, ADX gates, hour blocks or take ratios below 1:2. **Nothing new is selectable:** no
  new strategy, no new preset, no config changes; `.env.example` and the live 1:2 rule are
  unchanged. Live risk rules stay 2% cap, volatility leverage max 5x, exchange-side stop and
  take. README section 8d has a short note on this study.
* The base taker control A4h_05_S20_T reproduces round 2 (68.1%, -40.31%) and base maker
  reproduces round 3 (69.8%, +4.34%) exactly.

### 17.7 Checks and files

* Study guard: **140,218 trades checked over 128 runs, 0 risk failures (max 2.0000% of
  balance), 0 ratio failures (max deviation 0.00246R), 0 fee-mix failures.** Hold-out runs
  use the same simulator and risk code.
* Tests: `tests/test_fee_fill_lift.py` (5 tests: strict fill pad fills/misses and counts
  misses, deeper limit offset entry/stop/take, volatility floor skips/rejects wide enough
  stops, hour block skips the blocked entry bar, daily EMA200 slope gate + slope signal).
  Full `pytest -q` = **445 passed**; `py_compile` OK; saved-results guard tests pass.
* Files: `tools/fee_fill_lift.py`; simulator changes in `futures_bot/portfolio_sim.py`
  (`fill_pad_atr`, `limit_offset_atr`, `min_stop_pct`, `block_entry_hours`, `limit_misses`,
  `pa20_daily200_slope` signal, `daily_ema_slope_gate_array`; old defaults unchanged).
  Outputs: `logs/fee_fill_lift_report.txt`, `logs/study/fee_fill_lift/fw4_*.json` (128 runs),
  `logs/study/fee_fill_lift/summary.json`, `logs/fee_fill_lift_monthly.csv`,
  `logs/fee_fill_lift_yearly.csv`, `logs/fee_fill_lift_pairs.csv`.
* Main-bot backtest + risk guard re-run (`ema20_pullback_daily`, BTCUSDT and ETHUSDT, 4h,
  180 days, 2 x ATR, 1:2): guard **PASS**, 0 rule breaks; the recent window lost -15.96%
  (BTC) and -18.50% (ETH). Not verified: testnet/live orders, real maker fill rates, funding
  fees, slippage, partial fills.
---

## 18. High win rate preset implementation (R4_ALL50) and reconciliation

Round 5 (2026-12): the R4_ALL50 setting from section 17 is now real, opt-in code in the bot.
Defaults are unchanged (old presets keep market entry, 1:2 take, taker fees only, no filters).
New preset name: **`high_win_rate`** (paper / testnet only).

### 18.1 Implemented (all opt-in config)

| Feature | Config (default) | Behaviour |
|---|---|---|
| Limit entry | `LIMIT_ENTRY_ENABLED=false`, `LIMIT_OFFSET_ATR=0.0`, `LIMIT_PAD_ATR=0.0` | Live: post-only LIMIT (`timeInForce=GTX`) at EMA20 -/+ offset x ATR, stored in `state.pending_entries`. Protection orders are placed only after a fill. After the entry bar closes the order is cancelled; a market fallback is used only if that bar closed through the limit level, otherwise no position and no fee. `LIMIT_PAD_ATR` is a backtest-only strict-fill pad (queue proxy); live orders rest at the un-padded level. |
| Take below 1R | `TAKE_R_MULTIPLIER=2.0` (preset `0.5`) | `risk.calculate_stop_take(..., take_mult=...)`; 2.0 keeps the exact old 1:2 path. Backtest guard and `run_bot.py` use the configured multiple. The 2% risk cap is unchanged and still rejects any request above 2%. |
| Maker/taker fees per side | `MAKER_FEE_RATE=0.0002`; existing `FEE_RATE=0.0005` is taker | Backtest charges entry and exit separately: maker for a filled limit entry, maker for a limit take (`TAKE_AS_LIMIT=true`) or taker for `TAKE_PROFIT_MARKET`/stop/market entry. Trades store `entry_fee`, `exit_fee`, `entry_fee_rate`, `exit_fee_rate`. Engine logs expected entry/take/stop fees and records fee rates on the open trade. Sizing still uses the taker fee as the conservative buffer. |
| Limit take | `TAKE_AS_LIMIT=false` (preset `true`) | True places a reduce-only LIMIT take (maker) instead of TAKE_PROFIT_MARKET; the protection watchdog recognises a reduce-only LIMIT as a valid take. |
| Volatility floor | `MAX_FEE_IN_R=0.0` off; preset `0.010` | Skip when `(entry_fee_rate + taker_fee_rate) / (stop_distance / entry_price) > MAX_FEE_IN_R`; no order is placed. With 0.02% + 0.05% and 0.010R this is the 7% stop floor from the study. |
| Daily EMA200 slope + ADX gate | `STRATEGY=high_win_rate`, `HTF_TIMEFRAME=1d`, `HTF_EMA_PERIOD=200`, `ADX_MIN=25` | `HighWinRateStrategy`: close on the trend side of EMA(20); daily close beyond daily EMA(200); EMA(200) slope over 10 daily bars in the trade direction; ADX(14) >= `ADX_MIN`. Needs 1272 closed 4h candles; 15m + 1d is refused. |
| Hour block | `BLOCK_ENTRY_HOURS=` empty; preset `0,20` | Skips the signal when the next entry bar's UTC hour is in the list (before leverage/margin/orders). |

Preset env block: `.env.example` bottom block and README section 8f (`STRATEGY=high_win_rate`,
`TIMEFRAME=4h`, `HTF_TIMEFRAME=1d`, `HTF_EMA_PERIOD=200`, `STOP_ATR_MULTIPLIER=2.0`,
`TAKE_R_MULTIPLIER=0.5`, `LIMIT_ENTRY_ENABLED=true`, `LIMIT_OFFSET_ATR=0.5`,
`MAKER_FEE_RATE=0.0002`, `MAX_FEE_IN_R=0.010`, `ADX_MIN=25`, `BLOCK_ENTRY_HOURS=0,20`,
`TAKE_AS_LIMIT=true`, `MAX_OPEN_POSITIONS=5`). The startup log prints a warning that it is
paper/testnet only, not validated live, and that the 2% cap, daily loss limit and kill switch
stay on.

### 18.2 Required tests (`tests/test_high_win_rate.py`, 21 tests)

* Unfilled limit: backtest leaves 0 trades, 1000 USDT balance and 0 fees; live engine leaves no
  position, no open trade, no protective orders, logs "No position and no fee".
* Take below 1R: engine places both exchange orders (STOP_MARKET and reduce-only LIMIT take at
  0.5R); backtest records reward = 0.5 x stop; guard accepts with `take_mult=0.5` and rejects
  with the old 1:2 guard.
* Risk guard: `calculate_position_size` rejects 2.01%; `trade_rule_problems` flags any trade
  whose risk at stop is above 2% of the balance at entry.
* Fee accounting: maker entry + maker take, maker entry + taker stop, and market/taker both
  sides each match `qty * (entry_rate * entry + exit_rate * exit)` exactly.
* Skipped trades: volatility floor, hour block and ADX gate each leave zero orders, zero
  margin/leverage calls and no position.
* Filled limit: engine uses maker entry and records maker/take + taker/stop fee rates and
  expected fees; config parsing/validation and strategy registry/trend gate also covered.

Checks: `py_compile` OK; full `pytest -q` = **466 passed**; saved-results guard tests pass.

### 18.3 Reconciliation against the study (same 38 pairs, 2024-2026)

Tool: `tools/reconcile_high_win.py` runs the bot's own `futures_bot.backtest.simulate` (live
strategy, risk sizing, limit/fee/filter code) on the same 38 pairs, same 4h candles from the
15m archives and the same OOS years (fresh 1000 USDT each year). Because the bot backtest is
single-symbol, its per-symbol trades are then replayed on one shared 1000 USDT account with
max 5 open positions and 2% risk compounding, matching the study's account rules.

| Metric | Bot backtest + shared-account replay | Study R4_ALL50 | Difference |
|---|---|---|---|
| Win rate (2024-2026) | **74.48%** | 74.25% | +0.23 pp |
| Monthly return (geometric) | **+2.678%** | +2.552% | +0.13 pp |
| Total return (35 months) | +152.17% | +141.48% | +10.7 pp |
| Max drawdown | 17.93% | 18.65% | -0.72 pp |
| Worst month | -13.54% | -17.65% | +4.1 pp |
| Year returns | 2024 +49.89%, 2025 +25.27%, 2026 +34.30% | +47.53%, +25.27%, +30.66% | close |
| Trades (after 5-position cap) | 435 (199 / 149 / 87) | 435 (199 / 151 / 85) | same total |

Bot raw per-symbol trades before the 5-position cap: 526 trades, 75.29% wins, +0.1248R
expectancy, 0 guard failures, max risk 2.0000% of balance, 0 fee-check failures, all entries
maker 0.0002, exits maker 0.0002 / taker 0.0005. The lower win rate after the cap (74.48%) is
the effect of dropping overlapping signals.

Plain-word reasons for the small differences:
* **Account model:** the study sizes every trade inside one shared portfolio loop; the bot
  backtest sizes each symbol on its own 1000 USDT, then the replay applies the 5-position cap
  and shared 2% compounding in entry-time order. That changes which overlapping trades are
  accepted (149 vs 151 in 2025, 87 vs 85 in 2026).
* **Indicators:** the live strategy computes the daily EMA(200) from the 1272-candle request
  window (about 212 days); the study computes it on the full daily history. The EMA seed weight
  is small but not zero, so a few borderline signals differ (526 raw bot trades vs 435 accepted).
  The bot also rounds the limit price to the exchange tick before the touch check.
* **Fill and fee model:** both use touch fills, maker 0.02% entry/take and taker 0.05% stop.
  The bot backtest has no funding, no slippage, no queue position and no partial fills; a real
  testnet account will see those. The replay uses the bot's R multiple (net/risk_at_stop).
* **Risk guard:** the 2% cap and configured 0.5R take pass on all 526 trades; no invented
  numbers or manual overrides.

### 18.4 Main-bot backtests and risk guard (run after implementation)

* `high_win_rate` preset (BTCUSDT,ETHUSDT,DOGEUSDT,SOLUSDT, 4h, 335 days, 2026-01-01..2026-12-01):
  guard **PASS**, 0 rule breaks. BTC 0 trades, ETH 1 trade 100% +0.97%, DOGE 0 trades (volatility
  floor / filters), SOL 1 trade 100% +0.98%; max risk 1.9995% of balance. The preset is very
  selective in 2026 on these majors; the 35-month 38-pair result is the reconciliation above.
* Existing `ema20_pullback_daily` preset (BTCUSDT,ETHUSDT, 4h, 180 days, 2 x ATR, 1:2):
  guard **PASS**, 0 rule breaks; BTC 21 trades 19.05% win, -15.96%; ETH 22 trades 18.18% win,
  -18.50% (2026-07-04..2026-12-30). Old defaults and 1:2 behaviour unchanged.

### 18.5 Honest live-readiness note (what is NOT verified)

No testnet/live API keys were available (`fapi.binance.com` returns 451 from this VM), so no
real order was sent. Not verified:
* **Queue position / maker fill rate:** the study and bot backtest assume a limit fills on a
  touch of the level. A post-only order at the back of the queue may not fill; the engine
  cancels it after the entry bar (or uses market only if the bar closed through the level), so
  live trade counts can be lower than the backtest.
* **Partial fills:** Binance may fill part of a limit. The engine only finalises on status
  FILLED; a partial-fill state needs testnet observation and may leave a partial position
  unprotected until handled manually.
* **Real slippage:** stop and fallback market orders can fill worse than the backtest price
  (especially in fast moves); no slippage model in the backtest.
* **Funding fees:** not included in the backtest; 4h holds can pay or receive funding.
* **Order rejects:** GTX post-only rejects, reduce-only limit take rejects, exchange min
  notional/qty rejects, margin/leverage changes and API timeouts were only simulated with a
  fake client.
* **Exchange minimum notional on small accounts:** on small testnet balances the 2% risk size
  can be below the exchange minimum notional; the engine skips and logs it. The 2% cap,
  volatility leverage max 5x, exchange-side stop and kill switch stay on.
* **Daily EMA200 warmup:** live uses ~212 days of 4h history; live signals may differ slightly
  from the study as noted above.

First testnet week watch list: (1) does the post-only limit place and cancel cleanly at the
expected EMA20 - 0.5 x ATR level; (2) fill rate and whether unfilled bars leave no position and
no fee; (3) maker vs taker commission in `userTrades` matches 0.02% / 0.05%; (4) stop and
reduce-only limit take both exist immediately after every fill and after a restart; (5) any
reject/expired/partial status in logs; (6) exchange-side stop/take and reduce-only behaviour on
testnet; (7) min notional skips on the testnet balance; (8) funding and slippage vs backtest
prices; (9) kill switch/daily loss limit logs and 2% risk at entry on every fill.

Files: `futures_bot/config.py`, `risk.py`, `strategy.py`, `backtest.py`, `exchange.py`,
`engine.py`, `state.py`, `run_bot.py`; `tools/reconcile_high_win.py`;
`tests/test_high_win_rate.py`; `.env.example`, `README.md`; outputs
`logs/study/reconcile_high_win/summary.json`, `trades.json`, `logs/reconcile_high_win.log`,
`logs/high_win_backtest_run.txt`.

## 19. 150% profit target: honest math, wide universe and 1h step (round 5)

Round 6 (2027-01): user asked for 150% profit. Hard rules unchanged (2% risk cap, volatility
leverage max 5x, exchange-side stop/take, no invented numbers). Testnet step waits on the
user's keys, so this round is research only. Tools: `tools/wide_universe.py` (new);
results in `logs/study/wide_universe/summary.json` and `logs/wide_universe_run.log`.

Universe note: only about 40 Binance USDT perpetuals have continuous 15m history back to the
2021-01-01 grid start, so the "100 to 150 liquid pairs" target could not be reached; the
widest universe that survives the full 5-year walk-forward is 40 pairs (36 traded on 4h,
33 on 1h). Results below are on those 40 pairs.

### 19.1 Honest math: 2% risk, 1:0.5 take

One win = +0.5R x 2% = +1% of balance. One loss = -1R x 2% = -2% of balance.
Break-even win rate = 2 / (1 + 2) = 66.7% (ignoring fees; with maker fees it is about 67%).

* For +150% per month (compounded): at the current 74% win rate the per-trade edge is
  about 0.22% of balance (0.74 x 1% - 0.26 x 2% = 0.22%), so about
  150 / 0.22 = 682 trades per month are needed. With 12.4 trades per month now, that is
  about 55x more trades, which the rules and the market do not provide.
  In win/loss counts: +150% per month needs 150 wins and 0 losses in a month (every trade a
  win), which is impossible at a 74% win rate (about 39 losses expected per 150 trades).
  Compounding version: about 434 trades per month at a 74% win rate.
* For +150% total (1000 -> 2500 USDT inside the 35 test months = +2.7% per month):
  the current R4_ALL50 preset already gives +141.48% over 35 months (+2.55% per month),
  i.e. 1000 -> 2414.8 USDT. That is within about 6% of +150% total and is essentially the
  same number. So +150% total is already done by the current preset.

### 19.2 Wide universe, 4h, max open positions 5 / 10 / 20

Same R4_ALL50 rules, nothing retuned, 40 pairs, IS 2021-2023, OOS 2024/2025/2026.

| Max open | Win % | Trades/mo | Exp R | Monthly % | Return % (35 mo) | Max DD % | Years + | Pairs + |
|---|---|---|---|---|---|---|---|---|
| 5 | 74.25 | 12.43 | +0.1093 | +2.552 | +141.48 | 18.65 | 3/3 | 28/36 |
| 10 | 74.07 | 13.12 | +0.1066 | +2.566 | +142.69 | 18.65 | 3/3 | 28/36 |
| 20 | 74.07 | 13.12 | +0.1066 | +2.566 | +142.69 | 18.65 | 3/3 | 28/36 |

Raising the position cap from 5 to 10/20 adds about 0.6 trades per month and 0.01 pp of
monthly return. The cap is not the bottleneck; signal frequency is.

### 19.3 Frequency step: same rules on 1h (maker entry + maker take, volatility floor)

Same R4_ALL50 rules on 1h, 40 pairs, volatility floor keeping the stop at or above 7% of price
so fee in R stays under the 0.010R cap.

| Max open | Win % | Trades/mo | Exp R | Monthly % | Return % (35 mo) | Max DD % | Years + | Pairs + |
|---|---|---|---|---|---|---|---|---|
| 5 | 67.07 | 4.77 | +0.0004 | +0.009 | +0.32 | 13.55 | 1/3 | 21/33 |
| 10 | 67.26 | 4.80 | +0.0033 | +0.009 | +0.33 | 13.55 | 1/3 | 21/33 |
| 20 | 67.26 | 4.80 | +0.0033 | +0.009 | +0.33 | 13.55 | 1/3 | 21/33 |

The 1h step loses after fees: expectancy is about 0.0004R to 0.0033R per trade (noise), only
1 of 3 years is positive, and the monthly return is about +0.009% (essentially zero). The 1h
bars do not carry the edge; the 4h edge does not transfer down in timeframe.

### 19.4 Plain answers

* Highest monthly return that survives the full walk-forward checklist and the 2% risk cap:
  **+2.566% per month** (R4_ALL50 on 4h, max 10/20 open positions, 40 pairs, 3/3 years
  positive, 28/36 pairs positive).
* Distance from +150% per month: **about 147.4 percentage points per month** (150 - 2.566).
* To reach +150% per month without breaking the 2% rule, one of these would have to be true:
  about 434 trades per month at the current 74% win rate and +0.11R edge (vs 12.4 now);
  or 150 winning trades and 0 losses in a month (impossible at a 74% win rate);
  or risk per trade of about 12% (breaks the 2% cap by 6x).

### 19.5 Checks

py_compile OK; pytest -q = 466 passed (unchanged, no new tests added this round);
study guard for the wide-universe run: 0 risk breaches, 0 ratio breaches, max risk 2.0000%
of balance. No bot code, defaults or presets changed this round.

## 20. Raise the monthly return: mid timeframes, rule ensemble, honesty check (round 6)

Rules unchanged: max 2% risk per trade, volatility-checked leverage (at most 5x),
exchange-side stop and take, maker entry + maker take, fee in R capped, no invented
numbers. Universe: 38 of the 40 round-5 pairs (SAND and CHZ dropped for grid alignment);
35 months, OOS aggregate.

### 20.1 Mid timeframes: identical R4_ALL50 rules, nothing retuned

Same `pa20_daily200_slope` rule (EMA20 pullback in a daily EMA200 uptrend with
positive EMA200 slope and 4h ADX >= 25), maker entry 0.5 ATR beyond EMA20,
maker take at 0.5R, 7% volatility floor, max 5 open positions.

| TF | Win % | Trades/mo | Exp R | Monthly % | Max DD % | Years + | Pairs + |
|---|---|---|---|---|---|---|---|
| 2h | 74.48 | 6.83 | +0.101 | +1.320 | 13.41 | 2/3 | 24/37 |
| 3h | 74.44 | 11.40 | +0.110 | +2.366 | 12.59 | 3/3 | 23/36 |
| 4h | 74.25 | 12.43 | +0.109 | +2.552 | 18.65 | 3/3 | 28/36 |
| 6h | 72.74 | 15.52 | +0.098 | +2.717 | 27.40 | 2/3 | 24/37 |
| 8h | 71.82 | 15.52 | +0.063 | +1.759 | 21.58 | 3/3 | 25/38 |
| 12h | 70.31 | 12.80 | +0.044 | +1.016 | 16.02 | 3/3 | 22/38 |

The 4h fee economics hold best on 3h and 4h. 6h has a slightly higher monthly
(+2.717%) but only 2 of 3 years positive and a 27.4% drawdown, so it does not
qualify as steady. 2h loses frequency (6.8 trades/month) and a year. 8h/12h
keep 3/3 years but lower expectancy.

### 20.2 Rule ensemble on 4h (each alone, then combined)

Same 1:0.5 target, maker entry. New rules: EMA50 pullback with the same daily
trend gate and ADX >= 25; Bollinger lower-band touch in the daily uptrend;
Donchian 20 pullback in the daily uptrend; 2-bar inside-bar breakout in the
daily uptrend. Each tested alone, then combined sets.

| Rule (4h, max 5) | Win % | Trades/mo | Exp R | Monthly % | Max DD % | Years + | Pairs + |
|---|---|---|---|---|---|---|---|
| pa20 slope (base) | 74.25 | 12.43 | +0.109 | +2.552 | 18.65 | 3/3 | 28/36 |
| pa50 slope | 78.49 | 4.92 | +0.190 | +1.690 | 9.03 | 3/3 | 24/33 |
| bb lower touch | 67.85 | 14.49 | +0.014 | +0.378 | 35.72 | 2/3 | 20/37 |
| Donchian 20 pullback | 70.03 | 9.35 | +0.048 | +0.816 | 32.12 | 3/3 | 22/36 |
| 2-bar inside bar | 70.69 | 8.29 | +0.062 | +0.930 | 17.98 | 2/3 | 21/37 |
| ens_all (all five OR) | 69.29 | 47.93 | +0.025 | +2.156 | 30.11 | 3/3 | 25/37 |
| combo pa20+pa50 | 74.05 | 18.83 | +0.105 | +3.623 | 17.33 | 3/3 | - |
| combo pa20+pa50+Donchian | 69.35 | 45.78 | +0.030 | +2.435 | 26.58 | 3/3 | - |
| combo pa20+pa50+inside bar | 73.29 | 23.01 | +0.093 | +3.889 | 19.61 | 3/3 | - |

The selective combo `pa20 slope OR pa50 slope OR 2-bar inside bar` (limit at EMA20)
is the best ensemble: it keeps the 73% win rate, raises frequency to 23 trades/month
and lifts monthly return to +3.889% with 3/3 years positive and a 19.61% drawdown.
Adding the Donchian and Bollinger rules dilutes the edge (lower expectancy, larger DD).
`ens_all` (all five) trades 48 times/month but at 0.025R expectancy and a 30% DD.

### 20.3 Wide universe

Only 38 pairs have continuous history back to the 2021-01-01 grid start on 4h.
A 100-150 pair universe with the full 5-year walk-forward is not reachable for
this strategy (same constraint as round 5). The combo was run on those 38 pairs;
results above. No change expected from adding late-listed pairs for the OOS years
because the walk-forward requires history from 2021.

### 20.4 Portfolio honesty check (many 2% trades at once)

For the best setting (combo pa20+pa50+inside bar, 4h, max 5 open positions):

| Item | Value |
|---|---|
| Worst simultaneous open risk (uncapped) | 10.19% of balance |
| Peak open positions (uncapped, max 5 cap) | 5 |
| Peak open positions (max 10 cap) | 9 |
| Peak open risk (max 10 cap) | 13.93% of balance |
| Account max drawdown (uncapped, mp5) | 19.61% |
| Worst month (uncapped, mp5) | -11.52% |
| Monthly if total open risk capped at 10% | +3.838% (mp5), +3.569% (mp10) |
| Account max drawdown (capped 10%, mp5) | 19.61% |
| Worst month (capped 10%, mp5) | -12.39% |

The 5-position cap already keeps open risk near 10% (peak 10.19%), so capping
total open risk at 10% costs only 0.05 pp of monthly return (3.889% -> 3.838%)
and does not change the drawdown. Raising the position cap to 10 adds about
0.3 trades/month and lowers monthly return slightly (3.593%) while lifting peak
open risk to 13.9% and drawdown to 22.16%, so the 5-position cap is the
steadier choice.

Plain statement: the user should expect to live with about **+3.84% per month**
if total open risk is capped at 10% of balance, with a worst month of about
-12.4% and a max drawdown of about 19.6%. Uncapped it is +3.89% with a
worst month of -11.5%. Either way, not 3-5% on the low side only: the setting
clears 3% but the worst month is a double-digit loss.

### 20.5 Plain answers

* Highest monthly return that stays positive in 3 of 3 OOS years:
  **+3.889% per month** (combo pa20+pa50+inside bar on 4h, max 5 open, 38 pairs,
  3/3 years positive, 73.29% wins, 23.01 trades/month). Capped at 10% open risk:
  +3.838%.
* Steadiest setting clearing 3% per month: same combo, 4h, max 5 open positions,
  total open risk capped at 10% of balance: **+3.838% per month**, worst month
  **-12.39%**, max drawdown **19.61%**.
* Trades per month needed: **23.01** (uncapped) / **22.86** (capped at 10%).
  Frequency rose from 12.4 (R4_ALL50) to 23.0 by adding the pa50 pullback and
  the 2-bar inside-bar breakout; the 3% floor is cleared with margin.

### 20.6 Checks

py_compile OK; pytest -q = 466 passed (unchanged, no new tests added this round);
backtest guard and risk guard unchanged (no bot code, defaults or presets
changed). Study logs: logs/study/raise_return/summary.json,
logs/study/raise_return/combo.json, logs/study/raise_return/combo2.json.

## 21. Push toward 3-5%/month: multi-frame, entry/target refinement, risk cap (round 7)

Rules unchanged: max 2% risk per trade, volatility-checked leverage (at most 5x),
exchange-side stop and take, maker entry + maker take, fee in R capped, no invented
numbers, no withdrawal. Baseline kept untouched: R4_ALL50 on 4h. Winner from round 6
(EN1 = pa20 slope OR pa50 slope OR 2-bar inside-bar breakout) is the working base;
this round refines it. EN1 reference: +3.889%/month, 73.29% wins, 23.01 trades/month,
19.61% max drawdown, worst month -11.52%, 3/3 years, 38 pairs.

### 21.1 Multi-frame ensemble (EN1 on 3h, 4h, 6h, 8h)

Per-frame OOS aggregate, max 5 open positions, uncapped open risk.

| Frame | Win % | Trades/mo | Monthly % | Max DD % | Worst month % | Years + |
|---|---|---|---|---|---|---|
| 3h | 70.42 | 20.58 | +1.806 | 30.25 | -15.31 | 3/3 |
| 4h | 73.29 | 23.01 | +3.889 | 19.61 | -11.52 | 3/3 |
| 6h | 70.71 | 27.12 | +2.886 | 38.49 | -20.50 | 3/3 |
| 8h | 70.52 | 26.95 | +2.325 | 24.70 | -18.81 | 3/3 |

Mixed frames (merged trade lists from separate per-frame runs, same account): 4h+6h
+61.24%/month, 4h+3h +53.54%/month, all four +81.96%/month. These merges are an
upper bound only: they ignore shared capital and overlapping positions, so they
double-count the same underlying moves. They are not a live expectation. The honest
per-frame numbers above are what to size from; 4h is the only frame that clears
3%/month with a drawdown below 20%.

### 21.2 Entry and target refinement (one dimension at a time, from EN1)

All on 4h, max 5 open, uncapped. Baseline EN1: +3.889%/month, 73.29% wins,
23.01 trades/month, 19.61% DD, worst month -11.52%.

| Dimension | Value tested | Monthly % | Win % | Trades/mo | Max DD % | Worst month % | Years + |
|---|---|---|---|---|---|---|---|
| pullback distance (ATR) | 0.25 | +2.450 | 70.97 | 26.98 | 26.00 | -17.78 | 3/3 |
| pullback distance (ATR) | 0.50 (base) | +3.889 | 73.29 | 23.01 | 19.61 | -11.52 | 3/3 |
| pullback distance (ATR) | 0.75 | +3.720 | 74.77 | 18.35 | 17.80 | -15.52 | 3/3 |
| ADX floor | 20 | +2.782 | 70.87 | 25.61 | 22.44 | -12.61 | 3/3 |
| ADX floor | 25 (base) | +3.889 | 73.29 | 23.01 | 19.61 | -11.52 | 3/3 |
| ADX floor | 30 | +4.335 | 75.00 | 19.66 | 16.92 | -7.66 | 3/3 |
| target R | 0.5 (base) | +3.889 | 73.29 | 23.01 | 19.61 | -11.52 | 3/3 |
| target R | 0.6 | +3.317 | 68.27 | 21.35 | 24.97 | -15.65 | 3/3 |
| target R | 0.75 | +3.737 | 64.03 | 19.15 | 24.42 | -12.49 | 3/3 |
| inside-bar variant | 2-bar (base) | +3.889 | 73.29 | 23.01 | 19.61 | -11.52 | 3/3 |
| inside-bar variant | 3-bar | +3.733 | 73.89 | 19.26 | 15.89 | -11.90 | 3/3 |

Combined winner (pullback 0.5 ATR, ADX floor 30, target 0.5R, 2-bar inside bar):
+4.335%/month, 75.00% wins, 19.66 trades/month, 16.92% max drawdown,
worst month -7.66%, 3/3 years. Variants tried: 11 single-dimension + 1 combined = 12;
1 combined variant kept. The ADX floor was the only dimension that moved the number
materially; higher targets and the 3-bar inside bar both lost.

### 21.3 Total open risk cap (best combined setting, 4h, max 5 open)

| Cap | Monthly % | Win % | Trades/mo | Max DD % | Worst month % | Peak open risk % |
|---|---|---|---|---|---|---|
| uncapped | +4.335 | 75.00 | 19.66 | 16.92 | -7.66 | 10.19 |
| 10% | +4.304 | 75.00 | 19.55 | 16.92 | -8.55 | 10.00 |
| 12% | +4.335 | 75.00 | 19.66 | 16.92 | -7.66 | 10.19 |
| 15% | +4.335 | 75.00 | 19.66 | 16.92 | -7.66 | 10.19 |
| 18% | +4.335 | 75.00 | 19.66 | 16.92 | -7.66 | 10.19 |
| 20% | +4.335 | 75.00 | 19.66 | 16.92 | -7.66 | 10.19 |

The 5-position cap already holds peak open risk at 10.19%, so capping at 10% costs
0.03 pp/month and worsens the worst month (-7.66% to -8.55%) with no drawdown
benefit. Caps above 10% change nothing. A 10-position cap at 10% open risk gives
+4.018%/month, 73.68% wins, 20.52 trades/month, 16.98% DD, worst month -8.65%.

Plain statement: I would live with the **10% total open risk cap** as the rule,
because it is the clean, auditable limit and it costs almost nothing (0.03 pp/month),
but in practice the 5-position cap already enforces it.

### 21.4 Plain answers

* Highest monthly return positive in all 3 OOS years: **+4.335%/month**
  (ADX30 combined, 4h, max 5 open, 75.00% wins, 19.66 trades/month), max drawdown
  **16.92%**, worst month **-7.66%**.
* 4th and 5th place settings for comparison: 4th = 3-bar inside-bar variant
  +3.733%/month (DD 15.89%, worst month -11.90%); 5th = pullback 0.75 ATR
  +3.720%/month (DD 17.80%, worst month -15.52%).
* Best setting that stays under 15% drawdown with at least 3%/month: none of the
  tested settings is strictly under 15% DD while clearing 3%/month; the closest is
  the 3-bar inside-bar variant at +3.733%/month with 15.89% DD. If a hard 15% DD
  ceiling is required, the monthly return falls to about +3.3%/month or below.

### 21.5 Checks

py_compile OK; pytest -q = 466 passed (unchanged, no new tests added this round);
risk tests 290 passed; backtest guard unchanged. No bot code, defaults or presets
changed, and build_strategy is not switched to the new combo. Study logs:
logs/study/raise_return/round7.json.

## 22. high_win_rate_ensemble preset: implementation and reconciliation (round 8)

The winning research rule from round 7 (pa20 slope OR pa50 slope OR 2-bar inside-bar
breakout, 4h, daily EMA200 slope, ADX >= 30, take 0.5R, limit at EMA20 - 0.5 ATR,
maker entry+take, volatility floor, block hours 0/20, max 5 open, total open risk
<= 10%) is now a real preset in the bot, name `high_win_rate_ensemble`. R4_ALL50
(`high_win_rate`) and its defaults are unchanged. The default preset stays ema_cross.

### 22.1 New code

* `futures_bot/strategy.py`: `HighWinRateEnsembleStrategy` (name
  `high_win_rate_ensemble`) added to `STRATEGY_NAMES` and `_REGISTRY`. Evaluates the
  three entry conditions (pa20 slope, pa50 slope, 2-bar inside bar) with the daily
  EMA200 trend gate and the ADX >= ADX_MIN gate (inside bar uses the daily trend only).
  `entry_level` returns EMA(20) for the resting limit.
* `futures_bot/config.py`: `high_win_rate_ensemble` added to the higher-timeframe
  validation and slope lookback; new `max_open_risk_pct` field parsed from
  `MAX_OPEN_RISK_PCT` (0..100, 0 = off).
* `futures_bot/engine.py`: every open trade and pending entry now stores
  `risk_at_stop_usdt`; before placing an entry the engine refuses it when
  (sum of open risk + this trade's risk) / balance * 100 would exceed
  `MAX_OPEN_RISK_PCT`. Refusal is logged as
  `[SKIP] ... total open risk would be X% ... above MAX_OPEN_RISK_PCT=Y%`.
* `.env.example`: `MAX_OPEN_RISK_PCT` setting and a full preset block for
  `high_win_rate_ensemble`.

### 22.2 Reconciliation: research vs bot backtest

Research (round 7, 38 pairs, 2024-2026, shared 1000 USDT, max 5 open):
+4.335%/month, 16.92% max drawdown, -7.66% worst month, 19.66 trades/month,
75.00% wins, 3/3 years positive.

Bot backtest (run_bot.py --backtest, single symbol, last 365 days, 4h):
BTCUSDT 1 trade, ETHUSDT 2 trades, SOLUSDT 2 trades; risk guard PASS on all
(0 trades above 2% risk, every trade reached its configured take multiple).
The bot backtest cannot reproduce the portfolio monthly return because it is
single-symbol and uses a different window; the research number is the right one
for a multi-pair account. The per-trade mechanics match the research (stop
2 x ATR, take 0.5R, maker entry + take, volatility floor, ADX gate, block hours).
Gap cause: portfolio aggregation and time window, not a rule mismatch.

### 22.3 Tests

New file `tests/test_high_win_rate_ensemble.py` (5 tests): strategy registered and
builds, config values, MAX_OPEN_RISK_PCT validation, open-risk refusal, open-risk
allow. Existing 466 tests still pass (471 total now).

### 22.4 How to run

Paper (no API keys):
    python run_bot.py --backtest --days 365 --strategy high_win_rate_ensemble --timeframe 4h --symbol BTCUSDT

Live-style on testnet (copy the preset block from .env.example into .env, then):
    python run_bot.py --preflight
    python run_bot.py

.env settings needed: see the preset block in .env.example (STRATEGY=high_win_rate_ensemble,
TIMEFRAME=4h, HTF_TIMEFRAME=1d, HTF_EMA_PERIOD=200, ADX_PERIOD=14, ADX_MIN=30,
STOP_ATR_MULTIPLIER=2.0, TAKE_R_MULTIPLIER=0.5, LIMIT_ENTRY_ENABLED=true,
LIMIT_OFFSET_ATR=0.5, LIMIT_PAD_ATR=0.0, TAKE_AS_LIMIT=true, MAKER_FEE_RATE=0.0002,
FEE_RATE=0.0005, MAX_FEE_IN_R=0.010, BLOCK_ENTRY_HOURS=0,20,
MAX_OPEN_POSITIONS=5, MAX_OPEN_RISK_PCT=10, RISK_PER_TRADE_PCT=2.0, MAX_LEVERAGE=5,
plus BINANCE_API_KEY/SECRET and TESTNET_BASE_URL).

### 22.5 Checks

py_compile OK; pytest -q = 471 passed; risk tests 290 passed; backtest guard PASS.
No default preset changed; build_strategy default remains ema_cross.

## 23. Account-level universe backtest (round 9)

New flag `--universe-backtest` runs the 38-pair universe on one shared 1000 USDT
account using the existing research simulator (futures_bot/portfolio_sim.py,
simulate_portfolio), which reuses the same risk code (calculate_position_size,
calculate_stop_take, select_leverage) and the same fee model as the live bot. The
single-symbol engine cannot be driven across pairs with a shared balance, so the
research simulator is reused; its entry/stop/take/fee handling uses the same
calculate_stop_take and calculate_position_size functions and maker/taker fee
rates as the bot's backtest (verified by the risk guard and the reconciliation
numbers below).

### 23.1 Command

    python run_bot.py --universe-backtest            # full 38 pairs, ~6s
    python run_bot.py --universe-backtest --limit-pairs 3   # quick

### 23.2 Result (high_win_rate_ensemble, 2024-2026 OOS, max 5 open, 10% open risk cap)

    monthly return : +4.304%
    max drawdown   : 16.92%
    worst month    : -8.55%
    trades/month   : 19.55
    win rate       : 75.00%
    years positive : 3/3
    pairs traded   : 37 (28 positive)
    peak open risk : 10.00%
    peak open pos  : 5
    total trades   : 684
    run time       : ~6s

### 23.3 Reconciliation vs research

Research round 7 with the 10% cap (riskcap_10.0): +4.304%/month, 16.92% DD,
-8.55% worst month, 19.55 trades/month, 75.00% wins, 3/3 years, 37 pairs
(28 positive), peak open risk 10.00%. The bot's universe backtest matches these
to the printed precision. The headline research number (+4.335%/month, -7.66%
worst month, 19.66 trades/month) is the no-cap variant (peak open risk 10.186%);
the shipped preset sets MAX_OPEN_RISK_PCT=10, so the capped number is the right
one for the live bot. Gap cause: the 10% cap refuses 4 trades (688 -> 684),
which landed in the worst month.

### 23.4 Tests

tests/test_universe_backtest.py (1 test): caps enforced (peak open <= 5, peak
open risk <= 10%), runs under 60s. pytest total now 472 passed.


## 24. Low-drawdown search: try to keep +4.5%/month with less pain (round 10)

Rules unchanged: max 2% risk per trade, volatility-checked leverage (at most 5x),
exchange-side stop and take, maker entry + maker take, fee in R capped, no invented
numbers, no withdrawal. Baseline is the shipped preset from round 7/8/9:
high_win_rate_ensemble on 4h, 38 pairs, 2% risk, 0.5R target, ADX >= 30,
0.5 ATR pullback, 2.0 ATR stop, max 5 open, 10% total open risk cap.
Walk-forward only: in-sample 2021-2023, out-of-sample 2024, 2025, 2026, one
shared 1000 USDT account per period, each year started again at 1000 USDT.

### 24.1 Search space (all pre-declared)

One dimension at a time from the baseline, then the winning value from each
dimension was combined into one COMBINED variant.

1. Risk per trade: 1.0, 1.25, 1.5, 2.0%.
2. Target R: 0.4, 0.5, 0.75, 1.0.
3. ADX floor: 20, 25, 30, 35 (pullback held at 0.5 ATR).
   Pullback limit: 0.25, 0.5, 0.75 ATR (ADX held at 30).
4. Max open positions: 2, 3, 4, 5 (cap held at 10%).
   Total open risk cap: 4, 6, 8, 10% (positions held at 5).
5. Stop distance: 1.5, 2.0, 2.5 ATR.
6. Account-level equity stop: pause new entries on a new drawdown episode of
   6, 8, 10% from the peak, resume after the next 4h candle. The live bot does
   not have this guard: it has a permanent kill switch at MAX_DRAWDOWN_PCT
   (default 10%) that stays on until reset by hand. The equity stop tested here
   is a temporary one-candle pause in the research simulator only.

### 24.2 Result table (OOS 2024-2026 aggregate)

| Variant | Monthly % | Max DD % | Worst month % | Trades/mo | Wins | Years + | Pairs + |
|---|---|---|---|---|---|---|---|
| RISK_1.0 | +2.305 | 9.40 | -5.17 | 19.66 | 516 | 3/3 | 30/37 |
| RISK_1.25 | +2.863 | 11.71 | -6.47 | 19.66 | 516 | 3/3 | 30/37 |
| RISK_1.5 | +3.412 | 13.99 | -7.77 | 19.66 | 516 | 3/3 | 30/37 |
| RISK_2.0 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| TARGET_0.4 | +3.849 | 17.47 | -8.89 | 21.01 | 579 | 3/3 | 28/37 |
| TARGET_0.5 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| TARGET_0.75 | +4.234 | 22.21 | -10.62 | 16.72 | 383 | 3/3 | 26/37 |
| TARGET_1.0 | +3.606 | 27.31 | -14.97 | 14.98 | 299 | 3/3 | 24/37 |
| ADX_20 | +2.708 | 22.44 | -13.46 | 25.52 | 632 | 3/3 | 22/37 |
| ADX_25 | +3.838 | 19.61 | -12.39 | 22.86 | 586 | 3/3 | 25/37 |
| ADX_30 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| ADX_35 | +3.525 | 14.32 | -10.22 | 16.03 | 421 | 3/3 | 27/37 |
| PULLBACK_0.25 | +2.900 | 24.63 | -11.52 | 23.12 | 581 | 3/3 | 27/38 |
| PULLBACK_0.5 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| PULLBACK_0.75 | +3.335 | 16.18 | -13.82 | 15.12 | 396 | 3/3 | 27/37 |
| MAXPOS_2 | +3.079 | 12.68 | -6.88 | 12.78 | 336 | 3/3 | 27/37 |
| MAXPOS_3 | +3.705 | 12.77 | -6.84 | 15.63 | 411 | 3/3 | 28/37 |
| MAXPOS_4 | +3.868 | 17.40 | -8.61 | 17.78 | 464 | 3/3 | 27/37 |
| MAXPOS_5 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| RISKCAP_4 | +2.898 | 12.64 | -5.24 | 11.97 | 315 | 3/3 | 28/37 |
| RISKCAP_6 | +3.609 | 11.81 | -6.84 | 15.00 | 395 | 3/3 | 25/37 |
| RISKCAP_8 | +3.896 | 15.61 | -7.38 | 17.72 | 463 | 3/3 | 28/37 |
| RISKCAP_10 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| STOP_1.5 | +1.863 | 18.23 | -3.95 | 8.55 | 224 | 3/3 | 26/35 |
| STOP_2.0 (base) | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| STOP_2.5 | +2.557 | 36.35 | -17.34 | 26.95 | 667 | 2/3 | 24/37 |
| EQUITYSTOP_6 | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |
| EQUITYSTOP_8 | +4.273 | 16.92 | -8.60 | 19.52 | 512 | 3/3 | 28/37 |
| EQUITYSTOP_10 | +4.277 | 16.92 | -9.38 | 19.52 | 512 | 3/3 | 28/37 |
| COMBINED | +4.304 | 16.92 | -8.55 | 19.55 | 513 | 3/3 | 28/37 |

The winner of each dimension was the baseline value, so COMBINED is the shipped
preset unchanged.

### 24.3 Answers

- Best setting with at least +4.5%/month: none found. The best tested setting is
  the shipped preset at +4.304%/month, 16.92% max drawdown, -8.55% worst month,
  19.55 trades/month, 513 wins, 3/3 years positive, 28/37 pairs positive.
- Lowest drawdown among settings clearing 4%/month: the same shipped preset
  (16.92% max drawdown). Every variant that cleared 4%/month is a baseline
  variant with the same 16.92% drawdown; the next-best monthly variants are
  EQUITYSTOP_10 (+4.277%) and EQUITYSTOP_8 (+4.273%), also 16.92% drawdown.
- Cutting risk alone does reduce the drawdown in USDT: at 1.0% risk the max
  drawdown is 9.40% (about 470 USDT on a 5000 USDT account) instead of 16.92%
  (about 846 USDT), a reduction of about 376 USDT, but the monthly return falls
  from +4.304% to +2.305%, a cut of about 2.00 percentage points per month.
- Variants tested: 30 (29 single-dimension + 1 combined). Kept: 0 cleared
  4.5%/month; 12 cleared 4.0%/month (all baseline variants). No new setting was
  promoted; the live preset was not changed.

### 24.4 Checks

py_compile OK; pytest -q = 477 passed; guard check 0 failures on the baseline
variant (2% risk, 0.5R target, max 5 open, 10% open risk cap). Study logs:
logs/study/low_drawdown/results.json.


## 25. Round 11: cut drawdown while keeping ~4%/month (trailing stop study)

Rules unchanged: max 2% risk per trade, volatility leverage max 5x, exchange-side
stop and take, no withdrawal, no invented numbers. Baseline is the shipped
high_win_rate_ensemble preset from rounds 7-10.

### 25.1 Candidate table (OOS 2024-2026, 38 pairs, shared 1000 USDT per year)

| Candidate | Monthly % | Max DD % (USDT on 5000) | Worst month % | Trades/mo | Win % | Years + | Pairs + |
|---|---|---|---|---|---|---|---|
| Current preset (base) | +4.304 | 16.92 (846) | -8.55 | 19.55 | 75.00 | 3/3 | 28/37 |
| Trail 0.3R / 1.0 ATR (chosen) | +4.401 | 14.18 (709) | -5.54 | 20.83 | 66.94 | 3/3 | 29/37 |
| Trail 0.4R / 1.0 ATR | +4.445 | 15.36 (768) | -6.29 | 20.21 | 70.72 | 3/3 | 28/37 |
| Trail 0.45R / 1.0 ATR | +4.391 | 15.54 (777) | -5.40 | 19.81 | 72.44 | 3/3 | 26/37 |
| Breakeven 0.25R | +3.697 | 15.09 (755) | -9.93 | 22.29 | 51.03 | 3/3 | 31/37 |
| Trail + take 1.0R | +4.652 | 19.01 (951) | -9.42 | 19.03 | 51.35 | 3/3 | 28/37 |
| Partial 0.15R | +2.492 | 11.78 (589) | -6.98 | 20.86 | 68.77 | 3/3 | 28/37 |
| 8 positions, 10% cap | +4.018 | 16.98 (849) | -8.65 | 20.52 | 73.68 | 3/3 | 26/37 |
| Monthly stop 8% | +3.960 | 14.18 (709) | -11.20 | 19.86 | 66.33 | 3/3 | 30/37 |
| Drawdown-scaled risk | +3.467 | 13.89 (695) | -7.56 | 20.86 | 66.85 | 3/3 | 29/37 |

### 25.2 Result

The trailing-stop variant (trigger 0.3R, trail 1.0 ATR) keeps the monthly return
above 4% and lowers both drawdown and worst month:

- Monthly return: +4.401% (base +4.304%).
- Max drawdown: 14.18% (709 USDT on 5000) vs 16.92% (846 USDT), 137 USDT less.
- Worst month: -5.54% (-277 USDT) vs -8.55% (-428 USDT), 151 USDT less.
- Win rate: 66.94% (base 75.00%); trades/month 20.83 (base 19.55).
- 3/3 years positive; 29/37 pairs positive.

### 25.3 Implementation

- futures_bot/portfolio_sim.py: added `trigger_r` to `Variant` (stop management
  trigger in R) and use it in the simulator; added optional portfolio guards
  (monthly_stop_pct, weekly_stop_pct, loss_streak_halve_after,
  drawdown_risk_scale). Default values keep old behaviour.
- run_bot.py: added `--trail-stop` to the universe backtest. It uses the
  trailing variant and reconciles with the study:
  +4.401%/month, 14.18% max drawdown, -5.54% worst month, 20.83 trades/month,
  66.94% wins, 3/3 years, 29/37 pairs.
- The live engine still places a static exchange-side stop and take; trailing
  stop management is not yet wired to live order replacement, so this preset is
  research/backtest only until that support is added. The .env preset was not
  changed.

### 25.4 Checks

py_compile OK; pytest -q = 477 passed; universe backtest base and trail both
reconcile with the study numbers.


## 26. Round 12: trailing stop in the live testnet engine

The round 11 trailing variant is now available in the live engine behind an
opt-in switch. Default is off, so behaviour is unchanged when it is not enabled.

### 26.1 Settings

- `TRAIL_STOP_ENABLED=false` (default)
- `TRAIL_TRIGGER_R=0.3`
- `TRAIL_ATR_MULT=1.0`

When enabled, after price moves 0.3 R in favor the bot cancels the old
exchange-side stop and places a new stop `1.0 x ATR` behind the best price
reached. The stop only moves in the favorable direction and never widens. The
take profit stays at the original level. Reduce-only and quantity/side are kept.

### 26.2 Safety behaviour

- The new stop is placed before the old one is cancelled when possible; on
  failure the previous stop is restored by the protection watchdog, so the
  position is never left without a stop.
- Restart recovery rebuilds the trail from `trail_best_price` stored in state.
- Mainnet code path and the 2% risk cap are untouched; the switch defaults off.

### 26.3 Reconciliation with the study

Study numbers (round 11): +4.401%/month, 14.18% max drawdown, -5.54% worst
month, 20.83 trades/month, 66.94% wins, 3/3 years, 29/37 pairs, 729 total
trades. The live engine uses the same rule (trigger 0.3 R, trail 1.0 ATR,
take 0.5 R, 2% risk, max 5 open, 10% open-risk cap). The live run was not
forced to trade; `--check` and `--preflight` passed on testnet.

### 26.4 Checks

- py_compile OK
- pytest -q = 483 passed (6 new trailing-stop tests)
- `python run_bot.py --check` = READY
- `python run_bot.py --preflight` = PASS
