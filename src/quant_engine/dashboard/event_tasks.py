"""Event Contract (ec_v1) async workbench jobs and independent Shadow/Gate Live daemon controller."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, AsyncIterator, Callable

import numpy as np

from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.adapters.rich_kline_fetcher import RichKlineFetcher
from quant_engine.backtest.event_runner import (
    EventBacktestReport,
    EventBacktestRunner,
    MultiHorizonEventRunner,
)
from quant_engine.config import AppConfig
from quant_engine.dashboard.schemas import (
    EventBacktestJobRequest,
    EventDataSyncRequest,
    EventEvolutionJobRequest,
    EventLiveDaemonStartRequest,
    JobSnapshot,
)
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventSettlementTrack,
    EventSizingMode,
)
from quant_engine.storage.event_parquet_store import EventParquetStore
from quant_engine.storage.event_sqlite_store import (
    EventExperimentRecord,
    EventParamVersionRecord,
    EventRunRecord,
    EventSQLiteStore,
)
from quant_engine.strategy.event_contract.config import EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorExtractor

EVENT_DEFAULT_SYMBOLS: tuple[str, ...] = (
    "ETHUSDT",
    "BTCUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
)

# Validated 5m + 15m Dual-Horizon Champion factor subsets & weights (DUAL_FIX_11_20_c3b)
CHAMPION_5M_FACTORS: tuple[str, ...] = (
    "F01_twap_spot_lead_basis",
    "F02_perp_spot_basis_z60",
    "F03_perp_spot_basis_z240",
    "F04_perp_spot_basis_vel_3m",
    "F05_perp_minus_spot_ret_5m",
    "F06_spot_mr_15m_norm",
    "F07_spot_mr_30m_norm",
    "F08_spot_mr_60m_norm",
    "F09_mtf_ema_ribbon_alignment",
    "F10_vwap_sigma_deviation",
    "F11_bb_kc_squeeze_momentum",
    "F12_true_ofi_perp_minus_spot",
    "F13_whale_trade_size_shock",
    "F14_connors_rsi_exhaustion",
    "F15_har_rv_and_vr_regime",
    "F17_basis_d1_shock",
    "F20_btc_lead_basis_and_ret3m",
)

CHAMPION_15M_FACTORS: tuple[str, ...] = (
    "F01_twap_spot_lead_basis",
    "F02_perp_spot_basis_z60",
    "F03_perp_spot_basis_z240",
    "F04_perp_spot_basis_vel_3m",
    "F05_perp_minus_spot_ret_5m",
    "F06_spot_mr_15m_norm",
    "F07_spot_mr_30m_norm",
    "F08_spot_mr_60m_norm",
    "F09_mtf_ema_ribbon_alignment",
    "F10_vwap_sigma_deviation",
    "F11_bb_kc_squeeze_momentum",
    "F12_true_ofi_perp_minus_spot",
    "F13_whale_trade_size_shock",
    "F14_connors_rsi_exhaustion",
    "F15_har_rv_and_vr_regime",
    "F16_lorentzian_knn_prob",
)

EVENT_CHAMPION_META: dict[str, Any] = {
    "preset_id": "DUAL_FIX_11_20_c3b",
    "label": "双周期冠军 DUAL_FIX_11_20_c3b (5m+15m)",
    "description": "5m f17_btc_log_100 (1.1% 固定 / P≥0.585 / 并发≤3) + 15m f16_ens_65_25_10 (2.0% 固定 / P≥0.605 / 并发≤2)",
    "shared_risk": {
        "daily_loss_limit_pct": 0.05,
        "dd_half_size_pct": 0.09,
        "max_global_open_risk_pct": 0.048,
        "max_concurrent_5m": 3,
        "max_concurrent_15m": 2,
    },
}

RUN_ID_PATTERN = re.compile(r"run_id=([A-Za-z0-9_\-]+)")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def build_event_backtest_cli(req: EventBacktestJobRequest) -> str:
    if req.horizon_mode == "dual_5m_15m":
        return ".\\.venv\\Scripts\\python.exe scripts/evolve_dual_horizon.py"
    w = 5 if req.horizon_mode == "5m" else 15
    parts = [
        ".\\.venv\\Scripts\\python.exe",
        "scripts/run_event_backtest.py",
        "--window-minutes",
        str(w),
        "--symbols",
        ",".join(req.symbols),
        "--track",
        req.settlement_track,
        "--mode",
        req.execution_mode,
        "--sizing",
        req.sizing_mode,
        "--days",
        str(req.days),
        "--initial-equity",
        str(req.initial_equity),
    ]
    if not req.use_maker_entry:
        parts.append("--taker")
    if not req.save_db:
        parts.append("--no-save-db")
    return " ".join(parts)


def build_event_data_sync_cli(req: EventDataSyncRequest) -> str:
    return " ".join(
        [
            ".\\.venv\\Scripts\\python.exe",
            "scripts/sync_event_data.py",
            "--symbols",
            ",".join(req.symbols),
            "--days",
            str(req.days),
            "--markets",
            ",".join(req.markets),
            "--concurrency",
            str(req.concurrency),
        ]
    )


def build_event_evolution_cli(req: EventEvolutionJobRequest) -> str:
    if req.mode == "dual_horizon":
        return ".\\.venv\\Scripts\\python.exe scripts/evolve_dual_horizon.py"
    return " ".join(
        [
            ".\\.venv\\Scripts\\python.exe",
            "scripts/evolve_event_strategy.py",
            "--window-minutes",
            str(req.window_minutes),
            "--track",
            req.settlement_track,
            "--trials",
            str(req.trials),
            "--holdout-days",
            str(req.holdout_days),
        ]
    )


def build_event_live_cli(req: EventLiveDaemonStartRequest) -> str:
    parts = [
        ".\\.venv\\Scripts\\python.exe",
        "scripts/run_event_live.py",
        "--horizon",
        req.horizon_mode or "dual_5m_15m",
        "--equity",
        str(req.equity),
    ]
    if req.params_json:
        parts.extend(["--params-json", req.params_json])
    if req.mode == "testnet":
        parts.extend(["--live", "--testnet"])
    elif req.mode == "mainnet":
        parts.extend(["--live", "--mainnet"])
    elif req.live:
        parts.append("--live")
    return " ".join(parts)


def get_event_parquet_summary(
    parquet_dir: Path | str,
    symbols: tuple[str, ...] = EVENT_DEFAULT_SYMBOLS,
) -> list[dict[str, Any]]:
    """Inspect local 1m spot+perp Parquet files under `data/parquet/event_1m/`."""
    store = EventParquetStore(Path(parquet_dir) / "event_1m")
    now_ms = _now_ms()
    out: list[dict[str, Any]] = []
    for sym in symbols:
        entry: dict[str, Any] = {"symbol": sym}
        for market in ("spot", "perp"):
            rows = store.read_numpy(sym, market)
            if rows and len(rows.get("ts_open", [])) > 0:
                ts_arr = rows["ts_open"]
                first_ts = int(ts_arr[0])
                last_ts = int(ts_arr[-1])
                lag_min = round(max(0.0, (now_ms - last_ts) / 60_000.0), 1)
                entry[market] = {
                    "exists": True,
                    "bar_count": int(len(ts_arr)),
                    "first_ts": first_ts,
                    "last_ts": last_ts,
                    "lag_minutes": lag_min,
                }
            else:
                entry[market] = {
                    "exists": False,
                    "bar_count": 0,
                    "first_ts": None,
                    "last_ts": None,
                    "lag_minutes": None,
                }
        out.append(entry)
    return out


def evaluate_event_redlines(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Evaluate the 4 event-contract production acceptance redlines."""
    ret30 = float(summary.get("return_30d_equiv_pct", 0.0))
    bare_ev = float(summary.get("bare_ev_pct", 0.0))
    max_dd = float(summary.get("max_drawdown_pct", 100.0))
    mc95 = float(summary.get("mc95_max_drawdown_pct", 100.0))
    return [
        {
            "name": "30日等效收益 ≥ 50%",
            "passed": ret30 >= 50.0,
            "detail": f"{ret30:+.2f}%",
        },
        {
            "name": "裸等额 EV ≥ +5.0%",
            "passed": bare_ev >= 5.0,
            "detail": f"{bare_ev:+.2f}% / 笔",
        },
        {
            "name": "历史最大回撤 ≤ 22%",
            "passed": max_dd <= 22.0,
            "detail": f"{max_dd:.2f}%",
        },
        {
            "name": "MC95 回撤 ≤ 30%",
            "passed": mc95 <= 30.0,
            "detail": f"{mc95:.2f}%",
        },
    ]


def serialize_event_report(
    report: EventBacktestReport,
    *,
    run_id: str | None = None,
    horizon_mode: str = "dual_5m_15m",
) -> dict[str, Any]:
    """Serialize an EventBacktestReport with per-horizon, per-symbol, and redline breakdown."""
    by_horizon: dict[str, dict[str, Any]] = {}
    for t in report.trades:
        tag = t.regime_tag if t.regime_tag in {"5m", "15m"} else f"{max(1, (t.window_end_ts - t.window_start_ts) // 60_000)}m"
        bucket = by_horizon.setdefault(tag, {"trades": 0, "wins": 0, "roi_sum": 0.0, "net_pnl": 0.0})
        bucket["trades"] += 1
        if t.net_pnl_usdt > 0:
            bucket["wins"] += 1
        bucket["roi_sum"] += float(t.roi_on_stake)
        bucket["net_pnl"] += float(t.net_pnl_usdt)

    by_horizon_list = [
        {
            "horizon": h,
            "trades": b["trades"],
            "win_rate_pct": round(b["wins"] / max(b["trades"], 1) * 100.0, 2),
            "bare_ev_pct": round((b["roi_sum"] / max(b["trades"], 1)) * 100.0, 2),
            "net_pnl_usdt": round(b["net_pnl"], 2),
        }
        for h, b in sorted(by_horizon.items())
    ]

    by_symbol_map: dict[str, dict[str, Any]] = {}
    for t in report.trades:
        sb = by_symbol_map.setdefault(t.symbol, {"trades": 0, "wins": 0, "roi_sum": 0.0, "net_pnl": 0.0})
        sb["trades"] += 1
        if t.net_pnl_usdt > 0:
            sb["wins"] += 1
        sb["roi_sum"] += float(t.roi_on_stake)
        sb["net_pnl"] += float(t.net_pnl_usdt)

    by_symbol_list = [
        {
            "symbol": sym,
            "trades": b["trades"],
            "win_rate_pct": round(b["wins"] / max(b["trades"], 1) * 100.0, 2),
            "bare_ev_pct": round((b["roi_sum"] / max(b["trades"], 1)) * 100.0, 2),
            "net_pnl_usdt": round(b["net_pnl"], 2),
        }
        for sym, b in sorted(by_symbol_map.items())
    ]

    summary = {
        "run_id": run_id,
        "horizon_mode": horizon_mode,
        "span_days": round(report.span_days, 2),
        "initial_equity": round(float(report.initial_equity), 2),
        "ending_equity": round(float(report.ending_equity), 2),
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
        "bare_total_roi_pct": round(report.bare_total_roi_pct, 2),
        "avg_entry_price": round(report.avg_entry_price, 4),
        "avg_predicted_prob": round(report.avg_predicted_prob, 4),
        "brier_score": round(report.brier_score, 5),
        "ece_calibration": round(report.ece_calibration, 5),
        "maker_fill_rate_pct": round(report.maker_fill_rate * 100.0, 2),
        "total_fees_usdt": round(float(report.total_fees_usdt), 2),
        "by_horizon": by_horizon_list,
        "by_symbol": by_symbol_list,
    }
    summary["redlines"] = evaluate_event_redlines(summary)
    summary["all_redlines_passed"] = all(r["passed"] for r in summary["redlines"])
    return summary


def submit_event_data_sync_job(
    task_manager: Any,
    app_config: AppConfig,
    req: EventDataSyncRequest,
) -> JobSnapshot:
    cli = build_event_data_sync_cli(req)
    title = f"事件合约 1m 数据同步 ({len(req.symbols)} 币种 / {req.days}d)"

    def _worker(job: Any) -> dict[str, Any]:
        log = lambda msg, level="INFO": task_manager._append_log(job, msg, level=level)
        set_progress = lambda pct: task_manager._set_progress(job, pct)
        store = EventParquetStore(Path(app_config.storage.parquet_dir) / "event_1m")
        fetcher = RichKlineFetcher(proxy_config=app_config.proxy, concurrency=req.concurrency)
        now_ms = _now_ms()
        start_ms = now_ms - req.days * 86_400_000
        end_ms = now_ms - 60_000

        tasks = [(sym, mkt) for sym in req.symbols for mkt in req.markets]
        total = max(len(tasks), 1)
        synced: list[dict[str, Any]] = []

        for idx, (sym, mkt) in enumerate(tasks):
            if job.cancel_event.is_set():
                raise InterruptedError("事件合约数据同步已取消")
            existing = store.read_numpy(sym, mkt)
            fetch_from = start_ms
            if existing and len(existing.get("ts_open", [])) > 0:
                last_ts = int(existing["ts_open"][-1])
                if last_ts > start_ms:
                    fetch_from = last_ts + 60_000
            log(f"[{sym} {mkt}] 拉取 1m 富数据 ({datetime.fromtimestamp(fetch_from/1000, tz=timezone.utc).strftime('%Y-%m-%d %H:%M')} -> 最新)...", "INFO")
            if fetch_from < end_ms:
                rows = fetcher.fetch_1m_range(sym, mkt, fetch_from, end_ms)
                count = store.write_raw_rows(sym, mkt, rows) if rows else 0
                log(f"[{sym} {mkt}] 新增 {len(rows)} 根，合并落盘共 {count} 根", "INFO")
            else:
                count = int(len(existing["ts_open"])) if existing else 0
                log(f"[{sym} {mkt}] 已是最新，共 {count} 根", "INFO")
            synced.append({"symbol": sym, "market": mkt, "bar_count": count})
            set_progress(int(((idx + 1) / total) * 95))

        set_progress(100)
        return {"synced": synced, "summary": get_event_parquet_summary(app_config.storage.parquet_dir)}

    return task_manager._spawn_job("event_data_sync", title, req.model_dump(), cli, _worker)


def submit_event_backtest_job(
    task_manager: Any,
    app_config: AppConfig,
    event_backtest_db_path: Path,
    req: EventBacktestJobRequest,
) -> JobSnapshot:
    cli = build_event_backtest_cli(req)
    title = f"事件合约回测 · {req.horizon_mode} ({req.days}d)"

    def _worker(job: Any) -> dict[str, Any]:
        log = lambda msg, level="INFO": task_manager._append_log(job, msg, level=level)
        set_progress = lambda pct: task_manager._set_progress(job, pct)
        pq_store = EventParquetStore(Path(app_config.storage.parquet_dir) / "event_1m")
        ext = EventFactorExtractor()
        syms = tuple(req.symbols)
        log(f"加载 {len(syms)} 个币种的 1m 现货+永续双源数据...", "INFO")
        set_progress(10)

        def _load_horizon(win_min: int, knn_lb: int) -> dict[str, Any]:
            ds_map: dict[str, Any] = {}
            for s in syms:
                if job.cancel_event.is_set():
                    raise InterruptedError("事件合约回测已取消")
                spot = pq_store.read_numpy(s, "spot")
                perp = pq_store.read_numpy(s, "perp")
                if not spot or not perp:
                    log(f"[WARN] {s} 缺少 1m 现货或永续缓存，已跳过（请先在运维页同步 1m 数据）", "WARN")
                    continue
                ds_map[s] = ext.build_dataset(s, spot, perp, window_minutes=win_min, knn_lookback_windows=knn_lb)
            if ds_map:
                ext.enrich_cross_asset_factors(ds_map)
            return ds_map

        track = EventSettlementTrack(req.settlement_track)
        mode = EventExecutionMode(req.execution_mode)
        sizing = EventSizingMode(req.sizing_mode)
        init_eq = Decimal(str(req.initial_equity))

        if req.horizon_mode == "dual_5m_15m":
            log("构建 5m 与 15m 严格因果因子矩阵...", "INFO")
            ds_5m = _load_horizon(5, 960)
            set_progress(35)
            ds_15m = _load_horizon(15, 480)
            set_progress(55)
            if not ds_5m or not ds_15m:
                raise ValueError("缺少 1m 事件合约数据，请先在「Gate 运维与实盘」页面执行 1m 数据同步。")

            cfg_5m = EventStrategyConfig(
                symbols=tuple(ds_5m.keys()),
                window_minutes=5,
                settlement_track=track,
                execution_mode=mode,
                sizing_mode=sizing,
                use_maker_entry=req.use_maker_entry,
                taker_half_spread=Decimal(str(req.taker_half_spread)),
                min_prob_win=Decimal(str(req.min_prob_5m)),
                min_ev_per_share=Decimal(str(req.min_ev)),
                base_stake_pct=Decimal(str(req.stake_pct_5m)),
                max_concurrent_correlated=req.max_concurrent_5m,
                daily_loss_limit_pct=Decimal(str(req.daily_loss_limit_pct)),
                drawdown_halve_threshold_pct=Decimal(str(req.dd_half_size_pct)),
                enabled_factors=CHAMPION_5M_FACTORS if req.use_champion_preset else EventStrategyConfig().enabled_factors,
                l2_reg=100.0 if req.use_champion_preset else 60.0,
                weight_logistic=1.0 if req.use_champion_preset else 0.65,
                weight_gated=0.0 if req.use_champion_preset else 0.25,
                weight_gbdt=0.0 if req.use_champion_preset else 0.10,
                train_lookback_windows=12960,
                retrain_interval_windows=576,
            )
            cfg_15m = EventStrategyConfig(
                symbols=tuple(ds_15m.keys()),
                window_minutes=15,
                settlement_track=track,
                execution_mode=mode,
                sizing_mode=sizing,
                use_maker_entry=req.use_maker_entry,
                taker_half_spread=Decimal(str(req.taker_half_spread)),
                min_prob_win=Decimal(str(req.min_prob_15m)),
                min_ev_per_share=Decimal(str(req.min_ev)),
                base_stake_pct=Decimal(str(req.stake_pct_15m)),
                max_concurrent_correlated=req.max_concurrent_15m,
                daily_loss_limit_pct=Decimal(str(req.daily_loss_limit_pct)),
                drawdown_halve_threshold_pct=Decimal(str(req.dd_half_size_pct)),
                enabled_factors=CHAMPION_15M_FACTORS if req.use_champion_preset else EventStrategyConfig().enabled_factors,
                weight_logistic=0.65,
                weight_gated=0.25,
                weight_gbdt=0.10,
                train_lookback_windows=4320,
                retrain_interval_windows=192,
            )
            max_ts = min(int(ds_5m[s].window_start_ts[-1]) for s in ds_5m)
            start_ts = max_ts - req.days * 86_400_000
            log(f"启动 5m+15m 双周期同账户因果回测 ({req.days}d)...", "INFO")
            runner = MultiHorizonEventRunner(
                horizon_configs=[cfg_5m, cfg_15m],
                initial_equity=init_eq,
                global_daily_loss_limit_pct=Decimal(str(req.daily_loss_limit_pct)),
                global_drawdown_halve_pct=Decimal(str(req.dd_half_size_pct)),
                global_max_open_risk_pct=Decimal("0.048"),
            )
            report = runner.run([ds_5m, ds_15m], eval_start_ts=start_ts, eval_end_ts=max_ts)
            used_symbols = tuple(ds_5m.keys())
        else:
            win_min = 5 if req.horizon_mode == "5m" else 15
            ds = _load_horizon(win_min, 960 if win_min == 5 else 480)
            set_progress(45)
            if not ds:
                raise ValueError("缺少 1m 事件合约数据，请先在「Gate 运维与实盘」页面执行 1m 数据同步。")
            ev_cfg = EventStrategyConfig(
                symbols=tuple(ds.keys()),
                window_minutes=win_min,
                settlement_track=track,
                execution_mode=mode,
                sizing_mode=sizing,
                use_maker_entry=req.use_maker_entry,
                taker_half_spread=Decimal(str(req.taker_half_spread)),
                min_prob_win=Decimal(str(req.min_prob_5m if win_min == 5 else req.min_prob_15m)),
                min_ev_per_share=Decimal(str(req.min_ev)),
                base_stake_pct=Decimal(str(req.stake_pct_5m if win_min == 5 else req.stake_pct_15m)),
                max_concurrent_correlated=req.max_concurrent_5m if win_min == 5 else req.max_concurrent_15m,
                daily_loss_limit_pct=Decimal(str(req.daily_loss_limit_pct)),
                drawdown_halve_threshold_pct=Decimal(str(req.dd_half_size_pct)),
                enabled_factors=(
                    (CHAMPION_5M_FACTORS if win_min == 5 else CHAMPION_15M_FACTORS)
                    if req.use_champion_preset
                    else EventStrategyConfig().enabled_factors
                ),
                l2_reg=100.0 if (req.use_champion_preset and win_min == 5) else 60.0,
                weight_logistic=1.0 if (req.use_champion_preset and win_min == 5) else 0.65,
                weight_gated=0.0 if (req.use_champion_preset and win_min == 5) else 0.25,
                weight_gbdt=0.0 if (req.use_champion_preset and win_min == 5) else 0.10,
                train_lookback_windows=12960 if win_min == 5 else 4320,
                retrain_interval_windows=576 if win_min == 5 else 192,
            )
            max_ts = min(int(ds[s].window_start_ts[-1]) for s in ds)
            start_ts = max_ts - req.days * 86_400_000
            log(f"启动 {win_min}m 单周期因果回测 ({req.days}d)...", "INFO")
            runner = EventBacktestRunner(ev_cfg, initial_equity=init_eq)
            report = runner.run(ds, eval_start_ts=start_ts, eval_end_ts=max_ts)
            used_symbols = tuple(ds.keys())

        set_progress(85)
        run_id = f"ec_{req.horizon_mode}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        payload = serialize_event_report(report, run_id=run_id if req.save_db else None, horizon_mode=req.horizon_mode)
        payload["save_db"] = req.save_db

        if req.save_db:
            db = EventSQLiteStore(event_backtest_db_path, env_mode=EnvMode.BACKTEST)
            try:
                db.save_run(
                    EventRunRecord(
                        run_id=run_id,
                        env_mode=EnvMode.BACKTEST,
                        name=f"ec_v1 {req.horizon_mode} {req.execution_mode} ({req.days}d)",
                        horizon_mode=req.horizon_mode,
                        symbols=used_symbols,
                        settlement_track=req.settlement_track,
                        execution_mode=req.execution_mode,
                        sizing_mode=req.sizing_mode,
                        started_at=start_ts,
                        finished_at=max_ts,
                        created_at=_now_ms(),
                        params_json=json.dumps(req.model_dump(), ensure_ascii=False),
                        summary_json=json.dumps(payload, ensure_ascii=False),
                    )
                )
                db.save_trades(run_id, report.trades)
            finally:
                db.close()
            log(f"已写入 event_backtest.db (run_id={run_id}, trades={report.total_trades})", "INFO")

        log(
            f"回测完成 | 30d收益={payload['return_30d_equiv_pct']:+.2f}% | 胜率={payload['win_rate_pct']:.2f}% "
            f"| 裸EV={payload['bare_ev_pct']:+.2f}% | MaxDD={payload['max_drawdown_pct']:.2f}% | MC95={payload['mc95_max_drawdown_pct']:.2f}%",
            "INFO",
        )
        set_progress(100)
        return payload

    return task_manager._spawn_job("event_backtest", title, req.model_dump(), cli, _worker)


def submit_event_evolution_job(
    task_manager: Any,
    project_root: Path,
    event_backtest_db_path: Path,
    req: EventEvolutionJobRequest,
) -> JobSnapshot:
    cli = build_event_evolution_cli(req)
    title = (
        "事件合约双周期 WFO 冠军验收 (5m+15m)"
        if req.mode == "dual_horizon"
        else f"事件合约 {req.window_minutes}m Purged WFO 演进 ({req.trials} trials)"
    )

    def _worker(job: Any) -> dict[str, Any]:
        log = lambda msg, level="INFO": task_manager._append_log(job, msg, level=level)
        set_progress = lambda pct: task_manager._set_progress(job, pct)
        if req.mode == "dual_horizon":
            cmd = [sys.executable, "-u", str(project_root / "scripts" / "evolve_dual_horizon.py")]
            report_path = project_root / "data" / "compare" / "event_opt" / "dual_horizon_champion_report.json"
        else:
            cmd = [
                sys.executable,
                "-u",
                str(project_root / "scripts" / "evolve_event_strategy.py"),
                "--window-minutes",
                str(req.window_minutes),
                "--track",
                req.settlement_track,
                "--trials",
                str(req.trials),
                "--holdout-days",
                str(req.holdout_days),
            ]
            report_path = project_root / "data" / "compare" / "event_opt" / f"ec_v1_{req.window_minutes}m_report.json"

        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"

        log(f"启动演进子进程: {cli}", "INFO")
        set_progress(10)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=str(project_root),
            env=child_env,
        )
        assert proc.stdout is not None
        lines_seen = 0
        for raw in proc.stdout:
            if job.cancel_event.is_set():
                proc.terminate()
                raise InterruptedError("事件合约演进已取消")
            line = raw.rstrip("\r\n")
            if line:
                lines_seen += 1
                lvl = "ERROR" if ("[ERR" in line or "Traceback" in line) else "INFO"
                log(line, lvl)
                set_progress(min(90, 10 + lines_seen))

        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"演进脚本异常退出 (exit_code={rc})")

        parsed_report: dict[str, Any] = {}
        if report_path.exists():
            try:
                parsed_report = json.loads(report_path.read_text(encoding="utf-8"))
            except Exception:
                parsed_report = {}

        exp_id = f"ec_exp_{req.mode}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        holdout_metrics = parsed_report.get("holdout_conservative") or parsed_report.get("holdout") or {}
        dev_metrics = parsed_report.get("dev_champion") or parsed_report.get("dev") or {}
        redlines = evaluate_event_redlines(holdout_metrics) if holdout_metrics else []
        gate_passed = bool(redlines) and all(r["passed"] for r in redlines)

        if req.save_db:
            db = EventSQLiteStore(event_backtest_db_path, env_mode=EnvMode.BACKTEST)
            try:
                now_ts = _now_ms()
                db.save_experiment(
                    EventExperimentRecord(
                        experiment_id=exp_id,
                        horizon_mode="dual_5m_15m" if req.mode == "dual_horizon" else f"{req.window_minutes}m",
                        settlement_track=req.settlement_track,
                        created_at=now_ts,
                        params_json=json.dumps(req.model_dump(), ensure_ascii=False),
                        dev_metrics_json=json.dumps(dev_metrics, ensure_ascii=False),
                        holdout_metrics_json=json.dumps(holdout_metrics, ensure_ascii=False),
                        gate_passed=gate_passed,
                        gate_report_json=json.dumps({"redlines": redlines}, ensure_ascii=False),
                        status="SHADOW" if gate_passed else "CANDIDATE",
                    )
                )
                if gate_passed:
                    db.save_param_version(
                        EventParamVersionRecord(
                            version_id=f"ec_v_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
                            horizon_mode="dual_5m_15m" if req.mode == "dual_horizon" else f"{req.window_minutes}m",
                            created_at=now_ts,
                            params_json=json.dumps(
                                parsed_report.get("champion_config", req.model_dump()), ensure_ascii=False
                            ),
                            source_experiment_id=exp_id,
                            status="SHADOW",
                            notes="通过 4 项事件合约封存盲测红线，自动生成 SHADOW 候选",
                        )
                    )
            finally:
                db.close()

        set_progress(100)
        return {
            "experiment_id": exp_id,
            "mode": req.mode,
            "gate_passed": gate_passed,
            "redlines": redlines,
            "dev_metrics": dev_metrics,
            "holdout_metrics": holdout_metrics,
            "raw_report_path": str(report_path.relative_to(project_root)) if report_path.exists() else None,
        }

    return task_manager._spawn_job("event_evolution", title, req.model_dump(), cli, _worker)


def submit_event_connectivity_job(
    task_manager: Any,
    app_config: AppConfig,
) -> JobSnapshot:
    cli = ".\\.venv\\Scripts\\python.exe scripts/run_event_live.py --once"
    title = "Gate API v4 (Testnet/Mainnet) & 1m 富数据 4 步连通性检测"

    def _worker(job: Any) -> dict[str, Any]:
        log = lambda msg, level="INFO": task_manager._append_log(job, msg, level=level)
        set_progress = lambda pct: task_manager._set_progress(job, pct)
        steps: list[dict[str, Any]] = []

        # Step 1: Check GateConfig credentials & target environment
        t0 = _now_ms()
        creds = GateApiCredentials.from_gate_config(app_config.gate)
        has_creds = bool(creds.api_key and creds.api_secret)
        env_label = "TESTNET 模拟盘" if creds.use_testnet else "MAINNET 实盘"
        steps.append(
            {
                "step": 1,
                "name": f"Gate API v4 凭证与目标环境 ({env_label})",
                "status": "OK" if has_creds else "WARN",
                "detail": (
                    f"{creds.effective_base_url} | Key ****{creds.api_key[-4:]}"
                    if has_creds
                    else f"{creds.effective_base_url} | 未配置 Key（仅可运行 Shadow Dry-Run）"
                ),
                "duration_ms": _now_ms() - t0,
            }
        )
        log(f"[Step 1] Gate 目标={env_label} ({creds.effective_base_url}) | Key={'已配置' if has_creds else '未配置'}", "INFO")
        set_progress(25)

        # Step 2: Test Binance 1m Spot+Perp rich kline reachability
        t1 = _now_ms()
        try:
            fetcher = RichKlineFetcher(proxy_config=app_config.proxy, concurrency=2)
            now_ms = _now_ms()
            spot_rows = fetcher.fetch_1m_range("BTCUSDT", "spot", now_ms - 10 * 60_000, now_ms)
            perp_rows = fetcher.fetch_1m_range("BTCUSDT", "perp", now_ms - 10 * 60_000, now_ms)
            ok_1m = len(spot_rows) > 0 and len(perp_rows) > 0
            steps.append(
                {
                    "step": 2,
                    "name": "1m 现货+永续双源微观结构拉取",
                    "status": "OK" if ok_1m else "FAIL",
                    "detail": f"BTCUSDT 近10m 现货 {len(spot_rows)} 根 / 永续 {len(perp_rows)} 根",
                    "duration_ms": _now_ms() - t1,
                }
            )
            log(f"[Step 2] 1m 双源拉取检测完成: spot={len(spot_rows)}, perp={len(perp_rows)}", "INFO")
        except Exception as exc:
            steps.append(
                {
                    "step": 2,
                    "name": "1m 现货+永续双源微观结构拉取",
                    "status": "FAIL",
                    "detail": str(exc),
                    "duration_ms": _now_ms() - t1,
                }
            )
        set_progress(50)

        # Step 3: Gate v4 public ticker connectivity
        t2 = _now_ms()
        executor = GateEventExecutor(credentials=creds, proxy_config=app_config.proxy)
        try:
            ticker = executor.fetch_gate_spot_ticker("ETH_USDT")
            last_px = ticker.get("last") or ticker.get("highest_bid") or "-"
            steps.append(
                {
                    "step": 3,
                    "name": "Gate API v4 公共行情连通性",
                    "status": "OK" if ticker else "FAIL",
                    "detail": f"{creds.effective_base_url} | ETH_USDT 最新价: {last_px}",
                    "duration_ms": _now_ms() - t2,
                }
            )
            log(f"[Step 3] Gate 公共行情连通: ETH_USDT={last_px}", "INFO")
        except Exception as exc:
            steps.append(
                {
                    "step": 3,
                    "name": "Gate API v4 公共行情连通性",
                    "status": "FAIL",
                    "detail": str(exc),
                    "duration_ms": _now_ms() - t2,
                }
            )
        set_progress(75)

        # Step 4: Gate API v4 HMAC-SHA512 private auth verification
        t3 = _now_ms()
        if has_creds:
            auth_res = executor.verify_private_auth()
            steps.append(
                {
                    "step": 4,
                    "name": "Gate API v4 HMAC-SHA512 私有鉴权",
                    "status": "OK" if auth_res["ok"] else "FAIL",
                    "detail": auth_res["detail"],
                    "duration_ms": _now_ms() - t3,
                }
            )
            log(f"[Step 4] Gate 私有鉴权: {auth_res['detail']}", "INFO" if auth_res["ok"] else "WARN")
        else:
            steps.append(
                {
                    "step": 4,
                    "name": "Gate API v4 HMAC-SHA512 私有鉴权",
                    "status": "WARN",
                    "detail": "跳过（未配置 Gate API Key，可先使用 Shadow Dry-Run）",
                    "duration_ms": _now_ms() - t3,
                }
            )
        set_progress(100)
        return {"steps": steps}

    return task_manager._spawn_job("event_connectivity", title, {}, cli, _worker)


class EventLiveDaemonController:
    """Independent subprocess controller for `scripts/run_event_live.py` (can run alongside PA daemon)."""

    def __init__(
        self,
        project_root: Path | str,
        config_path: Path | str = "config/settings.example.yaml",
        command_builder: Callable[[EventLiveDaemonStartRequest], list[str]] | None = None,
    ) -> None:
        self._project_root = Path(project_root)
        self._config_path = Path(config_path)
        self._command_builder = command_builder or self._default_command_builder
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._started_at: int | None = None
        self._exit_code: int | None = None
        self._active_req: EventLiveDaemonStartRequest | None = None
        self._session_id: str | None = None
        self._logs: deque[dict[str, Any]] = deque(maxlen=500)
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    def _default_command_builder(self, req: EventLiveDaemonStartRequest) -> list[str]:
        script = self._project_root / "scripts" / "run_event_live.py"
        cmd = [
            sys.executable,
            "-u",
            str(script),
            "--config",
            str(self._config_path),
            "--horizon",
            req.horizon_mode or "dual_5m_15m",
            "--equity",
            str(req.equity),
        ]
        if req.params_json:
            cmd.extend(["--params-json", req.params_json])
        if req.mode == "testnet":
            cmd.extend(["--live", "--testnet"])
        elif req.mode == "mainnet":
            cmd.extend(["--live", "--mainnet"])
        elif req.live:
            cmd.append("--live")
        return cmd

    def _is_running_unlocked(self) -> bool:
        if self._proc is None:
            return False
        rc = self._proc.poll()
        if rc is not None:
            self._exit_code = rc
            return False
        return True

    def _push_log(self, line: str, level: str = "INFO") -> None:
        match = RUN_ID_PATTERN.search(line)
        entry = {"ts": _now_ms(), "level": level, "message": line}
        with self._lock:
            if match:
                self._session_id = match.group(1)
            self._logs.append(entry)
            subs = list(self._subscribers)
        for loop, q in subs:
            if not loop.is_closed():
                loop.call_soon_threadsafe(q.put_nowait, entry)

    def _reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\r\n")
                if line:
                    lvl = "ERROR" if ("[ERR" in line or "Traceback" in line) else (
                        "WARN" if ("[WARN" in line or "REJECT" in line) else "INFO"
                    )
                    self._push_log(line, level=lvl)
        finally:
            rc = proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._exit_code = rc
            self._push_log(f"[EC-DAEMON] 事件合约引擎已退出 (exit_code={rc})", level="WARN" if rc else "INFO")

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self._is_running_unlocked()
            req = self._active_req
            started_at = self._started_at
            uptime = int((_now_ms() - started_at) / 1000) if (running and started_at) else 0
            return {
                "running": running,
                "pid": self._proc.pid if (running and self._proc is not None) else None,
                "started_at": started_at,
                "uptime_seconds": uptime,
                "mode": req.mode if req else "shadow",
                "live": req.live if req else False,
                "horizon_mode": req.horizon_mode if req else "dual_5m_15m",
                "window_minutes": req.window_minutes if req else None,
                "equity": req.equity if req else 1000.0,
                "session_id": self._session_id,
                "exit_code": self._exit_code,
                "cli_command": build_event_live_cli(req) if req else "",
                "recent_logs": list(self._logs)[-120:],
            }

    def start(self, req: EventLiveDaemonStartRequest) -> dict[str, Any]:
        with self._lock:
            if self._is_running_unlocked():
                raise RuntimeError("事件合约实时引擎已在运行中，请先停止后再重启。")
            cmd = self._command_builder(req)
            self._logs.clear()
            self._session_id = None
            self._exit_code = None
            self._active_req = req
            self._started_at = _now_ms()
            child_env = os.environ.copy()
            child_env["PYTHONUTF8"] = "1"
            child_env["PYTHONIOENCODING"] = "utf-8"
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(self._project_root),
                env=child_env,
            )
            proc = self._proc

        self._push_log(f"[EC-DAEMON] 启动命令: {build_event_live_cli(req)}", level="INFO")
        t = threading.Thread(target=self._reader_loop, args=(proc,), name="qe-ec-live-reader", daemon=True)
        t.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            running = self._is_running_unlocked()
        if proc is not None and running:
            self._push_log("[EC-DAEMON] 正在优雅停止事件合约引擎...", level="WARN")
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3.0)
            with self._lock:
                self._exit_code = proc.returncode
        return self.status()

    def shutdown(self) -> None:
        self.stop()

    async def subscribe_logs(self) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        with self._lock:
            initial_status = {
                "running": self._is_running_unlocked(),
                "session_id": self._session_id,
                "pid": self._proc.pid if (self._is_running_unlocked() and self._proc is not None) else None,
            }
            history = list(self._logs)[-100:]
            self._subscribers.append((loop, q))

        yield _format_sse("status", initial_status)
        for item in history:
            yield _format_sse("log", item)

        try:
            while True:
                try:
                    entry = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield _format_sse("log", entry)
        finally:
            with self._lock:
                self._subscribers = [(lp, qq) for lp, qq in self._subscribers if qq is not q]
