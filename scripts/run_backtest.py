"""Run 70/30 IS/OOS PA backtest reports with cache-first Parquet loading.

Usage:
  python scripts/run_backtest.py                  # Cache-first (no network if Parquet exists)
  python scripts/run_backtest.py --update         # Incrementally append latest bars to cache
  python scripts/run_backtest.py --refresh --days 90  # Force full re-download of N days
"""

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import time

from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.backtest.runner import BacktestReport, BacktestRunner
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.domain.models import Bar
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario
from quant_engine.strategy.scenarios.range_sweep import RangeSweepScenario
from quant_engine.strategy.scenarios.trend_pullback import TrendPullbackScenario


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _print_report(label: str, report: BacktestReport, initial_equity: Decimal) -> None:
    ret_pct = ((report.ending_equity - initial_equity) / initial_equity) * Decimal("100")
    print(f"\n--- {label} (run_id={report.run_id}) ---")
    print(
        f"Bars: {report.total_bars} | Signals: {report.total_signals} "
        f"(Approved: {report.approved_signals}, Rejected: {report.rejected_signals}) | "
        f"Trades: {len(report.trades)} | Equity: {report.ending_equity:.2f} USDT ({ret_pct:+.2f}%)"
    )
    if report.reject_reasons:
        reasons_str = ", ".join(
            f"{k}={v}" for k, v in sorted(report.reject_reasons.items(), key=lambda x: -x[1])
        )
        print(f"  Rejects: {reasons_str}")
    if not report.by_scenario:
        print("  (No closed trades)")
        return
    print(
        f"  {'Scenario':<18} {'Trades':>6} {'WinRate':>8} {'Exp(R)':>8} "
        f"{'NetPnL':>10} {'MaxDD(R)':>9} {'AvgMFE(R)':>10} {'AvgMAE(R)':>10}"
    )
    for name, s in sorted(report.by_scenario.items()):
        print(
            f"  {name:<18} {s.trades:>6} {s.win_rate * 100:>7.1f}% {s.expectancy_r:>+8.3f} "
            f"{s.net_pnl:>+10.2f} {s.max_drawdown_r:>9.2f} {s.avg_mfe_r:>+10.2f} {s.avg_mae_r:>+10.2f}"
        )


def _merge_bars(existing: list[Bar], incoming: list[Bar]) -> list[Bar]:
    merged: dict[int, Bar] = {b.ts_open: b for b in existing}
    for b in incoming:
        merged[b.ts_open] = b
    return [merged[ts] for ts in sorted(merged)]


def _load_or_fetch_bars(
    symbol: str,
    days: int,
    refresh: bool,
    update: bool,
    fetcher: BinanceHistoryFetcher,
    pq_store: ParquetBarStore,
) -> list[Bar]:
    cached = pq_store.read_bars(symbol, Timeframe.M5)
    now_ms = int(time.time() * 1000)

    if cached and not refresh and not update:
        print(f"Using cached {len(cached)} bars: {_fmt_ts(cached[0].ts_open)} -> {_fmt_ts(cached[-1].ts_close)}")
        return cached

    if cached and update and not refresh:
        start_ms = cached[-1].ts_open + Timeframe.M5.interval_ms
        if start_ms >= now_ms:
            print(f"Cache already up-to-date ({len(cached)} bars).")
            return cached
        print(f"Incrementally fetching {symbol} 5m klines since {_fmt_ts(start_ms)}...")
        new_bars = fetcher.fetch_klines(symbol, start_ms, now_ms, Timeframe.M5)
        bars = _merge_bars(cached, new_bars)
        pq_store.write_bars(symbol, Timeframe.M5, bars)
        print(f"Appended {len(new_bars)} bars; total {len(bars)}: {_fmt_ts(bars[0].ts_open)} -> {_fmt_ts(bars[-1].ts_close)}")
        return bars

    start_ms = now_ms - days * 24 * 60 * 60 * 1000
    print(f"Fetching {symbol} 5m klines ({days} days)...")
    bars = fetcher.fetch_klines(symbol, start_ms, now_ms, Timeframe.M5)
    pq_store.write_bars(symbol, Timeframe.M5, bars)
    print(f"Fetched & cached {len(bars)} bars: {_fmt_ts(bars[0].ts_open)} -> {_fmt_ts(bars[-1].ts_close)}")
    return bars


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run PA 70/30 IS/OOS backtest.")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"], help="Symbols to backtest")
    parser.add_argument("--days", type=int, default=90, help="Lookback days for --refresh or cold start")
    parser.add_argument("--update", action="store_true", help="Incrementally fetch new bars since last cached bar")
    parser.add_argument("--refresh", action="store_true", help="Force full re-fetch of --days history")
    parser.add_argument("--no-save-db", action="store_true", help="Skip persisting backtest runs to SQLite")
    parser.add_argument("--config", default="config/settings.example.yaml", help="Path to YAML config")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    instruments = cfg.instrument_map()
    fetcher = BinanceHistoryFetcher(proxy_config=cfg.proxy, binance_config=cfg.binance)
    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    store = None if args.no_save_db else SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
    initial_equity = Decimal("10000")
    run_tag = datetime.now(timezone.utc).strftime("%m%d_%H%M%S")

    try:
        for symbol in args.symbols:
            print(f"\n==========================================")
            print(f"Symbol: {symbol}")
            bars = _load_or_fetch_bars(
                symbol=symbol,
                days=args.days,
                refresh=args.refresh,
                update=args.update,
                fetcher=fetcher,
                pq_store=pq_store,
            )
            runner = BacktestRunner(
                instrument=instruments[symbol],
                scenarios=[
                    BreakoutAILScenario(),
                    TrendPullbackScenario(),
                    RangeSweepScenario(),
                ],
                risk_config=cfg.risk,
                initial_equity=initial_equity,
                store=store,
            )
            is_rep, oos_rep = runner.run_is_oos_split(bars, in_sample_ratio=0.7, run_tag=run_tag)
            _print_report(f"{symbol} [In-Sample 70%]", is_rep, initial_equity)
            _print_report(f"{symbol} [Out-of-Sample 30%]", oos_rep, initial_equity)
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    main()
