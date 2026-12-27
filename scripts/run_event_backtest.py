"""CLI runner for single or dual-horizon Gate Event Contract backtests (ec_v1)."""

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

from quant_engine.backtest.event_runner import EventBacktestRunner, MultiHorizonEventRunner
from quant_engine.config import AppConfig
from quant_engine.dashboard.event_tasks import (
    CHAMPION_15M_FACTORS,
    CHAMPION_5M_FACTORS,
    serialize_event_report,
)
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
    parser = argparse.ArgumentParser(description="Run Gate 5m/15m/dual Event Contract backtest (ec_v1).")
    parser.add_argument("--horizon", type=str, default=None, choices=["dual_5m_15m", "5m", "15m"], help="Event horizon mode (overrides --window-minutes)")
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
    parser.add_argument("--window-minutes", type=int, default=15, choices=[5, 15], help="Single-horizon event window (5 or 15)")
    parser.add_argument("--maker", action="store_true", default=True)
    parser.add_argument("--taker", action="store_true", default=False, help="Force Taker entry (0.07*p*(1-p) fee)")
    parser.add_argument("--taker-half-spread", type=str, default="0.01", help="Taker half-spread stress buffer per share")
    parser.add_argument("--days", type=int, default=30, help="Evaluate final N days (default: 30)")
    parser.add_argument("--initial-equity", type=str, default="1000")
    parser.add_argument("--min-prob", type=str, default="0.56", help="Single-horizon min calibrated win probability")
    parser.add_argument("--min-prob-5m", type=str, default="0.585", help="5m min win probability")
    parser.add_argument("--min-prob-15m", type=str, default="0.605", help="15m min win probability")
    parser.add_argument("--stake-pct-5m", type=str, default="0.008", help="5m base stake fraction (V3 default: 0.008)")
    parser.add_argument("--stake-pct-15m", type=str, default="0.022", help="15m base stake fraction (V3 default: 0.022)")
    parser.add_argument("--max-concurrent-5m", type=int, default=1)
    parser.add_argument("--max-concurrent-15m", type=int, default=2)
    parser.add_argument("--daily-loss-limit", type=str, default="0.05")
    parser.add_argument("--dd-half-size", type=str, default="0.09")
    parser.add_argument("--min-ev", type=str, default="0.01")
    parser.add_argument(
        "--chronological-cal-split",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Sort pooled samples chronologically before 80/20 Platt calibration split (V4 default: True)",
    )
    parser.add_argument(
        "--center-prior-bias",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Shrink logistic/GBDT/Platt intercepts toward 0 (50/50 neutral prior; V4 default: True)",
    )
    parser.add_argument("--champion-preset", action=argparse.BooleanOptionalAction, default=False, help="Use validated V4 DUAL_V4_CHR_CTR_W7_20261227_1250 factor subsets and weights")
    parser.add_argument("--no-save-db", action="store_true", default=False, help="Skip writing to event_backtest.db")
    parser.add_argument("--params-json", type=str, default=None, help="Optional JSON file with EventStrategyConfig")
    parser.add_argument("--config", type=str, default=None)
    args = parser.parse_args()

    app_cfg = AppConfig.from_yaml(args.config) if args.config else AppConfig()
    store = EventParquetStore(Path(app_cfg.storage.parquet_dir) / "event_1m")
    symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip())
    horizon_mode = args.horizon or f"{args.window_minutes}m"
    use_maker = not args.taker
    taker_half_spread = Decimal(args.taker_half_spread) if args.taker else Decimal("0.0")
    init_eq = Decimal(args.initial_equity)

    extractor = EventFactorExtractor()

    def _load_horizon(win_min: int, knn_lb: int, syms: tuple[str, ...]) -> dict:
        ds_map = {}
        for sym in syms:
            spot = store.read_numpy(sym, "spot")
            perp = store.read_numpy(sym, "perp")
            if not spot or (horizon_mode == "dual_5m_15m" and not perp):
                print(f"[WARN] Missing 1m data for {sym}, skipping.")
                continue
            ds_map[sym] = extractor.build_dataset(
                sym,
                spot,
                perp,
                window_minutes=win_min,
                knn_lookback_windows=knn_lb,
            )
        if ds_map:
            extractor.enrich_cross_asset_factors(ds_map)
        return ds_map

    if horizon_mode == "dual_5m_15m":
        ds_5m = _load_horizon(5, 960, symbols)
        ds_15m = _load_horizon(15, 480, symbols)
        if not ds_5m or not ds_15m:
            raise SystemExit("No 1m event datasets found. Run scripts/sync_event_data.py first.")
        cfg_5m = EventStrategyConfig(
            symbols=tuple(ds_5m.keys()),
            window_minutes=5,
            settlement_track=EventSettlementTrack(args.track),
            execution_mode=EventExecutionMode(args.mode),
            sizing_mode=EventSizingMode(args.sizing),
            use_maker_entry=use_maker,
            taker_half_spread=taker_half_spread,
            min_prob_win=Decimal(args.min_prob_5m),
            min_ev_per_share=Decimal(args.min_ev),
            min_model_agreement=Decimal("0.35") if args.champion_preset else Decimal("0.50"),
            base_stake_pct=Decimal(args.stake_pct_5m),
            max_concurrent_correlated=args.max_concurrent_5m,
            daily_loss_limit_pct=Decimal(args.daily_loss_limit),
            drawdown_halve_threshold_pct=Decimal(args.dd_half_size),
            enabled_factors=CHAMPION_5M_FACTORS if args.champion_preset else EventStrategyConfig().enabled_factors,
            l2_reg=100.0 if args.champion_preset else 60.0,
            weight_logistic=1.0 if args.champion_preset else 0.65,
            weight_gated=0.0 if args.champion_preset else 0.25,
            weight_gbdt=0.0 if args.champion_preset else 0.10,
            train_lookback_windows=12960,
            retrain_interval_windows=2016,
            chronological_cal_split=args.chronological_cal_split,
            center_prior_bias=args.center_prior_bias,
        )
        cfg_15m = EventStrategyConfig(
            symbols=tuple(ds_15m.keys()),
            window_minutes=15,
            settlement_track=EventSettlementTrack(args.track),
            execution_mode=EventExecutionMode(args.mode),
            sizing_mode=EventSizingMode(args.sizing),
            use_maker_entry=use_maker,
            taker_half_spread=taker_half_spread,
            min_prob_win=Decimal(args.min_prob_15m),
            min_ev_per_share=Decimal(args.min_ev),
            min_model_agreement=Decimal("0.45") if args.champion_preset else Decimal("0.50"),
            base_stake_pct=Decimal(args.stake_pct_15m),
            max_concurrent_correlated=args.max_concurrent_15m,
            daily_loss_limit_pct=Decimal(args.daily_loss_limit),
            drawdown_halve_threshold_pct=Decimal(args.dd_half_size),
            enabled_factors=CHAMPION_15M_FACTORS if args.champion_preset else EventStrategyConfig().enabled_factors,
            l2_reg=80.0 if args.champion_preset else 60.0,
            weight_logistic=0.65,
            weight_gated=0.25,
            weight_gbdt=0.10,
            train_lookback_windows=4320,
            retrain_interval_windows=672,
            chronological_cal_split=args.chronological_cal_split,
            center_prior_bias=args.center_prior_bias,
        )
        max_ts = min(int(ds_5m[s].window_start_ts[-1]) for s in ds_5m)
        start_ts = max_ts - args.days * 86_400_000
        runner = MultiHorizonEventRunner(
            horizon_configs=[cfg_5m, cfg_15m],
            initial_equity=init_eq,
            global_daily_loss_limit_pct=Decimal(args.daily_loss_limit),
            global_drawdown_halve_pct=Decimal(args.dd_half_size),
            global_max_open_risk_pct=Decimal("0.048"),
        )
        report = runner.run([ds_5m, ds_15m], eval_start_ts=start_ts, eval_end_ts=max_ts)
        used_symbols = tuple(ds_5m.keys())
        ev_cfg_dump = {"5m": cfg_5m.model_dump(mode="json"), "15m": cfg_15m.model_dump(mode="json")}
        ev_cfg_track = cfg_5m.settlement_track.value
        ev_cfg_mode = cfg_5m.execution_mode.value
        ev_cfg_sizing = cfg_5m.sizing_mode.value
        ev_cfg_maker = cfg_5m.use_maker_entry
    else:
        win_min = 5 if horizon_mode == "5m" else 15
        if args.params_json:
            raw = json.loads(Path(args.params_json).read_text(encoding="utf-8"))
            ev_cfg = EventStrategyConfig.model_validate(raw)
        else:
            min_prob_val = args.min_prob_5m if (win_min == 5 and args.min_prob == "0.56" and args.horizon) else (
                args.min_prob_15m if (win_min == 15 and args.min_prob == "0.56" and args.horizon) else args.min_prob
            )
            stake_pct_val = args.stake_pct_5m if win_min == 5 else args.stake_pct_15m
            ev_cfg = EventStrategyConfig(
                symbols=symbols,
                window_minutes=win_min,
                settlement_track=EventSettlementTrack(args.track),
                execution_mode=EventExecutionMode(args.mode),
                sizing_mode=EventSizingMode(args.sizing),
                use_maker_entry=use_maker,
                taker_half_spread=taker_half_spread,
                min_prob_win=Decimal(min_prob_val),
                min_ev_per_share=Decimal(args.min_ev),
                base_stake_pct=Decimal(stake_pct_val),
                max_concurrent_correlated=args.max_concurrent_5m if win_min == 5 else args.max_concurrent_15m,
                daily_loss_limit_pct=Decimal(args.daily_loss_limit),
                drawdown_halve_threshold_pct=Decimal(args.dd_half_size),
                enabled_factors=(
                    (CHAMPION_5M_FACTORS if win_min == 5 else CHAMPION_15M_FACTORS)
                    if args.champion_preset
                    else EventStrategyConfig().enabled_factors
                ),
                l2_reg=100.0 if (args.champion_preset and win_min == 5) else (80.0 if args.champion_preset else 60.0),
                weight_logistic=1.0 if (args.champion_preset and win_min == 5) else 0.65,
                weight_gated=0.0 if (args.champion_preset and win_min == 5) else 0.25,
                weight_gbdt=0.0 if (args.champion_preset and win_min == 5) else 0.10,
                train_lookback_windows=12960 if win_min == 5 else 4320,
                retrain_interval_windows=2016 if win_min == 5 else 672,
                chronological_cal_split=args.chronological_cal_split,
                center_prior_bias=args.center_prior_bias,
            )

        datasets = _load_horizon(ev_cfg.window_minutes, ev_cfg.knn_lookback_windows, ev_cfg.symbols)
        if not datasets:
            raise SystemExit("No 1m event datasets found. Run scripts/sync_event_data.py first.")
        max_ts = max(int(ds.window_start_ts[-1]) for ds in datasets.values())
        start_ts = max_ts - args.days * 86_400_000

        runner = EventBacktestRunner(ev_cfg, initial_equity=init_eq)
        report = runner.run(datasets, eval_start_ts=start_ts, eval_end_ts=max_ts)
        used_symbols = tuple(datasets.keys())
        ev_cfg_dump = ev_cfg.model_dump(mode="json")
        ev_cfg_track = ev_cfg.settlement_track.value
        ev_cfg_mode = ev_cfg.execution_mode.value
        ev_cfg_sizing = ev_cfg.sizing_mode.value
        ev_cfg_maker = ev_cfg.use_maker_entry

    run_id = f"ec_{horizon_mode}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    if not args.no_save_db:
        db = EventSQLiteStore(app_cfg.storage.event_db_path_for(EnvMode.BACKTEST), env_mode=EnvMode.BACKTEST)
        try:
            summary = serialize_event_report(report, run_id=run_id, horizon_mode=horizon_mode)
            db.save_run(
                EventRunRecord(
                    run_id=run_id,
                    env_mode=EnvMode.BACKTEST,
                    name=f"ec_v1 {horizon_mode} {ev_cfg_mode} ({args.days}d)",
                    horizon_mode=horizon_mode,
                    symbols=used_symbols,
                    settlement_track=ev_cfg_track,
                    execution_mode=ev_cfg_mode,
                    sizing_mode=ev_cfg_sizing,
                    started_at=start_ts,
                    finished_at=max_ts,
                    created_at=int(time.time() * 1000),
                    params_json=json.dumps(ev_cfg_dump, ensure_ascii=False),
                    summary_json=json.dumps(summary, ensure_ascii=False),
                )
            )
            db.save_trades(run_id, report.trades)
        finally:
            db.close()

    print("=" * 72)
    print(f"ec_v1 Backtest | run_id={run_id} | Horizon={horizon_mode} | Track={ev_cfg_track} | Mode={ev_cfg_mode} | Sizing={ev_cfg_sizing}")
    print(f"Entry={'MAKER (0% fee)' if ev_cfg_maker else f'TAKER (0.07*p*(1-p) fee, half_spread={taker_half_spread})'} | Span={report.span_days:.1f}d")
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
