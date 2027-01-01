# Telegram alert bot (alert_bot/)

This is a small, clean replacement for the original alert script. It watches Binance USDⓈ-M
futures klines over the public WebSocket, computes RSI(14), MACD(12, 26, 9) and EMA(50), and
sends a clear Telegram message when a rule fires. It can also run a paper account or send real
testnet orders with the project's risk rules (2% risk per trade, 1:2 stop/take, volatility
leverage, max 5x, exchange-side stop and take).

**Read this first (honest result, TESTING.md section 12):**

* The original BUY rule (RSI < 14 + MACD > signal + close > EMA(50)) fired **0 times** in 7
  years of BTC, ETH and SOL data on 4h and 1d. It cannot work: RSI below 14 only happens in a
  crash, and then the price is below EMA(50), not above it.
* Fixed versions were tested in-sample (2020-2023) and out-of-sample (2024-2026). **None of
  them has an edge after fees.** The best one (MACD cross + EMA50 on 1d) was flat out of
  sample: +0.45% over 3 years. On 4h it lost money out of sample.
* **Use it for alerts and learning only. Do not use it with real money.** No setting in this
  folder changes that.

## 1. Create a Telegram bot token with BotFather

1. Open Telegram and search for **@BotFather**. Start a chat.
2. Send `/newbot`.
3. Give a name (for example `My Alert Bot`) and a username that ends with `bot` (for example
   `my_alert_bot_bot`).
4. BotFather sends a **token** like `1234567890:AA...`. Treat it like a password. Never share
   it, never post it in a chat, never put it in a file that goes to git.
5. If the token ever leaks: send `/revoke` to BotFather and make a new one.

## 2. Find your chat id

1. Open your new bot chat in Telegram and press **Start** (send `/start`).
2. In a browser, open: `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` (put your token in
   place of `<YOUR_TOKEN>`).
3. Find `"chat":{"id":123456789,...}`. That number is your **chat id**. For a group chat the id
   is negative (for example `-1001234567890`); add the bot to the group first.

## 3. Install and set up

```bash
python3 -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp alert_bot/.env.example .env         # then edit .env
```

Edit `.env` in the project folder:

```env
TELEGRAM_BOT_TOKEN=1234567890:AA...    # from BotFather
TELEGRAM_CHAT_ID=123456789             # from getUpdates
ALERT_MODE=alert                       # alert (default) | paper | trade
ALERT_STRATEGY=macd_cross_trend        # default; see the list in .env.example
```

The token and chat id are read from `.env` (or real environment variables) only. They are
never hardcoded, never printed, and never written to the log.

## 4. Run it

```bash
# Check settings and warm-up only (no Telegram message, no WebSocket), then exit
python -m alert_bot --check

# Start the bot (alert mode by default: Telegram messages only, no orders)
python -m alert_bot

# Other modes for one run
python -m alert_bot --mode paper       # simulated trades, no API keys
python -m alert_bot --mode trade       # testnet orders (needs testnet keys in .env)
```

On start the bot loads 150 closed candles per pair and timeframe over the public REST API
(`GET /fapi/v1/klines`), so RSI, MACD and EMA(50) work on the first live candle. Then it
connects to the public WebSocket (`btcusdt@kline_4h/...`) and processes only **closed**
candles. If the WebSocket drops, it reconnects and waits 1s, 2s, 4s ... up to 60s between
tries. Position state, cooldown and paper balance are saved in `state/alert_state.json`, so a
restart does not forget an open position or the last alert time.

## 5. What a message looks like

```
[ALERT] BUY signal: BTCUSDT 4h
Signal candle closed at 62,350 (2026-12-31 12:00 UTC)
Reason: close 62350.0000 > EMA(50) 61200.0000 and RSI(14) 38.2 < 50 (pullback inside an uptrend)
Suggested plan (if traded, 1000.00 USDT, 2% risk): entry ~62350, stop 61200 (-1.84%),
take 64650 (+3.69%), size 0.0867, leverage 3x, risk 20.00 USDT (2.00% of balance),
reward:risk 1:2.00
No tested rule was shown to be profitable. Alerts are information, not financial advice.
```

Messages have a cooldown per pair and timeframe (`ALERT_COOLDOWN_SECONDS`, default 3600 = 1
hour, like the original script). A blocked message does not block a trade or a state change.

## 6. Modes

| `ALERT_MODE` | Telegram | Orders | API keys | Notes |
|---|---|---|---|---|
| `alert` (default) | yes | none | none | Alerts with reason and a suggested 1:2 plan |
| `paper` | yes | simulated | none | Uses the risk engine: 2% cap, 1:2, volatility leverage, 0.05%/side fees; stop/take checked on closed candles; opposite signal closes at the candle close |
| `trade` | yes | testnet by default | testnet keys | Market entry, then exchange-side `STOP_MARKET` + `TAKE_PROFIT_MARKET` (`closePosition=true`), opposite signal closes at market. Live needs `BOT_MODE=live` AND `BOT_LIVE_CONFIRM=YES_I_UNDERSTAND_REAL_MONEY_RISK`. **Testnet only in practice: no edge, and this small trader has no daily loss limit or kill switch** (the main bot `run_bot.py` has those) |

For real risk control (kill switch, daily loss limit, protection watchdog), use the main bot
with `run_bot.py` and read the main README. Never enable withdrawal permission on any API key.

## 7. Backtest the rules yourself (no keys needed)

```bash
python -m alert_bot.backtest
```

This runs the original rule and the fixed rules on real Binance klines (BTCUSDT from 2020-01,
ETHUSDT from 2020-01, SOLUSDT from 2020-09, to 2026-12-29), in-sample 2020-2023 and
out-of-sample 2024-2026, with the same 1:2 and 2% risk rules. Results are saved under
`logs/backtest/alertbot/`. Current result: **no rule is promising** (TESTING.md section 12).

## 8. Keep it running

The bot needs a machine that stays on: your computer kept awake, a Raspberry Pi, or a small
VPS. If the machine sleeps or the internet stops, no alerts are sent. In trade mode, the
exchange-side stop and take orders of an open position stay on Binance.

```bash
# simple: tmux
tmux new -s alerts
cd /path/to/project && source .venv/bin/activate
python -m alert_bot
# press Ctrl+B then D to detach; tmux attach -t alerts to come back
```

For a VPS that starts on boot, use a systemd service like in the main README (section 11), but
with `ExecStart=/path/to/.venv/bin/python -m alert_bot` and `WorkingDirectory=/path/to/project`.
Stop with `Ctrl+C` (or `systemctl stop`).

## 9. Files

| File | What it does |
|---|---|
| `signals.py` | MACD, RSI/MACD/EMA rules (original + fixed), reason text |
| `backtest.py` | Rule backtest on real klines (`python -m alert_bot.backtest`) |
| `config.py` | `.env` settings and validation (secrets hidden) |
| `market.py` | REST warm-up, WebSocket URL and kline message parsing |
| `engine.py` | Position state machine, cooldown, paper trades, message text |
| `trader.py` | Optional trade mode (testnet/live) with exchange-side stop/take |
| `telegram.py` | Telegram sendMessage (token never logged) |
| `state.py` | JSON state file with atomic save |
| `bot.py` | Runner: warm-up, WebSocket loop, reconnect with backoff |

## 10. Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | - | Bot token from BotFather. Secret. |
| `TELEGRAM_CHAT_ID` | - | Your chat id. |
| `ALERT_MODE` | `alert` | `alert`, `paper` or `trade` |
| `ALERT_STRATEGY` | `macd_cross_trend` | Entry rule; list in `.env.example` |
| `SYMBOLS` | `BTCUSDT,ETHUSDT,SOLUSDT` | Pairs to watch |
| `TIMEFRAMES` | `4h,1d` | Candle sizes |
| `ALERT_COOLDOWN_SECONDS` | `3600` | Minimum seconds between two Telegram alerts for one stream |
| `RISK_PER_TRADE_PCT` | `2.0` | Risk per trade, hard maximum 2.0 |
| `MAX_LEVERAGE` | `5` | Leverage cap, hard maximum 5 |
| `STOP_ATR_MULTIPLIER` | `1.5` | Stop = this x ATR(14); take = 2 x stop distance |
| `ATR_PERIOD` | `14` | ATR length |
| `FEE_RATE` | `0.0005` | Fee per side (0.05%) |
| `PAPER_START_BALANCE` | `1000` | Starting paper balance (also the reference balance in alert plans) |
| `ALERT_REST_URL` | `https://fapi.binance.com` | Public REST host for warm-up |
| `ALERT_WS_URL` | `wss://fstream.binance.com` | Public WebSocket host |
| `LOG_DIR` | `logs` | Log folder |
| `STATE_FILE` | `state/alert_state.json` | Position, cooldown and paper balance |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | - | Trade mode only. Trade permission only; never withdrawals. |
| `BOT_MODE` | `testnet` | Trade mode: `testnet` or `live` |
| `BOT_LIVE_CONFIRM` | empty | Must be `YES_I_UNDERSTAND_REAL_MONEY_RISK` for live trade mode |

## 11. Security and limits

* Keep `.env` private (it is in `.gitignore`). Never share the bot token.
* The alert bot only calls public market data endpoints in alert and paper mode. It has no
  withdrawal or transfer code at all.
* Trade mode is small and simple on purpose: it has **no daily loss limit, no kill switch and
  no daily PnL check** (the main bot does). It was tested with a fake exchange client in the
  unit tests only. It was **not** run against real testnet or live keys here, because this
  project has no keys. Use it on testnet only, and only if you want to see the plumbing work.
* Binance may block the REST/WebSocket hosts in some countries (HTTP 451). If warm-up fails,
  the bot logs a warning and still listens to the WebSocket; if both fail, change
  `ALERT_REST_URL` / `ALERT_WS_URL` or use a network where Binance is available.
