"""Fetch real Binance USDS-M 5m klines and run 70/30 IS/OOS PA backtest reports."""

from datetime import datetime, timezone
from decimal import Decimal
import time

from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.backtest.runner import BacktestReport, BacktestRunner
from quant_engine.config import AppConfig
from quant_engine.domain.enums import Timeframe
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario
from quant_engine.strategy.scenarios.range_sweep import RangeSweepScenario
from quant_engine.strategy.scenarios.trend_pullback import TrendPullbackScenario


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _print_report(label: str, report: BacktestReport, initial_equity: Decimal) -> None:
    ret_pct = ((report.ending_equity - initial_equity) / initial_equity) * Decimal("100")
    print(f"\n--- {label} ---")
    print(
        f"Bars: {report.total_bars} | Signals: {report.total_signals} "
        f"(Approved: {report.approved_signals}, Rejected: {report.rejected_signals}) | "
        f"Trades: {len(report.trades)} | Equity: {report.ending_equity:.2f} USDT ({ret_pct:+.2f}%)"
    )
    if report.reject_reasons:
        reasons_str = ", ".join(f"{k}={v}" for k, v in sorted(report.reject_reasons.items(), key=lambda x: -x[1]))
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


def main() -> None:
    cfg = AppConfig.from_yaml("config/settings.example.yaml")
    instruments = cfg.instrument_map()
    fetcher = BinanceHistoryFetcher(proxy_config=cfg.proxy, binance_config=cfg.binance)
    pq_store = ParquetBarStore(cfg.storage.parquet_dir)

    days = 90
    end_ts_ms = int(time.time() * 1000)
    start_ts_ms = end_ts_ms - days * 24 * 60 * 60 * 1000
    initial_equity = Decimal("10000")

    for symbol in ("BTCUSDT", "ETHUSDT"):
        print(f"\n==========================================")
        print(f"Fetching {symbol} 5m klines ({days} days)...")
        try:
            bars = fetcher.fetch_klines(symbol, start_ts_ms, end_ts_ms, Timeframe.M5)
            pq_store.write_bars(symbol, Timeframe.M5, bars)
            print(f"Fetched & cached {len(bars)} bars: {_fmt_ts(bars[0].ts_open)} -> {_fmt_ts(bars[-1].ts_close)}")
        except Exception as exc:
            print(f"Fetch failed ({exc}); falling back to cached Parquet...")
            bars = pq_store.read_bars(symbol, Timeframe.M5)
            if not bars:
                raise
            print(f"Loaded {len(bars)} cached bars: {_fmt_ts(bars[0].ts_open)} -> {_fmt_ts(bars[-1].ts_close)}")

        runner = BacktestRunner(
            instrument=instruments[symbol],
            scenarios=[
                BreakoutAILScenario(),
                TrendPullbackScenario(),
                RangeSweepScenario(),
            ],
            risk_config=cfg.risk,
            initial_equity=initial_equity,
        )
        is_rep, oos_rep = runner.run_is_oos_split(bars, in_sample_ratio=0.7)
        _print_report(f"{symbol} [In-Sample 70%]", is_rep, initial_equity)
        _print_report(f"{symbol} [Out-of-Sample 30%]", oos_rep, initial_equity)


if __name__ == "__main__":
    main()
