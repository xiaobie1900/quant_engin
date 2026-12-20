"""SQLite runtime store with run_id & env_mode isolation across backtest, demo, and live."""

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from quant_engine.domain.enums import (
    CloseReason,
    EnvMode,
    OrderPurpose,
    OrderStatus,
    OrderType,
    RiskDecision,
    Side,
    SignalSource,
    Timeframe,
    MarketRegime,
)
from quant_engine.domain.models import (
    Bar,
    ContextSnapshot,
    ExperimentRecord,
    FillEvent,
    OrderSpec,
    ParamVersionRecord,
    RunRecord,
    SignalRecord,
    TradeRecord,
)


class SQLiteStore:
    """Manages isolated SQLite persistence keyed by run_id and env_mode."""

    DATA_TABLES = (
        "bars_snapshot",
        "context_snapshots",
        "signals",
        "orders",
        "fills",
        "trades",
    )

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        # Allow multi-threaded FastAPI read endpoints to share/open connections cleanly
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _table_has_column(self, table: str, column: str) -> bool:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any(r["name"] == column for r in rows)

    def _table_exists(self, table: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        return row is not None

    def _create_tables(self) -> None:
        self._conn.executescript(
            """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                env_mode TEXT NOT NULL,
                name TEXT NOT NULL,
                symbol TEXT NOT NULL DEFAULT '',
                started_at INTEGER NOT NULL,
                finished_at INTEGER,
                params_json TEXT NOT NULL DEFAULT '{}',
                summary_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER
            );

            CREATE TABLE IF NOT EXISTS bars_snapshot (
                run_id TEXT NOT NULL DEFAULT 'default',
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                ts_open INTEGER NOT NULL,
                ts_close INTEGER NOT NULL,
                open TEXT NOT NULL,
                high TEXT NOT NULL,
                low TEXT NOT NULL,
                close TEXT NOT NULL,
                volume TEXT NOT NULL,
                is_closed INTEGER NOT NULL,
                PRIMARY KEY (run_id, symbol, timeframe, ts_open)
            );

            CREATE TABLE IF NOT EXISTS context_snapshots (
                run_id TEXT NOT NULL DEFAULT 'default',
                snapshot_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                ts_event INTEGER NOT NULL,
                regime TEXT NOT NULL,
                htf_zones_json TEXT NOT NULL,
                indicators_json TEXT NOT NULL,
                PRIMARY KEY (run_id, snapshot_id)
            );

            CREATE TABLE IF NOT EXISTS signals (
                run_id TEXT NOT NULL DEFAULT 'default',
                signal_id TEXT NOT NULL,
                ts_event INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                scenario_tag TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                risk_decision TEXT NOT NULL,
                reject_reason TEXT NOT NULL,
                strategy_id TEXT NOT NULL DEFAULT 'pa_v1_mvp',
                strategy_version TEXT NOT NULL DEFAULT '1.0',
                timeframe_pair TEXT NOT NULL DEFAULT '5m+1h',
                signal_rationale_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (run_id, signal_id)
            );

            CREATE TABLE IF NOT EXISTS orders (
                run_id TEXT NOT NULL DEFAULT 'default',
                client_order_id TEXT NOT NULL,
                position_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                purpose TEXT NOT NULL,
                order_type TEXT NOT NULL,
                quantity TEXT NOT NULL,
                price TEXT,
                stop_price TEXT,
                reduce_only INTEGER NOT NULL,
                ts_event INTEGER NOT NULL,
                reason_code TEXT NOT NULL DEFAULT '',
                reason_detail TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (run_id, client_order_id)
            );

            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL DEFAULT 'default',
                client_order_id TEXT NOT NULL,
                exchange_order_id TEXT NOT NULL,
                position_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                purpose TEXT NOT NULL,
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                expected_price TEXT,
                fill_price TEXT NOT NULL,
                slippage_bps TEXT NOT NULL,
                quantity TEXT NOT NULL,
                fee TEXT NOT NULL,
                fee_asset TEXT NOT NULL,
                status TEXT NOT NULL,
                ts_event INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trades (
                run_id TEXT NOT NULL DEFAULT 'default',
                position_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                open_scenario TEXT NOT NULL,
                open_ts INTEGER NOT NULL,
                close_ts INTEGER NOT NULL,
                close_reason TEXT NOT NULL,
                gross_pnl TEXT NOT NULL,
                total_fee TEXT NOT NULL,
                net_pnl TEXT NOT NULL,
                realized_r TEXT NOT NULL,
                mfe_r TEXT NOT NULL,
                mae_r TEXT NOT NULL,
                strategy_id TEXT NOT NULL DEFAULT 'pa_v1_mvp',
                strategy_version TEXT NOT NULL DEFAULT '1.0',
                timeframe_pair TEXT NOT NULL DEFAULT '5m+1h',
                entry_rationale_json TEXT NOT NULL DEFAULT '{}',
                exit_rationale_json TEXT NOT NULL DEFAULT '{}',
                fee_r_cost TEXT NOT NULL DEFAULT '0',
                PRIMARY KEY (run_id, position_id)
            );

            CREATE TABLE IF NOT EXISTS experiments (
                experiment_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                timeframe_pair TEXT NOT NULL,
                slice_mode TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                params_json TEXT NOT NULL,
                is_metrics_json TEXT NOT NULL DEFAULT '{}',
                oos_metrics_json TEXT NOT NULL DEFAULT '{}',
                gate_passed INTEGER NOT NULL DEFAULT 0,
                gate_report_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'CANDIDATE'
            );

            CREATE TABLE IF NOT EXISTS param_versions (
                version_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                timeframe_pair TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                params_json TEXT NOT NULL,
                source_experiment_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'SHADOW',
                notes TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_ctx_run_sym_ts ON context_snapshots(run_id, symbol, ts_event);
            CREATE INDEX IF NOT EXISTS idx_sig_run_sym_ts ON signals(run_id, symbol, ts_event);
            CREATE INDEX IF NOT EXISTS idx_ord_run_sym_ts ON orders(run_id, symbol, ts_event);
            CREATE INDEX IF NOT EXISTS idx_fills_run_pos ON fills(run_id, position_id);
            CREATE INDEX IF NOT EXISTS idx_trades_run_sym_ts ON trades(run_id, symbol, open_ts);
            CREATE INDEX IF NOT EXISTS idx_exp_strat_sym ON experiments(strategy_id, symbol, created_at);
            CREATE INDEX IF NOT EXISTS idx_pv_strat_sym ON param_versions(strategy_id, symbol, status);
            """
        )
        self._conn.commit()

    def _init_schema(self) -> None:
        # Migrate legacy single-tenant tables (pre-run_id) without losing existing demo records
        if self._table_exists("bars_snapshot") and not self._table_has_column("bars_snapshot", "run_id"):
            self._migrate_legacy_schema()
        else:
            self._create_tables()
        # Phase 2 lossless column migrations for existing backtest.db / demo.db
        self._ensure_phase2_columns()

    def _ensure_phase2_columns(self) -> None:
        """Add Phase 2 rationale/version columns to pre-existing SQLite tables losslessly."""
        migrations: dict[str, list[tuple[str, str]]] = {
            "runs": [
                ("created_at", "INTEGER"),
            ],
            "signals": [
                ("strategy_id", "TEXT NOT NULL DEFAULT 'pa_v1_mvp'"),
                ("strategy_version", "TEXT NOT NULL DEFAULT '1.0'"),
                ("timeframe_pair", "TEXT NOT NULL DEFAULT '5m+1h'"),
                ("signal_rationale_json", "TEXT NOT NULL DEFAULT '{}'"),
            ],
            "orders": [
                ("reason_code", "TEXT NOT NULL DEFAULT ''"),
                ("reason_detail", "TEXT NOT NULL DEFAULT ''"),
            ],
            "trades": [
                ("strategy_id", "TEXT NOT NULL DEFAULT 'pa_v1_mvp'"),
                ("strategy_version", "TEXT NOT NULL DEFAULT '1.0'"),
                ("timeframe_pair", "TEXT NOT NULL DEFAULT '5m+1h'"),
                ("entry_rationale_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("exit_rationale_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("fee_r_cost", "TEXT NOT NULL DEFAULT '0'"),
            ],
        }
        changed = False
        for table, cols in migrations.items():
            if not self._table_exists(table):
                continue
            for col_name, col_ddl in cols:
                if not self._table_has_column(table, col_name):
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}")
                    changed = True
        if changed:
            self._conn.commit()

    def _migrate_legacy_schema(self) -> None:
        legacy_run_id = "demo_legacy"
        cur = self._conn.cursor()
        for tbl in self.DATA_TABLES:
            if self._table_exists(tbl):
                cur.execute(f"ALTER TABLE {tbl} RENAME TO _legacy_{tbl}")
        self._conn.commit()

        self._create_tables()

        if self._table_exists("_legacy_bars_snapshot"):
            self._conn.execute(
                """
                INSERT INTO bars_snapshot (run_id, symbol, timeframe, ts_open, ts_close, open, high, low, close, volume, is_closed)
                SELECT ?, symbol, timeframe, ts_open, ts_close, open, high, low, close, volume, is_closed FROM _legacy_bars_snapshot
                """,
                (legacy_run_id,),
            )
        if self._table_exists("_legacy_context_snapshots"):
            self._conn.execute(
                """
                INSERT INTO context_snapshots (run_id, snapshot_id, symbol, ts_event, regime, htf_zones_json, indicators_json)
                SELECT ?, snapshot_id, symbol, ts_event, regime, htf_zones_json, indicators_json FROM _legacy_context_snapshots
                """,
                (legacy_run_id,),
            )
        if self._table_exists("_legacy_signals"):
            self._conn.execute(
                """
                INSERT INTO signals (run_id, signal_id, ts_event, symbol, source, scenario_tag, plan_json, risk_decision, reject_reason)
                SELECT ?, signal_id, ts_event, symbol, source, scenario_tag, plan_json, risk_decision, reject_reason FROM _legacy_signals
                """,
                (legacy_run_id,),
            )
        if self._table_exists("_legacy_orders"):
            self._conn.execute(
                """
                INSERT INTO orders (run_id, client_order_id, position_id, symbol, side, purpose, order_type, quantity, price, stop_price, reduce_only, ts_event)
                SELECT ?, client_order_id, position_id, symbol, side, purpose, order_type, quantity, price, stop_price, reduce_only, ts_event FROM _legacy_orders
                """,
                (legacy_run_id,),
            )
        if self._table_exists("_legacy_fills"):
            self._conn.execute(
                """
                INSERT INTO fills (run_id, client_order_id, exchange_order_id, position_id, symbol, purpose, side, order_type, expected_price, fill_price, slippage_bps, quantity, fee, fee_asset, status, ts_event)
                SELECT ?, client_order_id, exchange_order_id, position_id, symbol, purpose, side, order_type, expected_price, fill_price, slippage_bps, quantity, fee, fee_asset, status, ts_event FROM _legacy_fills
                """,
                (legacy_run_id,),
            )
        if self._table_exists("_legacy_trades"):
            self._conn.execute(
                """
                INSERT INTO trades (run_id, position_id, symbol, side, open_scenario, open_ts, close_ts, close_reason, gross_pnl, total_fee, net_pnl, realized_r, mfe_r, mae_r)
                SELECT ?, position_id, symbol, side, open_scenario, open_ts, close_ts, close_reason, gross_pnl, total_fee, net_pnl, realized_r, mfe_r, mae_r FROM _legacy_trades
                """,
                (legacy_run_id,),
            )

        row = self._conn.execute(
            "SELECT MIN(ts_open) AS min_ts, MAX(ts_close) AS max_ts FROM bars_snapshot WHERE run_id = ?",
            (legacy_run_id,),
        ).fetchone()
        started_at = int(row["min_ts"]) if row and row["min_ts"] is not None else 0
        finished_at = int(row["max_ts"]) if row and row["max_ts"] is not None else None
        self.upsert_run(
            RunRecord(
                run_id=legacy_run_id,
                env_mode=EnvMode.DEMO,
                name="模拟盘历史记录 (迁移)",
                symbol="ALL",
                started_at=started_at,
                finished_at=finished_at,
            )
        )

        for tbl in self.DATA_TABLES:
            self._conn.execute(f"DROP TABLE IF EXISTS _legacy_{tbl}")
        self._conn.commit()

    def upsert_run(self, run: RunRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO runs
            (run_id, env_mode, name, symbol, started_at, finished_at, params_json, summary_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.run_id,
                run.env_mode.value,
                run.name,
                run.symbol,
                run.started_at,
                run.finished_at,
                run.params_json,
                run.summary_json,
                run.created_at,
            ),
        )
        self._conn.commit()

    def get_run(self, run_id: str) -> RunRecord | None:
        row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return RunRecord(
            run_id=row["run_id"],
            env_mode=EnvMode(row["env_mode"]),
            name=row["name"],
            symbol=row["symbol"],
            started_at=int(row["started_at"]),
            finished_at=int(row["finished_at"]) if row["finished_at"] is not None else None,
            params_json=row["params_json"],
            summary_json=row["summary_json"],
            created_at=int(row["created_at"]) if row["created_at"] is not None else None,
        )

    def list_runs(
        self, env_mode: EnvMode | None = None, symbol: str | None = None
    ) -> list[RunRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if env_mode is not None:
            clauses.append("env_mode = ?")
            params.append(env_mode.value)
        if symbol:
            clauses.append("(symbol = ? OR symbol = 'ALL')")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM runs {where_sql} ORDER BY COALESCE(created_at, started_at) DESC, rowid DESC", params
        ).fetchall()
        return [
            RunRecord(
                run_id=row["run_id"],
                env_mode=EnvMode(row["env_mode"]),
                name=row["name"],
                symbol=row["symbol"],
                started_at=int(row["started_at"]),
                finished_at=int(row["finished_at"]) if row["finished_at"] is not None else None,
                params_json=row["params_json"],
                summary_json=row["summary_json"],
                created_at=int(row["created_at"]) if row["created_at"] is not None else None,
            )
            for row in rows
        ]

    def list_run_symbols(self, run_id: str | None = None) -> list[str]:
        if run_id is not None:
            rows = self._conn.execute(
                "SELECT DISTINCT symbol FROM bars_snapshot WHERE run_id = ? ORDER BY symbol ASC",
                (run_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT DISTINCT symbol FROM bars_snapshot ORDER BY symbol ASC"
            ).fetchall()
        return [str(r["symbol"]) for r in rows]

    def save_bar(self, bar: Bar, run_id: str = "default") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO bars_snapshot
            (run_id, symbol, timeframe, ts_open, ts_close, open, high, low, close, volume, is_closed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                bar.symbol,
                bar.timeframe.value,
                bar.ts_open,
                bar.ts_close,
                str(bar.open),
                str(bar.high),
                str(bar.low),
                str(bar.close),
                str(bar.volume),
                1 if bar.is_closed else 0,
            ),
        )
        self._conn.commit()

    def save_bars_bulk(self, bars: list[Bar], run_id: str = "default") -> None:
        """Batch-insert bars in a single transaction for fast backtest persistence."""
        if not bars:
            return
        self._conn.executemany(
            """
            INSERT OR REPLACE INTO bars_snapshot
            (run_id, symbol, timeframe, ts_open, ts_close, open, high, low, close, volume, is_closed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    b.symbol,
                    b.timeframe.value,
                    b.ts_open,
                    b.ts_close,
                    str(b.open),
                    str(b.high),
                    str(b.low),
                    str(b.close),
                    str(b.volume),
                    1 if b.is_closed else 0,
                )
                for b in bars
            ],
        )
        self._conn.commit()

    def save_context_snapshot(self, snapshot: ContextSnapshot, run_id: str = "default") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO context_snapshots
            (run_id, snapshot_id, symbol, ts_event, regime, htf_zones_json, indicators_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                snapshot.snapshot_id,
                snapshot.symbol,
                snapshot.ts_event,
                snapshot.regime.value,
                json.dumps(snapshot.htf_zones, ensure_ascii=False),
                json.dumps(snapshot.indicators, ensure_ascii=False),
            ),
        )
        self._conn.commit()

    def save_context_snapshots_bulk(
        self, snapshots: list[ContextSnapshot], run_id: str = "default"
    ) -> None:
        if not snapshots:
            return
        rows = [
            (
                run_id,
                s.snapshot_id,
                s.symbol,
                s.ts_event,
                s.regime.value,
                json.dumps(s.htf_zones, ensure_ascii=False),
                json.dumps(s.indicators, ensure_ascii=False),
            )
            for s in snapshots
        ]
        self._conn.executemany(
            """
            INSERT OR REPLACE INTO context_snapshots
            (run_id, snapshot_id, symbol, ts_event, regime, htf_zones_json, indicators_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()

    def save_signal(self, record: SignalRecord, run_id: str = "default") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO signals
            (run_id, signal_id, ts_event, symbol, source, scenario_tag, plan_json, risk_decision, reject_reason,
             strategy_id, strategy_version, timeframe_pair, signal_rationale_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                record.signal_id,
                record.ts_event,
                record.symbol,
                record.source.value,
                record.scenario_tag,
                record.plan_json,
                record.risk_decision.value,
                record.reject_reason,
                record.strategy_id,
                record.strategy_version,
                record.timeframe_pair,
                record.signal_rationale_json,
            ),
        )
        self._conn.commit()

    def save_order(self, order: OrderSpec, run_id: str = "default") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO orders
            (run_id, client_order_id, position_id, symbol, side, purpose, order_type, quantity, price, stop_price,
             reduce_only, ts_event, reason_code, reason_detail)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                order.client_order_id,
                order.position_id,
                order.symbol,
                order.side.value,
                order.purpose.value,
                order.order_type.value,
                str(order.quantity),
                str(order.price) if order.price is not None else None,
                str(order.stop_price) if order.stop_price is not None else None,
                1 if order.reduce_only else 0,
                order.ts_event,
                order.reason_code,
                order.reason_detail,
            ),
        )
        self._conn.commit()

    def save_fill(self, fill: FillEvent, run_id: str = "default") -> None:
        self._conn.execute(
            """
            INSERT INTO fills
            (run_id, client_order_id, exchange_order_id, position_id, symbol, purpose, side, order_type,
             expected_price, fill_price, slippage_bps, quantity, fee, fee_asset, status, ts_event)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                fill.client_order_id,
                fill.exchange_order_id,
                fill.position_id,
                fill.symbol,
                fill.purpose.value,
                fill.side.value,
                fill.order_type.value,
                str(fill.expected_price) if fill.expected_price is not None else None,
                str(fill.fill_price),
                str(fill.slippage_bps),
                str(fill.quantity),
                str(fill.fee),
                fill.fee_asset,
                fill.status.value,
                fill.ts_event,
            ),
        )
        self._conn.commit()

    def save_trade(self, trade: TradeRecord, run_id: str = "default") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO trades
            (run_id, position_id, symbol, side, open_scenario, open_ts, close_ts, close_reason,
             gross_pnl, total_fee, net_pnl, realized_r, mfe_r, mae_r,
             strategy_id, strategy_version, timeframe_pair, entry_rationale_json, exit_rationale_json, fee_r_cost)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                trade.position_id,
                trade.symbol,
                trade.side.value,
                trade.open_scenario,
                trade.open_ts,
                trade.close_ts,
                trade.close_reason.value,
                str(trade.gross_pnl),
                str(trade.total_fee),
                str(trade.net_pnl),
                str(trade.realized_r),
                str(trade.mfe_r),
                str(trade.mae_r),
                trade.strategy_id,
                trade.strategy_version,
                trade.timeframe_pair,
                trade.entry_rationale_json,
                trade.exit_rationale_json,
                str(trade.fee_r_cost),
            ),
        )
        self._conn.commit()

    def save_experiment(self, exp: ExperimentRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO experiments
            (experiment_id, strategy_id, symbol, timeframe_pair, slice_mode, created_at,
             params_json, is_metrics_json, oos_metrics_json, gate_passed, gate_report_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                exp.experiment_id,
                exp.strategy_id,
                exp.symbol,
                exp.timeframe_pair,
                exp.slice_mode,
                exp.created_at,
                exp.params_json,
                exp.is_metrics_json,
                exp.oos_metrics_json,
                1 if exp.gate_passed else 0,
                exp.gate_report_json,
                exp.status,
            ),
        )
        self._conn.commit()

    def list_experiments(
        self, strategy_id: str | None = None, symbol: str | None = None
    ) -> list[ExperimentRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if strategy_id:
            clauses.append("strategy_id = ?")
            params.append(strategy_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM experiments {where_sql} ORDER BY created_at DESC", params
        ).fetchall()
        return [
            ExperimentRecord(
                experiment_id=row["experiment_id"],
                strategy_id=row["strategy_id"],
                symbol=row["symbol"],
                timeframe_pair=row["timeframe_pair"],
                slice_mode=row["slice_mode"],
                created_at=int(row["created_at"]),
                params_json=row["params_json"],
                is_metrics_json=row["is_metrics_json"],
                oos_metrics_json=row["oos_metrics_json"],
                gate_passed=bool(row["gate_passed"]),
                gate_report_json=row["gate_report_json"],
                status=row["status"],
            )
            for row in rows
        ]

    def save_param_version(self, pv: ParamVersionRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO param_versions
            (version_id, strategy_id, symbol, timeframe_pair, created_at,
             params_json, source_experiment_id, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pv.version_id,
                pv.strategy_id,
                pv.symbol,
                pv.timeframe_pair,
                pv.created_at,
                pv.params_json,
                pv.source_experiment_id,
                pv.status,
                pv.notes,
            ),
        )
        self._conn.commit()

    def list_param_versions(
        self,
        strategy_id: str | None = None,
        symbol: str | None = None,
        status: str | None = None,
    ) -> list[ParamVersionRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if strategy_id:
            clauses.append("strategy_id = ?")
            params.append(strategy_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM param_versions {where_sql} ORDER BY created_at DESC", params
        ).fetchall()
        return [
            ParamVersionRecord(
                version_id=row["version_id"],
                strategy_id=row["strategy_id"],
                symbol=row["symbol"],
                timeframe_pair=row["timeframe_pair"],
                created_at=int(row["created_at"]),
                params_json=row["params_json"],
                source_experiment_id=row["source_experiment_id"],
                status=row["status"],
                notes=row["notes"],
            )
            for row in rows
        ]

    def promote_param_version(
        self,
        pv: ParamVersionRecord,
        *,
        archive_reason: str = "",
    ) -> list[str]:
        """Promote a perpetual strategy champion to ACTIVE while archiving prior ACTIVE versions of the same (strategy_id, symbol)."""
        from datetime import datetime, timedelta, timezone
        import time

        cst = timezone(timedelta(hours=8))
        now_ms = int(time.time() * 1000)
        stamp = datetime.fromtimestamp(now_ms / 1000.0, tz=cst).strftime("%Y-%m-%d %H:%M:%S CST")
        priors = self._conn.execute(
            """
            SELECT version_id, notes FROM param_versions
            WHERE strategy_id = ? AND symbol = ? AND status = 'ACTIVE' AND version_id != ?
            """,
            (pv.strategy_id, pv.symbol, pv.version_id),
        ).fetchall()
        archived_ids: list[str] = []
        reason = archive_reason or f"被新冠军 {pv.version_id} 替换"
        for pr in priors:
            old_notes = (pr["notes"] or "").strip()
            tag = f"[{stamp} 归档: {reason}]"
            merged = f"{old_notes} | {tag}" if old_notes else tag
            self._conn.execute(
                "UPDATE param_versions SET status = 'ARCHIVED', notes = ? WHERE version_id = ?",
                (merged, pr["version_id"]),
            )
            archived_ids.append(pr["version_id"])

        active_pv = ParamVersionRecord(
            version_id=pv.version_id,
            strategy_id=pv.strategy_id,
            symbol=pv.symbol,
            timeframe_pair=pv.timeframe_pair,
            created_at=pv.created_at or now_ms,
            params_json=pv.params_json,
            source_experiment_id=pv.source_experiment_id,
            status="ACTIVE",
            notes=pv.notes,
        )
        self.save_param_version(active_pv)
        return archived_ids

    def update_param_version_status(
        self,
        version_id: str,
        status: str,
        notes: str | None = None,
    ) -> bool:
        """Update a param_version's lifecycle status (SHADOW / ACTIVE / ARCHIVED)."""
        from datetime import datetime, timedelta, timezone
        import time

        row = self._conn.execute(
            "SELECT strategy_id, symbol FROM param_versions WHERE version_id = ?",
            (version_id,),
        ).fetchone()
        if row is None:
            return False
        if status == "ACTIVE":
            cst = timezone(timedelta(hours=8))
            stamp = datetime.fromtimestamp(time.time(), tz=cst).strftime("%Y-%m-%d %H:%M:%S CST")
            priors = self._conn.execute(
                """
                SELECT version_id, notes FROM param_versions
                WHERE strategy_id = ? AND symbol = ? AND status = 'ACTIVE' AND version_id != ?
                """,
                (row["strategy_id"], row["symbol"], version_id),
            ).fetchall()
            for pr in priors:
                old_notes = (pr["notes"] or "").strip()
                tag = f"[{stamp} 归档: 被 {version_id} 替换]"
                merged = f"{old_notes} | {tag}" if old_notes else tag
                self._conn.execute(
                    "UPDATE param_versions SET status = 'ARCHIVED', notes = ? WHERE version_id = ?",
                    (merged, pr["version_id"]),
                )
        if notes is not None:
            self._conn.execute(
                "UPDATE param_versions SET status = ?, notes = ? WHERE version_id = ?",
                (status, notes, version_id),
            )
        else:
            self._conn.execute(
                "UPDATE param_versions SET status = ? WHERE version_id = ?",
                (status, version_id),
            )
        self._conn.commit()
        return True

    def list_bars(self, run_id: str | None, symbol: str, timeframe: Timeframe) -> list[Bar]:
        if run_id is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM bars_snapshot
                WHERE run_id = ? AND symbol = ? AND timeframe = ?
                ORDER BY ts_open ASC
                """,
                (run_id, symbol, timeframe.value),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM bars_snapshot
                WHERE symbol = ? AND timeframe = ?
                ORDER BY ts_open ASC
                """,
                (symbol, timeframe.value),
            ).fetchall()
        return [
            Bar(
                symbol=row["symbol"],
                timeframe=Timeframe(row["timeframe"]),
                ts_open=int(row["ts_open"]),
                ts_close=int(row["ts_close"]),
                open=Decimal(row["open"]),
                high=Decimal(row["high"]),
                low=Decimal(row["low"]),
                close=Decimal(row["close"]),
                volume=Decimal(row["volume"]),
                is_closed=bool(row["is_closed"]),
            )
            for row in rows
        ]

    def list_context_snapshots(
        self, run_id: str | None, symbol: str | None = None
    ) -> list[ContextSnapshot]:
        clauses: list[str] = []
        params: list[str] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM context_snapshots {where_sql} ORDER BY ts_event ASC",
            params,
        ).fetchall()
        return [
            ContextSnapshot(
                snapshot_id=row["snapshot_id"],
                symbol=row["symbol"],
                ts_event=int(row["ts_event"]),
                regime=MarketRegime(row["regime"]),
                htf_zones=json.loads(row["htf_zones_json"]),
                indicators=json.loads(row["indicators_json"]),
            )
            for row in rows
        ]

    def list_signals(self, run_id: str | None, symbol: str | None = None) -> list[SignalRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM signals {where_sql} ORDER BY ts_event ASC",
            params,
        ).fetchall()
        return [
            SignalRecord(
                signal_id=row["signal_id"],
                ts_event=int(row["ts_event"]),
                symbol=row["symbol"],
                source=SignalSource(row["source"]),
                scenario_tag=row["scenario_tag"],
                plan_json=row["plan_json"],
                risk_decision=RiskDecision(row["risk_decision"]),
                reject_reason=row["reject_reason"],
                strategy_id=row["strategy_id"] if "strategy_id" in row.keys() else "pa_v1_mvp",
                strategy_version=row["strategy_version"] if "strategy_version" in row.keys() else "1.0",
                timeframe_pair=row["timeframe_pair"] if "timeframe_pair" in row.keys() else "5m+1h",
                signal_rationale_json=(
                    row["signal_rationale_json"] if "signal_rationale_json" in row.keys() else "{}"
                ),
            )
            for row in rows
        ]

    def list_orders(self, run_id: str | None, symbol: str | None = None) -> list[OrderSpec]:
        clauses: list[str] = []
        params: list[str] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM orders {where_sql} ORDER BY ts_event ASC",
            params,
        ).fetchall()
        return [
            OrderSpec(
                client_order_id=row["client_order_id"],
                position_id=row["position_id"],
                symbol=row["symbol"],
                side=Side(row["side"]),
                purpose=OrderPurpose(row["purpose"]),
                order_type=OrderType(row["order_type"]),
                quantity=Decimal(row["quantity"]),
                price=Decimal(row["price"]) if row["price"] is not None else None,
                stop_price=Decimal(row["stop_price"]) if row["stop_price"] is not None else None,
                reduce_only=bool(row["reduce_only"]),
                ts_event=int(row["ts_event"]),
                reason_code=row["reason_code"] if "reason_code" in row.keys() else "",
                reason_detail=row["reason_detail"] if "reason_detail" in row.keys() else "",
            )
            for row in rows
        ]

    def list_fills(self, run_id: str | None, symbol: str | None = None) -> list[FillEvent]:
        clauses: list[str] = []
        params: list[str] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM fills {where_sql} ORDER BY ts_event ASC",
            params,
        ).fetchall()
        return [
            FillEvent(
                client_order_id=row["client_order_id"],
                exchange_order_id=row["exchange_order_id"],
                position_id=row["position_id"],
                symbol=row["symbol"],
                purpose=OrderPurpose(row["purpose"]),
                side=Side(row["side"]),
                order_type=OrderType(row["order_type"]),
                expected_price=Decimal(row["expected_price"]) if row["expected_price"] is not None else None,
                fill_price=Decimal(row["fill_price"]),
                quantity=Decimal(row["quantity"]),
                fee=Decimal(row["fee"]),
                fee_asset=row["fee_asset"],
                status=OrderStatus(row["status"]),
                ts_event=int(row["ts_event"]),
            )
            for row in rows
        ]

    def list_trades(self, run_id: str | None = None, symbol: str | None = None) -> list[TradeRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM trades {where_sql} ORDER BY open_ts ASC", params
        ).fetchall()
        return [
            TradeRecord(
                position_id=row["position_id"],
                symbol=row["symbol"],
                side=Side(row["side"]),
                open_scenario=row["open_scenario"],
                open_ts=int(row["open_ts"]),
                close_ts=int(row["close_ts"]),
                close_reason=CloseReason(row["close_reason"]),
                gross_pnl=Decimal(row["gross_pnl"]),
                total_fee=Decimal(row["total_fee"]),
                net_pnl=Decimal(row["net_pnl"]),
                realized_r=Decimal(row["realized_r"]),
                mfe_r=Decimal(row["mfe_r"]),
                mae_r=Decimal(row["mae_r"]),
                strategy_id=row["strategy_id"] if "strategy_id" in row.keys() else "pa_v1_mvp",
                strategy_version=row["strategy_version"] if "strategy_version" in row.keys() else "1.0",
                timeframe_pair=row["timeframe_pair"] if "timeframe_pair" in row.keys() else "5m+1h",
                entry_rationale_json=(
                    row["entry_rationale_json"] if "entry_rationale_json" in row.keys() else "{}"
                ),
                exit_rationale_json=(
                    row["exit_rationale_json"] if "exit_rationale_json" in row.keys() else "{}"
                ),
                fee_r_cost=Decimal(row["fee_r_cost"]) if "fee_r_cost" in row.keys() else Decimal("0"),
            )
            for row in rows
        ]

    def count_rows(self, table: str, run_id: str | None = None) -> int:
        allowed = {"runs", "experiments", "param_versions", *self.DATA_TABLES}
        if table not in allowed:
            raise ValueError(f"Unsupported table: {table}")
        if run_id is not None and table not in ("runs", "experiments", "param_versions"):
            row = self._conn.execute(
                f"SELECT COUNT(*) AS cnt FROM {table} WHERE run_id = ?", (run_id,)
            ).fetchone()
        else:
            row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
        return int(row["cnt"])

    def close(self) -> None:
        self._conn.close()
