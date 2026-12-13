"""CLI entry point for Binance Futures Demo live loop (with --dry-run mode)."""

import argparse
import asyncio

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
    return parser.parse_args()


async def _run() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    env_mode = EnvMode.DEMO if cfg.binance.use_demo else EnvMode.MAINNET
    store = SQLiteStore(cfg.storage.db_path_for(env_mode))
    notifier = build_notifier(cfg.notifier, cfg.proxy)
    executor = BinanceDemoExecutor(cfg.binance, cfg.proxy)
    exec_tf = Timeframe(args.exec_tf)
    ctx_tf = None if args.strategy == "pa_v2.1" else (Timeframe(args.ctx_tf) if args.ctx_tf else Timeframe.H1)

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
