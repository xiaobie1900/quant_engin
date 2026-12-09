"""FastAPI backend serving isolated backtest, demo, and live runs for visual chart review."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.storage.sqlite_store import SQLiteStore

STATIC_DIR = Path(__file__).parent / "static"
ZERO = Decimal("0")


def create_app(db_paths: dict[EnvMode, Path | str] | Path | str) -> FastAPI:
    """Create the FastAPI review dashboard bound to isolated per-environment SQLite stores."""
    app = FastAPI(title="Quant Engine 复盘看板", version="0.1.0")
    if isinstance(db_paths, (Path, str)):
        stores: dict[EnvMode, SQLiteStore] = {EnvMode.BACKTEST: SQLiteStore(db_paths)}
    else:
        # Open one independent SQLiteStore per environment (backtest.db / demo.db / mainnet.db)
        stores = {mode: SQLiteStore(path) for mode, path in db_paths.items()}
    app.state.stores = stores

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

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

                payload.append(
                    {
                        "run_id": r.run_id,
                        "env_mode": r.env_mode.value,
                        "name": r.name,
                        "symbol": r.symbol,
                        "symbols": symbols,
                        "started_at": r.started_at,
                        "finished_at": r.finished_at,
                        "params": json.loads(r.params_json or "{}"),
                        "summary": json.loads(r.summary_json or "{}"),
                        "trade_count": trade_count,
                        "signal_count": signal_count,
                        "order_count": order_count,
                        "net_pnl": f"{net_pnl:.2f}",
                        "win_rate": round(win_rate, 1),
                    }
                )
        payload.sort(key=lambda item: item["started_at"], reverse=True)
        return payload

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

        available_symbols = store.list_run_symbols(run_id)
        signals_all = store.list_signals(run_id)
        orders_all = store.list_orders(run_id)
        if not available_symbols:
            sym_set = {s.symbol for s in signals_all} | {o.symbol for o in orders_all}
            available_symbols = sorted(sym_set)

        selected_symbol = symbol or (available_symbols[0] if available_symbols else run.symbol)
        tf = Timeframe(timeframe)

        bars = store.list_bars(run_id, selected_symbol, tf) if selected_symbol else []
        # Deduplicate & convert to UNIX seconds required by lightweight-charts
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

        trades = store.list_trades(run_id=run_id, symbol=selected_symbol or None)
        signals = store.list_signals(run_id=run_id, symbol=selected_symbol or None)
        orders = store.list_orders(run_id=run_id, symbol=selected_symbol or None)
        fills = store.list_fills(run_id=run_id, symbol=selected_symbol or None)
        snapshots = store.list_context_snapshots(run_id=run_id, symbol=selected_symbol or None)

        return {
            "run": {
                "run_id": run.run_id,
                "env_mode": run.env_mode.value,
                "name": run.name,
                "symbol": run.symbol,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "params": json.loads(run.params_json or "{}"),
                "summary": json.loads(run.summary_json or "{}"),
            },
            "available_symbols": available_symbols,
            "symbol": selected_symbol,
            "timeframe": tf.value,
            "bars": chart_bars,
            "trades": [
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
                for t in trades
            ],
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

    return app
