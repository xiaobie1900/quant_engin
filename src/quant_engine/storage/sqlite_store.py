"""SQLite runtime store implementing the 5 core audit & chart-review tables."""

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from quant_engine.domain.enums import (
    CloseReason,
    MarketRegime,
    OrderPurpose,
    OrderStatus,
    OrderType,
    RiskDecision,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import (
    Bar,
    ContextSnapshot,
    FillEvent,
    OrderSpec,
    SignalRecord,
    TradeRecord,
)


class SQLiteStore:
    """Manages SQLite persistence for bars, contexts, signals, orders/fills, and trades."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS bars_snapshot (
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
                PRIMARY KEY (symbol, timeframe, ts_open)
            );

            CREATE TABLE IF NOT EXISTS context_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                ts_event INTEGER NOT NULL,
                regime TEXT NOT NULL,
                htf_zones_json TEXT NOT NULL,
                indicators_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS signals (
                signal_id TEXT PRIMARY KEY,
                ts_event INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                scenario_tag TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                risk_decision TEXT NOT NULL,
                reject_reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                client_order_id TEXT PRIMARY KEY,
                position_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                purpose TEXT NOT NULL,
                order_type TEXT NOT NULL,
                quantity TEXT NOT NULL,
                price TEXT,
                stop_price TEXT,
                reduce_only INTEGER NOT NULL,
                ts_event INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                position_id TEXT PRIMARY KEY,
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
                mae_r TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def save_bar(self, bar: Bar) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO bars_snapshot
            (symbol, timeframe, ts_open, ts_close, open, high, low, close, volume, is_closed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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

    def save_context_snapshot(self, snapshot: ContextSnapshot) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO context_snapshots
            (snapshot_id, symbol, ts_event, regime, htf_zones_json, indicators_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.snapshot_id,
                snapshot.symbol,
                snapshot.ts_event,
                snapshot.regime.value,
                json.dumps(snapshot.htf_zones, ensure_ascii=False),
                json.dumps(snapshot.indicators, ensure_ascii=False),
            ),
        )
        self._conn.commit()

    def save_signal(self, record: SignalRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO signals
            (signal_id, ts_event, symbol, source, scenario_tag, plan_json, risk_decision, reject_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.signal_id,
                record.ts_event,
                record.symbol,
                record.source.value,
                record.scenario_tag,
                record.plan_json,
                record.risk_decision.value,
                record.reject_reason,
            ),
        )
        self._conn.commit()

    def save_order(self, order: OrderSpec) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO orders
            (client_order_id, position_id, symbol, side, purpose, order_type, quantity, price, stop_price, reduce_only, ts_event)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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
            ),
        )
        self._conn.commit()

    def save_fill(self, fill: FillEvent) -> None:
        self._conn.execute(
            """
            INSERT INTO fills
            (client_order_id, exchange_order_id, position_id, symbol, purpose, side, order_type,
             expected_price, fill_price, slippage_bps, quantity, fee, fee_asset, status, ts_event)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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

    def save_trade(self, trade: TradeRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO trades
            (position_id, symbol, side, open_scenario, open_ts, close_ts, close_reason,
             gross_pnl, total_fee, net_pnl, realized_r, mfe_r, mae_r)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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
            ),
        )
        self._conn.commit()

    def list_trades(self) -> list[TradeRecord]:
        rows = self._conn.execute("SELECT * FROM trades ORDER BY open_ts ASC").fetchall()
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
            )
            for row in rows
        ]

    def count_rows(self, table: str) -> int:
        allowed = {"bars_snapshot", "context_snapshots", "signals", "orders", "fills", "trades"}
        if table not in allowed:
            raise ValueError(f"Unsupported table: {table}")
        row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
        return int(row["cnt"])

    def close(self) -> None:
        self._conn.close()
