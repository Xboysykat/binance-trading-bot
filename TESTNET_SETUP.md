# Binance Futures Testnet Setup Guide

Use this guide to run the bot on the Binance Futures testnet with paper funds only.

## 1. Make testnet API keys

1. Open the Binance Futures Demo Trading site: https://demo.binance.com and log in.
2. Open **API Management** (account icon, or https://demo.binance.com/en/my/settings/api-management).
3. Click **Create API**, choose **System generated** (HMAC SHA256), name it `test-bot`.
4. Copy the API Key and Secret Key. Keep them private.

If your demo key is refused by the bot, set `TESTNET_BASE_URL=https://demo-fapi.binance.com`
in `.env` and try again. The default testnet host is
`https://testnet.binancefuture.com`.

## 2. Set the environment variables

Copy `.env.example` to `.env` and fill in:

```env
BOT_MODE=testnet
BINANCE_API_KEY=your_testnet_key_here
BINANCE_API_SECRET=your_testnet_secret_here
```

Do not set `BOT_LIVE_CONFIRM`. Do not put real-money keys here.

## 3. Start in paper mode (no keys needed)

```bash
python run_bot.py --backtest --days 30 --symbol BTCUSDT
```

## 4. Start in testnet mode

```bash
# Read-only check first
python run_bot.py --preflight
python run_bot.py --check

# Run one loop and exit
python run_bot.py --once

# Run continuously
python run_bot.py
```

## 5. First-week checklist

1. Post-only limit places and cancels cleanly at EMA20 - 0.5 x ATR.
2. Unfilled bars leave no position and no fee.
3. Maker (0.02%) vs taker (0.05%) commission in `userTrades` matches.
4. Stop and reduce-only limit take exist right after every fill and after a restart.
5. No reject, expired or partial-fill status in the logs.
6. Exchange-side stop/take and reduce-only behaviour works on testnet.
7. Minimum notional skips are logged on the testnet balance.
8. Funding and slippage vs backtest prices.
9. Kill switch / daily loss limit logs and 2% risk at entry on every fill.
```