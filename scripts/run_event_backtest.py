"""CLI runner for single or multi-symbol Gate 15m Event Contract backtests."""

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.backtest.event_runner import EventBacktestRunner
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventSettlementTrack,
    EventSizingMode,
)
from quant_engine.storage.event_parquet_store import EventParquetStore
from quant_engine.storage.event_sqlite_store import EventRunRecord, EventSQLiteStore
from quant_engine.strategy.event_contract.config import EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorExtractor


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Gate 15m Event Contract backtest (ec_v1).")
    parser.add_argument("--symbols", type=str, default="ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT")
    parser.add_argument("--track", type=str, default="SPOT_INDEX", choices=["SPOT_INDEX", "TWAP_60S"])
    parser.add_argument(
        "--mode",
        type=str,
        default="anchor_5050_hold",
        choices=[m.value for m in EventExecutionMode],
    )
    parser.add_argument(
        "--sizing",
        type=str,
        default="controlled_ladder",
        choices=[s.value for s in EventSizingMode],
    )
    parser.add_argument("--window-minutes", type=int, default=15, choices=[5, 15], help="Event horizon (5 or 15)")
    parser.add_argument("--maker", action="store_true", default=True)
    parser.add_argument("--taker", action="store_true", default=False, help="Force Taker entry (0.07*p*(1-p) fee)")
    parser.add_argument("--days", type=int, default=30, help="Evaluate final N days (default: 30)")
    parser.add_argument("--initial-equity", type=str, default="1000")
    parser.add_argument("--min-prob", type=str, default="0.56")
    parser.add_argument("--min-ev", type=str, default="0.04")
    parser.add_argument("--no-save-db", action="store_true", default=False, help="Skip writing to event_backtest.db")
    parser.add_argument("--params-json", type=str, default=None, help="Optional JSON file with EventStrategyConfig")
    parser.add_argument("--config", type=str, default=None)
    args = parser.parse_args()

    app_cfg = AppConfig.from_yaml(args.config) if args.config else AppConfig()
    store = EventParquetStore(Path(app_cfg.storage.parquet_dir) / "event_1m")
    symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip())

    if args.params_json:
        raw = json.loads(Path(args.params_json).read_text(encoding="utf-8"))
        ev_cfg = EventStrategyConfig.model_validate(raw)
    else:
        ev_cfg = EventStrategyConfig(
            symbols=symbols,
            window_minutes=args.window_minutes,
            settlement_track=EventSettlementTrack(args.track),
            execution_mode=EventExecutionMode(args.mode),
            sizing_mode=EventSizingMode(args.sizing),
            use_maker_entry=not args.taker,
            min_prob_win=Decimal(args.min_prob),
            min_ev_per_share=Decimal(args.min_ev),
        )

    extractor = EventFactorExtractor()
    datasets = {}
    for sym in ev_cfg.symbols:
        spot = store.read_numpy(sym, "spot")
        perp = store.read_numpy(sym, "perp")
        if not spot:
            print(f"[WARN] Missing 1m spot data for {sym}, skipping.")
            continue
        datasets[sym] = extractor.build_dataset(
            sym,
            spot,
            perp,
            window_minutes=ev_cfg.window_minutes,
            knn_lookback_windows=ev_cfg.knn_lookback_windows,
            knn_k=ev_cfg.knn_k,
        )

    if not datasets:
        raise SystemExit("No 1m event datasets found. Run scripts/sync_event_data.py first.")
    extractor.enrich_cross_asset_factors(datasets)

    max_ts = max(int(ds.window_start_ts[-1]) for ds in datasets.values())
    start_ts = max_ts - args.days * 86_400_000

    runner = EventBacktestRunner(ev_cfg, initial_equity=Decimal(args.initial_equity))
    report = runner.run(datasets, eval_start_ts=start_ts, eval_end_ts=max_ts)

    run_id = f"ec_{ev_cfg.window_minutes}m_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    if not args.no_save_db:
        db = EventSQLiteStore(app_cfg.storage.event_db_path_for(EnvMode.BACKTEST), env_mode=EnvMode.BACKTEST)
        try:
            summary = {
                "span_days": round(report.span_days, 2),
                "initial_equity": float(report.initial_equity),
                "ending_equity": float(report.ending_equity),
                "total_return_pct": round(report.total_return_pct, 2),
                "return_30d_equiv_pct": round(report.return_30d_equiv_pct, 2),
                "max_drawdown_pct": round(report.max_drawdown_pct, 2),
                "mc95_max_drawdown_pct": round(report.mc95_max_drawdown_pct, 2),
                "total_trades": report.total_trades,
                "wins": report.wins,
                "losses": report.losses,
                "ties": report.ties,
                "win_rate_pct": round(report.win_rate * 100.0, 2),
                "bare_ev_pct": round(report.bare_ev_per_dollar * 100.0, 2),
                "brier_score": round(report.brier_score, 5),
                "ece_calibration": round(report.ece_calibration, 5),
                "total_fees_usdt": float(report.total_fees_usdt),
                "trades_by_symbol": report.trades_by_symbol,
                "win_rate_by_symbol": {k: round(v * 100.0, 2) for k, v in report.win_rate_by_symbol.items()},
            }
            db.save_run(
                EventRunRecord(
                    run_id=run_id,
                    env_mode=EnvMode.BACKTEST,
                    name=f"ec_v1 {ev_cfg.window_minutes}m {ev_cfg.execution_mode.value} ({args.days}d)",
                    horizon_mode=f"{ev_cfg.window_minutes}m",
                    symbols=tuple(datasets.keys()),
                    settlement_track=ev_cfg.settlement_track.value,
                    execution_mode=ev_cfg.execution_mode.value,
                    sizing_mode=ev_cfg.sizing_mode.value,
                    started_at=start_ts,
                    finished_at=max_ts,
                    created_at=int(time.time() * 1000),
                    params_json=json.dumps(ev_cfg.model_dump(mode="json"), ensure_ascii=False),
                    summary_json=json.dumps(summary, ensure_ascii=False),
                )
            )
            db.save_trades(run_id, report.trades)
        finally:
            db.close()

    print("=" * 72)
    print(f"ec_v1 Backtest | run_id={run_id} | Track={ev_cfg.settlement_track.value} | Mode={ev_cfg.execution_mode.value} | Sizing={ev_cfg.sizing_mode.value}")
    print(f"Entry={'MAKER (0% fee)' if ev_cfg.use_maker_entry else 'TAKER (0.07*p*(1-p) fee)'} | Span={report.span_days:.1f}d")
    print("-" * 72)
    print(f"Ending Equity      : {report.ending_equity:.2f} USDT (from {report.initial_equity:.2f})")
    print(f"Total Return       : {report.total_return_pct:+.2f}%  |  30d Equiv Return : {report.return_30d_equiv_pct:+.2f}%")
    print(f"Max Drawdown       : {report.max_drawdown_pct:.2f}%   |  MC95 MaxDD (1k)  : {report.mc95_max_drawdown_pct:.2f}%")
    print(f"Trades / Win Rate  : {report.total_trades} ({report.wins}W/{report.losses}L/{report.ties}T) | WR={report.win_rate*100:.2f}%")
    print(f"Bare Equal-Stake EV: {report.bare_ev_per_dollar*100:+.2f}%/trade | Bare Sum ROI={report.bare_total_roi_pct:+.1f}%")
    print(f"Avg Entry / Pred P : {report.avg_entry_price:.4f} / {report.avg_predicted_prob:.4f} | Brier={report.brier_score:.4f} | ECE={report.ece_calibration:.4f}")
    print(f"Maker Fill Rate    : {report.maker_fill_rate*100:.1f}% | Total Fees: {report.total_fees_usdt:.2f} USDT")
    print(f"By Symbol          : { {s: f'{report.trades_by_symbol[s]}t/{report.win_rate_by_symbol[s]*100:.1f}%' for s in report.trades_by_symbol} }")
    print("=" * 72)


if __name__ == "__main__":
    main()
