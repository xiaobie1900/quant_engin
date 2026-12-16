"""FastAPI backend serving Quant Engine Studio (review charts + async quant workbench APIs)."""

from contextlib import asynccontextmanager
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from quant_engine.config import RISK_LEVEL_META, RISK_LEVEL_ORDER, AppConfig
from quant_engine.strategy.pa_v2_1.config import PA_V21_PROFILE_META, PA_V21_PROFILE_ORDER
from quant_engine.dashboard.schemas import (
    BacktestJobRequest,
    DataSyncRequest,
    EvolutionJobRequest,
    JobSnapshot,
    LiveDaemonStartRequest,
    ParamVersionStatusRequest,
    SmokeTestRequest,
)
from quant_engine.dashboard.tasks import LiveDaemonController, WorkbenchTaskManager
from quant_engine.domain.enums import DataSliceMode, EnvMode, OrderPurpose, Timeframe
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.registry import default_strategy_registry

STATIC_DIR = Path(__file__).parent / "static"
PROJECT_ROOT = Path(__file__).resolve().parents[3]
ZERO = Decimal("0")


def _mask_secret(value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return "未配置"
    if len(cleaned) <= 4:
        return "已配置 (****)"
    return f"已配置 (尾号 ****{cleaned[-4:]})"


def _resolve_run_leverage(run_params: dict[str, Any], default_leverage: Decimal) -> Decimal:
    """Resolve effective leverage for a run, falling back to current risk config."""
    raw = run_params.get("max_leverage") or run_params.get("leverage")
    if raw is not None and str(raw).strip():
        try:
            parsed = Decimal(str(raw))
            if parsed > ZERO:
                return parsed
        except Exception:
            pass
    return default_leverage if default_leverage > ZERO else Decimal("5")


def _build_entry_notional_map(fills: list[Any]) -> dict[str, Decimal]:
    """Sum total ENTRY fill notional per position_id (supports partial fills and scale-ins)."""
    totals: dict[str, Decimal] = {}
    for f in fills:
        if f.purpose is OrderPurpose.ENTRY:
            notional = f.fill_price * f.quantity
            totals[f.position_id] = totals.get(f.position_id, ZERO) + notional
    return totals


def _build_fill_vwap_by_order(fills: list[Any]) -> dict[str, Decimal]:
    """Compute volume-weighted fill price per client_order_id for MARKET order U-notional lookup."""
    notional_by_coid: dict[str, Decimal] = {}
    qty_by_coid: dict[str, Decimal] = {}
    for f in fills:
        notional_by_coid[f.client_order_id] = notional_by_coid.get(f.client_order_id, ZERO) + (
            f.fill_price * f.quantity
        )
        qty_by_coid[f.client_order_id] = qty_by_coid.get(f.client_order_id, ZERO) + f.quantity
    return {
        coid: (notional_by_coid[coid] / qty)
        for coid, qty in qty_by_coid.items()
        if qty > ZERO
    }


def _resolve_order_ref_price(
    order: Any,
    fill_vwap_by_coid: dict[str, Decimal],
    bar_closes: list[tuple[int, Decimal]],
) -> Decimal | None:
    """Resolve reference price for an order: limit/stop price -> actual fill VWAP -> nearest bar close."""
    if order.price is not None and order.price > ZERO:
        return order.price
    if order.stop_price is not None and order.stop_price > ZERO:
        return order.stop_price
    fill_px = fill_vwap_by_coid.get(order.client_order_id)
    if fill_px is not None and fill_px > ZERO:
        return fill_px
    if bar_closes:
        nearest = min(bar_closes, key=lambda item: abs(item[0] - order.ts_event))
        if nearest[1] > ZERO:
            return nearest[1]
    return None


def create_app(
    db_paths: dict[EnvMode, Path | str] | Path | str,
    app_config: AppConfig | None = None,
    config_path: Path | str | None = None,
    task_manager: WorkbenchTaskManager | None = None,
    live_controller: LiveDaemonController | None = None,
) -> FastAPI:
    """Create the FastAPI Quant Engine Studio app with backward-compatible read APIs."""
    cfg = app_config or AppConfig()

    if isinstance(db_paths, (Path, str)):
        backtest_db_path = Path(db_paths)
        stores: dict[EnvMode, SQLiteStore] = {EnvMode.BACKTEST: SQLiteStore(backtest_db_path)}
    else:
        stores = {mode: SQLiteStore(path) for mode, path in db_paths.items()}
        backtest_db_path = Path(db_paths.get(EnvMode.BACKTEST, cfg.storage.backtest_db_path))

    mgr = task_manager or WorkbenchTaskManager(app_config=cfg, backtest_db_path=backtest_db_path)
    daemon = live_controller or LiveDaemonController(
        project_root=PROJECT_ROOT,
        config_path=config_path or "config/settings.example.yaml",
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            daemon.shutdown()
            for st in stores.values():
                st.close()

    app = FastAPI(title="Quant Engine Studio", version="0.2.0", lifespan=lifespan)
    app.state.stores = stores
    app.state.config = cfg
    app.state.task_manager = mgr
    app.state.live_controller = daemon

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def disable_static_dev_cache(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/js/") or path.startswith("/static/css/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    # ------------------------------------------------------------------
    # Read-only review & audit APIs (100% backward compatible)
    # ------------------------------------------------------------------
    @app.get("/api/runs")
    def list_runs(
        env_mode: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        parsed_mode = EnvMode(env_mode) if env_mode else None
        target_stores = (
            [stores[parsed_mode]] if (parsed_mode and parsed_mode in stores) else list(stores.values())
        )
        payload: list[dict[str, Any]] = []

        for store in target_stores:
            runs = store.list_runs(env_mode=parsed_mode, symbol=symbol or None)
            for r in runs:
                trades = store.list_trades(run_id=r.run_id)
                trade_count = len(trades)
                net_pnl = sum((t.net_pnl for t in trades), ZERO)
                wins = sum(1 for t in trades if t.net_pnl > ZERO)
                win_rate = (wins / trade_count * 100.0) if trade_count > 0 else 0.0
                signal_count = store.count_rows("signals", run_id=r.run_id)
                order_count = store.count_rows("orders", run_id=r.run_id)
                symbols = store.list_run_symbols(r.run_id)

                params_dict = json.loads(r.params_json or "{}")
                payload.append(
                    {
                        "run_id": r.run_id,
                        "env_mode": r.env_mode.value,
                        "name": r.name,
                        "symbol": r.symbol,
                        "symbols": symbols,
                        "started_at": r.started_at,
                        "finished_at": r.finished_at,
                        "created_at": r.created_at if r.created_at is not None else r.started_at,
                        "params": params_dict,
                        "summary": json.loads(r.summary_json or "{}"),
                        "trade_count": trade_count,
                        "signal_count": signal_count,
                        "order_count": order_count,
                        "net_pnl": f"{net_pnl:.2f}",
                        "win_rate": round(win_rate, 1),
                    }
                )
        payload.sort(
            key=lambda item: (
                item["created_at"],
                1 if item["params"].get("split_role") == "OOS" else 0,
            ),
            reverse=True,
        )
        return payload

    def _build_detail_response(
        store: SQLiteStore,
        run_meta: dict[str, Any],
        run_id_filter: str | None,
        symbol: str | None,
        timeframe: str,
    ) -> dict[str, Any]:
        available_symbols = store.list_run_symbols(run_id_filter)
        signals_all = store.list_signals(run_id_filter)
        orders_all = store.list_orders(run_id_filter)
        if not available_symbols:
            sym_set = {s.symbol for s in signals_all} | {o.symbol for o in orders_all}
            available_symbols = sorted(sym_set)
        if not available_symbols and run_meta.get("symbol"):
            available_symbols = [
                s.strip() for s in str(run_meta["symbol"]).split(",") if s.strip() and s.strip() != "ALL"
            ]

        selected_symbol = symbol or (available_symbols[0] if available_symbols else "")
        tf = Timeframe(timeframe)

        bars = store.list_bars(run_id_filter, selected_symbol, tf) if selected_symbol else []
        bars_by_sec: dict[int, dict[str, Any]] = {}
        for b in bars:
            sec = b.ts_open // 1000
            bars_by_sec[sec] = {
                "time": sec,
                "open": float(b.open),
                "high": float(b.high),
                "low": float(b.low),
                "close": float(b.close),
                "volume": float(b.volume),
            }
        chart_bars = [bars_by_sec[t] for t in sorted(bars_by_sec)]

        trades = store.list_trades(run_id=run_id_filter, symbol=selected_symbol or None)
        signals = store.list_signals(run_id_filter, symbol=selected_symbol or None)
        orders = store.list_orders(run_id_filter, symbol=selected_symbol or None)
        fills = store.list_fills(run_id_filter, symbol=selected_symbol or None)
        snapshots = store.list_context_snapshots(run_id_filter, symbol=selected_symbol or None)

        run_params = run_meta.get("params") or {}
        effective_leverage = _resolve_run_leverage(run_params, cfg.risk.max_leverage)
        entry_notional_by_pos = _build_entry_notional_map(fills)
        fill_vwap_by_coid = _build_fill_vwap_by_order(fills)
        bar_closes = [(b.ts_close, b.close) for b in bars]

        trade_payloads: list[dict[str, Any]] = []
        for t in trades:
            entry_notional = entry_notional_by_pos.get(t.position_id, ZERO)
            margin_used = (entry_notional / effective_leverage) if entry_notional > ZERO else ZERO
            margin_roi_pct = (
                ((t.net_pnl / margin_used) * Decimal("100"))
                if margin_used > ZERO
                else None
            )
            trade_payloads.append(
                {
                    "position_id": t.position_id,
                    "symbol": t.symbol,
                    "side": t.side.value,
                    "open_scenario": t.open_scenario,
                    "open_ts": t.open_ts,
                    "close_ts": t.close_ts,
                    "close_reason": t.close_reason.value,
                    "gross_pnl": str(t.gross_pnl),
                    "total_fee": str(t.total_fee),
                    "net_pnl": str(t.net_pnl),
                    "entry_notional": f"{entry_notional:.2f}" if entry_notional > ZERO else None,
                    "margin_used": f"{margin_used:.2f}" if margin_used > ZERO else None,
                    "leverage": str(effective_leverage),
                    "margin_roi_pct": f"{margin_roi_pct:.2f}" if margin_roi_pct is not None else None,
                    "realized_r": str(t.realized_r),
                    "mfe_r": str(t.mfe_r),
                    "mae_r": str(t.mae_r),
                    "strategy_id": t.strategy_id,
                    "strategy_version": t.strategy_version,
                    "timeframe_pair": t.timeframe_pair,
                    "entry_rationale": json.loads(t.entry_rationale_json or "{}"),
                    "exit_rationale": json.loads(t.exit_rationale_json or "{}"),
                    "fee_r_cost": str(t.fee_r_cost),
                }
            )

        return {
            "run": run_meta,
            "available_symbols": available_symbols,
            "symbol": selected_symbol,
            "timeframe": tf.value,
            "bars": chart_bars,
            "trades": trade_payloads,
            "signals": [
                {
                    "signal_id": s.signal_id,
                    "ts_event": s.ts_event,
                    "symbol": s.symbol,
                    "source": s.source.value,
                    "scenario_tag": s.scenario_tag,
                    "risk_decision": s.risk_decision.value,
                    "reject_reason": s.reject_reason,
                    "strategy_id": s.strategy_id,
                    "strategy_version": s.strategy_version,
                    "timeframe_pair": s.timeframe_pair,
                    "signal_rationale": json.loads(s.signal_rationale_json or "{}"),
                    "plan": json.loads(s.plan_json or "{}"),
                }
                for s in signals
            ],
            "orders": [
                {
                    "client_order_id": o.client_order_id,
                    "position_id": o.position_id,
                    "symbol": o.symbol,
                    "side": o.side.value,
                    "purpose": o.purpose.value,
                    "order_type": o.order_type.value,
                    "quantity": str(o.quantity),
                    "ref_price": (
                        f"{ref_px:.4f}".rstrip("0").rstrip(".")
                        if (ref_px := _resolve_order_ref_price(o, fill_vwap_by_coid, bar_closes)) is not None
                        else None
                    ),
                    "notional_usdt": (
                        f"{(o.quantity * ref_px):.2f}"
                        if ref_px is not None
                        else None
                    ),
                    "price": str(o.price) if o.price is not None else None,
                    "stop_price": str(o.stop_price) if o.stop_price is not None else None,
                    "reduce_only": o.reduce_only,
                    "ts_event": o.ts_event,
                    "reason_code": o.reason_code,
                    "reason_detail": o.reason_detail,
                }
                for o in orders
            ],
            "fills": [
                {
                    "client_order_id": f.client_order_id,
                    "exchange_order_id": f.exchange_order_id,
                    "position_id": f.position_id,
                    "symbol": f.symbol,
                    "purpose": f.purpose.value,
                    "side": f.side.value,
                    "order_type": f.order_type.value,
                    "fill_price": str(f.fill_price),
                    "quantity": str(f.quantity),
                    "fee": str(f.fee),
                    "ts_event": f.ts_event,
                }
                for f in fills
            ],
            "snapshots": [
                {
                    "snapshot_id": sn.snapshot_id,
                    "symbol": sn.symbol,
                    "ts_event": sn.ts_event,
                    "regime": sn.regime.value,
                    "htf_zones": sn.htf_zones,
                    "indicators": sn.indicators,
                }
                for sn in snapshots
            ],
        }

    @app.get("/api/env/{env_mode}/detail")
    def get_env_continuous_detail(
        env_mode: str,
        symbol: str | None = Query(default=None),
        timeframe: str = Query(default="5m"),
    ) -> dict[str, Any]:
        """Return one unified continuous timeline for DEMO or MAINNET (no per-restart run grouping)."""
        try:
            mode = EnvMode(env_mode.upper())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid env_mode: {env_mode}") from exc
        if mode is EnvMode.BACKTEST:
            raise HTTPException(status_code=400, detail="Use /api/runs/{run_id}/detail for BACKTEST runs")
        store = stores.get(mode)
        if store is None:
            raise HTTPException(status_code=404, detail=f"Store not configured for {mode.value}")

        runs = store.list_runs()
        latest_run = runs[0] if runs else None
        run_meta = {
            "run_id": f"{mode.value.lower()}_continuous",
            "env_mode": mode.value,
            "name": "模拟盘连续实录" if mode is EnvMode.DEMO else "实盘连续实录",
            "symbol": latest_run.symbol if latest_run else "",
            "started_at": runs[-1].started_at if runs else 0,
            "finished_at": latest_run.finished_at if latest_run else None,
            "params": json.loads(latest_run.params_json or "{}") if latest_run else {},
            "summary": json.loads(latest_run.summary_json or "{}") if latest_run else {},
        }
        return _build_detail_response(
            store=store,
            run_meta=run_meta,
            run_id_filter=None,
            symbol=symbol,
            timeframe=timeframe,
        )

    @app.get("/api/runs/{run_id}/detail")
    def get_run_detail(
        run_id: str,
        symbol: str | None = Query(default=None),
        timeframe: str = Query(default="5m"),
    ) -> dict[str, Any]:
        store: SQLiteStore | None = None
        run = None
        for candidate in stores.values():
            found = candidate.get_run(run_id)
            if found is not None:
                store = candidate
                run = found
                break
        if run is None or store is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

        run_meta = {
            "run_id": run.run_id,
            "env_mode": run.env_mode.value,
            "name": run.name,
            "symbol": run.symbol,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "params": json.loads(run.params_json or "{}"),
            "summary": json.loads(run.summary_json or "{}"),
        }
        return _build_detail_response(
            store=store,
            run_meta=run_meta,
            run_id_filter=run_id,
            symbol=symbol,
            timeframe=timeframe,
        )

    @app.get("/api/experiments")
    def list_experiments(
        strategy_id: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        payload: list[dict[str, Any]] = []
        for mode, store in stores.items():
            for exp in store.list_experiments(strategy_id=strategy_id, symbol=symbol):
                payload.append(
                    {
                        "env_mode": mode.value,
                        "experiment_id": exp.experiment_id,
                        "strategy_id": exp.strategy_id,
                        "symbol": exp.symbol,
                        "timeframe_pair": exp.timeframe_pair,
                        "slice_mode": exp.slice_mode,
                        "created_at": exp.created_at,
                        "params": json.loads(exp.params_json or "{}"),
                        "is_metrics": json.loads(exp.is_metrics_json or "{}"),
                        "oos_metrics": json.loads(exp.oos_metrics_json or "{}"),
                        "gate_passed": exp.gate_passed,
                        "gate_report": json.loads(exp.gate_report_json or "{}"),
                        "status": exp.status,
                    }
                )
        payload.sort(key=lambda x: x["created_at"], reverse=True)
        return payload

    @app.get("/api/param-versions")
    def list_param_versions(
        strategy_id: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        payload: list[dict[str, Any]] = []
        for mode, store in stores.items():
            for pv in store.list_param_versions(strategy_id=strategy_id, symbol=symbol, status=status):
                payload.append(
                    {
                        "env_mode": mode.value,
                        "version_id": pv.version_id,
                        "strategy_id": pv.strategy_id,
                        "symbol": pv.symbol,
                        "timeframe_pair": pv.timeframe_pair,
                        "created_at": pv.created_at,
                        "params": json.loads(pv.params_json or "{}"),
                        "source_experiment_id": pv.source_experiment_id,
                        "status": pv.status,
                        "notes": pv.notes,
                    }
                )
        payload.sort(key=lambda x: x["created_at"], reverse=True)
        return payload

    # ------------------------------------------------------------------
    # Quant Engine Studio workbench APIs
    # ------------------------------------------------------------------
    @app.get("/api/workbench/meta")
    def get_workbench_meta() -> dict[str, Any]:
        proxy_mode, effective_proxy = cfg.proxy.effective_proxy_info()
        return {
            "app_name": "Quant Engine Studio",
            "default_strategy": cfg.strategy.default_strategy_id,
            "single_tf_strategies": ["pa_v2.1"],
            "strategy_exec_tfs": {k: v.value for k, v in cfg.strategy.strategy_exec_tfs.items()},
            "strategies": default_strategy_registry.list_strategies(),
            "symbols": [
                {
                    "symbol": s.symbol,
                    "asset_class": s.asset_class.value,
                    "correlation_group": s.correlation_group,
                    "tick_size": str(s.tick_size),
                    "step_size": str(s.step_size),
                    "min_notional": str(s.min_notional),
                }
                for s in cfg.symbols
            ],
            "exec_timeframes": ["5m", "15m", "30m", "1h"],
            "ctx_timeframes": ["1h", "4h", "1d"],
            "slice_modes": [m.value for m in DataSliceMode],
            "parquet_cache": mgr.get_parquet_summary(),
            "environment": {
                "proxy_enabled": cfg.proxy.enabled,
                "proxy_mode": proxy_mode,
                "effective_proxy": effective_proxy,
                "http_proxy": cfg.proxy.http_proxy or "",
                "socks5_proxy": cfg.proxy.socks5_proxy or "",
                "ws_proxy": cfg.proxy.ws_proxy or "",
                "binance_use_demo": cfg.binance.use_demo,
                "binance_endpoint": (
                    cfg.binance.demo_fapi_url if cfg.binance.use_demo else cfg.binance.mainnet_fapi_url
                ),
                "binance_api_key_status": _mask_secret(cfg.binance.api_key),
                "binance_api_secret_status": _mask_secret(cfg.binance.api_secret),
                "feishu_status": _mask_secret(cfg.notifier.feishu_webhook_url),
                "telegram_status": (
                    "已配置"
                    if (cfg.notifier.telegram_bot_token and cfg.notifier.telegram_chat_id)
                    else "未配置"
                ),
            },
            "risk": cfg.risk.to_summary_dict(),
            "risk_presets": {
                key: {
                    "key": key,
                    "label": RISK_LEVEL_META.get(key, {}).get("label", key),
                    "short_label": RISK_LEVEL_META.get(key, {}).get("short_label", key),
                    "description": RISK_LEVEL_META.get(key, {}).get("description", ""),
                    "params": preset.to_summary_dict(),
                }
                for key, preset in cfg.all_risk_presets().items()
            },
            "risk_preset_order": list(RISK_LEVEL_ORDER),
            "strategy_profiles": {
                "pa_v2.1": {
                    key: {
                        "key": key,
                        "label": PA_V21_PROFILE_META.get(key, {}).get("label", key),
                        "short_label": PA_V21_PROFILE_META.get(key, {}).get("short_label", key),
                        "description": PA_V21_PROFILE_META.get(key, {}).get("description", ""),
                        "params": params_dict,
                    }
                    for key, params_dict in cfg.strategy.all_strategy_profiles("pa_v2.1").items()
                }
            },
            "strategy_profile_order": list(PA_V21_PROFILE_ORDER),
        }

    @app.post("/api/jobs/backtest", response_model=JobSnapshot)
    def submit_backtest_job(req: BacktestJobRequest) -> JobSnapshot:
        try:
            return mgr.submit_backtest(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/jobs/evolution", response_model=JobSnapshot)
    def submit_evolution_job(req: EvolutionJobRequest) -> JobSnapshot:
        try:
            return mgr.submit_evolution(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/jobs/data-sync", response_model=JobSnapshot)
    def submit_data_sync_job(req: DataSyncRequest) -> JobSnapshot:
        try:
            return mgr.submit_data_sync(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/jobs/smoke-test", response_model=JobSnapshot)
    def submit_smoke_test_job(req: SmokeTestRequest) -> JobSnapshot:
        try:
            return mgr.submit_smoke_test(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/jobs", response_model=list[JobSnapshot])
    def list_jobs(limit: int = Query(default=50, ge=1, le=200)) -> list[JobSnapshot]:
        return mgr.list_jobs(limit=limit)

    @app.get("/api/jobs/{job_id}", response_model=JobSnapshot)
    def get_job(job_id: str) -> JobSnapshot:
        snap = mgr.get_job(job_id)
        if snap is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return snap

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        snap = mgr.get_job(job_id)
        if snap is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        cancelled = mgr.cancel_job(job_id)
        return {"job_id": job_id, "cancelled": cancelled}

    @app.get("/api/jobs/{job_id}/stream")
    async def stream_job(job_id: str) -> StreamingResponse:
        if mgr.get_job(job_id) is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return StreamingResponse(
            mgr.subscribe(job_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/param-versions/{version_id}/status")
    def update_param_version_status(
        version_id: str,
        req: ParamVersionStatusRequest,
    ) -> dict[str, Any]:
        for mode, store in stores.items():
            updated = store.update_param_version_status(
                version_id=version_id,
                status=req.status,
                notes=req.notes,
            )
            if updated:
                return {
                    "version_id": version_id,
                    "env_mode": mode.value,
                    "status": req.status,
                    "notes": req.notes,
                }
        raise HTTPException(status_code=404, detail=f"ParamVersion not found: {version_id}")

    @app.get("/api/live/status")
    def get_live_status() -> dict[str, Any]:
        return daemon.status()

    @app.post("/api/live/start")
    def start_live_daemon(req: LiveDaemonStartRequest) -> dict[str, Any]:
        try:
            return daemon.start(req)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/live/stop")
    def stop_live_daemon() -> dict[str, Any]:
        return daemon.stop()

    @app.get("/api/live/logs/stream")
    async def stream_live_logs() -> StreamingResponse:
        return StreamingResponse(
            daemon.subscribe_logs(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
