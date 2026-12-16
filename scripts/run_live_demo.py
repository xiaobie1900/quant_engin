"""CLI entry point for Binance Futures Demo live loop (with --dry-run mode)."""

import argparse
import asyncio
import sys

from quant_engine.adapters.binance_demo import BinanceDemoExecutor
from quant_engine.adapters.notifier import build_notifier
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.live.engine import LiveTradingEngine
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario
from quant_engine.strategy.scenarios.range_sweep import RangeSweepScenario
from quant_engine.strategy.scenarios.trend_pullback import TrendPullbackScenario


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run quant_engine live loop on Binance Futures Demo.")
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument("--dry-run", action="store_true", help="Listen to mainnet WS without placing exchange orders")
    parser.add_argument("--warmup-bars", type=int, default=300, help="Number of cached 5m bars for indicator warmup")
    parser.add_argument("--strategy", default="pa_v1_mvp", help="Strategy ID (pa_v1_mvp | pa_v2 | pa_v2.1)")
    parser.add_argument("--exec-tf", default="5m", help="Execution timeframe (5m, 15m, 30m, 1h)")
    parser.add_argument("--ctx-tf", default=None, help="Context timeframe (1h, 4h, 1d; optional for single-TF strategies)")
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
        help="PA_V2.1 underlying parameter preset (conservative | moderate | aggressive; omit to use active_snapshots)",
    )
    return parser.parse_args()


async def _run() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    env_mode = EnvMode.DEMO if cfg.binance.use_demo else EnvMode.MAINNET
    store = SQLiteStore(cfg.storage.db_path_for(env_mode))
    notifier = build_notifier(cfg.notifier, cfg.proxy)
    executor = BinanceDemoExecutor(cfg.binance, cfg.proxy)
    exec_tf = Timeframe(args.exec_tf)
    ctx_tf = None if args.strategy == "pa_v2.1" else (Timeframe(args.ctx_tf) if args.ctx_tf else Timeframe.H1)
    effective_risk = cfg.resolve_risk_config(args.risk_level, strategy_id=args.strategy)
    strat_level = args.strategy_level if args.strategy == "pa_v2.1" else None
    print(
        f"Risk Profile: {args.risk_level or 'yaml-default'} "
        f"(risk={effective_risk.risk_per_trade_pct}, lev={effective_risk.max_leverage}x, "
        f"daily_limit={effective_risk.daily_loss_limit_pct}) | "
        f"Strategy Profile: {strat_level or 'active_snapshots'}",
        flush=True,
    )

    engine = LiveTradingEngine(
        config=cfg,
        executor=executor,
        scenarios=[
            BreakoutAILScenario(),
            TrendPullbackScenario(),
            RangeSweepScenario(),
        ],
        store=store,
        notifier=notifier,
        dry_run=args.dry_run,
        strategy_id=args.strategy,
        exec_tf=exec_tf,
        ctx_tf=ctx_tf,
        risk_level=args.risk_level,
        strategy_level=strat_level,
    )

    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    for sym in cfg.instrument_map():
        cached = pq_store.read_bars(sym, Timeframe.M5)
        if cached:
            engine.warmup(sym, cached[-args.warmup_bars :])
            print(
                f"Warmed up {sym} with {min(len(cached), args.warmup_bars)} cached 5m bars.",
                flush=True,
            )

    try:
        await engine.run_forever()
    finally:
        store.close()


if __name__ == "__main__":
    asyncio.run(_run())
