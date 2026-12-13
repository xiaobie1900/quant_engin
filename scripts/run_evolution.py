"""One-command automated PA_V2 evolution pipeline (Stage 1 Ablation + Stage 2 Optuna WFO + PromotionGate).

Usage:
  python scripts/run_evolution.py --symbols BTCUSDT --n-trials 20 --workers 4
  python scripts/run_evolution.py --symbols BTCUSDT ETHUSDT --slice-mode REGIME_BALANCED --days 90
"""

import argparse
from decimal import Decimal

from quant_engine.config import AppConfig
from quant_engine.domain.enums import DataSliceMode, EnvMode, Timeframe
from quant_engine.evolution import EvolutionEngine, PromotionGateConfig
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore


def _parse_tf_pairs(
    raw_pairs: list[str] | None, strategy_id: str
) -> tuple[tuple[Timeframe, Timeframe | None], ...]:
    is_single_tf = strategy_id == "pa_v2.1"
    if not raw_pairs:
        raw_pairs = ["5m", "15m", "30m", "1h"] if is_single_tf else ["5m+1h", "15m+1h", "15m+4h"]
    parsed: list[tuple[Timeframe, Timeframe | None]] = []
    for item in raw_pairs:
        if "+" in item:
            parts = item.split("+")
            if len(parts) != 2:
                raise ValueError(f"Invalid timeframe pair '{item}', expected format like '15m+1h'")
            parsed.append((Timeframe(parts[0].strip()), None if is_single_tf else Timeframe(parts[1].strip())))
        else:
            parsed.append((Timeframe(item.strip()), None if is_single_tf else Timeframe.H1))
    return tuple(parsed)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run PA_V2 automated evolution (Ablation + Optuna WFO + Gates).")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT"], help="Symbols to evolve")
    parser.add_argument("--strategy", default="pa_v2", help="Target strategy ID (default: pa_v2)")
    parser.add_argument(
        "--slice-mode",
        default=DataSliceMode.RECENT_ADAPTIVE.value,
        choices=[m.value for m in DataSliceMode],
        help="Dataset curation mode",
    )
    parser.add_argument("--days", type=int, default=90, help="Lookback days for curation")
    parser.add_argument(
        "--tf-pairs",
        nargs="+",
        default=None,
        help="Timeframe pool for Stage 1 ablation (e.g. '5m 15m 30m 1h' for pa_v2.1 or '5m+1h 15m+1h' for pa_v2)",
    )
    parser.add_argument("--n-trials", type=int, default=20, help="Optuna TPE trials in Stage 2")
    parser.add_argument("--n-folds", type=int, default=3, help="Rolling WFO folds")
    parser.add_argument("--top-k", type=int, default=2, help="Top-K candidates to persist to SQLite")
    parser.add_argument("--workers", type=int, default=1, help="Parallel worker processes for Stage 1 ablation")
    parser.add_argument("--min-oos-trades", type=int, default=25, help="PromotionGate minimum OOS trades")
    parser.add_argument("--no-save-db", action="store_true", help="Skip persisting experiments and Top-K runs")
    parser.add_argument("--config", default="config/settings.example.yaml", help="Path to YAML config")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    instruments = cfg.instrument_map()
    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    store = None if args.no_save_db else SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
    tf_pairs = _parse_tf_pairs(args.tf_pairs, args.strategy)
    slice_mode = DataSliceMode(args.slice_mode)
    gate_cfg = PromotionGateConfig(min_oos_trades=args.min_oos_trades)

    try:
        for symbol in args.symbols:
            bars = pq_store.read_bars(symbol, Timeframe.M5)
            if not bars:
                print(f"[{symbol}] No cached Parquet bars found. Run scripts/run_backtest.py --refresh first.")
                continue
            print(f"\n==========================================")
            print(f"Evolving {args.strategy} on {symbol} ({len(bars)} cached 5m bars, mode={slice_mode.value})")

            instrument = instruments[symbol]
            base_params = cfg.strategy.resolve_params(args.strategy, symbol, instrument.asset_class)
            engine = EvolutionEngine(
                instrument=instrument,
                risk_config=cfg.risk,
                strategy_id=args.strategy,
                gate_config=gate_cfg,
                store=store,
            )
            summary = engine.run_evolution(
                bars=bars,
                slice_mode=slice_mode,
                recent_days=args.days,
                tf_pairs=tf_pairs,
                n_trials=args.n_trials,
                n_folds=args.n_folds,
                top_k=args.top_k,
                workers=args.workers,
                base_params=base_params,
            )

            print(
                f"Curated Bars: {summary.curated_bars_count} / {summary.total_cached_bars} cached 5m bars "
                f"(mode={slice_mode.value}, days={args.days})"
            )
            print(f"Regime Distribution: {summary.regime_distribution}")
            print("\n--- Stage 1 Ablation (Top 5) ---")
            print(f"  {'TF':<8} {'Preset':<14} {'Trades':>6} {'WinRate':>8} {'Exp(R)':>8} {'MaxDD(R)':>9} {'NetPnL':>10}")
            for r in summary.ablation_results[:5]:
                print(
                    f"  {r.timeframe_pair:<8} {r.preset_name:<14} {r.trades:>6} "
                    f"{r.win_rate * Decimal('100'):>7.1f}% {r.expectancy_r:>+8.3f} "
                    f"{r.max_drawdown_r:>9.2f} {r.net_pnl:>+10.2f}"
                )

            print("\n--- Stage 2 Optuna WFO Top Candidates & PromotionGate ---")
            for idx, cand in enumerate(summary.top_candidates, start=1):
                gate_tag = "PASS -> SHADOW" if cand.gate_report.passed else "FAIL"
                print(
                    f"  #{idx} [{cand.timeframe_pair}] exp_id={cand.experiment_id} | "
                    f"IS_Exp={cand.is_expectancy_r:+.3f}R | OOS_Exp={cand.oos_expectancy_r:+.3f}R "
                    f"(Trades={cand.oos_trades_count}, WR={cand.oos_win_rate * 100:.1f}%, DD={cand.oos_max_dd_r:.2f}R) | "
                    f"Gate: {gate_tag}"
                )
                for chk in cand.gate_report.checks:
                    mark = "OK" if chk.passed else "FAIL"
                    print(f"      [{mark}] {chk.name}: {chk.detail}")
            if summary.persisted_run_ids:
                print(f"\nPersisted Top-K Dashboard runs: {', '.join(summary.persisted_run_ids)}")
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    main()
