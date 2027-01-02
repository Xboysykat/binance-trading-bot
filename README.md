# Binance Futures Trading Bot (simple risk-first bot)

A small Python bot for **Binance USDⓈ-M Futures**. It starts on the **Binance Futures testnet**
(paper funds). Live trading is off until you turn it on with an explicit confirmation phrase.

> This software is for learning and testing. It can lose money. Futures trading with leverage is
> high risk. Only use money you can afford to lose.

---

## 1. What it does

* Watches the pairs you choose (default: `BTCUSDT`, `ETHUSDT`) on one candle size (default: `15m`).
* Looks for an entry signal on **closed candles only**. The entry rule is pluggable (see
  [section 9](#9-settings-env)); the default is EMA(9) crossing EMA(21).
* Before every trade it measures volatility (ATR and the recent price swing).
* It picks a conservative leverage for that volatility, then calculates the stop loss,
  take profit and order size.
* It sends the entry order, then **immediately** places the stop loss and take profit
  **on Binance** (`STOP_MARKET` and `TAKE_PROFIT_MARKET` with `closePosition=true`).
  These orders stay on Binance even if your internet or computer goes down.
* It logs every signal, decision, trade and reason to files in `logs/`.
* It stops trading when a safety rule hits (daily loss limit, loss streak, drawdown).

No indicator library is needed. It only uses `requests` and `python-dotenv`.

---

## 2. The risk rules (fixed and tested)

| Rule | Value | Notes |
|---|---|---|
| Risk-to-reward | **1:2** | Take profit is 2x the stop-loss distance from entry. |
| Risk per trade | **max 2% of balance** | Order size = risk amount / stop distance. Fees are included in the risk. Higher leverage never raises the risk. |
| Stop distance | `1.5 x ATR(14)` by default | Configurable with `STOP_ATR_MULTIPLIER`. |
| Leverage | **max 5x**, less when volatility is high | See the ladder below. |
| Daily loss limit | 5% of the day-start balance | No new trades until the next UTC day. |
| Kill switch | 3 losses in a row, or 10% drawdown from peak balance | Stays on until you reset it by hand. |

### Leverage ladder (why the bot picked that leverage)

The bot computes two numbers as a percent of price:

* **ATR%** = ATR(14) / price * 100 (how far one candle usually travels)
* **Swing%** = (highest high - lowest low of the last 14 candles) / price * 100

It uses the **higher** of the two as "volatility":

| Volatility (% of price) | Leverage (with a 5x cap) |
|---|---|
| under 0.75% (low) | 5x |
| 0.75% to under 1.50% (normal) | 3x |
| 1.50% to under 3.00% (high) | 2x |
| 3.00% or more (very high) | 1x |

Every decision is written to the log, for example:

```
[LEVERAGE] BTCUSDT: 3x. Volatility is 1.10% of price (normal). ATR is 0.42% of price and the
recent swing is 1.10% of price; the higher value (1.10%) is used. Ladder for a 5x cap: under
0.75% -> 5x, under 1.50% -> 3x, under 3.00% -> 2x, 3.00% or more -> 1x. Chosen leverage: 3x.
```

### Position size example

Balance 1000 USDT, risk 2% = 20 USDT. Entry 100, stop 99 (distance 1), taker fee 0.05%:

```
qty = 20 / (1 + 0.0005 * (100 + 99)) = 19.90 units
Loss at stop = 19.90 * 1 + fees = 20 USDT = exactly 2% (never more)
```

If 2x leverage cannot support that quantity with your balance, the bot **reduces the quantity**,
so the risk goes down instead of up.

---

## 3. What you need

* Python 3.10 or newer.
* A Binance account (for live) and a **Binance Futures Demo Trading** account (for testnet).
* A computer, VPS or server that stays **switched on and connected to the internet**.
  The bot is only alive while it runs. If you close the laptop, the bot stops opening new trades.
  (Stop-loss and take-profit orders already placed on Binance still work.)
* A network that can reach Binance. If Binance blocks your country, the API answers HTTP 451 and
  the bot cannot connect. Run it on a server in a supported region in that case.

---

## 4. Setup

```bash
# 1. Go to the project folder
cd binance-futures-bot

# 2. Create a virtual environment (recommended)
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Create your local settings file
cp .env.example .env             # Windows: copy .env.example .env
# Then edit .env and add your API keys (see below).
```

`.env` is listed in `.gitignore`. Never commit it. Never share it. Never paste your keys into chat.

---

## 5. Create your Binance API key safely

The bot only needs permission to **read** and **trade futures**. It never asks for withdrawal
permission and it contains no withdrawal code.

### Testnet key (use this first)

1. Go to the Binance Futures Demo Trading site: <https://demo.binance.com> and log in.
2. Open **API Management** (account icon, or <https://demo.binance.com/en/my/settings/api-management>).
3. Click **Create API**, choose **System generated** (HMAC SHA256), give it a name like `test-bot`.
4. Copy the API Key and Secret Key into your `.env`:

   ```env
   BOT_MODE=testnet
   BINANCE_API_KEY=your_testnet_key_here
   BINANCE_API_SECRET=your_testnet_secret_here
   ```

5. Demo trading funds are paper money. The bot defaults to the host
   `https://testnet.binancefuture.com`. If your demo key is refused, set
   `TESTNET_BASE_URL=https://demo-fapi.binance.com` in `.env` and try again.

### Live key (only after testnet works well)

1. Log in to Binance, open **API Management** (Profile -> API Management).
2. Click **Create API** -> **System generated** -> name it (for example `futures-bot`).
3. Open **Edit restrictions**:
   * Enable **Read** and **Enable Futures**. Nothing else is needed.
   * Leave **Enable Withdrawals** OFF. Never turn it on.
   * Optional but good: restrict access to your server IP address.
4. Save the API Key and Secret Key in `.env`, in your own editor. Do not send them to anyone,
   and do not paste them into a chat.

The bot shows only the mode and host in its logs. API keys are sent only in the signed request
header and are never printed.

---

## 6. Run it on testnet

```bash
# Read-only check: connection, key permissions, account mode, balance, filters
python run_bot.py --check

# Preflight (no orders sent): keys, testnet host, filters, fees, risk cap, kill switch
python run_bot.py --preflight

# Start the bot (testnet is the default)
python run_bot.py
```

`--check` should print your testnet balance and "Hedge mode: no (One-way mode)".
If it says Hedge mode, switch the futures account to **One-way** mode in Binance settings.

If the testnet account holds an unrealistic balance, set `SIZING_BALANCE_USDT=1000` in `.env`.
The bot then sizes trades from that value, but still prints and guards against the real balance.
This setting is refused on any mainnet base URL.

Prove the order path with `python run_bot.py --testnet-selftest`. It runs on testnet only,
places one minimum-notional BTCUSDT order with exchange-side stop and take, reads them back,
then closes and cancels everything.

The bot needs the account in **One-way mode** (not Hedge mode).

What you will see while it runs:

```
2026-12-30 10:00:00 UTC | INFO     | [BTCUSDT] Candle 2026-12-30 09:45 UTC closed at 60123.4000: no signal from EMA(9) cross EMA(21). ATR 180.2000 (0.30% of price). No trade.
2026-12-30 10:15:00 UTC | INFO     | [SIGNAL] BTCUSDT LONG: EMA(9) cross EMA(21) fired on the closed 15m candle (2026-12-30 10:00 UTC).
2026-12-30 10:15:00 UTC | INFO     | [LEVERAGE] BTCUSDT: 3x. Volatility is 1.10% of price (normal). ...
2026-12-30 10:15:00 UTC | INFO     | [PLAN] BTCUSDT LONG: entry ~60123.4000 | stop 59853.2000 (-0.45%) | take 60663.8000 (+0.90%) | R:R 1:2.00 ...
2026-12-30 10:15:00 UTC | INFO     | [SIZE] BTCUSDT: risk budget 20.00 USDT (2.00% of 1000.00 USDT balance). ... Loss at stop incl. fees 19.95 USDT (2.00% of balance).
2026-12-30 10:15:00 UTC | INFO     | [TRADE OPEN] BTCUSDT LONG | qty 0.031 | entry 60123.4000 | STOP 59853.2000 | TAKE 60663.8000 | R:R 1:2.00 | leverage 3x | risk 19.95 USDT (2.00%) | stop order 123 | take order 124.
```

Useful commands:

```bash
python run_bot.py --once          # run one loop and exit (quick test)
python run_bot.py --reset-kill    # reset the kill switch after fixing the cause
```

Stop the bot with `Ctrl+C`.

---

## 7. Go live (real money) - only when you are ready

Live mode is a deliberate opt-in. You must set **both** lines in `.env`:

```env
BOT_MODE=live
BOT_LIVE_CONFIRM=YES_I_UNDERSTAND_REAL_MONEY_RISK
BINANCE_API_KEY=your_live_key_here
BINANCE_API_SECRET=your_live_secret_here
```

Without the exact confirmation phrase the bot refuses to start in live mode.

Before going live:

1. Run the paper backtest and read [TESTING.md](TESTING.md). The default strategy currently loses
   money in the backtest, so do not start live trading with it without a better strategy.
2. Run on testnet for at least a few days and read the logs.
3. Start with a small balance. The bot risks up to 2% per trade per pair. With two pairs open
   at the same time, the total risk can reach 4%.
4. Check the first live trade in the Binance app: entry, stop loss and take profit orders must
   all be visible.
5. Never enable withdrawal permission on the API key.

---

## 8. Paper backtest (no API keys needed)

Test the strategy on real Binance market data before using even testnet keys. The backtest uses
**the same strategy, risk and sizing code** as the live bot. It simulates entries at the next
candle open, fees, and stop/take hits. It downloads public klines from Binance's public data
portal (`data.binance.vision`) and caches them in `.cache/`.

```bash
# Last 30 complete UTC days on the default timeframe (15m)
python run_bot.py --backtest --days 30 --symbol BTCUSDT

# Both pairs, 180 days, 500 USDT starting balance
python run_bot.py --backtest --days 180 --symbol BTCUSDT,ETHUSDT --balance 500

# Another timeframe, strategy or end date
python run_bot.py --backtest --days 90 --symbol ETHUSDT --timeframe 1h --end-date 2026-11-30
python run_bot.py --backtest --days 30 --symbol BTCUSDT --strategy ema_htf

# Fixed variant comparison: in-sample (older 70%) vs out-of-sample (newest 30%), 365 days
python tools/compare_variants.py --days 365 --symbols BTCUSDT,ETHUSDT --balance 1000

# 6-year walk-forward test: 10 liquid pairs, 4 new strategy ideas, 2021-2022 in-sample, 2023-2026 untouched
python tools/walkforward.py

# Portfolio study: 38 pairs, 1d/4h/15m/5m, wide stops vs high frequency, 2021-2023 in-sample,
# 2024/2025/2026 untouched (downloads public archives on the first run, then caches them)
python tools/portfolio_walkforward.py

# Short-timeframe win-rate study (15m / 1h / 5m, six fixed variants), 2021-2023 in-sample,
# 2024/2025/2026 out-of-sample, per-month wins/losses and up/down days
python tools/winshape_walkforward.py --skip-fetch

# Reward-ratio curve (1:0.5 to 1:3) on 1h/4h plus three 1:2 win-rate lift tests
python tools/reward_curve.py --skip-fetch

# What 15-20% per month needs at 2% risk and 1:2 reward (math only)
python tools/monthly_target.py
```

Options: `--days`, `--symbol` (repeat it or use commas; default: `SYMBOLS`), `--timeframe`,
`--strategy`, `--balance` (default 1000), `--end-date` (default: yesterday UTC), `--data-url`,
`--cache-dir`.

It prints a result table: trades, win rate, total R, average win and loss in R, the biggest risk
at entry as a percent of balance (and of the starting balance), max drawdown, and the number of
trades that broke the 2% cap or the 1:2 ratio (both must be 0). If any trade breaks a rule, the
command exits with code 1. Full results (metrics plus every trade) are saved in
`logs/backtest/<symbol>_<timeframe>_<days>d_<end>.json`.

The backtest does not apply the live kill switch or daily loss limit, so the strategy itself can be
measured. It also does not model gaps or slippage through the stop. Read [TESTING.md](TESTING.md)
for the current results: **no strategy in this repository has an edge**. The default EMA 9/21
cross loses money, and 7 standard alternatives (higher timeframes, trend filter, chop filter,
wider stop, Donchian breakout) were tested in-sample and out-of-sample and none held up. A
second 6-year walk-forward test on 10 liquid pairs (trend pullback, volume breakout, range mean
reversion, cross-sectional momentum) also found no edge out of sample, and the math of a 15-20%
monthly target is in [TESTING.md](TESTING.md) sections 9-10.

---

## 8b. Telegram alert bot (separate tool)

`alert_bot/` is a separate, small Telegram alert tool built from a user's RSI + MACD + EMA
script. It uses public WebSocket klines, REST warm-up, a JSON state file, and sends clear
alerts with the signal reason. It can also run a paper account, or testnet orders with
exchange-side stop and take. Default is alert mode (no orders, no API keys).

```bash
python -m alert_bot --check        # validate settings and warm-up, then exit
python -m alert_bot                # start the alert bot (needs TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID in .env)
python -m alert_bot.backtest       # backtest the alert rules on real klines
```

Read [alert_bot/README.md](alert_bot/README.md) for BotFather steps, the chat id, modes and
settings. Honest result (TESTING.md section 12): the original rule sent 0 signals in 7 years,
and no fixed rule has an edge out of sample. **Use it as alerts only, not with real money.**

---

## 8d. Short-timeframe win-rate study (no config found)

`tools/winshape_walkforward.py` (TESTING.md section 14) searched 15m, 1h and 5m for a rule
that could give about one trade a day with roughly 20 wins and 10 losses per month (66.7% wins
at 1:2). Six fixed variants were tested on the same 38 pairs, with the same risk rules and
0.05% fee per side. **None survived out of sample.** The best out-of-sample win rate was
**35.6%** (1h EMA20 pullback + daily EMA200 filter: 43 wins and 78 losses per month, return
-19.4% over 35 months). No variant had a single month with 20+ wins and 10 or fewer losses.
No new strategy or preset was added from that study. Full per-month data:
`logs/winshape_monthly.csv`.

The next study (`tools/reward_curve.py`, TESTING.md section 15) tested where a 70% win rate
exists: reward ratios from 1:0.5 to 1:3 on 1h and 4h, plus three 1:2 lift attempts. **The best
1:2 win rate that survives all walk-forward checks is 38.7%** (4h, partial exit). **No setting
reaches 70% pooled out of sample.** The closest is 1:0.5 on 4h at 68.1%, which still loses
-40.3% over 35 months because it is below its 68.2% break-even after fees. At 1:2 the 4h EMA20
pullback + daily EMA200 rule made +2.37% per month out of sample and is wired as the optional
`ema20_pullback_daily` preset in section 8e.

The fee-wall study (`tools/fee_wall.py`, TESTING.md section 16) then cut the cost per trade
with maker limit entry+take and wider stops at 1:0.5 and 1:1. The best out-of-sample result is
**69.8% wins and +4.34% per month** (4h EMA20 pullback, stop 2 x ATR, take 1:0.5, maker
entry+take): still just below 70%, and it needs limit entries and a take below 1:2 that the
live bot does not support. No setting reached 70% OOS and made money. **Nothing new is
selectable**; `.env.example` and the live 1:2 rule are unchanged.

The fill-stress study (`tools/fee_fill_lift.py`, TESTING.md section 17) then tested the maker
fills. The 69.8% base setting does **not** survive worse fills: it drops to 67.7% wins /
+1.65% per month with 0.05xATR extra penetration and loses money at 0.10xATR. A stacked rule
(4h EMA20 pullback limit 0.5xATR below EMA20, stop >= 7% volatility floor, daily EMA200 slope
+ 4h ADX>=25 gate, skip 00:00/20:00 UTC entries, maker entry+take, take 1:0.5) reached
**74.25% wins and +2.55% per month** OOS (73.70% / +1.87% per month at 0.10xATR strict fill;
69.51% / +0.46% per month at 0.25xATR). It is the best of 88 variants tried and trades only
12.4 times a month; on the other 19 pairs it got 76.24% wins. **Still nothing new is
selectable**; `.env.example` is unchanged.

---

## 8c. Best effort preset (paper / testnet only)

The portfolio walk-forward study (`tools/portfolio_walkforward.py`, [TESTING.md](TESTING.md)
section 13) tested wide-stop trend following on 38 pairs (1d and 4h) and high-frequency rules
on 15m (38 pairs) and 5m (20 pairs), all on one 1000 USDT account with the same risk rules.
Result: **the best out-of-sample rule makes +0.82% per month** (W2: 4h Donchian(55) breakout
plus a daily EMA(200) trend filter, stop 3 x ATR, 1:2 take). That is **18-24 times smaller
than 15-20% per month**. High frequency lost everything: fees were 0.07-0.19R per trade.

`STRATEGY=donchian_daily` is wired in as the "best effort" preset. It is selectable with
`--strategy donchian_daily` or the `.env` lines below (also at the bottom of `.env.example`):

```ini
STRATEGY=donchian_daily
TIMEFRAME=4h
HTF_TIMEFRAME=1d
HTF_EMA_PERIOD=200
DONCHIAN_LOOKBACK=55
STOP_ATR_MULTIPLIER=3.0
MAX_OPEN_POSITIONS=5
SYMBOLS=BTCUSDT,ETHUSDT,XRPUSDT,ADAUSDT,LINKUSDT,LTCUSDT,TRXUSDT,ETCUSDT,XLMUSDT,BCHUSDT,BNBUSDT,DOGEUSDT,ATOMUSDT,ALGOUSDT,VETUSDT,THETAUSDT,COMPUSDT,ZECUSDT,DASHUSDT,XTZUSDT,NEOUSDT,KAVAUSDT,BATUSDT,SOLUSDT,DOTUSDT,AVAXUSDT,UNIUSDT,FILUSDT,NEARUSDT,AAVEUSDT,SUSHIUSDT,YFIUSDT,MKRUSDT,EGLDUSDT,ENJUSDT,GRTUSDT,CRVUSDT,SNXUSDT
```

How it behaves (2024-2026 out of sample, 1000 USDT, fresh start each year):

| Measure | W2 result |
|---|---|
| Monthly rate | **+0.82% per month** (33.0% over 35 months) |
| Yearly | 2024 **-13.0%**, 2025 +22.6%, 2026 (Jan-Nov) +24.7% |
| Trades | 14.7 per month, 37.6% win rate, 0.098R average |
| Drawdown | 46.5% (worst year) |
| Losing months | 17 of 35, worst month **-23.1%** |
| Longest losing streak | 16 trades |

Warnings (read before running):

* **Paper/testnet only. No 15-20% strategy was found.** Do not expect this to pay you.
* The main bot's **daily loss limit (5%) and kill switch (3 losses in a row, about -6% at 2%
  risk) stay active** and they will cut a good run too: in the 2024-2026 test the kill-switch
  rule fired **78 times** (first on 2024-01-03, about twice a month); reset with
  `python run_bot.py --reset-kill`. The daily loss limit was hit on 5 days.
* The bot opens one position per symbol and stops at `MAX_OPEN_POSITIONS=5` (0 = no cap).
  The backtest assumes entry at the next 4h candle open, no slippage and no funding fees.
* The strategy needs 1212 closed 4h candles (about 202 days) of history for the daily EMA(200).
  Binance returns at most 1498 closed candles per request, so 4h + 1d works; 15m + 1d is refused.

---

## 8e. Reward-ratio study preset: `ema20_pullback_daily` (paper / testnet only)

The reward-ratio study ([TESTING.md](TESTING.md) section 15) found one 1:2 rule that passed
the walk-forward checks on 4h: **EMA(20) pullback reclaim + daily EMA(200) trend filter, stop
2 x ATR(14), take 1:2**. Out of sample 2024-2026 it made **+126.7% over 35 months (2.37% per
month)** on 1000 USDT, with **38.4% win rate**, 29.0 trades/month, 36.5% worst-year drawdown,
and 3 of 3 years positive (2024 +10.2%, 2025 +49.6%, 2026 Jan-Nov +37.6%). 25 of 38 pairs were
positive. **This is NOT a 70% win rate and NOT 15-20% per month.** Naming, entry rule and
settings were fixed before the run; nothing was tuned.

```ini
STRATEGY=ema20_pullback_daily
TIMEFRAME=4h
HTF_TIMEFRAME=1d
HTF_EMA_PERIOD=200
STOP_ATR_MULTIPLIER=2.0
MAX_OPEN_POSITIONS=5
SYMBOLS=BTCUSDT,ETHUSDT,XRPUSDT,ADAUSDT,LINKUSDT,LTCUSDT,TRXUSDT,ETCUSDT,XLMUSDT,BCHUSDT,BNBUSDT,DOGEUSDT,ATOMUSDT,ALGOUSDT,VETUSDT,THETAUSDT,COMPUSDT,ZECUSDT,DASHUSDT,XTZUSDT,NEOUSDT,KAVAUSDT,BATUSDT,SOLUSDT,DOTUSDT,AVAXUSDT,UNIUSDT,FILUSDT,NEARUSDT,AAVEUSDT,SUSHIUSDT,YFIUSDT,MKRUSDT,EGLDUSDT,ENJUSDT,GRTUSDT,CRVUSDT,SNXUSDT
```

It needs 1212 closed 4h candles (about 202 days) for the daily EMA(200); 4h + 1d works within
Binance's 1498-candle request limit, 15m + 1d is refused at startup. The existing
`donchian_daily` preset (section 8c) stays available and is untouched. Warnings:

* **Paper/testnet only. No 70% win-rate setting was found at 1:2.** Do not expect 70% wins or
  15-20% per month from this preset.
* The main bot's daily loss limit (5%) and kill switch (3 losses in a row, about -6% at 2% risk)
  stay active and will cut a winning run too. Reset with `python run_bot.py --reset-kill`.
* The reward-ratio study also tested lower takes (1:0.5 to 1:3), a limit entry, a partial exit
  and a regime filter. These are research results only and are **not** available in the live
  bot: the live bot keeps exchange-side 1:2 stop/take and no partial exits.
* A 180-day main-bot backtest of this preset on BTCUSDT and ETHUSDT (2026-07-04..2026-12-30)
  lost 15.96% and 18.50% with the guard passing. The 35-month 2024-2026 result above is the
  walk-forward result, not a promise for any single window.

---

## 8f. High win rate preset: `high_win_rate` (R4_ALL50, paper / testnet only)

The fill/fee-lift study ([TESTING.md](TESTING.md) section 18) found a 70%+ win-rate setting on
4h: **EMA(20) pullback setup + daily EMA(200) slope and close gate + 4h ADX(14) >= 25, stop
2 x ATR, take 0.5R, post-only limit at EMA20 - 0.5 x ATR, maker entry and limit take, a
volatility floor and a 00:00/20:00 UTC entry-bar block**. Out of sample 2024-2026 on 38 pairs
it made **74.25% wins and +2.55% per month** (35 months, shared 1000 USDT, max 5 open),
max drawdown 18.65%, 3/3 years positive; on the 19 pairs never used to pick it: 76.24% wins.

```ini
STRATEGY=high_win_rate
TIMEFRAME=4h
SYMBOLS=BTCUSDT,ETHUSDT,XRPUSDT,ADAUSDT,LINKUSDT,LTCUSDT,TRXUSDT,ETCUSDT,XLMUSDT,BCHUSDT,BNBUSDT,DOGEUSDT,ATOMUSDT,ALGOUSDT,VETUSDT,THETAUSDT,COMPUSDT,ZECUSDT,DASHUSDT,XTZUSDT,NEOUSDT,KAVAUSDT,BATUSDT,SOLUSDT,DOTUSDT,AVAXUSDT,UNIUSDT,FILUSDT,NEARUSDT,AAVEUSDT,SUSHIUSDT,YFIUSDT,MKRUSDT,EGLDUSDT,ENJUSDT,GRTUSDT,CRVUSDT,SNXUSDT
HTF_TIMEFRAME=1d
HTF_EMA_PERIOD=200
ADX_PERIOD=14
ADX_MIN=25
STOP_ATR_MULTIPLIER=2.0
TAKE_R_MULTIPLIER=0.5
LIMIT_ENTRY_ENABLED=true
LIMIT_OFFSET_ATR=0.5
LIMIT_PAD_ATR=0.0
TAKE_AS_LIMIT=true
MAKER_FEE_RATE=0.0002
FEE_RATE=0.0005
MAX_FEE_IN_R=0.010
BLOCK_ENTRY_HOURS=0,20
MAX_OPEN_POSITIONS=5
RISK_PER_TRADE_PCT=2.0
MAX_LEVERAGE=5
```

**WARNING: paper / testnet only. Not validated live.** The 2% risk cap, volatility-checked
leverage (max 5x), daily loss limit and kill switch stay on. Limit fills in the study assume
touch fills; real queue position, partial fills, slippage, funding and order rejects are not
included. A resting limit leaves no position and no fee until it fills; a skipped trade
(volatility floor, ADX gate, hour block, unfilled limit) places no order. See TESTING.md
section 18 for the reconciliation and the live-readiness checklist.

---

## 8g. High win rate ensemble preset: `high_win_rate_ensemble` (round 7, paper / testnet only)

Follow-up to section 8f: a selective OR of three setups (pa20 slope, pa50 slope, 2-bar
inside bar) on 4h with a daily EMA(200) trend gate and a 4h ADX(14) >= 30 floor,
target 0.5R, max 5 open, total open risk <= 10%. Out of sample 2024-2026 on 38 pairs:
**75.00% wins, +4.335%/month, 16.92% max drawdown, -7.66% worst month, 3/3 years
positive** (19.66 trades/month). See TESTING.md section 21-22.

```ini
STRATEGY=high_win_rate_ensemble
TIMEFRAME=4h
SYMBOLS=BTCUSDT,ETHUSDT,XRPUSDT,ADAUSDT,LINKUSDT,LTCUSDT,TRXUSDT,ETCUSDT,XLMUSDT,BCHUSDT,BNBUSDT,DOGEUSDT,ATOMUSDT,ALGOUSDT,VETUSDT,THETAUSDT,COMPUSDT,ZECUSDT,DASHUSDT,XTZUSDT,NEOUSDT,KAVAUSDT,BATUSDT,SOLUSDT,DOTUSDT,AVAXUSDT,UNIUSDT,FILUSDT,NEARUSDT,AAVEUSDT,SUSHIUSDT,YFIUSDT,MKRUSDT,EGLDUSDT,ENJUSDT,GRTUSDT,CRVUSDT,SNXUSDT
HTF_TIMEFRAME=1d
HTF_EMA_PERIOD=200
ADX_PERIOD=14
ADX_MIN=30
STOP_ATR_MULTIPLIER=2.0
TAKE_R_MULTIPLIER=0.5
LIMIT_ENTRY_ENABLED=true
LIMIT_OFFSET_ATR=0.5
LIMIT_PAD_ATR=0.0
TAKE_AS_LIMIT=true
MAKER_FEE_RATE=0.0002
FEE_RATE=0.0005
MAX_FEE_IN_R=0.010
BLOCK_ENTRY_HOURS=0,20
MAX_OPEN_POSITIONS=5
MAX_OPEN_RISK_PCT=10
RISK_PER_TRADE_PCT=2.0
MAX_LEVERAGE=5
```

Paper (no API keys, single symbol):
    python run_bot.py --backtest --days 365 --strategy high_win_rate_ensemble --timeframe 4h --symbol BTCUSDT

Account-level (38 pairs, shared 1000 USDT):
    python run_bot.py --universe-backtest

Testnet preflight:
    python run_bot.py --preflight
    python run_bot.py

## 9. Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `BOT_MODE` | `testnet` | `testnet` or `live` |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | - | API credentials. Never share. |
| `BOT_LIVE_CONFIRM` | empty | Must be `YES_I_UNDERSTAND_REAL_MONEY_RISK` for live mode |
| `SYMBOLS` | `BTCUSDT,ETHUSDT` | Pairs to trade (comma separated) |
| `TIMEFRAME` | `15m` | Candle size: `1m`, `3m`, `5m`, `15m`, `30m`, `1h`, `2h`, `4h`, `6h`, `8h`, `12h`, `1d`, `3d`, `1w`, `1M` |
| `RISK_PER_TRADE_PCT` | `2.0` | Risk per trade. Hard maximum 2.0. |
| `MAX_LEVERAGE` | `5` | Leverage cap. Hard maximum 5. |
| `DAILY_LOSS_LIMIT_PCT` | `5.0` | Stop for the rest of the UTC day after this loss (percent of day-start balance) |
| `MAX_CONSECUTIVE_LOSSES` | `3` | Kill switch after this many losses in a row |
| `MAX_DRAWDOWN_PCT` | `10.0` | Kill switch when balance is this far below its peak |
| `EMA_FAST` / `EMA_SLOW` | `9` / `21` | Signal moving averages |
| `ATR_PERIOD` | `14` | ATR length for volatility and stop distance |
| `STOP_ATR_MULTIPLIER` | `1.5` | Stop distance = this x ATR. Take profit = `TAKE_R_MULTIPLIER` x stop distance. |
| `STRATEGY` | `ema_cross` | Entry signal: `ema_cross`, `ema_htf`, `ema_adx`, `donchian`, `ema_pullback`, `breakout_vol`, `range_reversion`, `donchian_daily` (section 8c), `ema20_pullback_daily` (section 8e) or `high_win_rate` (section 8f) or `high_win_rate_ensemble` (section 8g, paper/testnet only). Same risk rules for all. |
| `HTF_TIMEFRAME` | `4h` | Higher timeframe for `ema_htf`, `donchian_daily`, `ema20_pullback_daily` and `high_win_rate` (must be a larger whole multiple of `TIMEFRAME`) |
| `HTF_EMA_PERIOD` | `50` | Trend EMA on the higher timeframe for `ema_htf`, `donchian_daily`, `ema20_pullback_daily` and `high_win_rate` (presets: `200`) |
| `TAKE_R_MULTIPLIER` | `2.0` | Take distance in R. `2.0` = the old 1:2 rule; high win rate preset: `0.5`. The 2% stop risk does not change. |
| `MAKER_FEE_RATE` | `0.0002` | Maker fee for limit entries and limit takes (0.02%). `FEE_RATE` stays the taker fee (0.05%). |
| `LIMIT_ENTRY_ENABLED` | `false` | `true`: place a post-only (GTX) limit at the strategy level, monitor it, and only protect after a fill. Fallback market entry only if the bar closes through the limit level. |
| `LIMIT_OFFSET_ATR` | `0.0` | Resting limit level = EMA20 -/+ this x ATR (preset: `0.5`). |
| `LIMIT_PAD_ATR` | `0.0` | Backtest-only strict-fill penetration pad in ATR (queue proxy); live orders rest at the un-padded level. |
| `TAKE_AS_LIMIT` | `false` | `true`: reduce-only LIMIT take (maker fee); `false`: `TAKE_PROFIT_MARKET` (old behaviour). |
| `TRAIL_STOP_ENABLED` | `false` | Opt-in trailing stop on the live engine. Off by default; behaviour is unchanged when off. |
| `TRAIL_TRIGGER_R` | `0.3` | Move the stop only after price has moved this many R in favor (live engine). |
| `TRAIL_ATR_MULT` | `1.0` | Trail distance behind the best price, in ATR (live engine). |
| `MAX_FEE_IN_R` | `0.0` | Volatility floor: skip when `(entry + stop fee) / stop%` exceeds this R cap (0 = off; preset `0.010`). No order is placed. |
| `BLOCK_ENTRY_HOURS` | empty | Comma list of UTC entry-bar hours to skip (preset `0,20`). No order is placed. |
| `ADX_PERIOD` | `14` | ADX length for `ema_adx` |
| `ADX_MIN` | `20` | `ema_adx` skips signals when ADX is below this (flat market filter) |
| `DONCHIAN_LOOKBACK` | `20` | Channel length for `donchian` and `donchian_daily` (preset: `55`) |
| `MAX_OPEN_POSITIONS` | `0` | Maximum trades open at the same time. `0` = no cap (old behaviour). Preset: `5`. |
| `FEE_RATE` | `0.0005` | Taker fee included in the risk calculation (0.05%) |
| `LOOP_SECONDS` | `20` | How often the bot checks the account, open positions, protection orders and candles |
| `TESTNET_BASE_URL` | `https://testnet.binancefuture.com` | Testnet REST host (alternative: `https://demo-fapi.binance.com`) |
| `LIVE_BASE_URL` | `https://fapi.binance.com` | Live REST host |
| `LOG_DIR` | `logs` | Log folder |
| `STATE_FILE` | `state/state.json` | Saved state (kill switch, open trades, daily figures) |

Values outside the safe limits (risk above 2%, leverage above 5, unknown timeframe) are rejected
at startup.

### Strategies (entry signal only)

All strategies share the same risk code: 2% risk cap, 1:2 stop/take, volatility-based leverage,
daily loss limit and kill switch. Only the entry signal changes. Pick one in `.env` with
`STRATEGY=...` or on the command line with `python run_bot.py --strategy ema_htf` (it also works
with `--backtest`). The running bot prints the chosen strategy in its startup log.

| `STRATEGY` | Entry rule |
|---|---|
| `ema_cross` (default) | EMA(9) crosses EMA(21) |
| `ema_htf` | EMA(9)/EMA(21) cross, but only in the direction of the higher-timeframe trend (last closed 4h candle above/below its EMA(50)) |
| `ema_adx` | EMA(9)/EMA(21) cross, skipped when ADX(14) is below 20 (flat market) |
| `donchian` | Close breaks above the previous 20-candle high (LONG) or below the previous 20-candle low (SHORT) |
| `ema_pullback` | Trend pullback: EMA(50) above/below EMA(200) sets the trend. LONG when RSI(14) dipped to 40 or lower in the last 3 candles and the close crosses back above EMA(20); SHORT is the mirror image (RSI 60, EMA(20)). Fixed lengths. |
| `breakout_vol` | Donchian(20) close breakout, but only when the breakout candle's volume is more than 1.5 x the average volume of the prior 20 candles. Fixed lengths. |
| `range_reversion` | Range mean reversion: ADX(14) below 20, close outside the Bollinger(20, 2) band and RSI(14) below 30 (LONG) or above 70 (SHORT), only in the direction of the EMA(200) trend. Fixed lengths. |
| `donchian_daily` | **Best effort preset (section 8c).** Close crosses the previous `DONCHIAN_LOOKBACK`-candle high/low (one signal per crossing), only in the direction of the higher-timeframe trend (last closed HTF candle above/below its EMA(`HTF_EMA_PERIOD`)). Use with `TIMEFRAME=4h`, `HTF_TIMEFRAME=1d`, `HTF_EMA_PERIOD=200`, `DONCHIAN_LOOKBACK=55`, `STOP_ATR_MULTIPLIER=3.0`, `MAX_OPEN_POSITIONS=5`. |
| `ema20_pullback_daily` | **Reward-ratio study preset (section 8e).** Close crosses EMA(20) from at/below to above (LONG) or above to below (SHORT), only in the direction of the higher-timeframe trend (last closed HTF candle above/below its EMA(`HTF_EMA_PERIOD`)). Use with `TIMEFRAME=4h`, `HTF_TIMEFRAME=1d`, `HTF_EMA_PERIOD=200`, `STOP_ATR_MULTIPLIER=2.0`, `MAX_OPEN_POSITIONS=5`. |
| `high_win_rate` | **High win rate preset (section 8f, R4_ALL50, paper/testnet only).** Close on the trend side of EMA(20), daily close beyond daily EMA(`HTF_EMA_PERIOD`), daily EMA slope over 10 bars in the trade direction, ADX(`ADX_PERIOD`) >= `ADX_MIN`. Use with the limit/maker, 0.5R take, volatility floor and hour block settings of section 8f. |

Cross-sectional momentum (`momentum_rs`, long the strongest / short the weakest of 10 pairs) needs
all pairs at once, so it is not a live `STRATEGY`. It lives in `futures_bot/portfolio_backtest.py`
and runs in the walk-forward tool `tools/walkforward.py`.

`ema_htf` needs more candles from Binance (for example 15m candles with a 4h EMA(50): 832
candles). The limit is 1500 per request, so an invalid combination (for example 5m candles with a
4h EMA(50)) is refused at startup with a clear message. See [TESTING.md](TESTING.md) section 7
for the strategy experiment and why no strategy is recommended for real money.

---

## 10. Files and logs

| File | What is inside |
|---|---|
| `logs/bot.log` | Every decision: signals, volatility, leverage reason, size, fills, guards, errors. Rotates at 5 MB. |
| `logs/trades.jsonl` | One JSON line per trade event (`OPEN`, `CLOSE`) and guard event, with all numbers and the leverage reason. |
| `state/state.json` | Kill switch, loss streak, peak balance, open trades. Kept across restarts. |

You can review the results later in any text editor, or with:

```bash
grep "\[TRADE" logs/bot.log
cat logs/trades.jsonl
```

If the bot restarts, it reads `state/state.json`. If it finds an open position without both
stop-loss and take-profit orders, it closes that position at market and logs it. Old stop/take
orders left without a position are cancelled.

---

## 11. Keep it running

The bot must run on a machine that stays on: your own computer (kept awake), a Raspberry Pi,
or a VPS. If the machine sleeps or loses internet, the bot stops. Exchange-side stop loss and
take profit orders already placed still protect an open position.

**Option A: tmux or screen (simple, on any Linux machine or VPS)**

```bash
tmux new -s bot
cd /path/to/binance-futures-bot && source .venv/bin/activate
python run_bot.py
# Press Ctrl+B then D to detach. It keeps running.
# Re-attach later: tmux attach -t bot
```

**Option B: systemd service (Linux VPS, starts on boot)**

Create `/etc/systemd/system/futures-bot.service` (change the paths and user):

```ini
[Unit]
Description=Binance Futures Bot
After=network-online.target
Wants=network-online.target

[Service]
User=botuser
WorkingDirectory=/home/botuser/binance-futures-bot
ExecStart=/home/botuser/binance-futures-bot/.venv/bin/python run_bot.py
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now futures-bot
sudo systemctl status futures-bot
journalctl -u futures-bot -f
```

On Windows, use Task Scheduler ("At startup") to run `python run_bot.py` in the project folder.

---

## 12. Tests

```bash
pytest -q
```

The tests cover position sizing (including the 2% cap, fees, margin buffer and lot limits), the
1:2 stop/take calculation (with tick rounding for long and short), volatility-based leverage
selection, the strategy signal, indicators, the daily loss limit / kill switch, config safety,
the full entry flow against a fake exchange (including the emergency close when a protection
order fails, the per-loop protection watchdog, and the kill switch right after the third loss),
the strategy layer (resampling without look-ahead, ADX, Donchian, HTF filter, and the 2% / 1:2
guard for every strategy), and the backtest guard: no simulated trade may ever risk more than 2%
of the balance at entry or have a reward smaller than twice the stop distance.

```bash
pytest -q tests/test_risk.py       # risk rules only
pytest -q tests/test_backtest.py   # backtest guard and simulation
```

See [TESTING.md](TESTING.md) for the test report, the fixes from the self-review and the
real-data backtest result tables.

---

## 13. Limits and notes

* No entry strategy in this repository has shown a reliable edge. The backtest in [TESTING.md](TESTING.md)
  shows losses for the default EMA cross and for every tested alternative, and the best rule of
  the portfolio study (`donchian_daily`) makes only +0.82% per month out of sample with a 46%
  drawdown. Do not trade real money with it and do not expect 15-20% per month. The
  short-timeframe win-rate search (section 14) also found no rule: 15m/5m/1h win rates were
  33-36% against the 42-49% needed for 15-20% per month at one trade a day after fees. The
  reward-ratio study (section 15) found a 4h 1:2 rule (`ema20_pullback_daily`) at +2.37% per
  month OOS with 38.4% win rate and 36.5% drawdown, and **no 1:2 rule near 70%**: the best
  surviving 1:2 win rate was 38.7%, and the closest to 70% was 68.1% at 1:0.5 (which lost
  money because the 4h fee puts break-even at 68.2%). You can add
  your own signal in `futures_bot/strategy.py` and test it with the backtest; the risk engine
  stays the same.
* The bot does not move the stop loss or take profit after entry.
* One position per pair at a time. The bot assumes **One-way** position mode.
* Taker fee default is 0.05% per side. Change `FEE_RATE` to match your fee tier.
* Funding fees are not part of the 2% trade risk calculation, but they are included in the
  daily PnL used by the daily loss limit.
* Withdrawal permission is never needed and never requested. Do not enable it on your API key.
