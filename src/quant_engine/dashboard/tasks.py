"""Asynchronous background task manager (SSE) and live daemon subprocess controller."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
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
from uuid import uuid4

import pyarrow.parquet as pq

from quant_engine.adapters.binance_demo import BinanceDemoExecutor
from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.backtest.runner import BacktestReport, BacktestRunner, ScenarioStats
from quant_engine.config import RISK_LEVEL_META, AppConfig
from quant_engine.strategy.pa_v2_1.config import PA_V21_PROFILE_META
from quant_engine.dashboard.schemas import (
    BacktestJobRequest,
    DataSyncRequest,
    EvolutionJobRequest,
    JobSnapshot,
    JobStatusLiteral,
    JobTypeLiteral,
    LiveDaemonStartRequest,
    SmokeTestRequest,
)
from quant_engine.domain.enums import DataSliceMode, OrderPurpose, OrderType, Side, Timeframe
from quant_engine.domain.models import Bar, OrderSpec, round_price_tick, round_to_step
from quant_engine.evolution import EvolutionEngine, PromotionGateConfig
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore

ZERO = Decimal("0")
RUN_ID_PATTERN = re.compile(r"run_id=([A-Za-z0-9_\-]+)")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt_ts_utc(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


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


def _serialize_scenario_stats(stats: ScenarioStats) -> dict[str, Any]:
    return {
        "scenario": stats.scenario,
        "trades": stats.trades,
        "win_rate": round(float(stats.win_rate) * 100.0, 2),
        "expectancy_r": round(float(stats.expectancy_r), 4),
        "net_pnl": round(float(stats.net_pnl), 2),
        "max_drawdown_r": round(float(stats.max_drawdown_r), 3),
        "avg_mfe_r": round(float(stats.avg_mfe_r), 3),
        "avg_mae_r": round(float(stats.avg_mae_r), 3),
    }


def _serialize_backtest_report(report: BacktestReport, initial_equity: Decimal) -> dict[str, Any]:
    ret_pct = (
        ((report.ending_equity - initial_equity) / initial_equity) * Decimal("100")
        if initial_equity > ZERO
        else ZERO
    )
    return {
        "run_id": report.run_id,
        "strategy_id": report.strategy_id,
        "timeframe_pair": report.timeframe_pair,
        "total_bars": report.total_bars,
        "total_signals": report.total_signals,
        "approved_signals": report.approved_signals,
        "rejected_signals": report.rejected_signals,
        "total_trades": report.total_trades,
        "win_rate": round(float(report.win_rate) * 100.0, 2),
        "expectancy_r": round(float(report.expectancy_r), 4),
        "profit_factor": round(float(report.profit_factor), 2),
        "payoff_ratio": round(float(report.payoff_ratio), 2),
        "max_drawdown_r": round(float(report.max_drawdown_r), 3),
        "mfe_capture_ratio": round(float(report.mfe_capture_ratio) * 100.0, 2),
        "ending_equity": round(float(report.ending_equity), 2),
        "return_pct": round(float(ret_pct), 2),
        "reject_reasons": dict(sorted(report.reject_reasons.items(), key=lambda x: -x[1])),
        "by_scenario": [_serialize_scenario_stats(s) for _, s in sorted(report.by_scenario.items())],
        "by_close_reason": [
            _serialize_scenario_stats(s) for _, s in sorted(report.by_close_reason.items())
        ],
    }


def build_backtest_cli(req: BacktestJobRequest) -> str:
    parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_backtest.py"]
    parts.extend(["--symbols", *req.symbols])
    if req.mode == "compare":
        parts.extend(["--compare", *req.compare_strategies])
    else:
        parts.extend(["--strategy", req.strategy])
    if req.exec_tf:
        parts.extend(["--exec-tf", req.exec_tf])
    needs_ctx = (
        any(s != "pa_v2.1" for s in req.compare_strategies)
        if req.mode == "compare"
        else req.strategy != "pa_v2.1"
    )
    if req.ctx_tf and needs_ctx:
        parts.extend(["--ctx-tf", req.ctx_tf])
    if req.data_mode == "update":
        parts.append("--update")
        if req.days is not None:
            parts.extend(["--days", str(req.days)])
    elif req.data_mode == "refresh":
        parts.extend(["--refresh", "--days", str(req.days or 90)])
    elif req.days is not None:
        parts.extend(["--days", str(req.days)])
    if req.risk_level:
        parts.extend(["--risk-level", req.risk_level])
    has_v21 = ("pa_v2.1" in req.compare_strategies) if req.mode == "compare" else (req.strategy == "pa_v2.1")
    if req.strategy_level and has_v21:
        parts.extend(["--strategy-level", req.strategy_level])
    if not req.save_db:
        parts.append("--no-save-db")
    return " ".join(parts)


def build_evolution_cli(req: EvolutionJobRequest) -> str:
    parts = [
        ".\\.venv\\Scripts\\python.exe",
        "scripts/run_evolution.py",
        "--symbols",
        *req.symbols,
        "--strategy",
        req.strategy,
        "--slice-mode",
        req.slice_mode,
        "--days",
        str(req.days),
        "--tf-pairs",
        *req.tf_pairs,
        "--n-trials",
        str(req.n_trials),
        "--n-folds",
        str(req.n_folds),
        "--top-k",
        str(req.top_k),
        "--workers",
        str(req.workers),
        "--min-oos-trades",
        str(req.min_oos_trades),
    ]
    if not req.save_db:
        parts.append("--no-save-db")
    return " ".join(parts)


def build_data_sync_cli(req: DataSyncRequest) -> str:
    parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_backtest.py", "--symbols", *req.symbols]
    if req.mode == "refresh":
        parts.extend(["--refresh", "--days", str(req.days)])
    else:
        parts.append("--update")
    parts.append("--no-save-db")
    return " ".join(parts)


def build_live_cli(req: LiveDaemonStartRequest) -> str:
    parts = [
        ".\\.venv\\Scripts\\python.exe",
        "scripts/run_live_demo.py",
        "--strategy",
        req.strategy,
    ]
    if req.exec_tf:
        parts.extend(["--exec-tf", req.exec_tf])
    if req.ctx_tf and req.strategy != "pa_v2.1":
        parts.extend(["--ctx-tf", req.ctx_tf])
    if req.risk_level:
        parts.extend(["--risk-level", req.risk_level])
    if req.strategy == "pa_v2.1" and req.strategy_level:
        parts.extend(["--strategy-level", req.strategy_level])
    parts.extend(["--warmup-bars", str(req.warmup_bars)])
    if req.dry_run:
        parts.append("--dry-run")
    return " ".join(parts)


def _format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@dataclass
class _JobState:
    job_id: str
    job_type: JobTypeLiteral
    title: str
    status: JobStatusLiteral = "PENDING"
    progress: int = 0
    created_at: int = field(default_factory=_now_ms)
    started_at: int | None = None
    finished_at: int | None = None
    params: dict[str, Any] = field(default_factory=dict)
    cli_command: str = ""
    logs: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[tuple[str, dict[str, Any]] | None]]] = field(
        default_factory=list
    )

    def to_snapshot(self) -> JobSnapshot:
        return JobSnapshot(
            job_id=self.job_id,
            job_type=self.job_type,
            title=self.title,
            status=self.status,
            progress=self.progress,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            params=dict(self.params),
            cli_command=self.cli_command,
            logs=list(self.logs),
            result=self.result,
            error=self.error,
        )


class WorkbenchTaskManager:
    """Executes long-running quant jobs in isolated background threads with SSE streaming."""

    def __init__(
        self,
        app_config: AppConfig,
        backtest_db_path: Path | str,
        fetcher_factory: Callable[[AppConfig], BinanceHistoryFetcher] | None = None,
        executor_factory: Callable[[AppConfig], BinanceDemoExecutor] | None = None,
    ) -> None:
        self._cfg = app_config
        self._backtest_db_path = Path(backtest_db_path)
        self._fetcher_factory = fetcher_factory or (
            lambda cfg: BinanceHistoryFetcher(proxy_config=cfg.proxy, binance_config=cfg.binance)
        )
        self._executor_factory = executor_factory or (
            lambda cfg: BinanceDemoExecutor(cfg.binance, cfg.proxy)
        )
        self._lock = threading.Lock()
        self._parquet_lock = threading.Lock()
        self._jobs: dict[str, _JobState] = {}

    def _validate_symbols(self, symbols: list[str]) -> None:
        allowed = set(self._cfg.instrument_map().keys())
        unknown = [s for s in symbols if s not in allowed]
        if unknown:
            raise ValueError(f"Unsupported symbols: {', '.join(unknown)}. Allowed: {', '.join(sorted(allowed))}")

    def _emit(self, job: _JobState, event: str, payload: dict[str, Any]) -> None:
        with self._lock:
            subs = list(job.subscribers)
        for loop, q in subs:
            if not loop.is_closed():
                loop.call_soon_threadsafe(q.put_nowait, (event, payload))

    def _close_subscribers(self, job: _JobState) -> None:
        with self._lock:
            subs = list(job.subscribers)
            job.subscribers.clear()
        for loop, q in subs:
            if not loop.is_closed():
                loop.call_soon_threadsafe(q.put_nowait, None)

    def _append_log(self, job: _JobState, message: str, level: str = "INFO") -> None:
        entry = {"ts": _now_ms(), "level": level, "message": message}
        with self._lock:
            job.logs.append(entry)
            if len(job.logs) > 500:
                job.logs = job.logs[-500:]
        self._emit(job, "log", entry)

    def _set_progress(self, job: _JobState, progress: int, message: str | None = None) -> None:
        clamped = max(0, min(100, progress))
        with self._lock:
            job.progress = clamped
        self._emit(job, "progress", {"progress": clamped, "status": job.status})
        if message:
            self._append_log(job, message)

    def _spawn_job(
        self,
        job_type: JobTypeLiteral,
        title: str,
        params: dict[str, Any],
        cli_command: str,
        worker: Callable[[_JobState], dict[str, Any]],
    ) -> JobSnapshot:
        job_id = f"{job_type}_{uuid4().hex[:10]}"
        job = _JobState(
            job_id=job_id,
            job_type=job_type,
            title=title,
            params=params,
            cli_command=cli_command,
        )
        with self._lock:
            self._jobs[job_id] = job

        def _runner() -> None:
            with self._lock:
                job.status = "RUNNING"
                job.started_at = _now_ms()
                job.progress = 2
            self._emit(job, "status", {"status": "RUNNING", "progress": 2})
            try:
                result = worker(job)
                if job.cancel_event.is_set():
                    with self._lock:
                        job.status = "CANCELLED"
                        job.finished_at = _now_ms()
                    self._append_log(job, "任务已被用户终止。", level="WARN")
                    self._emit(job, "done", job.to_snapshot().model_dump())
                else:
                    with self._lock:
                        job.status = "SUCCEEDED"
                        job.progress = 100
                        job.result = result
                        job.finished_at = _now_ms()
                    self._append_log(job, "任务执行完成。", level="SUCCESS")
                    self._emit(job, "done", job.to_snapshot().model_dump())
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                with self._lock:
                    job.status = "CANCELLED" if job.cancel_event.is_set() else "FAILED"
                    job.error = err_msg
                    job.finished_at = _now_ms()
                self._append_log(job, f"任务失败: {err_msg}", level="ERROR")
                self._emit(job, "done", job.to_snapshot().model_dump())
            finally:
                self._close_subscribers(job)

        thread = threading.Thread(target=_runner, name=f"qe-job-{job_id}", daemon=True)
        thread.start()
        return job.to_snapshot()

    def list_jobs(self, limit: int = 50) -> list[JobSnapshot]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)[:limit]
            return [j.to_snapshot() for j in jobs]

    def get_job(self, job_id: str) -> JobSnapshot | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_snapshot() if job else None

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status not in ("PENDING", "RUNNING"):
                return False
            job.cancel_event.set()
        self._append_log(job, "已收到终止信号，等待当前子步骤安全退出...", level="WARN")
        return True

    async def subscribe(self, job_id: str) -> AsyncIterator[str]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            snapshot = job.to_snapshot()
            is_terminal = job.status in ("SUCCEEDED", "FAILED", "CANCELLED")
            q: asyncio.Queue[tuple[str, dict[str, Any]] | None] | None = None
            if not is_terminal:
                loop = asyncio.get_running_loop()
                q = asyncio.Queue()
                job.subscribers.append((loop, q))

        yield _format_sse("snapshot", snapshot.model_dump())
        if is_terminal or q is None:
            yield _format_sse("done", snapshot.model_dump())
            return

        try:
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                ev_name, payload = item
                yield _format_sse(ev_name, payload)
                if ev_name == "done":
                    break
        finally:
            with self._lock:
                job_ref = self._jobs.get(job_id)
                if job_ref is not None:
                    job_ref.subscribers = [(lp, qq) for lp, qq in job_ref.subscribers if qq is not q]

    def get_parquet_summary(self) -> list[dict[str, Any]]:
        pq_store = ParquetBarStore(self._cfg.storage.parquet_dir)
        now_ms = _now_ms()
        items: list[dict[str, Any]] = []
        for sym_cfg in self._cfg.symbols:
            path = pq_store.path_for(sym_cfg.symbol, Timeframe.M5)
            if not path.exists():
                items.append(
                    {
                        "symbol": sym_cfg.symbol,
                        "exists": False,
                        "bar_count": 0,
                        "first_ts": None,
                        "last_ts": None,
                        "lag_minutes": None,
                        "file_size_kb": 0.0,
                    }
                )
                continue
            try:
                table = pq.read_table(path, columns=["ts_open", "ts_close"])
                count = table.num_rows
                first_ts = int(table["ts_open"][0].as_py()) if count > 0 else None
                last_ts = int(table["ts_close"][count - 1].as_py()) if count > 0 else None
                lag_min = round(max(0.0, (now_ms - last_ts) / 60000.0), 1) if last_ts else None
                items.append(
                    {
                        "symbol": sym_cfg.symbol,
                        "exists": True,
                        "bar_count": count,
                        "first_ts": first_ts,
                        "last_ts": last_ts,
                        "lag_minutes": lag_min,
                        "file_size_kb": round(path.stat().st_size / 1024.0, 1),
                    }
                )
            except Exception as exc:
                items.append(
                    {
                        "symbol": sym_cfg.symbol,
                        "exists": True,
                        "bar_count": 0,
                        "first_ts": None,
                        "last_ts": None,
                        "lag_minutes": None,
                        "file_size_kb": round(path.stat().st_size / 1024.0, 1),
                        "error": str(exc),
                    }
                )
        return items

    def _load_or_fetch_bars(
        self,
        job: _JobState,
        symbol: str,
        data_mode: str,
        days: int,
    ) -> list[Bar]:
        pq_store = ParquetBarStore(self._cfg.storage.parquet_dir)
        cached = pq_store.read_bars(symbol, Timeframe.M5)
        now_ms = _now_ms()

        if cached and data_mode == "cache":
            self._append_log(
                job,
                f"[{symbol}] 使用本地缓存 {len(cached)} 根 5m K 线 ({_fmt_ts_utc(cached[0].ts_open)} -> {_fmt_ts_utc(cached[-1].ts_close)})",
            )
            return cached

        fetcher = self._fetcher_factory(self._cfg)
        if cached and data_mode == "update":
            start_ms = cached[-1].ts_open + Timeframe.M5.interval_ms
            if start_ms >= now_ms:
                self._append_log(job, f"[{symbol}] 本地缓存已是最新 ({len(cached)} 根)。")
                return cached
            self._append_log(job, f"[{symbol}] 增量拉取自 {_fmt_ts_utc(start_ms)} 至今的 5m K 线...")
            new_bars = fetcher.fetch_klines(symbol, start_ms, now_ms, Timeframe.M5)
            bars = _merge_bars(cached, new_bars)
            with self._parquet_lock:
                pq_store.write_bars(symbol, Timeframe.M5, bars)
            self._append_log(job, f"[{symbol}] 增量补齐 +{len(new_bars)} 根，共 {len(bars)} 根。")
            return bars

        start_ms = now_ms - days * 24 * 60 * 60 * 1000
        self._append_log(job, f"[{symbol}] 全量拉取最近 {days} 天 5m K 线...")
        bars = fetcher.fetch_klines(symbol, start_ms, now_ms, Timeframe.M5)
        if not bars:
            raise ValueError(f"未能拉取到 {symbol} 历史 K 线数据")
        with self._parquet_lock:
            pq_store.write_bars(symbol, Timeframe.M5, bars)
        self._append_log(
            job,
            f"[{symbol}] 拉取并缓存 {len(bars)} 根 ({_fmt_ts_utc(bars[0].ts_open)} -> {_fmt_ts_utc(bars[-1].ts_close)})",
        )
        return bars

    def submit_backtest(self, req: BacktestJobRequest) -> JobSnapshot:
        self._validate_symbols(req.symbols)
        primary_strat = req.strategy if req.mode == "single" else (
            "pa_v2.1" if "pa_v2.1" in req.compare_strategies else None
        )
        effective_risk = self._cfg.resolve_risk_config(req.risk_level, strategy_id=primary_strat)
        cli = build_backtest_cli(req)
        tf_desc = (
            (req.exec_tf or "配置默认(多周期)")
            if req.strategy == "pa_v2.1"
            else f"{req.exec_tf or '配置默认'}+{req.ctx_tf or '1h'}"
        )
        risk_short = RISK_LEVEL_META.get(req.risk_level or "", {}).get("short_label")
        strat_short = PA_V21_PROFILE_META.get(req.strategy_level or "", {}).get("short_label")
        suffix_parts = []
        if risk_short:
            suffix_parts.append(f"{risk_short}风控")
        if strat_short:
            suffix_parts.append(f"{strat_short}策略")
        tag_suffix = f" · {'/'.join(suffix_parts)}" if suffix_parts else ""
        label = (
            f"A/B 对比 ({' vs '.join(req.compare_strategies)})"
            if req.mode == "compare"
            else f"回测 {req.strategy} ({tf_desc}{tag_suffix})"
        )
        title = f"{label} · {','.join(req.symbols)}"

        def _parse_exec_tfs(raw: str | None) -> list[Timeframe] | None:
            if not raw or not raw.strip():
                return None
            parsed = [Timeframe(tok.strip()) for tok in raw.split(",") if tok.strip()]
            return list(dict.fromkeys(parsed)) if parsed else None

        def _worker(job: _JobState) -> dict[str, Any]:
            instruments = self._cfg.instrument_map()
            initial_equity = Decimal(str(req.initial_equity))
            run_tag = f"{datetime.now(timezone.utc).strftime('%m%d_%H%M%S')}_{job.job_id.rsplit('_', 1)[-1][:4]}"
            explicit_exec_tfs = _parse_exec_tfs(req.exec_tf)
            ctx_tf = Timeframe(req.ctx_tf) if req.ctx_tf else None
            strategy_list = list(req.compare_strategies) if req.mode == "compare" else [req.strategy]
            total_steps = max(1, len(req.symbols) * len(strategy_list))
            done_steps = 0

            risk_label = RISK_LEVEL_META.get(req.risk_level or "", {}).get("label", "YAML 冠军策略默认")
            max_sym_str = "不限" if effective_risk.max_positions_per_symbol <= 0 else str(effective_risk.max_positions_per_symbol)
            max_tf_str = "不限" if effective_risk.max_positions_per_tf <= 0 else str(effective_risk.max_positions_per_tf)
            sizing_str = (
                f"分数凯利(f={effective_risk.kelly_fraction}, {float(effective_risk.kelly_min_risk_pct)*100:.1f}~{float(effective_risk.kelly_max_risk_pct)*100:.1f}%)"
                if effective_risk.sizing_mode != "fixed"
                else f"固定({float(effective_risk.risk_per_trade_pct)*100:.2f}%)"
            )
            self._append_log(
                job,
                f"风控等级: {risk_label} | 仓位={sizing_str} "
                f"杠杆={effective_risk.max_leverage}x 组合={float(effective_risk.max_portfolio_risk_pct)*100:.2f}% "
                f"相关性={float(effective_risk.max_correlated_risk_pct)*100:.2f}% "
                f"并发(品种/周期)={max_sym_str}/{max_tf_str} 对冲={'开' if effective_risk.allow_hedge else '关'} "
                f"回撤降仓={float(effective_risk.drawdown_reduce_threshold_pct)*100:.0f}% "
                f"日熔断=-{float(effective_risk.daily_loss_limit_pct)*100:.1f}%/{effective_risk.max_consecutive_losses}连亏",
            )
            has_v21 = ("pa_v2.1" in strategy_list)
            effective_strategy_profile: dict[str, Any] | None = None
            if has_v21:
                strat_lvl_label = PA_V21_PROFILE_META.get(req.strategy_level or "", {}).get("label", "V3 冠军快照 (active_snapshots + tf_params)")
                if req.strategy_level:
                    effective_strategy_profile = self._cfg.strategy.all_strategy_profiles("pa_v2.1").get(req.strategy_level)
                    if effective_strategy_profile:
                        self._append_log(
                            job,
                            f"PA_V2.1 底层参数等级: {strat_lvl_label} | 实体≥{effective_strategy_profile['trend_bar_body_ratio']} "
                            f"CLV≥{effective_strategy_profile['signal_bar_clv_min']} SL缓冲={effective_strategy_profile['sl_buffer_atr']}ATR "
                            f"目标={effective_strategy_profile['scalp_target_r']}/{effective_strategy_profile['swing_target_r']}R "
                            f"分批={float(effective_strategy_profile['partial_close_pct'])*100:.0f}% 保本={effective_strategy_profile['be_trigger_r']}R "
                            f"时间停={effective_strategy_profile['time_stop_bars']}K",
                        )
                else:
                    self._append_log(job, f"PA_V2.1 底层参数等级: {strat_lvl_label}")

            store = SQLiteStore(self._backtest_db_path) if req.save_db else None
            symbol_results: list[dict[str, Any]] = []
            all_run_ids: list[str] = []

            try:
                for symbol in req.symbols:
                    if job.cancel_event.is_set():
                        break
                    bars = self._load_or_fetch_bars(job, symbol, req.data_mode, req.days or 90)
                    if req.days is not None and req.data_mode != "refresh":
                        total_cached = len(bars)
                        bars = _slice_recent_days(bars, req.days)
                        self._append_log(
                            job,
                            f"[{symbol}] 按最近 {req.days} 天切片: {len(bars)} / {total_cached} 根 5m K 线 "
                            f"({_fmt_ts_utc(bars[0].ts_open)} -> {_fmt_ts_utc(bars[-1].ts_close)})",
                        )
                    instrument = instruments[symbol]
                    strat_entries: list[dict[str, Any]] = []

                    for strat_id in strategy_list:
                        if job.cancel_event.is_set():
                            break
                        is_single_tf = strat_id == "pa_v2.1"
                        if strat_id == "pa_v1_mvp" and (req.mode == "compare" or not explicit_exec_tfs):
                            strat_exec_tfs = [Timeframe.M5]
                        elif explicit_exec_tfs:
                            strat_exec_tfs = list(explicit_exec_tfs) if is_single_tf else [explicit_exec_tfs[0]]
                        else:
                            strat_exec_tfs = self._cfg.strategy.resolve_exec_tfs(strat_id, symbol, None)
                        strat_ctx_tf: Timeframe | None = (
                            None
                            if is_single_tf
                            else (Timeframe.H1 if strat_id == "pa_v1_mvp" and req.mode == "compare" else (ctx_tf or Timeframe.H1))
                        )
                        tf_pair = (
                            ",".join(tf.value for tf in strat_exec_tfs)
                            if is_single_tf
                            else f"{strat_exec_tfs[0].value}+{strat_ctx_tf.value}"
                        )
                        self._append_log(job, f"[{symbol}] 运行 {strat_id} ({tf_pair}) 70/30 IS/OOS 回测...")
                        strat_level = req.strategy_level if strat_id == "pa_v2.1" else None
                        strat_risk = self._cfg.resolve_risk_config(
                            req.risk_level, strategy_id=strat_id, symbol=symbol
                        )
                        resolved_params = self._cfg.strategy.resolve_params(
                            strategy_id=strat_id,
                            symbol=symbol,
                            asset_class=instrument.asset_class,
                            strategy_level=strat_level,
                            exec_tf=strat_exec_tfs[0],
                        )
                        tf_params_map = (
                            {
                                tf.value: self._cfg.strategy.resolve_params(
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
                            risk_level=req.risk_level,
                            strategy_level=strat_level,
                        )
                        is_rep, oos_rep = runner.run_is_oos_split(bars, in_sample_ratio=0.7, run_tag=run_tag)
                        is_ser = _serialize_backtest_report(is_rep, initial_equity)
                        oos_ser = _serialize_backtest_report(oos_rep, initial_equity)
                        all_run_ids.extend([is_rep.run_id, oos_rep.run_id])
                        strat_entries.append(
                            {
                                "strategy_id": strat_id,
                                "timeframe_pair": tf_pair,
                                "in_sample": is_ser,
                                "out_of_sample": oos_ser,
                            }
                        )
                        done_steps += 1
                        pct = int(10 + (done_steps / total_steps) * 88)
                        self._set_progress(
                            job,
                            pct,
                            f"[{symbol}] {strat_id} ({tf_pair}) 完成: IS Exp={is_ser['expectancy_r']:+.3f}R, "
                            f"OOS Exp={oos_ser['expectancy_r']:+.3f}R, OOS 笔数={oos_ser['total_trades']}",
                        )

                    symbol_results.append(
                        {
                            "symbol": symbol,
                            "bar_count": len(bars),
                            "strategies": strat_entries,
                        }
                    )
            finally:
                if store is not None:
                    store.close()

            return {
                "mode": req.mode,
                "initial_equity": req.initial_equity,
                "save_db": req.save_db,
                "risk_level": req.risk_level,
                "risk_config": effective_risk.to_summary_dict(),
                "strategy_level": req.strategy_level,
                "strategy_profile_params": effective_strategy_profile,
                "run_ids": all_run_ids,
                "symbols": symbol_results,
            }

        return self._spawn_job("backtest", title, req.model_dump(), cli, _worker)

    def submit_evolution(self, req: EvolutionJobRequest) -> JobSnapshot:
        self._validate_symbols(req.symbols)
        cli = build_evolution_cli(req)
        title = f"自动演进 {req.strategy} · {','.join(req.symbols)} ({req.slice_mode})"

        def _worker(job: _JobState) -> dict[str, Any]:
            instruments = self._cfg.instrument_map()
            pq_store = ParquetBarStore(self._cfg.storage.parquet_dir)
            is_v21 = req.strategy == "pa_v2.1"
            tf_pairs = tuple(
                (Timeframe(p.split("+")[0]), None if is_v21 else Timeframe(p.split("+")[1]))
                if "+" in p
                else (Timeframe(p), None if is_v21 else Timeframe.H1)
                for p in req.tf_pairs
            )
            slice_mode = DataSliceMode(req.slice_mode)
            gate_cfg = PromotionGateConfig(min_oos_trades=req.min_oos_trades)
            store = SQLiteStore(self._backtest_db_path) if req.save_db else None
            results: list[dict[str, Any]] = []

            try:
                total = max(1, len(req.symbols))
                for idx, symbol in enumerate(req.symbols):
                    if job.cancel_event.is_set():
                        break
                    bars = pq_store.read_bars(symbol, Timeframe.M5)
                    if not bars:
                        raise ValueError(f"[{symbol}] 未找到本地 Parquet 缓存，请先在运维中心同步历史行情。")
                    # 注意：此处 len(bars) 为本地全量缓存根数，实际演进由 EvolutionEngine 按 slice_mode + days 切片
                    self._set_progress(
                        job,
                        int(5 + (idx / total) * 85),
                        f"[{symbol}] 已读取本地缓存 {len(bars)} 根 5m K 线，按 {slice_mode.value} ({req.days}d) 切片并开始两阶段演进 (trials={req.n_trials}, folds={req.n_folds})...",
                    )
                    instrument = instruments[symbol]
                    base_params = self._cfg.strategy.resolve_params(
                        req.strategy, symbol, instrument.asset_class
                    )
                    engine = EvolutionEngine(
                        instrument=instrument,
                        risk_config=self._cfg.risk,
                        strategy_id=req.strategy,
                        gate_config=gate_cfg,
                        store=store,
                    )
                    summary = engine.run_evolution(
                        bars=bars,
                        slice_mode=slice_mode,
                        recent_days=req.days,
                        tf_pairs=tf_pairs,
                        n_trials=req.n_trials,
                        n_folds=req.n_folds,
                        top_k=req.top_k,
                        workers=req.workers,
                        base_params=base_params,
                    )

                    candidates_ser = []
                    for c in summary.top_candidates:
                        candidates_ser.append(
                            {
                                "experiment_id": c.experiment_id,
                                "timeframe_pair": c.timeframe_pair,
                                "params": c.params,
                                "is_expectancy_r": round(float(c.is_expectancy_r), 4),
                                "oos_expectancy_r": round(float(c.oos_expectancy_r), 4),
                                "oos_trades_count": c.oos_trades_count,
                                "oos_win_rate": round(float(c.oos_win_rate) * 100.0, 2),
                                "oos_max_dd_r": round(float(c.oos_max_dd_r), 3),
                                "objective_score": round(float(c.objective_score), 4),
                                "gate_passed": c.gate_report.passed,
                                "gate_checks": [
                                    {"name": ch.name, "passed": ch.passed, "detail": ch.detail}
                                    for ch in c.gate_report.checks
                                ],
                                "param_version_id": c.param_version.version_id if c.param_version else None,
                            }
                        )

                    ablation_ser = [
                        {
                            "timeframe_pair": a.timeframe_pair,
                            "preset_name": a.preset_name,
                            "trades": a.trades,
                            "win_rate": round(float(a.win_rate) * 100.0, 2),
                            "expectancy_r": round(float(a.expectancy_r), 4),
                            "max_drawdown_r": round(float(a.max_drawdown_r), 3),
                            "net_pnl": round(float(a.net_pnl), 2),
                        }
                        for a in summary.ablation_results[:10]
                    ]

                    results.append(
                        {
                            "symbol": symbol,
                            "strategy_id": summary.strategy_id,
                            "slice_mode": summary.slice_mode.value,
                            "total_cached_bars": summary.total_cached_bars,
                            "curated_bars_count": summary.curated_bars_count,
                            "regime_distribution": {
                                k: round(float(v) * 100.0, 2) for k, v in summary.regime_distribution.items()
                            },
                            "ablation_results": ablation_ser,
                            "top_candidates": candidates_ser,
                            "persisted_run_ids": list(summary.persisted_run_ids),
                        }
                    )
                    self._set_progress(
                        job,
                        int(15 + ((idx + 1) / total) * 82),
                        f"[{symbol}] 演进完成（实际切片 {summary.curated_bars_count}/{summary.total_cached_bars} 根 5m K 线），候选 {len(candidates_ser)} 个，落盘 {len(summary.persisted_run_ids)} 轮复盘。",
                    )
            finally:
                if store is not None:
                    store.close()

            return {"symbols": results, "save_db": req.save_db}

        return self._spawn_job("evolution", title, req.model_dump(), cli, _worker)

    def submit_data_sync(self, req: DataSyncRequest) -> JobSnapshot:
        self._validate_symbols(req.symbols)
        cli = build_data_sync_cli(req)
        mode_zh = "增量同步" if req.mode == "update" else f"全量重拉 ({req.days}d)"
        title = f"Parquet 行情{mode_zh} · {','.join(req.symbols)}"

        def _worker(job: _JobState) -> dict[str, Any]:
            pq_store = ParquetBarStore(self._cfg.storage.parquet_dir)
            synced: list[dict[str, Any]] = []
            total = max(1, len(req.symbols))

            for idx, symbol in enumerate(req.symbols):
                if job.cancel_event.is_set():
                    break
                before_count = len(pq_store.read_bars(symbol, Timeframe.M5))
                bars = self._load_or_fetch_bars(job, symbol, req.mode, req.days)
                synced.append(
                    {
                        "symbol": symbol,
                        "bars_before": before_count,
                        "bars_added": max(0, len(bars) - before_count) if req.mode == "update" else len(bars),
                        "bars_total": len(bars),
                        "first_ts": bars[0].ts_open if bars else None,
                        "last_ts": bars[-1].ts_close if bars else None,
                    }
                )
                self._set_progress(job, int(((idx + 1) / total) * 95))

            return {"mode": req.mode, "items": synced}

        return self._spawn_job("data_sync", title, req.model_dump(), cli, _worker)

    def submit_smoke_test(self, req: SmokeTestRequest) -> JobSnapshot:
        self._validate_symbols([req.symbol])
        cli = ".\\.venv\\Scripts\\python.exe scripts/smoke_demo_order.py"
        title = f"模拟盘 API 5 步冒烟测试 · {req.symbol}"

        def _worker(job: _JobState) -> dict[str, Any]:
            steps: list[dict[str, Any]] = []
            if not self._cfg.binance.api_key or not self._cfg.binance.api_secret:
                raise ValueError(
                    "未配置 QE_BINANCE__API_KEY 或 QE_BINANCE__API_SECRET，请先在 .env 中填写币安合约模拟盘密钥。"
                )

            inst = self._cfg.instrument_map()[req.symbol]
            executor = self._executor_factory(self._cfg)
            fetcher = self._fetcher_factory(self._cfg)

            # Step 1: Query account equity
            t0 = time.perf_counter()
            self._set_progress(job, 15, "步骤 1/5: 验证 API 鉴权并查询账户权益...")
            equity = executor.get_account_equity()
            steps.append(
                {
                    "step": 1,
                    "name": "鉴权与权益查询",
                    "status": "OK",
                    "duration_ms": int((time.perf_counter() - t0) * 1000),
                    "detail": f"可用账户权益: {equity} USDT",
                }
            )

            # Step 2: Query positions & open orders
            t0 = time.perf_counter()
            self._set_progress(job, 35, "步骤 2/5: 查询当前持仓与挂单...")
            positions = executor.get_positions()
            open_orders = executor.get_open_orders(req.symbol)
            steps.append(
                {
                    "step": 2,
                    "name": "持仓与挂单查询",
                    "status": "OK",
                    "duration_ms": int((time.perf_counter() - t0) * 1000),
                    "detail": f"当前持仓 {len(positions)} 个 | {req.symbol} 挂单 {len(open_orders)} 笔",
                }
            )

            # Step 3: Place safe LIMIT BUY order at 90% of market price
            t0 = time.perf_counter()
            now_ms = _now_ms()
            recent = fetcher.fetch_klines(req.symbol, now_ms - 15 * 60 * 1000, now_ms, Timeframe.M5)
            if not recent:
                raise ValueError(f"无法获取 {req.symbol} 最新 5m 价格")
            ref_price = recent[-1].close
            safe_limit_price = round_price_tick(ref_price * Decimal("0.90"), inst.tick_size)
            safe_qty = max(
                Decimal("0.003"),
                round_to_step((Decimal("120") / safe_limit_price) + inst.step_size, inst.step_size),
            )
            client_oid = f"smoke_{int(time.time())}"
            test_order = OrderSpec(
                client_order_id=client_oid,
                position_id="smoke_test",
                symbol=req.symbol,
                side=Side.LONG,
                purpose=OrderPurpose.ENTRY,
                order_type=OrderType.LIMIT,
                quantity=safe_qty,
                price=safe_limit_price,
                reduce_only=False,
                ts_event=now_ms,
            )
            self._set_progress(
                job,
                55,
                f"步骤 3/5: 挂 90% 现价安全限价买单 {req.symbol} qty={safe_qty} @ {safe_limit_price}...",
            )
            ex_order_id = executor.place_order(test_order)
            steps.append(
                {
                    "step": 3,
                    "name": "挂安全限价单 (90% 现价)",
                    "status": "OK",
                    "duration_ms": int((time.perf_counter() - t0) * 1000),
                    "detail": f"exchange_order_id={ex_order_id}, client_order_id={client_oid}, {safe_qty} @ {safe_limit_price}",
                }
            )

            # Step 4 & 5: Verify in openOrders & Cancel (always attempt cancel)
            try:
                t0 = time.perf_counter()
                self._set_progress(job, 75, "步骤 4/5: 核验挂单出现在 openOrders...")
                active = executor.get_open_orders(req.symbol)
                matched = [o for o in active if o.client_order_id == client_oid]
                if len(matched) != 1:
                    raise RuntimeError(f"未在 openOrders 中找到测试单 {client_oid}")
                steps.append(
                    {
                        "step": 4,
                        "name": "openOrders 挂单核验",
                        "status": "OK",
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                        "detail": f"成功匹配 client_order_id={client_oid}",
                    }
                )
            finally:
                t0 = time.perf_counter()
                self._set_progress(job, 90, "步骤 5/5: 自动撤销测试挂单...")
                executor.cancel_order(req.symbol, client_oid)
                steps.append(
                    {
                        "step": 5,
                        "name": "自动撤单清理",
                        "status": "OK",
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                        "detail": f"已撤销 {client_oid}，模拟盘下单链路验证通过",
                    }
                )

            return {
                "symbol": req.symbol,
                "equity": str(equity),
                "exchange_order_id": ex_order_id,
                "client_order_id": client_oid,
                "ref_price": str(ref_price),
                "limit_price": str(safe_limit_price),
                "quantity": str(safe_qty),
                "steps": steps,
            }

        return self._spawn_job("smoke_test", title, req.model_dump(), cli, _worker)


class LiveDaemonController:
    """Manages the lifecycle and streaming stdout ring-buffer of `scripts/run_live_demo.py`."""

    def __init__(
        self,
        project_root: Path | str,
        config_path: Path | str = "config/settings.example.yaml",
        command_builder: Callable[[LiveDaemonStartRequest], list[str]] | None = None,
    ) -> None:
        self._project_root = Path(project_root)
        self._config_path = Path(config_path)
        self._command_builder = command_builder or self._default_command_builder
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._started_at: int | None = None
        self._exit_code: int | None = None
        self._active_req: LiveDaemonStartRequest | None = None
        self._run_id: str | None = None
        self._logs: deque[dict[str, Any]] = deque(maxlen=500)
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    def _default_command_builder(self, req: LiveDaemonStartRequest) -> list[str]:
        script = self._project_root / "scripts" / "run_live_demo.py"
        cmd = [
            sys.executable,
            "-u",
            str(script),
            "--config",
            str(self._config_path),
            "--strategy",
            req.strategy,
        ]
        if req.exec_tf:
            cmd.extend(["--exec-tf", req.exec_tf])
        if req.ctx_tf and req.strategy != "pa_v2.1":
            cmd.extend(["--ctx-tf", req.ctx_tf])
        if req.risk_level:
            cmd.extend(["--risk-level", req.risk_level])
        if req.strategy == "pa_v2.1" and req.strategy_level:
            cmd.extend(["--strategy-level", req.strategy_level])
        cmd.extend(["--warmup-bars", str(req.warmup_bars)])
        if req.dry_run:
            cmd.append("--dry-run")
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
                self._run_id = match.group(1)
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
                    lvl = "ERROR" if ("[ERROR]" in line or "Traceback" in line) else (
                        "WARN" if ("[REJECT]" in line or "异常" in line) else "INFO"
                    )
                    self._push_log(line, level=lvl)
        finally:
            rc = proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._exit_code = rc
            self._push_log(f"[DAEMON] 实时引擎进程已退出 (exit_code={rc})", level="WARN" if rc else "INFO")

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
                "dry_run": req.dry_run if req else True,
                "strategy": req.strategy if req else "pa_v2.1",
                "exec_tf": req.exec_tf if req else None,
                "ctx_tf": req.ctx_tf if req else None,
                "risk_level": req.risk_level if req else None,
                "strategy_level": req.strategy_level if req else None,
                "warmup_bars": req.warmup_bars if req else 28800,
                "run_id": self._run_id,
                "exit_code": self._exit_code,
                "cli_command": build_live_cli(req) if req else "",
                "recent_logs": list(self._logs)[-120:],
            }

    def start(self, req: LiveDaemonStartRequest) -> dict[str, Any]:
        with self._lock:
            if self._is_running_unlocked():
                raise RuntimeError("模拟盘实时引擎已在运行中，请先停止后再重新启动。")
            cmd = self._command_builder(req)
            self._logs.clear()
            self._run_id = None
            self._exit_code = None
            self._active_req = req
            self._started_at = _now_ms()
            child_env = os.environ.copy()
            # Force UTF-8 stdout/stderr in Windows child Python process to match encoding="utf-8" reader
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

        self._push_log(f"[DAEMON] 启动命令: {build_live_cli(req)}", level="INFO")
        t = threading.Thread(target=self._reader_loop, args=(proc,), name="qe-live-reader", daemon=True)
        t.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            running = self._is_running_unlocked()
        if proc is not None and running:
            self._push_log("[DAEMON] 正在优雅停止模拟盘实时引擎...", level="WARN")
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
                "run_id": self._run_id,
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
