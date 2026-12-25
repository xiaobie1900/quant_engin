"""Run 70/30 IS/OOS PA backtest reports with multi-strategy, multi-TF, and A/B comparison support.

Usage:
  python scripts/run_backtest.py                              # Default pa_v1_mvp on 5m+1h (cache-first)
  python scripts/run_backtest.py --strategy pa_v2 --exec-tf 15m --ctx-tf 1h
  python scripts/run_backtest.py --compare pa_v1_mvp pa_v2 --exec-tf 15m --ctx-tf 1h
  python scripts/run_backtest.py --update                     # Incrementally append latest bars
  python scripts/run_backtest.py --refresh --days 90          # Force full re-download
"""

import argparse
import time
from datetime import datetime, timezone
from decimal import Decimal

from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.backtest.runner import BacktestReport, BacktestRunner
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.domain.models import Bar
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _print_report(label: str, report: BacktestReport, initial_equity: Decimal) -> None:
    ret_pct = ((report.ending_equity - initial_equity) / initial_equity) * Decimal("100")
    print(f"\n--- {label} (strategy={report.strategy_id}, tf={report.timeframe_pair}, run_id={report.run_id}) ---")
    print(
        f"Bars: {report.total_bars} | Signals: {report.total_signals} "
        f"(Approved: {report.approved_signals}, Rejected: {report.rejected_signals}) | "
        f"Trades: {report.total_trades} | WinRate: {report.win_rate * 100:.1f}% | "
        f"Payoff: {report.payoff_ratio:.2f} | PF: {report.profit_factor:.2f} | "
        f"Exp(R): {report.expectancy_r:+.3f} | MaxDD(R): {report.max_drawdown_r:.2f} | "
        f"MFE Capture: {report.mfe_capture_ratio:.2f} | "
        f"Equity: {report.ending_equity:.2f} USDT ({ret_pct:+.2f}%)"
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
    if report.by_close_reason:
        print("  Close Reason Attribution:")
        print(
            f"  {'CloseReason':<18} {'Trades':>6} {'WinRate':>8} {'Exp(R)':>8} "
            f"{'NetPnL':>10} {'AvgMFE(R)':>10} {'AvgMAE(R)':>10}"
        )
        for reason, s in sorted(report.by_close_reason.items()):
            print(
                f"  {reason:<18} {s.trades:>6} {s.win_rate * 100:>7.1f}% {s.expectancy_r:>+8.3f} "
                f"{s.net_pnl:>+10.2f} {s.avg_mfe_r:>+10.2f} {s.avg_mae_r:>+10.2f}"
            )


def _print_compare_table(
    symbol: str, rows: list[tuple[str, str, BacktestReport, BacktestReport]], initial_equity: Decimal
) -> None:
    print(f"\n=== A/B Comparison Summary: {symbol} ===")
    print(
        f"  {'Strategy':<12} {'TF':<8} {'IS_Tr':>5} {'IS_ExpR':>8} "
        f"{'OOS_Tr':>6} {'OOS_WR':>7} {'OOS_ExpR':>9} {'OOS_DD':>7} {'OOS_MFE%':>9} {'OOS_Ret%':>9}"
    )
    for strat_id, tf_pair, is_rep, oos_rep in rows:
        ret_pct = ((oos_rep.ending_equity - initial_equity) / initial_equity) * Decimal("100")
        print(
            f"  {strat_id:<12} {tf_pair:<8} {is_rep.total_trades:>5} {is_rep.expectancy_r:>+8.3f} "
            f"{oos_rep.total_trades:>6} {oos_rep.win_rate * 100:>6.1f}% {oos_rep.expectancy_r:>+9.3f} "
            f"{oos_rep.max_drawdown_r:>7.2f} {oos_rep.mfe_capture_ratio * 100:>8.1f}% {ret_pct:>+8.2f}%"
        )


def _merge_bars(existing: list[Bar], incoming: list[Bar]) -> list[Bar]:
    merged: dict[int, Bar] = {b.ts_open: b for b in existing}
    for b in incoming:
        merged[b.ts_open] = b
    return [merged[ts] for ts in sorted(merged)]


def _slice_recent_days(bars: list[Bar], days: int) -> list[Bar]:
    if not bars or days <= 0:
        return bars
    cutoff_ms = bars[-1].ts_close - days * 24 * 60 * 60 * 1000
    sliced = [b for b in bars if b.ts_open >= cutoff_ms]
    return sliced or bars


def _load_or_fetch_bars(
    symbol: str,
    days: int | None,
    refresh: bool,
    update: bool,
    fetcher: BinanceHistoryFetcher,
    pq_store: ParquetBarStore,
) -> list[Bar]:
    cached = pq_store.read_bars(symbol, Timeframe.M5)
    now_ms = int(time.time() * 1000)

    if cached and not refresh and not update:
        if days is not None:
            sliced = _slice_recent_days(cached, days)
            print(
                f"Using cached {len(sliced)} / {len(cached)} bars (last {days}d): "
                f"{_fmt_ts(sliced[0].ts_open)} -> {_fmt_ts(sliced[-1].ts_close)}"
            )
            return sliced
        print(f"Using cached {len(cached)} bars: {_fmt_ts(cached[0].ts_open)} -> {_fmt_ts(cached[-1].ts_close)}")
        return cached

    if cached and update and not refresh:
        start_ms = cached[-1].ts_open + Timeframe.M5.interval_ms
        if start_ms >= now_ms:
            bars = cached
            print(f"Cache already up-to-date ({len(cached)} bars).")
        else:
            print(f"Incrementally fetching {symbol} 5m klines since {_fmt_ts(start_ms)}...")
            new_bars = fetcher.fetch_klines(symbol, start_ms, now_ms, Timeframe.M5)
            bars = _merge_bars(cached, new_bars)
            pq_store.write_bars(symbol, Timeframe.M5, bars)
            print(f"Appended {len(new_bars)} bars; total {len(bars)}: {_fmt_ts(bars[0].ts_open)} -> {_fmt_ts(bars[-1].ts_close)}")
        if days is not None:
            sliced = _slice_recent_days(bars, days)
            print(
                f"Sliced last {days}d: {len(sliced)} / {len(bars)} bars "
                f"({_fmt_ts(sliced[0].ts_open)} -> {_fmt_ts(sliced[-1].ts_close)})"
            )
            return sliced
        return bars

    fetch_days = days if days is not None else 90
    start_ms = now_ms - fetch_days * 24 * 60 * 60 * 1000
    print(f"Fetching {symbol} 5m klines ({fetch_days} days)...")
    bars = fetcher.fetch_klines(symbol, start_ms, now_ms, Timeframe.M5)
    pq_store.write_bars(symbol, Timeframe.M5, bars)
    print(f"Fetched & cached {len(bars)} bars: {_fmt_ts(bars[0].ts_open)} -> {_fmt_ts(bars[-1].ts_close)}")
    return bars


def _parse_exec_tfs_arg(raw: str | None) -> list[Timeframe] | None:
    if not raw or not raw.strip():
        return None
    items = [Timeframe(tok.strip()) for tok in raw.split(",") if tok.strip()]
    return list(dict.fromkeys(items)) if items else None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run PA 70/30 IS/OOS backtest or A/B comparison.")
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Symbols to backtest (omit to use all symbols configured in YAML)",
    )
    parser.add_argument("--strategy", default="pa_v1_mvp", help="Strategy ID (pa_v1_mvp | pa_v2 | pa_v2.1)")
    parser.add_argument("--compare", nargs="+", default=None, help="Run A/B comparison across strategies, e.g. --compare pa_v2 pa_v2.1")
    parser.add_argument(
        "--exec-tf",
        default=None,
        help="Execution timeframe(s), e.g. 15m or 15m,1h (omit to use strategy/symbol configured exec_tfs)",
    )
    parser.add_argument("--ctx-tf", default=None, help="Context timeframe (1h, 4h, 1d; optional for single-TF strategies like pa_v2.1)")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Slice recent N days from cache/update, or lookback days for --refresh / cold start (default: all cached / 90 for refresh)",
    )
    parser.add_argument("--update", action="store_true", help="Incrementally fetch new bars since last cached bar")
    parser.add_argument("--refresh", action="store_true", help="Force full re-fetch of --days history")
    parser.add_argument("--no-save-db", action="store_true", help="Skip persisting backtest runs to SQLite")
    parser.add_argument(
        "--risk-level",
        choices=["conservative", "moderate", "aggressive"],
        default=None,
        help="Risk profile preset (conservative | moderate | aggressive; omit to use YAML risk config)",
    )
    parser.add_argument(
        "--strategy-level",
        choices=["conservative", "moderate", "aggressive"],
        default=None,
        help="Strategy parameter profile for pa_v2.1 (conservative | moderate | aggressive; omit to use active_snapshots)",
    )
    parser.add_argument("--config", default="config/settings.example.yaml", help="Path to YAML config")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    effective_risk = cfg.resolve_risk_config(args.risk_level)
    instruments = cfg.instrument_map()
    target_symbols = args.symbols if args.symbols else list(instruments.keys())
    fetcher = BinanceHistoryFetcher(proxy_config=cfg.proxy, binance_config=cfg.binance)
    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    store = None if args.no_save_db else SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
    initial_equity = Decimal("10000")
    run_tag = datetime.now(timezone.utc).strftime("%m%d_%H%M%S")
    print(
        f"Risk Profile: {args.risk_level or 'yaml-default'} "
        f"(mode={effective_risk.sizing_mode}, risk={effective_risk.risk_per_trade_pct}, lev={effective_risk.max_leverage}x, "
        f"fee_cap={effective_risk.max_fee_to_risk_ratio}, daily_limit={effective_risk.daily_loss_limit_pct}) | "
        f"PA_V2.1 Strategy Profile: {args.strategy_level or 'active_snapshots'}"
    )

    explicit_exec_tfs = _parse_exec_tfs_arg(args.exec_tf)
    ctx_tf = Timeframe(args.ctx_tf) if args.ctx_tf else None
    strategy_list = args.compare if args.compare else [args.strategy]

    try:
        for symbol in target_symbols:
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
            instrument = instruments[symbol]
            compare_rows: list[tuple[str, str, BacktestReport, BacktestReport]] = []

            for strat_id in strategy_list:
                is_single_tf = strat_id == "pa_v2.1"
                if strat_id == "pa_v1_mvp" and (args.compare or explicit_exec_tfs is None):
                    strat_exec_tfs = [Timeframe.M5]
                else:
                    strat_exec_tfs = cfg.strategy.resolve_exec_tfs(strat_id, symbol, explicit_exec_tfs)
                strat_ctx_tf: Timeframe | None = (
                    None
                    if is_single_tf
                    else (Timeframe.H1 if strat_id == "pa_v1_mvp" and args.compare else (ctx_tf or Timeframe.H1))
                )
                strat_level = args.strategy_level if strat_id == "pa_v2.1" else None
                strat_risk = cfg.resolve_risk_config(args.risk_level, strategy_id=strat_id, symbol=symbol)
                resolved_params = cfg.strategy.resolve_params(
                    strategy_id=strat_id,
                    symbol=symbol,
                    asset_class=instrument.asset_class,
                    strategy_level=strat_level,
                    exec_tf=strat_exec_tfs[0],
                )
                tf_params_map = (
                    {
                        tf.value: cfg.strategy.resolve_params(
                            strategy_id=strat_id,
                            symbol=symbol,
                            asset_class=instrument.asset_class,
                            strategy_level=strat_level,
                            exec_tf=tf,
                        )
                        for tf in strat_exec_tfs
                    }
                    if len(strat_exec_tfs) > 1
                    else None
                )
                runner = BacktestRunner(
                    instrument=instrument,
                    risk_config=strat_risk,
                    initial_equity=initial_equity,
                    store=store,
                    strategy_id=strat_id,
                    exec_tf=strat_exec_tfs[0],
                    exec_tfs=strat_exec_tfs,
                    ctx_tf=strat_ctx_tf,
                    strategy_params=resolved_params,
                    tf_strategy_params=tf_params_map,
                    check_same_bar_sl=is_single_tf,
                    conservative_same_bar=is_single_tf,
                    risk_level=args.risk_level,
                    strategy_level=strat_level,
                )
                is_rep, oos_rep = runner.run_is_oos_split(bars, in_sample_ratio=0.7, run_tag=run_tag)
                _print_report(f"{symbol} [In-Sample 70%]", is_rep, initial_equity)
                _print_report(f"{symbol} [Out-of-Sample 30%]", oos_rep, initial_equity)
                compare_rows.append((strat_id, oos_rep.timeframe_label, is_rep, oos_rep))

            if args.compare:
                _print_compare_table(symbol, compare_rows, initial_equity)
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    main()
