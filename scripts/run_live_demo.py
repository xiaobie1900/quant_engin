"""CLI entry point for Binance Futures Demo live loop (with --dry-run mode)."""

import argparse
import asyncio
import sys
import time

from quant_engine.adapters.binance_demo import BinanceDemoExecutor
from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.adapters.connectivity import format_preflight_failure_text, run_preflight_check
from quant_engine.adapters.notifier import build_notifier
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.domain.models import Bar, InstrumentSpec
from quant_engine.live.engine import LiveTradingEngine
from quant_engine.storage.file_logger import install_process_file_logger
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario
from quant_engine.strategy.scenarios.range_sweep import RangeSweepScenario
from quant_engine.strategy.scenarios.trend_pullback import TrendPullbackScenario


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run quant_engine live loop on Binance Futures Demo.")
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument("--dry-run", action="store_true", help="Listen to mainnet WS without placing exchange orders")
    parser.add_argument(
        "--warmup-bars",
        type=int,
        default=3000,
        help="Number of cached 5m bars for indicator warmup (0 = auto-compute from slowest exec_tf x slow_ema_period)",
    )
    parser.add_argument("--strategy", default=None, help="Strategy ID (pa_v1_mvp | pa_v2 | pa_v2.1; omit to use YAML default_strategy_id)")
    parser.add_argument(
        "--exec-tf",
        default=None,
        help="Execution timeframe(s), e.g. 15m or 15m,1h (omit to use per-symbol YAML exec_tfs)",
    )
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
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        default=False,
        help="Skip startup network & market-data connectivity preflight check",
    )
    return parser.parse_args()


def _parse_exec_tfs_arg(raw: str | None) -> list[Timeframe] | None:
    if not raw or not raw.strip():
        return None
    items = [Timeframe(tok.strip()) for tok in raw.split(",") if tok.strip()]
    return list(dict.fromkeys(items)) if items else None


def compute_required_warmup_5m_bars(
    cfg: AppConfig,
    *,
    strategy_id: str,
    symbol: str,
    inst: InstrumentSpec,
    explicit_tfs: list[Timeframe] | None,
    strat_level: str | None,
    requested_warmup: int,
) -> int:
    """Compute required 5m warmup bars across all configured symbol timeframes and tf_params."""
    sym_tfs = cfg.strategy.resolve_exec_tfs(strategy_id=strategy_id, symbol=symbol, explicit_tfs=explicit_tfs)
    min_needed = 3000
    for tf in sym_tfs:
        tf_min = max(5, tf.interval_ms // 60_000)
        tf_p = cfg.strategy.resolve_params(
            strategy_id=strategy_id,
            symbol=symbol,
            asset_class=inst.asset_class,
            strategy_level=strat_level,
            exec_tf=tf,
        )
        ema_p = max(int(tf_p.get("ema_period") or 20), int(tf_p.get("slow_ema_period") or 0), 20)
        # Include 15% safety buffer above exact EMA seed period so recursive EMA/swings settle cleanly
        tf_bars_5m = int(ema_p * max(1, tf_min // 5) * 1.15)
        if tf_bars_5m > min_needed:
            min_needed = tf_bars_5m
    auto_target = min(50000, min_needed)
    if requested_warmup <= 0:
        return auto_target
    return min(50000, max(requested_warmup, auto_target))


def sync_warmup_bars_for_symbol(
    pq_store: ParquetBarStore,
    fetcher: BinanceHistoryFetcher | None,
    symbol: str,
    target_warmup: int,
    now_ms: int | None = None,
) -> list[Bar]:
    """Load cached 5m bars and incrementally backfill any stale gap up to `now_ms` before indicator warmup."""
    m5_ms = Timeframe.M5.interval_ms
    cur_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    last_closed_open_ms = ((cur_ms // m5_ms) - 1) * m5_ms
    cached = [b for b in pq_store.read_bars(symbol, Timeframe.M5) if b.ts_close <= cur_ms]

    if fetcher is None:
        return cached[-target_warmup:] if target_warmup > 0 else cached

    need_cold_start = len(cached) < target_warmup
    has_tail_gap = bool(cached) and cached[-1].ts_open < last_closed_open_ms
    if not need_cold_start and not has_tail_gap:
        return cached[-target_warmup:]

    fetch_start = (
        cur_ms - (target_warmup + 12) * m5_ms
        if need_cold_start
        else cached[-1].ts_open + m5_ms
    )
    if cached and need_cold_start and cached[-1].ts_open < last_closed_open_ms:
        # Ensure both sufficient history depth AND zero tail gap
        fetch_start = min(fetch_start, cached[-1].ts_open + m5_ms)

    try:
        fetched = [
            b
            for b in fetcher.fetch_klines(symbol, fetch_start, cur_ms, Timeframe.M5)
            if b.ts_close <= cur_ms
        ]
        if fetched:
            by_open: dict[int, Bar] = {b.ts_open: b for b in cached}
            before_cnt = len(by_open)
            for b in fetched:
                by_open[b.ts_open] = b
            merged = [by_open[k] for k in sorted(by_open)]
            pq_store.write_bars(symbol, Timeframe.M5, merged)
            added = len(merged) - before_cnt
            print(
                f"[WARMUP-SYNC] {symbol} 预热前自动补齐 5m K 线: +{added} 根 (本地总计 {len(merged)} 根)",
                flush=True,
            )
            cached = merged
    except Exception as exc:
        print(
            f"[WARN] {symbol} 预热增量补齐失败，降级使用本地缓存 ({type(exc).__name__}: {exc})",
            flush=True,
        )

    return cached[-target_warmup:]


async def _run() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    if not args.skip_preflight:
        preflight_target = (
            "pa_dry_run" if args.dry_run else ("pa_demo" if cfg.binance.use_demo else "pa_mainnet")
        )
        ok, report, blockers = run_preflight_check(cfg, preflight_target)  # type: ignore[arg-type]
        if not ok:
            print(format_preflight_failure_text(preflight_target, report, blockers), flush=True)
            sys.exit(2)
        print(
            f"[PREFLIGHT] 网络与行情体检通过 ({preflight_target}"
            + (f" | 出口IP={report.exit_ip}" if report.exit_ip else "")
            + ")",
            flush=True,
        )
    strategy_id = args.strategy or cfg.strategy.default_strategy_id
    env_mode = EnvMode.DEMO if cfg.binance.use_demo else EnvMode.MAINNET
    log_handle = install_process_file_logger(
        "perpetual",
        env_mode,
        log_dir=cfg.storage.log_dir,
        max_bytes=cfg.storage.log_max_bytes,
        backup_count=cfg.storage.log_backup_count,
    )
    print(
        f"[LOG] 永续合约本地轮转日志: {log_handle.log_path} "
        f"(单文件上限 {cfg.storage.log_max_bytes / (1024 * 1024):.1f}MB, 最多保留 {cfg.storage.log_backup_count} 个备份)",
        flush=True,
    )
    store = SQLiteStore(cfg.storage.db_path_for(env_mode))
    notifier = build_notifier(cfg.notifier, cfg.proxy)
    executor = BinanceDemoExecutor(cfg.binance, cfg.proxy)
    exec_tfs = _parse_exec_tfs_arg(args.exec_tf)
    exec_tf = exec_tfs[0] if exec_tfs else None
    ctx_tf = None if strategy_id == "pa_v2.1" else (Timeframe(args.ctx_tf) if args.ctx_tf else Timeframe.H1)
    effective_risk = cfg.resolve_risk_config(args.risk_level, strategy_id=strategy_id)
    strat_level = args.strategy_level if strategy_id == "pa_v2.1" else None
    print(
        f"Strategy: {strategy_id} | ExecTF: {args.exec_tf or 'per-symbol-yaml'} | "
        f"Risk Profile: {args.risk_level or 'yaml-champion'} "
        f"(mode={effective_risk.sizing_mode}, risk={effective_risk.risk_per_trade_pct}, lev={effective_risk.max_leverage}x, "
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
        strategy_id=strategy_id,
        exec_tf=exec_tf,
        exec_tfs=exec_tfs,
        ctx_tf=ctx_tf,
        risk_level=args.risk_level,
        strategy_level=strat_level,
    )

    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    history_fetcher = BinanceHistoryFetcher(cfg.proxy, cfg.binance)
    for sym, inst in cfg.instrument_map().items():
        target_warmup = compute_required_warmup_5m_bars(
            cfg,
            strategy_id=strategy_id,
            symbol=sym,
            inst=inst,
            explicit_tfs=exec_tfs,
            strat_level=strat_level,
            requested_warmup=args.warmup_bars,
        )
        warmup_slice = sync_warmup_bars_for_symbol(
            pq_store=pq_store,
            fetcher=history_fetcher,
            symbol=sym,
            target_warmup=target_warmup,
        )
        if warmup_slice:
            engine.warmup(sym, warmup_slice)
            print(
                f"Warmed up {sym} with {len(warmup_slice)} closed 5m bars (target={target_warmup}).",
                flush=True,
            )

    try:
        await engine.run_forever()
    finally:
        store.close()
        log_handle.close()


if __name__ == "__main__":
    asyncio.run(_run())
