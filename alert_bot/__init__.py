"""Telegram alert bot: public WebSocket klines, RSI/MACD/EMA signals, optional paper/trade mode.

Modules:
  signals   pure signal rules (original rule + fixed variants) and MACD
  backtest  backtest of these rules on real Binance klines (reuses futures_bot.risk)
  config    .env settings (Telegram token and chat id are never printed or logged)
  state     small JSON state file (position tracking and alert cooldown)
  market    REST warm-up and WebSocket kline parsing
  telegram  Telegram sendMessage client
  engine    signal state machine (NONE / LONG / SHORT), paper trade plan, cooldown
  trader    optional trade mode via the main bot's Binance client (testnet default)
  bot       runs the WebSocket loop with reconnect, REST warm-up and Telegram alerts
"""
