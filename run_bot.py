#!/usr/bin/env python3
"""Entry point for the Binance futures bot.

Usage:
    python run_bot.py              # run the bot (testnet by default)
    python run_bot.py --check      # read-only connection and key check, then exit
    python run_bot.py --once       # run one loop iteration, then exit
    python run_bot.py --reset-kill # reset the kill switch, then exit
    python run_bot.py --backtest --days 30 --symbol BTCUSDT   # paper backtest, no API keys
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from dotenv import load_dotenv

from futures_bot.config import ConfigError, load_config
from futures_bot.engine import TradingEngine
from futures_bot.exchange import BinanceFuturesClient
from futures_bot.logging_setup import setup_logging
from futures_bot.state import StateStore
from futures_bot.strategy import STRATEGY_NAMES, build_strategy


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Binance USDⓈ-M futures bot with 1:2 R:R, 2% risk cap and volatility-based leverage."
    )
    parser.add_argument("--check", action="store_true", help="check connection, keys and settings, then exit")
    parser.add_argument("--preflight", action="store_true", help="read-only environment check before any run (no orders sent), then exit")
    parser.add_argument("--testnet-selftest", action="store_true",
                        help="testnet only: place one minimum-notional BTCUSDT order with stop and take, read it back, then close and clean up")
    parser.add_argument("--once", action="store_true", help="run one loop iteration, then exit")
    parser.add_argument("--reset-kill", action="store_true", help="reset the kill switch and loss streak, then exit")
    parser.add_argument(
        "--strategy", choices=STRATEGY_NAMES, default=None,
        help="entry strategy for the bot or the backtest (default: STRATEGY from .env, which defaults to ema_cross)",
    )

    bt = parser.add_argument_group("paper backtest (needs NO API keys, uses public kline data)")
    bt.add_argument("--backtest", action="store_true", help="run a backtest on public Binance klines, then exit")
    bt.add_argument("--days", type=int, default=30, help="number of complete UTC days to test (default: 30)")
    bt.add_argument(
        "--symbol", action="append", default=None,
        help="symbol to test, for example BTCUSDT. Repeat the flag or use commas. Default: SYMBOLS from .env",
    )
    bt.add_argument("--timeframe", default=None, help="candle size for the backtest (default: TIMEFRAME from .env)")
    bt.add_argument("--balance", type=float, default=1000.0, help="starting balance in USDT (default: 1000)")
    bt.add_argument("--end-date", default=None, help="last UTC day of the test, YYYY-MM-DD (default: yesterday)")
    bt.add_argument(
        "--data-url", default=None,
        help="base URL of the Binance public data portal (default: https://data.binance.vision/data/futures/um)",
    )
    bt.add_argument("--cache-dir", default=".cache/binance_vision", help="folder for downloaded kline archives")
    bt.add_argument("--universe-backtest", action="store_true",
                    help="account-level backtest over the 38-pair universe (shared 1000 USDT)")
    bt.add_argument("--limit-pairs", type=int, default=None, help="limit universe to first N pairs")
    bt.add_argument("--trail-stop", action="store_true",
                    help="universe backtest: use the trailing-stop variant (trigger 0.3R, trail 1.0 ATR)")
    return parser


def _collect_symbols(args) -> Optional[list]:
    if not args.symbol:
        return None
    symbols = []
    for part in args.symbol:
        for sym in part.split(","):
            sym = sym.strip().upper()
            if sym and sym not in symbols:
                symbols.append(sym)
    return symbols


def run_universe_backtest_mode(args) -> int:
    """Account-level backtest over the 38-pair universe (shared 1000 USDT)."""
    import time
    from datetime import datetime, timezone
    from tools.portfolio_walkforward import (
        PERIODS, prepare_timeframe, combine_oos, GRID_START_MS, TF_MS,
    )
    from futures_bot.portfolio_sim import Variant, simulate_portfolio

    tf = "4h"
    tf_ms = TF_MS[tf]
    signal_key = "en1_a30"
    limit_pairs = getattr(args, "limit_pairs", None)

    R4_BASE = dict(
        take_mult=0.5, entry_mode="limit", maker_fees=True, limit_level="ema20",
        fill_pad_atr=0.0, limit_offset_atr=0.5, min_stop_pct=7.0,
        block_entry_hours=(0, 20),
    )
    trail = bool(getattr(args, "trail_stop", False))
    if trail:
        R4_BASE = dict(R4_BASE, manage="trail", trigger_r=0.3, trail_atr=1.0)
        vid = "high_win_rate_ensemble_trail"
    else:
        vid = "high_win_rate_ensemble"
    variant = Variant(
        vid, vid, tf, signal_key,
        2.0, **R4_BASE,
    )

    load_dotenv()
    try:
        cfg = load_config(env=dict(os.environ), require_keys=False)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    max_pos = int(getattr(cfg, "max_open_positions", 0) or 5) or 5
    max_risk = float(getattr(cfg, "max_open_risk_pct", 0.0) or 10.0)

    t0 = time.time()
    print(f"Universe backtest: tf={tf} signal={signal_key} variant={vid} max_open={max_pos} "
          f"max_open_risk_pct={max_risk} limit_pairs={limit_pairs or 'all'}")
    pairs, dropped, med_atr, gaps = prepare_timeframe(tf, [signal_key], limit_pairs=limit_pairs)
    print(f"Prepared {len(pairs)} pairs ({time.time()-t0:.1f}s). Dropped: {dropped}")

    oos_periods = [p for p in PERIODS if p[0].startswith("OOS_")]
    runs = []
    for name, ps, pe in oos_periods:
        run = simulate_portfolio(
            pairs, variant, tf_ms, GRID_START_MS, ps, pe, period=name,
            max_positions=max_pos, max_open_risk_pct=max_risk,
        )
        runs.append(run)
        print(f"  {name}: trades={run.trade_count if hasattr(run,'trade_count') else len(run.trades)} "
              f"end={run.end_balance:.2f} dd={run.max_drawdown_pct:.2f}% peakOpen={run.peak_open_positions} "
              f"peakRisk={run.peak_open_risk_pct:.2f}%")

    combined = combine_oos(runs, 1000.0)
    print()
    print(f"ACCOUNT-LEVEL RESULT ({vid}, 2024-2026 OOS):")
    print(f"  monthly return : {combined['monthly_pct']:+.3f}%")
    print(f"  max drawdown   : {combined['max_drawdown_pct']:.2f}%")
    print(f"  worst month    : {combined['worst_month_pct']:+.2f}%")
    print(f"  trades/month   : {combined['trades_per_month']:.2f}")
    print(f"  win rate       : {combined['win_rate_pct']:.2f}%")
    print(f"  years positive : {combined['years_positive']}/3")
    print(f"  pairs traded   : {combined['pairs_traded']}  (positive {combined['pairs_positive']})")
    print(f"  peak open risk : {max(r.peak_open_risk_pct for r in runs):.2f}%")
    print(f"  peak open pos  : {max(r.peak_open_positions for r in runs)}")
    print(f"  total trades   : {combined['trades']}")
    print(f"  run time       : {time.time()-t0:.1f}s")
    print()
    print("Research (round 7): +4.335%/month, 16.92% DD, -7.66% worst month, "
          "19.66 trades/month, 75.00% wins, 3/3 years")
    return 0


def run_testnet_selftest_mode(args) -> int:
    """Testnet only: place one minimum-notional BTCUSDT order with exchange-side stop and take,
    read everything back, then close and cancel. Never runs on a mainnet base URL."""
    from futures_bot.exchange import (
        BinanceFuturesClient, format_price, format_quantity,
    )

    load_dotenv()
    try:
        cfg = load_config(require_keys=True, overrides={"STRATEGY": args.strategy} if getattr(args, "strategy", None) else None)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    base = cfg.base_url.lower()
    if "testnet" not in base and "demo" not in base:
        print("[SELFTEST] Refused: base URL is not a testnet or demo host: " + cfg.base_url, file=sys.stderr)
        return 1

    symbol = "BTCUSDT"
    client = BinanceFuturesClient(cfg.api_key, cfg.api_secret, cfg.base_url)
    client.ping()
    client.sync_time()

    def step(name, detail=""):
        line = "[SELFTEST] " + name + (" - " + detail if detail else "")
        print(line)
        return line

    cleanup_done = False
    def cleanup():
        nonlocal cleanup_done
        if cleanup_done:
            return
        cleanup_done = True
        try:
            client.cancel_all_orders(symbol)
        except Exception as exc:
            print(f"[SELFTEST] cleanup cancel_all_orders failed: {exc}", file=sys.stderr)
        try:
            pos = client.position_amt(symbol)
            if abs(pos) > 0:
                side = "SELL" if pos > 0 else "BUY"
                client.close_position_market(symbol, side, format_quantity(abs(pos), 0.0001), "fbst-cleanup")
        except Exception as exc:
            print(f"[SELFTEST] cleanup close failed: {exc}", file=sys.stderr)

    try:
        step("1. connectivity", "base_url=" + cfg.base_url)
        pos0 = client.position_amt(symbol)
        if abs(pos0) > 0:
            print(f"[SELFTEST] Refused: {symbol} already has a position ({pos0}). Clean the account first.", file=sys.stderr)
            return 1
        rules = client.symbol_rules(symbol)
        step("2. symbol filters", f"status={rules.status} tick={rules.tick_size} step={rules.step_size} minQty={rules.min_qty} minNotional={rules.min_notional}")
        if rules.status != "TRADING":
            print(f"[SELFTEST] {symbol} is not trading (status {rules.status}).", file=sys.stderr)
            return 1

        # Use 5x leverage (hard cap) for the test order.
        try:
            client.set_leverage(symbol, 5)
            step("3. leverage set", "5x")
        except Exception as exc:
            step("3. leverage set", f"skipped/already set ({exc})")

        mark = client.mark_price(symbol)
        step("4. mark price", str(mark))
        qty_raw = (rules.min_notional / mark) * 1.05
        # Round UP to the lot step so the order clears minNotional.
        from decimal import Decimal, ROUND_CEILING
        lot_step = Decimal(str(rules.step_size))
        qty_ceil = (Decimal(str(qty_raw)) / lot_step).to_integral_value(rounding=ROUND_CEILING) * lot_step
        qty_str = format(qty_ceil, "f")
        if float(qty_str) < rules.min_qty:
            qty_str = format_quantity(rules.min_qty, rules.step_size)
        step("5. order quantity", f"{qty_str} BTC (minimum notional {rules.min_notional} USDT)")

        client_id = "fbst-entry"
        entry_order = client.place_market_order(symbol, "BUY", qty_str, client_id)
        step("6. market entry placed", f"orderId={entry_order.get('orderId')} status={entry_order.get('status')} executedQty={entry_order.get('executedQty')} avgPrice={entry_order.get('avgPrice')}")

        # Read the position back from the exchange.
        pos = client.position_amt(symbol)
        entry_price = float(entry_order.get("avgPrice") or mark)
        if pos == 0:
            # Fall back to positionRisk entry price.
            try:
                info = client.position_risk(symbol)
                for item in info:
                    if item.get("symbol") == symbol:
                        entry_price = float(item.get("entryPrice") or entry_price)
                        pos = float(item.get("positionAmt") or pos)
            except Exception as exc:
                step("position read", f"fallback failed: {exc}")
        step("7. position read back", f"positionAmt={pos} entryPrice={entry_price}")

        stop_price = float(format_price(entry_price * 0.99, rules.tick_size))
        take_price = float(format_price(entry_price * 1.01, rules.tick_size))
        exit_side = "SELL"
        sl_order = client.place_stop_market(symbol, exit_side, format_price(stop_price, rules.tick_size), "fbst-sl")
        step("8. stop-loss placed", f"algoId={sl_order.get('algoId')} status={sl_order.get('algoStatus')} type={sl_order.get('orderType') or sl_order.get('type')} trigger={sl_order.get('triggerPrice')}")
        tp_order = client.place_take_profit_market(symbol, exit_side, format_price(take_price, rules.tick_size), "fbst-tp")
        step("9. take-profit placed", f"algoId={tp_order.get('algoId')} status={tp_order.get('algoStatus')} type={tp_order.get('orderType') or tp_order.get('type')} trigger={tp_order.get('triggerPrice')}")

        orders = client.open_algo_orders(symbol)
        step("10. protective orders read back", f"count={len(orders)} " + ", ".join(f"{o.get('orderType') or o.get('type')} trigger={o.get('triggerPrice')}" for o in orders))
        def _t(o):
            return str(o.get("orderType") or o.get("type") or "").upper()
        has_sl = any(_t(o) == "STOP_MARKET" for o in orders)
        has_tp = any(_t(o) == "TAKE_PROFIT_MARKET" for o in orders)
        step("11. protection check", f"stop={has_sl} take={has_tp}")
        if not (has_sl and has_tp):
            raise RuntimeError("protective orders were not both present after placement")

        # Fees from the entry fill.
        commission = 0.0
        try:
            fills = client.user_trades(symbol, start_time=0, limit=50)
            recent = [f for f in fills if int(f.get("orderId", 0)) == int(entry_order.get("orderId", 0))]
            commission = sum(float(f.get("commission", 0) or 0) for f in (recent or fills[-1:]))
        except Exception as exc:
            step("12. fee read", f"could not read fills: {exc}")
        else:
            step("12. fee read", f"entry commission={commission}")

        # Close the position and cancel all orders.
        close_side = "SELL" if pos > 0 else "BUY"
        close_order = client.close_position_market(symbol, close_side, format_quantity(abs(pos), rules.step_size), "fbst-close")
        step("13. position closed", f"orderId={close_order.get('orderId')} status={close_order.get('status')} executedQty={close_order.get('executedQty')} avgPrice={close_order.get('avgPrice')}")
        client.cancel_all_orders(symbol)
        step("14. all orders cancelled", "done")

        final_pos = client.position_amt(symbol)
        final_orders = list(client.open_orders(symbol)) + list(client.open_algo_orders(symbol))
        step("15. final state", f"positionAmt={final_pos} openOrders={len(final_orders)}")
        if abs(final_pos) > 0 or len(final_orders) > 0:
            raise RuntimeError("self-test did not end flat")
        print("[SELFTEST] Result: PASS")
        return 0
    except Exception as exc:
        print(f"[SELFTEST] FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        cleanup()
        try:
            final_pos = client.position_amt(symbol)
            final_orders = list(client.open_orders(symbol)) + list(client.open_algo_orders(symbol))
            print(f"[SELFTEST] after cleanup: positionAmt={final_pos} openOrders={len(final_orders)}", file=sys.stderr)
        except Exception:
            pass
        return 1
    finally:
        # Always attempt cleanup if we placed an entry.
        pass


def run_backtest_mode(args) -> int:
    """Paper backtest on public market data. Never reads API keys or touches an account."""
    from futures_bot.backtest import format_results_table, guard_failures, save_result, simulate
    from futures_bot.backtest_data import VISION_BASE, default_rules, fetch_klines, parse_end_date

    if not (1 <= args.days <= 1000):
        print("--days must be between 1 and 1000", file=sys.stderr)
        return 2
    if args.balance <= 0:
        print("--balance must be more than 0", file=sys.stderr)
        return 2

    load_dotenv()
    overrides = {}
    symbols = _collect_symbols(args)
    if symbols:
        overrides["SYMBOLS"] = ",".join(symbols)
    if args.timeframe:
        overrides["TIMEFRAME"] = args.timeframe
    if args.strategy:
        overrides["STRATEGY"] = args.strategy
    try:
        cfg = load_config(env=dict(os.environ), require_keys=False, overrides=overrides or None)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    strategy = build_strategy(cfg)
    try:
        end_day = parse_end_date(args.end_date)
    except ValueError as exc:
        print(f"--end-date error: {exc}", file=sys.stderr)
        return 2

    print(
        f"Paper backtest: symbols={','.join(cfg.symbols)} | timeframe={cfg.timeframe} | days={args.days} | "
        f"strategy={cfg.strategy} ({strategy.describe(cfg)}) | "
        f"start balance={args.balance:.2f} USDT | risk/trade={cfg.risk_per_trade_pct:g}% | "
        f"max leverage={cfg.max_leverage}x | stop={cfg.stop_atr_multiplier:g} x ATR({cfg.atr_period}) | "
        f"EMA {cfg.ema_fast}/{cfg.ema_slow} | taker fee={cfg.fee_rate:g} | maker fee={cfg.maker_fee_rate:g} | "
        f"take={cfg.take_r_multiplier:g}R | limit entry={'yes' if cfg.limit_entry_enabled else 'no'} | "
        f"max fee in R={cfg.max_fee_in_r:g} | blocked hours={list(cfg.block_entry_hours) or 'none'}"
    )
    if cfg.strategy == "high_win_rate":
        print("HIGH WIN RATE PRESET (R4_ALL50): paper/testnet only, not validated live. The 2% risk cap and kill switch stay on.")
    if cfg.strategy == "high_win_rate_ensemble":
        print("HIGH WIN RATE ENSEMBLE PRESET (round 7): paper/testnet only. +4.335%/month, 16.92% DD. The 2% risk cap and kill switch stay on.")
    print("Data: Binance public data portal (USDⓈ-M futures klines). No API keys used. No real orders.")
    print("Note: the live kill switch and daily loss limit are not applied here. Each trade risks the configured percent of the balance at that time.")
    print()

    results = []
    for symbol in cfg.symbols:
        try:
            rules = default_rules(symbol)
            min_candles = max(strategy.candles_needed(cfg) + 5, 60)
            data = fetch_klines(
                symbol, cfg.timeframe, args.days, end_date=end_day, min_warmup_candles=min_candles,
                cache_dir=args.cache_dir, base_url=args.data_url or VISION_BASE,
            )
            result = simulate(
                data.candles, cfg, symbol, rules, start_balance=args.balance,
                window_start_ms=data.window_start_ms, window_end_ms=data.window_end_ms, days=args.days,
            )
        except Exception as exc:
            print(f"[{symbol}] backtest failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        results.append(result)
        path = save_result(result, cfg.log_dir)
        print(f"[{symbol}] {len(data.candles)} candles, {result.metrics()['trades']} trades. Full result: {path}")
        print()

    print(format_results_table(results))
    print()

    failures = []
    for result in results:
        take_mult = float(result.settings.get("take_r_multiplier", 2.0) or 2.0)
        for index, problems in guard_failures(result.trades, take_mult=take_mult):
            failures.append(f"{result.symbol} trade #{index + 1}: {', '.join(problems)}")
    if failures:
        print("GUARD CHECK FAILED: simulated trades broke the risk rules:")
        for line in failures[:50]:
            print(f"  - {line}")
        return 1
    print(
        "Guard check: PASS. 0 trades risked more than 2% of the balance at entry. "
        "Every trade reached its configured take multiple (1:2 for old presets, 1:0.5 for the high win rate preset)."
    )
    return 0


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)

    if getattr(args, "testnet_selftest", False):
        return run_testnet_selftest_mode(args)
    if getattr(args, "universe_backtest", False):
        return run_universe_backtest_mode(args)
    if args.backtest:
        return run_backtest_mode(args)

    try:
        cfg = load_config(overrides={"STRATEGY": args.strategy} if args.strategy else None)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    # Keep working with config-like objects (including test doubles) by filling
    # in the attributes that main() and the engine read, when they are missing.
    _defaults = {
        "mode": "testnet", "is_live": False, "api_key": "", "api_secret": "",
        "base_url": "https://testnet.binancefuture.com", "symbols": ("BTCUSDT",),
        "timeframe": "15m", "risk_per_trade_pct": 2.0, "max_leverage": 5,
        "daily_loss_limit_pct": 5.0, "max_consecutive_losses": 3,
        "max_drawdown_pct": 10.0, "stop_atr_multiplier": 1.5, "strategy": "ema_cross",
        "htf_timeframe": "4h", "htf_ema_period": 50, "adx_period": 14,
        "adx_min": 20.0, "donchian_lookback": 20, "ema_fast": 9, "ema_slow": 21,
        "atr_period": 14, "loop_seconds": 20, "fee_rate": 0.0005,
        "log_dir": "logs", "state_file": "state/state.json",
        "max_open_positions": 0, "max_open_risk_pct": 0.0,
        "sizing_balance_usdt": 0.0, "maker_fee_rate": 0.0002,
        "take_r_multiplier": 2.0, "limit_entry_enabled": False,
        "limit_pad_atr": 0.0, "limit_offset_atr": 0.0, "max_fee_in_r": 0.0,
        "block_entry_hours": (), "take_as_limit": False,
    }
    for _name, _value in _defaults.items():
        if not hasattr(cfg, _name):
            try:
                setattr(cfg, _name, _value)
            except Exception:
                pass

    # Single-cycle mode is a testnet tool: refuse a mainnet base URL.
    if getattr(args, "once", False) and not getattr(cfg, "is_live", False):
        _base = str(getattr(cfg, "base_url", "") or "")
        if "testnet" not in _base.lower() and "demo" not in _base.lower():
            print(f"[ONCE] Refused: base URL is not a testnet or demo host: {_base}", file=sys.stderr)
            return 1

    if args.preflight:
        log = setup_logging(cfg.log_dir)
        client = BinanceFuturesClient(cfg.api_key, cfg.api_secret, cfg.base_url)
        store = StateStore(cfg.state_file)
        engine = TradingEngine(cfg, client, store, log)
        return 0 if engine.preflight() else 1

    log = setup_logging(cfg.log_dir)
    log.info("=" * 72)
    if cfg.is_live:
        log.warning("LIVE MODE: THIS BOT WILL TRADE REAL MONEY. Risk per trade is capped at %.2f%% of balance.",
                    cfg.risk_per_trade_pct)
        log.warning("You confirmed with BOT_LIVE_CONFIRM. If you did not mean this, stop the bot now (Ctrl+C).")
    else:
        log.info("TESTNET MODE: paper funds only. base_url=%s", cfg.base_url)
    strategy = build_strategy(cfg)
    log.info(
        "Settings: symbols=%s | timeframe=%s | strategy=%s (%s) | risk/trade=%.2f%% | max leverage=%dx | "
        "daily loss limit=%.2f%% | max consecutive losses=%d | max drawdown=%.2f%% | stop=%.1f x ATR(%d) | "
        "EMA %d/%d | loop=%ss",
        ",".join(cfg.symbols), cfg.timeframe, cfg.strategy, strategy.describe(cfg),
        cfg.risk_per_trade_pct, cfg.max_leverage,         cfg.daily_loss_limit_pct, cfg.max_consecutive_losses,
        cfg.max_drawdown_pct, cfg.stop_atr_multiplier, cfg.atr_period, cfg.ema_fast, cfg.ema_slow,
        cfg.loop_seconds,
    )
    log.info(
        "Trade rules: %s | take=%.2fR | maker fee=%.4f | taker fee=%.4f | limit entry=%s "
        "(offset %.2f ATR, pad %.2f ATR) | limit take=%s | max fee in R=%g | blocked hours=%s.",
        cfg.strategy, cfg.take_r_multiplier, cfg.maker_fee_rate, cfg.fee_rate,
        cfg.limit_entry_enabled, cfg.limit_offset_atr, cfg.limit_pad_atr, cfg.take_as_limit,
        cfg.max_fee_in_r, list(cfg.block_entry_hours) or "none",
    )
    if cfg.strategy == "high_win_rate":
        log.warning(
            "HIGH WIN RATE PRESET (R4_ALL50): paper/testnet only, not validated live. "
            "The 2% risk cap, daily loss limit and kill switch stay on. Do not use real money."
        )
        if cfg.is_live:
            log.warning("LIVE MODE with high_win_rate is not validated; use testnet/paper only.")

    client = BinanceFuturesClient(cfg.api_key, cfg.api_secret, cfg.base_url)
    store = StateStore(cfg.state_file)
    engine = TradingEngine(cfg, client, store, log)

    try:
        if args.reset_kill:
            balance = engine.reset_kill()
            log.warning("[RESET] Kill switch cleared. Loss streak and drawdown peak reset (peak = %.2f USDT).", balance)
            if not (args.check or args.once):
                return 0
        if args.check:
            return 0 if engine.check() else 1
        engine.startup()
        engine.run(once=args.once)
    except KeyboardInterrupt:
        log.info("[STOP] Stopped by user (Ctrl+C). Exchange-side stop/take orders stay on Binance.")
        return 0
    except Exception as exc:
        log.error("[FATAL] %s: %s", type(exc).__name__, exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
