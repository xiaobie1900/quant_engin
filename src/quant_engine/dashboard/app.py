"""FastAPI backend serving Quant Engine Studio (review charts + async quant workbench APIs)."""

from contextlib import asynccontextmanager
import json
from decimal import Decimal
import os
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

from quant_engine.adapters.connectivity import (
    format_preflight_failure_text,
    run_network_diagnostics,
    run_preflight_check,
)
from quant_engine.config import RISK_LEVEL_META, RISK_LEVEL_ORDER, AppConfig
from quant_engine.strategy.pa_v2_1.config import PA_V21_PROFILE_META, PA_V21_PROFILE_ORDER
from quant_engine.dashboard.auth import install_token_guard
from quant_engine.dashboard.event_tasks import (
    EVENT_CHAMPION_META,
    EVENT_DEFAULT_SYMBOLS,
    EventLiveDaemonController,
    evaluate_event_redlines,
    get_event_parquet_summary,
    submit_event_backtest_job,
    submit_event_connectivity_job,
    submit_event_data_sync_job,
    submit_event_evolution_job,
)
from quant_engine.dashboard.schemas import (
    BacktestJobRequest,
    DataSyncRequest,
    EventBacktestJobRequest,
    EventDataSyncRequest,
    EventEvolutionJobRequest,
    EventLiveDaemonStartRequest,
    EvolutionJobRequest,
    JobSnapshot,
    LiveDaemonStartRequest,
    ParamVersionStatusRequest,
    SmokeTestRequest,
)
from quant_engine.dashboard.tasks import LiveDaemonController, WorkbenchTaskManager
from quant_engine.domain.enums import DataSliceMode, EnvMode, OrderPurpose, Timeframe
from quant_engine.storage.event_parquet_store import read_event_1m_with_live_cache
from quant_engine.storage.event_sqlite_store import EventSQLiteStore
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.registry import default_strategy_registry

PROJECT_ROOT = Path(__file__).resolve().parents[3]
WEB_DIST_DIR = PROJECT_ROOT / "dashboard_web" / "dist"
ZERO = Decimal("0")
EVENT_STRATEGY_IDS = frozenset({"ec_v1"})

PA_STRATEGY_META: dict[str, dict[str, Any]] = {
    "pa_v1_mvp": {
        "label": "pa_v1_mvp (5m+1h MVP 基准)",
        "single_tf": False,
        "default_exec_tf": "5m",
        "default_ctx_tf": "1h",
        "default_evo_tfs": ["5m+1h", "15m+1h"],
        "has_strategy_level": False,
        "summary": "多周期 1H KeyZones + 4 态 MarketRegime，包含 3 个基础 Scenario（BREAKOUT_AIL / TREND_PULLBACK / RANGE_SWEEP）。",
    },
    "pa_v2": {
        "label": "pa_v2 (15m+1h 多周期结构)",
        "single_tf": False,
        "default_exec_tf": "15m",
        "default_ctx_tf": "1h",
        "default_evo_tfs": ["5m+1h", "15m+1h", "15m+4h"],
        "has_strategy_level": False,
        "summary": "5 层多周期结构化 PA（HTF BOS/CHoCH + PDH/PDL 关键区 + L3 信号K评分），包含 4 个 Setup（H2_L2 / BO_RETEST / FAILED_BO / MTR）。",
    },
    "pa_v2.1": {
        "label": "pa_v2.1 (Al Brooks 纯单周期 · 多周期多单并发主力)",
        "single_tf": True,
        "default_exec_tf": "",
        "default_ctx_tf": None,
        "default_evo_tfs": ["15m", "1h", "4h", "1d"],
        "has_strategy_level": True,
        "summary": "纯单周期轨道锁定（零 HTF 噪音），支持分品种多周期并行与单品种无限多单并发（由分数凯利 + 组合/相关性上限兜底），包含 L0~L6 七层流水线、12 个 Brooks Setup 与利润棘轮主动持仓顾问。",
    },
}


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
    event_db_paths: dict[EnvMode, Path | str] | None = None,
    event_live_controller: EventLiveDaemonController | None = None,
    network_checker: Callable[..., Any] | None = None,
    preflight_checker: Callable[..., Any] | None = None,
    access_token: str | None = None,
    web_dist_dir: Path | str | None = None,
) -> FastAPI:
    """Create the FastAPI Quant Engine Studio app with backward-compatible read APIs."""
    cfg = app_config or AppConfig()

    if isinstance(db_paths, (Path, str)):
        backtest_db_path = Path(db_paths)
        stores: dict[EnvMode, SQLiteStore] = {EnvMode.BACKTEST: SQLiteStore(backtest_db_path)}
    else:
        stores = {mode: SQLiteStore(path) for mode, path in db_paths.items()}
        backtest_db_path = Path(db_paths.get(EnvMode.BACKTEST, cfg.storage.backtest_db_path))

    # Dedicated physically isolated Event Contract SQLite stores:
    # - BACKTEST: session-isolated by run_id
    # - DEMO & MAINNET: continuous monotonic timeline (no session split)
    ev_paths = event_db_paths if event_db_paths is not None else cfg.storage.all_event_db_paths()
    event_stores: dict[EnvMode, EventSQLiteStore] = {
        mode: EventSQLiteStore(path, env_mode=mode) for mode, path in ev_paths.items()
    }
    event_backtest_db_path = Path(ev_paths.get(EnvMode.BACKTEST, cfg.storage.event_backtest_db_path))

    mgr = task_manager or WorkbenchTaskManager(app_config=cfg, backtest_db_path=backtest_db_path)
    daemon = live_controller or LiveDaemonController(
        project_root=PROJECT_ROOT,
        config_path=config_path or "config/settings.example.yaml",
    )
    event_daemon = event_live_controller or EventLiveDaemonController(
        project_root=PROJECT_ROOT,
        config_path=config_path or "config/settings.example.yaml",
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            daemon.shutdown()
            event_daemon.shutdown()
            for st in stores.values():
                st.close()
            for est in event_stores.values():
                est.close()

    app = FastAPI(title="Quant Engine Studio", version="0.3.0", lifespan=lifespan)
    app.state.stores = stores
    app.state.event_stores = event_stores
    app.state.config = cfg
    app.state.task_manager = mgr
    app.state.live_controller = daemon
    app.state.event_live_controller = event_daemon

    # 访问令牌守卫(绑定非回环地址时由 run_dashboard.py 强制要求)
    install_token_guard(app, access_token if access_token is not None else os.environ.get("QE_DASHBOARD_TOKEN"))

    # React SPA 构建产物(dashboard_web/dist)；未构建时返回清晰提示
    dist_dir = Path(web_dist_dir) if web_dist_dir is not None else WEB_DIST_DIR
    has_spa = (dist_dir / "index.html").exists()

    @app.get("/")
    def index() -> Any:
        if has_spa:
            return FileResponse(dist_dir / "index.html", headers={"Cache-Control": "no-cache"})
        return HTMLResponse(
            "<h2>Quant Engine Studio 前端尚未构建</h2>"
            "<p>请在项目根目录运行：<code>python scripts/build_dashboard.py</code>，然后刷新页面。</p>",
            status_code=503,
        )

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
        # Exclude event-contract engines (ec_v1) from the perpetual-contract (PA) workbench
        pa_strategies = [
            s for s in default_strategy_registry.list_strategies() if s not in EVENT_STRATEGY_IDS
        ]
        strategy_risks = {
            sid: cfg.resolve_risk_config(None, strategy_id=sid).to_summary_dict()
            for sid in pa_strategies
        }
        pa_symbols = [s.symbol for s in cfg.symbols]
        pa_exec_tfs_by_symbol = {
            sym: [tf.value for tf in cfg.strategy.resolve_exec_tfs("pa_v2.1", sym, None)]
            for sym in pa_symbols
        }
        # Representative champion snapshot (4h core layer + 1h tactical layer overrides)
        rep_sym = pa_symbols[0] if pa_symbols else "BTCUSDT"
        rep_inst = cfg.instrument_map().get(rep_sym)
        champ_params = cfg.strategy.resolve_params(
            strategy_id="pa_v2.1",
            symbol=rep_sym,
            asset_class=rep_inst.asset_class if rep_inst else None,
            strategy_level=None,
            exec_tf=Timeframe.H4,
        )
        champ_1h_params = cfg.strategy.resolve_params(
            strategy_id="pa_v2.1",
            symbol=rep_sym,
            asset_class=rep_inst.asset_class if rep_inst else None,
            strategy_level=None,
            exec_tf=Timeframe.H1,
        )
        setup_flags = [
            "enable_h2_l2_ema",
            "enable_h1_l1_tight",
            "enable_first_ema_gap",
            "enable_breakout_pullback",
            "enable_failed_breakout",
            "enable_tr_fade",
            "enable_wedge_reversal",
            "enable_double_top_bottom",
            "enable_mtr",
            "enable_bo_follow_through",
            "enable_tr_breakout",
            "enable_compression_breakout",
        ]
        enabled_setups = [k.replace("enable_", "").upper() for k in setup_flags if champ_params.get(k)]
        # Look up latest ACTIVE & ARCHIVED param_versions for pa_v2.1 in backtest store
        active_pv_meta: dict[str, Any] | None = None
        archived_count = 0
        bt_store = stores.get(EnvMode.BACKTEST)
        if bt_store is not None:
            try:
                pvs = bt_store.list_param_versions(strategy_id="pa_v2.1")
                archived_count = sum(1 for pv in pvs if pv.status == "ARCHIVED")
                active_pv = next((pv for pv in pvs if pv.status == "ACTIVE"), None)
                if active_pv is not None:
                    active_pv_meta = {
                        "version_id": active_pv.version_id,
                        "created_at": active_pv.created_at,
                        "source_experiment_id": active_pv.source_experiment_id,
                        "notes": active_pv.notes,
                    }
            except Exception:
                active_pv_meta = None

        # Compute minimum 5m warmup bars across all configured symbol timeframes & tf_params (with 15% settle buffer)
        tf_min_map = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
        max_needed_5m = 3000
        inst_map_local = cfg.instrument_map()
        for sym, tfs in pa_exec_tfs_by_symbol.items():
            inst_obj = inst_map_local.get(sym)
            for tf_s in tfs:
                tf_min = tf_min_map.get(tf_s, 60)
                tf_p = cfg.strategy.resolve_params(
                    strategy_id="pa_v2.1",
                    symbol=sym,
                    asset_class=inst_obj.asset_class if inst_obj else None,
                    strategy_level=None,
                    exec_tf=Timeframe(tf_s),
                )
                ema_p = max(int(tf_p.get("ema_period") or 20), int(tf_p.get("slow_ema_period") or 20), 20)
                needed = int(ema_p * max(1, tf_min // 5) * 1.15)
                if needed > max_needed_5m:
                    max_needed_5m = needed
        rec_warmup_bars = min(50000, max_needed_5m)

        pa_champion = {
            "strategy_id": "pa_v2.1",
            "label": "V3 分层多周期均线栈对齐冠军 (20261227_V3)",
            "symbols": pa_symbols,
            "exec_tfs_by_symbol": pa_exec_tfs_by_symbol,
            "risk": strategy_risks.get("pa_v2.1", cfg.risk.to_summary_dict()),
            "enabled_setups": enabled_setups,
            "enabled_setup_count": len(enabled_setups),
            "total_setup_count": len(setup_flags),
            "params": champ_params,
            "tf_1h_params": champ_1h_params,
            "recommended_warmup_bars": rec_warmup_bars,
            "active_version": active_pv_meta,
            "archived_version_count": archived_count,
        }
        return {
            "app_name": "Quant Engine Studio",
            "default_strategy": cfg.strategy.default_strategy_id,
            "single_tf_strategies": ["pa_v2.1"],
            "strategy_exec_tfs": {k: v.value for k, v in cfg.strategy.strategy_exec_tfs.items()},
            "strategy_exec_tfs_multi": {
                k: [tf.value for tf in v] for k, v in cfg.strategy.strategy_exec_tfs_multi.items()
            },
            "strategies": pa_strategies,
            "pa_strategy_meta": {k: PA_STRATEGY_META[k] for k in pa_strategies if k in PA_STRATEGY_META},
            "strategy_risks": strategy_risks,
            "pa_champion": pa_champion,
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
            "exec_timeframes": ["5m", "15m", "30m", "1h", "4h", "1d"],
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

    @app.post("/api/network/check")
    def run_full_network_check() -> dict[str, Any]:
        """Run unified PA + EC network, proxy, exit IP, WS, and auth diagnostics."""
        checker = network_checker or run_network_diagnostics
        report = checker(cfg)
        return report.to_dict() if hasattr(report, "to_dict") else report

    @app.get("/api/live/status")
    def get_live_status() -> dict[str, Any]:
        return daemon.status()

    @app.post("/api/live/start")
    def start_live_daemon(req: LiveDaemonStartRequest) -> Any:
        if not req.skip_preflight:
            target = "pa_dry_run" if req.dry_run else ("pa_demo" if cfg.binance.use_demo else "pa_mainnet")
            checker = preflight_checker or run_preflight_check
            ok, report, blockers = checker(cfg, target)
            if not ok:
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": {
                            "code": "PREFLIGHT_FAILED",
                            "target": target,
                            "message": format_preflight_failure_text(target, report, blockers),
                            "preflight": report.to_dict(),
                            "blockers": [b.to_dict() for b in blockers],
                        }
                    },
                )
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

    # ------------------------------------------------------------------
    # Event Contract (ec_v1) dedicated workbench & audit APIs
    # ------------------------------------------------------------------
    def _build_event_detail_response(
        ev_store: EventSQLiteStore,
        run_meta: dict[str, Any],
        run_id_filter: str | None,
        symbol: str | None,
        horizon: str | None,
    ) -> dict[str, Any]:
        all_trades = ev_store.list_trades(run_id=run_id_filter)
        available_symbols = sorted({t.symbol for t in all_trades})
        if not available_symbols and run_meta.get("symbols"):
            available_symbols = list(run_meta["symbols"])

        trades = [
            t
            for t in all_trades
            if (not symbol or t.symbol == symbol)
            and (
                not horizon
                or (t.regime_tag if t.regime_tag in {"5m", "15m"} else f"{max(1, (t.window_end_ts - t.window_start_ts) // 60_000)}m") == horizon
            )
        ]
        signals = ev_store.list_signals(run_id=run_id_filter, symbol=symbol or None, limit=500)

        # Compute summary & equity curve on the filtered trade stream
        total_trades = len(trades)
        wins = sum(1 for t in trades if t.net_pnl_usdt > ZERO)
        losses = sum(1 for t in trades if t.net_pnl_usdt < ZERO)
        ties = total_trades - wins - losses
        net_pnl = sum((t.net_pnl_usdt for t in trades), ZERO)
        total_fees = sum((t.entry_fee_usdt + t.exit_fee_usdt for t in trades), ZERO)
        win_rate_pct = round((wins / total_trades * 100.0) if total_trades else 0.0, 2)
        bare_ev_pct = round(
            (sum(float(t.roi_on_stake) for t in trades) / total_trades * 100.0) if total_trades else 0.0,
            2,
        )

        # Brier score & peak-to-trough max drawdown from equity_after
        brier_sum = 0.0
        peak_eq = 0.0
        max_dd_pct = 0.0
        equity_curve: list[dict[str, Any]] = []
        by_horizon: dict[str, dict[str, Any]] = {}
        by_symbol: dict[str, dict[str, Any]] = {}

        for t in trades:
            y = 1.0 if t.net_pnl_usdt > ZERO else (0.5 if t.net_pnl_usdt == ZERO else 0.0)
            p = float(t.model_prob_win)
            brier_sum += (p - y) ** 2
            eq = float(t.equity_after)
            if eq > peak_eq:
                peak_eq = eq
            if peak_eq > 0:
                dd = (peak_eq - eq) / peak_eq * 100.0
                if dd > max_dd_pct:
                    max_dd_pct = dd
            equity_curve.append({"time": t.exit_ts // 1000, "value": round(eq, 2)})

            htag = t.regime_tag if t.regime_tag in {"5m", "15m"} else f"{max(1, (t.window_end_ts - t.window_start_ts) // 60_000)}m"
            hb = by_horizon.setdefault(htag, {"trades": 0, "wins": 0, "roi_sum": 0.0, "net_pnl": 0.0})
            hb["trades"] += 1
            if t.net_pnl_usdt > ZERO:
                hb["wins"] += 1
            hb["roi_sum"] += float(t.roi_on_stake)
            hb["net_pnl"] += float(t.net_pnl_usdt)

            sb = by_symbol.setdefault(t.symbol, {"trades": 0, "wins": 0, "roi_sum": 0.0, "net_pnl": 0.0})
            sb["trades"] += 1
            if t.net_pnl_usdt > ZERO:
                sb["wins"] += 1
            sb["roi_sum"] += float(t.roi_on_stake)
            sb["net_pnl"] += float(t.net_pnl_usdt)

        # Deduplicate timestamps for Lightweight Charts ascending time series
        eq_by_sec: dict[int, float] = {}
        for pt in equity_curve:
            eq_by_sec[pt["time"]] = pt["value"]
        clean_curve = [{"time": ts, "value": eq_by_sec[ts]} for ts in sorted(eq_by_sec)]

        base_summary = dict(run_meta.get("summary") or {})
        computed_summary = {
            "total_trades": total_trades,
            "wins": wins,
            "losses": losses,
            "ties": ties,
            "win_rate_pct": win_rate_pct,
            "bare_ev_pct": bare_ev_pct,
            "net_pnl_usdt": round(float(net_pnl), 2),
            "total_fees_usdt": round(float(total_fees), 2),
            "ending_equity": round(float(trades[-1].equity_after), 2) if trades else base_summary.get("ending_equity", 0.0),
            "initial_equity": base_summary.get("initial_equity", 1000.0),
            "total_return_pct": base_summary.get("total_return_pct", 0.0),
            "return_30d_equiv_pct": base_summary.get("return_30d_equiv_pct", 0.0),
            "max_drawdown_pct": round(max_dd_pct, 2) if trades else base_summary.get("max_drawdown_pct", 0.0),
            "mc95_max_drawdown_pct": base_summary.get("mc95_max_drawdown_pct", 0.0),
            "brier_score": round(brier_sum / total_trades, 5) if total_trades else base_summary.get("brier_score", 0.0),
            "ece_calibration": base_summary.get("ece_calibration", 0.0),
            "by_horizon": [
                {
                    "horizon": h,
                    "trades": b["trades"],
                    "win_rate_pct": round(b["wins"] / max(b["trades"], 1) * 100.0, 2),
                    "bare_ev_pct": round((b["roi_sum"] / max(b["trades"], 1)) * 100.0, 2),
                    "net_pnl_usdt": round(b["net_pnl"], 2),
                }
                for h, b in sorted(by_horizon.items())
            ],
            "by_symbol": [
                {
                    "symbol": s,
                    "trades": b["trades"],
                    "win_rate_pct": round(b["wins"] / max(b["trades"], 1) * 100.0, 2),
                    "bare_ev_pct": round((b["roi_sum"] / max(b["trades"], 1)) * 100.0, 2),
                    "net_pnl_usdt": round(b["net_pnl"], 2),
                }
                for s, b in sorted(by_symbol.items())
            ],
        }
        computed_summary["redlines"] = evaluate_event_redlines(computed_summary)

        return {
            "run": run_meta,
            "is_continuous": ev_store.is_continuous,
            "available_symbols": available_symbols,
            "summary": computed_summary,
            "equity_curve": clean_curve,
            "trades": [
                {
                    "trade_id": t.trade_id,
                    "symbol": t.symbol,
                    "horizon_tag": t.regime_tag if t.regime_tag in {"5m", "15m"} else f"{max(1, (t.window_end_ts - t.window_start_ts) // 60_000)}m",
                    "window_start_ts": t.window_start_ts,
                    "window_end_ts": t.window_end_ts,
                    "entry_ts": t.entry_ts,
                    "exit_ts": t.exit_ts,
                    "outcome": t.outcome.value,
                    "execution_mode": t.execution_mode.value,
                    "settlement_track": t.settlement_track.value,
                    "is_maker_entry": t.is_maker_entry,
                    "entry_price": str(t.entry_price),
                    "exit_price": str(t.exit_price),
                    "shares": str(t.shares),
                    "stake_usdt": str(t.stake_usdt),
                    "fee_usdt": str(t.entry_fee_usdt + t.exit_fee_usdt),
                    "net_pnl_usdt": str(t.net_pnl_usdt),
                    "roi_on_stake": round(float(t.roi_on_stake) * 100.0, 2),
                    "model_prob_win": round(float(t.model_prob_win) * 100.0, 2),
                    "net_ev_predicted": round(float(t.net_ev_predicted) * 100.0, 2),
                    "close_reason": t.close_reason.value,
                    "equity_after": str(t.equity_after),
                    "metadata": t.metadata,
                }
                for t in trades
            ],
            "signals": [
                {
                    "signal_id": s.signal_id,
                    "symbol": s.symbol,
                    "horizon_tag": s.horizon_tag,
                    "window_start_ts": s.window_start_ts,
                    "ts_event": s.ts_event,
                    "outcome": s.outcome,
                    "model_prob_win": round(float(s.model_prob_win) * 100.0, 2),
                    "market_implied_prob": round(float(s.market_implied_prob) * 100.0, 2),
                    "net_ev_per_share": round(float(s.net_ev_per_share) * 100.0, 2),
                    "decision": s.decision,
                    "reject_reason": s.reject_reason,
                    "top_factors": s.top_factors,
                    "rationale_summary": s.rationale_summary,
                }
                for s in signals
            ],
        }

    @app.get("/api/event/meta")
    def get_event_meta() -> dict[str, Any]:
        proxy_mode, effective_proxy = cfg.proxy.effective_proxy_info()
        gate_key = cfg.gate.api_key
        gate_sec = cfg.gate.api_secret
        return {
            "strategy_id": "ec_v1",
            "symbols": list(EVENT_DEFAULT_SYMBOLS),
            "champion_preset": EVENT_CHAMPION_META,
            "parquet_cache": get_event_parquet_summary(cfg.storage.parquet_dir),
            "db_paths": {m.value: str(p) for m, p in ev_paths.items()},
            "environment": {
                "proxy_enabled": cfg.proxy.enabled,
                "proxy_mode": proxy_mode,
                "effective_proxy": effective_proxy,
                "gate_use_testnet": cfg.gate.use_testnet,
                "gate_endpoint": cfg.gate.effective_base_url,
                "gate_api_key_status": _mask_secret(gate_key),
                "gate_api_secret_status": _mask_secret(gate_sec),
                "gate_live_ready": bool(gate_key.strip() and gate_sec.strip()),
                "feishu_status": _mask_secret(cfg.notifier.feishu_webhook_url),
                "telegram_status": (
                    "已配置"
                    if (cfg.notifier.telegram_bot_token and cfg.notifier.telegram_chat_id)
                    else "未配置"
                ),
            },
        }

    @app.get("/api/event/runs")
    def list_event_backtest_runs() -> list[dict[str, Any]]:
        """List session-isolated BACKTEST runs from event_backtest.db."""
        bt_store = event_stores.get(EnvMode.BACKTEST)
        if bt_store is None:
            return []
        out: list[dict[str, Any]] = []
        for r in bt_store.list_runs(limit=100):
            summary = json.loads(r.summary_json or "{}")
            out.append(
                {
                    "run_id": r.run_id,
                    "env_mode": r.env_mode.value,
                    "name": r.name,
                    "horizon_mode": r.horizon_mode,
                    "symbols": list(r.symbols),
                    "settlement_track": r.settlement_track,
                    "execution_mode": r.execution_mode,
                    "sizing_mode": r.sizing_mode,
                    "started_at": r.started_at,
                    "finished_at": r.finished_at,
                    "created_at": r.created_at,
                    "trade_count": summary.get("total_trades", bt_store.count_trades(r.run_id)),
                    "return_30d_equiv_pct": summary.get("return_30d_equiv_pct", 0.0),
                    "win_rate_pct": summary.get("win_rate_pct", 0.0),
                    "bare_ev_pct": summary.get("bare_ev_pct", 0.0),
                    "max_drawdown_pct": summary.get("max_drawdown_pct", 0.0),
                }
            )
        return out

    @app.get("/api/event/runs/{run_id}/detail")
    def get_event_run_detail(
        run_id: str,
        symbol: str | None = Query(default=None),
        horizon: str | None = Query(default=None),
    ) -> dict[str, Any]:
        bt_store = event_stores.get(EnvMode.BACKTEST)
        if bt_store is None:
            raise HTTPException(status_code=404, detail="Event backtest store not configured")
        run = bt_store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Event run not found: {run_id}")
        run_meta = {
            "run_id": run.run_id,
            "env_mode": run.env_mode.value,
            "name": run.name,
            "horizon_mode": run.horizon_mode,
            "symbols": list(run.symbols),
            "settlement_track": run.settlement_track,
            "execution_mode": run.execution_mode,
            "sizing_mode": run.sizing_mode,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "params": json.loads(run.params_json or "{}"),
            "summary": json.loads(run.summary_json or "{}"),
        }
        return _build_event_detail_response(bt_store, run_meta, run_id, symbol, horizon)

    @app.get("/api/event/env/{env_mode}/detail")
    def get_event_env_continuous_detail(
        env_mode: str,
        symbol: str | None = Query(default=None),
        horizon: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """Return continuous monotonic timeline for Event DEMO or MAINNET (no session isolation)."""
        try:
            mode = EnvMode(env_mode.upper())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid env_mode: {env_mode}") from exc
        if mode is EnvMode.BACKTEST:
            raise HTTPException(status_code=400, detail="Use /api/event/runs/{run_id}/detail for BACKTEST")
        ev_store = event_stores.get(mode)
        if ev_store is None:
            raise HTTPException(status_code=404, detail=f"Event store not configured for {mode.value}")
        runs = ev_store.list_runs(limit=20)
        latest = runs[0] if runs else None
        run_meta = {
            "run_id": f"event_{mode.value.lower()}_continuous",
            "env_mode": mode.value,
            "name": "事件合约 Shadow 连续实录" if mode is EnvMode.DEMO else "事件合约 Gate 实盘连续实录",
            "horizon_mode": latest.horizon_mode if latest else "dual_5m_15m",
            "symbols": list(latest.symbols) if latest else list(EVENT_DEFAULT_SYMBOLS),
            "settlement_track": latest.settlement_track if latest else "SPOT_INDEX",
            "execution_mode": latest.execution_mode if latest else "anchor_5050_hold",
            "sizing_mode": latest.sizing_mode if latest else "fixed_pct",
            "started_at": runs[-1].started_at if runs else 0,
            "finished_at": latest.finished_at if latest else None,
            "params": json.loads(latest.params_json or "{}") if latest else {},
            "summary": {},
        }
        return _build_event_detail_response(ev_store, run_meta, None, symbol, horizon)

    @app.get("/api/event/bars")
    def get_event_window_bars(
        symbol: str = Query(...),
        start_ts: int = Query(...),
        end_ts: int = Query(...),
    ) -> dict[str, Any]:
        """Return 1m spot bars around an event window (merging main archive and `.live_cache/`)."""
        data = read_event_1m_with_live_cache(
            Path(cfg.storage.parquet_dir) / "event_1m",
            symbol.upper(),
            "spot",
            start_ts=start_ts,
            end_ts=end_ts,
        )
        if not data or len(data.get("ts_open", [])) == 0:
            return {"symbol": symbol.upper(), "bars": []}
        ts_arr = data["ts_open"]
        bars = [
            {
                "time": int(ts_arr[i]) // 1000,
                "open": float(data["open"][i]),
                "high": float(data["high"][i]),
                "low": float(data["low"][i]),
                "close": float(data["close"][i]),
                "volume": float(data["volume"][i]),
            }
            for i in range(len(ts_arr))
        ]
        return {"symbol": symbol.upper(), "bars": bars}

    @app.post("/api/event/jobs/backtest", response_model=JobSnapshot)
    def submit_event_backtest(req: EventBacktestJobRequest) -> JobSnapshot:
        try:
            return submit_event_backtest_job(mgr, cfg, event_backtest_db_path, req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/event/jobs/data-sync", response_model=JobSnapshot)
    def submit_event_data_sync(req: EventDataSyncRequest) -> JobSnapshot:
        try:
            return submit_event_data_sync_job(mgr, cfg, req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/event/jobs/evolution", response_model=JobSnapshot)
    def submit_event_evolution(req: EventEvolutionJobRequest) -> JobSnapshot:
        try:
            return submit_event_evolution_job(mgr, PROJECT_ROOT, event_backtest_db_path, req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/event/jobs/connectivity", response_model=JobSnapshot)
    def submit_event_connectivity() -> JobSnapshot:
        return submit_event_connectivity_job(mgr, cfg)

    @app.get("/api/event/experiments")
    def list_event_experiments() -> list[dict[str, Any]]:
        bt_store = event_stores.get(EnvMode.BACKTEST)
        if bt_store is None:
            return []
        return [
            {
                "experiment_id": e.experiment_id,
                "horizon_mode": e.horizon_mode,
                "settlement_track": e.settlement_track,
                "created_at": e.created_at,
                "params": json.loads(e.params_json or "{}"),
                "dev_metrics": json.loads(e.dev_metrics_json or "{}"),
                "holdout_metrics": json.loads(e.holdout_metrics_json or "{}"),
                "gate_passed": e.gate_passed,
                "gate_report": json.loads(e.gate_report_json or "{}"),
                "status": e.status,
            }
            for e in bt_store.list_experiments()
        ]

    @app.get("/api/event/param-versions")
    def list_event_param_versions(
        status: str | None = Query(default=None),
        strategy_id: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        bt_store = event_stores.get(EnvMode.BACKTEST)
        if bt_store is None:
            return []
        return [
            {
                "version_id": pv.version_id,
                "strategy_id": pv.strategy_id,
                "horizon_mode": pv.horizon_mode,
                "created_at": pv.created_at,
                "saved_at_iso": pv.saved_at_iso,
                "params": json.loads(pv.params_json or "{}"),
                "source_experiment_id": pv.source_experiment_id,
                "status": pv.status,
                "notes": pv.notes,
            }
            for pv in bt_store.list_param_versions(status=status, strategy_id=strategy_id)
        ]

    @app.post("/api/event/param-versions/{version_id}/status")
    def update_event_param_version_status(
        version_id: str,
        req: ParamVersionStatusRequest,
    ) -> dict[str, Any]:
        bt_store = event_stores.get(EnvMode.BACKTEST)
        if bt_store is not None and bt_store.update_param_version_status(
            version_id=version_id, status=req.status, notes=req.notes
        ):
            return {"version_id": version_id, "status": req.status, "notes": req.notes}
        raise HTTPException(status_code=404, detail=f"EventParamVersion not found: {version_id}")

    @app.get("/api/event/live/status")
    def get_event_live_status() -> dict[str, Any]:
        return event_daemon.status()

    @app.post("/api/event/live/start")
    def start_event_live_daemon(req: EventLiveDaemonStartRequest) -> Any:
        if not req.skip_preflight:
            mode = req.mode or "shadow"
            target = "ec_shadow" if mode == "shadow" else ("ec_testnet" if mode == "testnet" else "ec_mainnet")
            checker = preflight_checker or run_preflight_check
            ok, report, blockers = checker(cfg, target)
            if not ok:
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": {
                            "code": "PREFLIGHT_FAILED",
                            "target": target,
                            "message": format_preflight_failure_text(target, report, blockers),
                            "preflight": report.to_dict(),
                            "blockers": [b.to_dict() for b in blockers],
                        }
                    },
                )
        try:
            return event_daemon.start(req)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/event/live/stop")
    def stop_event_live_daemon() -> dict[str, Any]:
        return event_daemon.stop()

    @app.get("/api/event/live/logs/stream")
    async def stream_event_live_logs() -> StreamingResponse:
        return StreamingResponse(
            event_daemon.subscribe_logs(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # SPA 深链接回退：必须在所有 /api 路由之后注册，避免遮蔽接口
    if has_spa:
        dist_root = dist_dir.resolve()

        @app.get("/{spa_path:path}", include_in_schema=False)
        def spa_fallback(spa_path: str) -> Any:
            if spa_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            candidate = (dist_root / spa_path).resolve()
            # 防目录穿越：仅允许 dist 内的真实文件(manifest/sw/图标/hash 资源)
            if candidate.is_file() and dist_root in candidate.parents:
                headers = {"Cache-Control": "no-cache"} if candidate.name in {"sw.js", "index.html"} else {}
                return FileResponse(candidate, headers=headers)
            return FileResponse(dist_root / "index.html", headers={"Cache-Control": "no-cache"})

    return app
