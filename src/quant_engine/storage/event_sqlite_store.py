"""Dedicated SQLite persistence store for Gate Event Contracts (ec_v1).

Physical & semantic isolation design:
- BACKTEST (`data/event_backtest.db`): session-isolated by `run_id`, allowing arbitrary
  historical replays, parameter sweeps, and overlapping time ranges without collisions.
- DEMO (`data/event_demo.db`) & MAINNET (`data/event_mainnet.db`): continuous monotonic
  timeline with NO session-level isolation (`run_id` normalized to `'continuous'`), while
  preserving `session_id` for process restart auditing. Natural-key deduplication ensures
  live/shadow timelines never regress or double-record trades across restarts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import (
    EventCloseReason,
    EventExecutionMode,
    EventOutcome,
    EventSettlementTrack,
    EventTradeRecord,
)

CONTINUOUS_RUN_ID = "continuous"
CST = timezone(timedelta(hours=8))


def _fmt_cst_iso(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=CST).strftime("%Y-%m-%d %H:%M:%S CST")


@dataclass(frozen=True, slots=True)
class EventRunRecord:
    """Metadata for an event contract backtest run or live/demo session launch."""

    run_id: str
    env_mode: EnvMode
    name: str
    horizon_mode: str  # "5m" | "15m" | "dual_5m_15m"
    symbols: tuple[str, ...]
    settlement_track: str
    execution_mode: str
    sizing_mode: str
    started_at: int
    finished_at: int | None = None
    created_at: int | None = None
    params_json: str = "{}"
    summary_json: str = "{}"


@dataclass(frozen=True, slots=True)
class EventSignalAuditRecord:
    """Persisted audit record for an approved or rejected event contract signal."""

    signal_id: str
    symbol: str
    horizon_tag: str
    window_start_ts: int
    ts_event: int
    outcome: str
    model_prob_win: Decimal
    market_implied_prob: Decimal
    net_ev_per_share: Decimal
    decision: str  # "APPROVED" | "REJECTED"
    reject_reason: str = ""
    top_factors: dict[str, float] = field(default_factory=dict)
    rationale_summary: str = ""
    session_id: str = ""


@dataclass(frozen=True, slots=True)
class EventExperimentRecord:
    """Persisted record for an event contract WFO / dual-horizon evolution run."""

    experiment_id: str
    horizon_mode: str
    settlement_track: str
    created_at: int
    params_json: str = "{}"
    dev_metrics_json: str = "{}"
    holdout_metrics_json: str = "{}"
    gate_passed: bool = False
    gate_report_json: str = "{}"
    status: str = "CANDIDATE"


@dataclass(frozen=True, slots=True)
class EventParamVersionRecord:
    """Versioned event contract parameter snapshot bound to strategy_id with save timestamp."""

    version_id: str
    horizon_mode: str
    created_at: int
    strategy_id: str = "ec_v1"
    saved_at_iso: str = ""
    params_json: str = "{}"
    source_experiment_id: str = ""
    status: str = "SHADOW"
    notes: str = ""


def _infer_horizon_tag(trade: EventTradeRecord) -> str:
    """Infer 5m / 15m horizon tag from regime_tag or window duration."""
    tag = (trade.regime_tag or "").strip()
    if tag in {"5m", "15m"}:
        return tag
    dur_min = max(1, int((trade.window_end_ts - trade.window_start_ts) // 60_000))
    return f"{dur_min}m"


class EventSQLiteStore:
    """Dedicated SQLite store for Event Contracts with env-aware isolation semantics."""

    def __init__(self, db_path: Path | str, env_mode: EnvMode = EnvMode.BACKTEST) -> None:
        self._db_path = Path(db_path)
        self._env_mode = env_mode
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    @property
    def env_mode(self) -> EnvMode:
        return self._env_mode

    @property
    def is_continuous(self) -> bool:
        """DEMO and MAINNET run on a single continuous monotonic timeline (no session split)."""
        return self._env_mode in (EnvMode.DEMO, EnvMode.MAINNET)

    def _effective_run_id(self, run_id: str) -> str:
        """Normalize run_id for continuous envs while preserving session isolation in BACKTEST."""
        return CONTINUOUS_RUN_ID if self.is_continuous else run_id

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS event_runs (
                run_id TEXT PRIMARY KEY,
                env_mode TEXT NOT NULL,
                name TEXT NOT NULL,
                horizon_mode TEXT NOT NULL DEFAULT 'dual_5m_15m',
                symbols_json TEXT NOT NULL DEFAULT '[]',
                settlement_track TEXT NOT NULL DEFAULT 'SPOT_INDEX',
                execution_mode TEXT NOT NULL DEFAULT 'anchor_5050_hold',
                sizing_mode TEXT NOT NULL DEFAULT 'fixed_pct',
                started_at INTEGER NOT NULL,
                finished_at INTEGER,
                created_at INTEGER NOT NULL,
                params_json TEXT NOT NULL DEFAULT '{}',
                summary_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS event_trades (
                run_id TEXT NOT NULL,
                trade_id TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT '',
                symbol TEXT NOT NULL,
                horizon_tag TEXT NOT NULL DEFAULT '15m',
                window_start_ts INTEGER NOT NULL,
                window_end_ts INTEGER NOT NULL,
                entry_ts INTEGER NOT NULL,
                exit_ts INTEGER NOT NULL,
                minute_in_window INTEGER NOT NULL DEFAULT 0,
                outcome TEXT NOT NULL,
                execution_mode TEXT NOT NULL,
                settlement_track TEXT NOT NULL,
                is_maker_entry INTEGER NOT NULL DEFAULT 0,
                entry_price TEXT NOT NULL,
                exit_price TEXT NOT NULL,
                shares TEXT NOT NULL,
                stake_usdt TEXT NOT NULL,
                entry_fee_usdt TEXT NOT NULL,
                exit_fee_usdt TEXT NOT NULL,
                gross_pnl_usdt TEXT NOT NULL,
                net_pnl_usdt TEXT NOT NULL,
                roi_on_stake TEXT NOT NULL,
                model_prob_win TEXT NOT NULL,
                net_ev_predicted TEXT NOT NULL,
                ladder_step INTEGER NOT NULL DEFAULT 0,
                close_reason TEXT NOT NULL,
                equity_after TEXT NOT NULL,
                regime_tag TEXT NOT NULL DEFAULT 'NEUTRAL',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (run_id, trade_id)
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_event_trades_natural_key
                ON event_trades (run_id, symbol, horizon_tag, window_start_ts, entry_ts, outcome);

            CREATE INDEX IF NOT EXISTS idx_event_trades_run_exit
                ON event_trades (run_id, exit_ts);

            CREATE TABLE IF NOT EXISTS event_signals (
                run_id TEXT NOT NULL,
                signal_id TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT '',
                symbol TEXT NOT NULL,
                horizon_tag TEXT NOT NULL DEFAULT '15m',
                window_start_ts INTEGER NOT NULL,
                ts_event INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                model_prob_win TEXT NOT NULL,
                market_implied_prob TEXT NOT NULL,
                net_ev_per_share TEXT NOT NULL,
                decision TEXT NOT NULL,
                reject_reason TEXT NOT NULL DEFAULT '',
                top_factors_json TEXT NOT NULL DEFAULT '{}',
                rationale_summary TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (run_id, signal_id)
            );

            CREATE INDEX IF NOT EXISTS idx_event_signals_run_ts
                ON event_signals (run_id, ts_event);

            CREATE TABLE IF NOT EXISTS event_experiments (
                experiment_id TEXT PRIMARY KEY,
                horizon_mode TEXT NOT NULL,
                settlement_track TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                params_json TEXT NOT NULL DEFAULT '{}',
                dev_metrics_json TEXT NOT NULL DEFAULT '{}',
                holdout_metrics_json TEXT NOT NULL DEFAULT '{}',
                gate_passed INTEGER NOT NULL DEFAULT 0,
                gate_report_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'CANDIDATE'
            );

            CREATE TABLE IF NOT EXISTS event_param_versions (
                version_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL DEFAULT 'ec_v1',
                horizon_mode TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                saved_at_iso TEXT NOT NULL DEFAULT '',
                params_json TEXT NOT NULL DEFAULT '{}',
                source_experiment_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'SHADOW',
                notes TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # Non-destructive schema migration for existing event_backtest.db files
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(event_param_versions)").fetchall()}
        if "strategy_id" not in cols:
            self._conn.execute(
                "ALTER TABLE event_param_versions ADD COLUMN strategy_id TEXT NOT NULL DEFAULT 'ec_v1'"
            )
        if "saved_at_iso" not in cols:
            self._conn.execute(
                "ALTER TABLE event_param_versions ADD COLUMN saved_at_iso TEXT NOT NULL DEFAULT ''"
            )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------
    # Runs (BACKTEST sessions / DEMO & MAINNET launch audit log)
    # ------------------------------------------------------------------
    def save_run(self, run: EventRunRecord) -> None:
        created_at = run.created_at if run.created_at is not None else int(time.time() * 1000)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO event_runs (
                run_id, env_mode, name, horizon_mode, symbols_json,
                settlement_track, execution_mode, sizing_mode,
                started_at, finished_at, created_at, params_json, summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.run_id,
                run.env_mode.value,
                run.name,
                run.horizon_mode,
                json.dumps(list(run.symbols), ensure_ascii=False),
                run.settlement_track,
                run.execution_mode,
                run.sizing_mode,
                run.started_at,
                run.finished_at,
                created_at,
                run.params_json,
                run.summary_json,
            ),
        )
        self._conn.commit()

    def get_run(self, run_id: str) -> EventRunRecord | None:
        row = self._conn.execute("SELECT * FROM event_runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 100) -> list[EventRunRecord]:
        rows = self._conn.execute(
            "SELECT * FROM event_runs ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_run(r) for r in rows]

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> EventRunRecord:
        syms = json.loads(row["symbols_json"] or "[]")
        return EventRunRecord(
            run_id=row["run_id"],
            env_mode=EnvMode(row["env_mode"]),
            name=row["name"],
            horizon_mode=row["horizon_mode"],
            symbols=tuple(syms),
            settlement_track=row["settlement_track"],
            execution_mode=row["execution_mode"],
            sizing_mode=row["sizing_mode"],
            started_at=int(row["started_at"]),
            finished_at=int(row["finished_at"]) if row["finished_at"] is not None else None,
            created_at=int(row["created_at"]),
            params_json=row["params_json"],
            summary_json=row["summary_json"],
        )

    # ------------------------------------------------------------------
    # Trades (session-isolated in BACKTEST; continuous idempotent in DEMO/MAINNET)
    # ------------------------------------------------------------------
    def save_trades(
        self,
        run_id: str,
        trades: list[EventTradeRecord],
        *,
        session_id: str = "",
    ) -> int:
        if not trades:
            return 0
        eff_run = self._effective_run_id(run_id)
        sess = session_id or run_id
        rows = []
        for t in trades:
            rows.append(
                (
                    eff_run,
                    t.trade_id,
                    sess,
                    t.symbol,
                    _infer_horizon_tag(t),
                    t.window_start_ts,
                    t.window_end_ts,
                    t.entry_ts,
                    t.exit_ts,
                    t.minute_in_window,
                    t.outcome.value,
                    t.execution_mode.value,
                    t.settlement_track.value,
                    1 if t.is_maker_entry else 0,
                    str(t.entry_price),
                    str(t.exit_price),
                    str(t.shares),
                    str(t.stake_usdt),
                    str(t.entry_fee_usdt),
                    str(t.exit_fee_usdt),
                    str(t.gross_pnl_usdt),
                    str(t.net_pnl_usdt),
                    str(t.roi_on_stake),
                    str(t.model_prob_win),
                    str(t.net_ev_predicted),
                    t.ladder_step,
                    t.close_reason.value,
                    str(t.equity_after),
                    t.regime_tag,
                    json.dumps(t.metadata or {}, ensure_ascii=False),
                )
            )
        self._conn.executemany(
            """
            INSERT OR REPLACE INTO event_trades (
                run_id, trade_id, session_id, symbol, horizon_tag,
                window_start_ts, window_end_ts, entry_ts, exit_ts, minute_in_window,
                outcome, execution_mode, settlement_track, is_maker_entry,
                entry_price, exit_price, shares, stake_usdt,
                entry_fee_usdt, exit_fee_usdt, gross_pnl_usdt, net_pnl_usdt,
                roi_on_stake, model_prob_win, net_ev_predicted, ladder_step,
                close_reason, equity_after, regime_tag, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def list_trades(
        self,
        run_id: str | None = None,
        *,
        symbol: str | None = None,
        horizon_tag: str | None = None,
    ) -> list[EventTradeRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if not self.is_continuous and run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        if horizon_tag:
            clauses.append("horizon_tag = ?")
            params.append(horizon_tag)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        # Order by settlement timestamp then SQLite rowid so simultaneous settlements in the same
        # window preserve exact settlement & equity_after progression instead of random UUID order.
        rows = self._conn.execute(
            f"SELECT * FROM event_trades {where} ORDER BY exit_ts ASC, rowid ASC",
            params,
        ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def count_trades(self, run_id: str | None = None) -> int:
        if not self.is_continuous and run_id is not None:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM event_trades WHERE run_id = ?", (run_id,)
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM event_trades").fetchone()
        return int(row["cnt"]) if row else 0

    @staticmethod
    def _row_to_trade(row: sqlite3.Row) -> EventTradeRecord:
        return EventTradeRecord(
            trade_id=row["trade_id"],
            symbol=row["symbol"],
            window_start_ts=int(row["window_start_ts"]),
            window_end_ts=int(row["window_end_ts"]),
            entry_ts=int(row["entry_ts"]),
            exit_ts=int(row["exit_ts"]),
            minute_in_window=int(row["minute_in_window"]),
            outcome=EventOutcome(row["outcome"]),
            execution_mode=EventExecutionMode(row["execution_mode"]),
            settlement_track=EventSettlementTrack(row["settlement_track"]),
            is_maker_entry=bool(row["is_maker_entry"]),
            entry_price=Decimal(row["entry_price"]),
            exit_price=Decimal(row["exit_price"]),
            shares=Decimal(row["shares"]),
            stake_usdt=Decimal(row["stake_usdt"]),
            entry_fee_usdt=Decimal(row["entry_fee_usdt"]),
            exit_fee_usdt=Decimal(row["exit_fee_usdt"]),
            gross_pnl_usdt=Decimal(row["gross_pnl_usdt"]),
            net_pnl_usdt=Decimal(row["net_pnl_usdt"]),
            roi_on_stake=Decimal(row["roi_on_stake"]),
            model_prob_win=Decimal(row["model_prob_win"]),
            net_ev_predicted=Decimal(row["net_ev_predicted"]),
            ladder_step=int(row["ladder_step"]),
            close_reason=EventCloseReason(row["close_reason"]),
            equity_after=Decimal(row["equity_after"]),
            regime_tag=row["regime_tag"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    # ------------------------------------------------------------------
    # Signals audit
    # ------------------------------------------------------------------
    def save_signal(self, run_id: str, sig: EventSignalAuditRecord) -> None:
        eff_run = self._effective_run_id(run_id)
        sess = sig.session_id or run_id
        self._conn.execute(
            """
            INSERT OR REPLACE INTO event_signals (
                run_id, signal_id, session_id, symbol, horizon_tag,
                window_start_ts, ts_event, outcome,
                model_prob_win, market_implied_prob, net_ev_per_share,
                decision, reject_reason, top_factors_json, rationale_summary
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eff_run,
                sig.signal_id,
                sess,
                sig.symbol,
                sig.horizon_tag,
                sig.window_start_ts,
                sig.ts_event,
                sig.outcome,
                str(sig.model_prob_win),
                str(sig.market_implied_prob),
                str(sig.net_ev_per_share),
                sig.decision,
                sig.reject_reason,
                json.dumps(sig.top_factors or {}, ensure_ascii=False),
                sig.rationale_summary,
            ),
        )
        self._conn.commit()

    def list_signals(
        self,
        run_id: str | None = None,
        *,
        symbol: str | None = None,
        limit: int = 500,
    ) -> list[EventSignalAuditRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if not self.is_continuous and run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM event_signals {where} ORDER BY ts_event DESC LIMIT ?",
            params,
        ).fetchall()
        return [
            EventSignalAuditRecord(
                signal_id=r["signal_id"],
                symbol=r["symbol"],
                horizon_tag=r["horizon_tag"],
                window_start_ts=int(r["window_start_ts"]),
                ts_event=int(r["ts_event"]),
                outcome=r["outcome"],
                model_prob_win=Decimal(r["model_prob_win"]),
                market_implied_prob=Decimal(r["market_implied_prob"]),
                net_ev_per_share=Decimal(r["net_ev_per_share"]),
                decision=r["decision"],
                reject_reason=r["reject_reason"],
                top_factors=json.loads(r["top_factors_json"] or "{}"),
                rationale_summary=r["rationale_summary"],
                session_id=r["session_id"],
            )
            for r in rows
        ]

    def count_signals(self, run_id: str | None = None) -> int:
        if not self.is_continuous and run_id is not None:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM event_signals WHERE run_id = ?", (run_id,)
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM event_signals").fetchone()
        return int(row["cnt"]) if row else 0

    # ------------------------------------------------------------------
    # Experiments & Param Versions
    # ------------------------------------------------------------------
    def save_experiment(self, exp: EventExperimentRecord) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO event_experiments (
                experiment_id, horizon_mode, settlement_track, created_at,
                params_json, dev_metrics_json, holdout_metrics_json,
                gate_passed, gate_report_json, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                exp.experiment_id,
                exp.horizon_mode,
                exp.settlement_track,
                exp.created_at,
                exp.params_json,
                exp.dev_metrics_json,
                exp.holdout_metrics_json,
                1 if exp.gate_passed else 0,
                exp.gate_report_json,
                exp.status,
            ),
        )
        self._conn.commit()

    def list_experiments(self, limit: int = 100) -> list[EventExperimentRecord]:
        rows = self._conn.execute(
            "SELECT * FROM event_experiments ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            EventExperimentRecord(
                experiment_id=r["experiment_id"],
                horizon_mode=r["horizon_mode"],
                settlement_track=r["settlement_track"],
                created_at=int(r["created_at"]),
                params_json=r["params_json"],
                dev_metrics_json=r["dev_metrics_json"],
                holdout_metrics_json=r["holdout_metrics_json"],
                gate_passed=bool(r["gate_passed"]),
                gate_report_json=r["gate_report_json"],
                status=r["status"],
            )
            for r in rows
        ]

    def save_param_version(self, pv: EventParamVersionRecord) -> None:
        saved_iso = pv.saved_at_iso or _fmt_cst_iso(pv.created_at)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO event_param_versions (
                version_id, strategy_id, horizon_mode, created_at, saved_at_iso,
                params_json, source_experiment_id, status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pv.version_id,
                pv.strategy_id,
                pv.horizon_mode,
                pv.created_at,
                saved_iso,
                pv.params_json,
                pv.source_experiment_id,
                pv.status,
                pv.notes,
            ),
        )
        self._conn.commit()

    def promote_champion_version(
        self,
        pv: EventParamVersionRecord,
        *,
        archive_reason: str = "",
    ) -> list[str]:
        """Promote a new champion to ACTIVE while archiving (never deleting) prior ACTIVE versions of the same strategy."""
        now_ms = int(time.time() * 1000)
        archive_stamp = _fmt_cst_iso(now_ms)
        prior_rows = self._conn.execute(
            """
            SELECT version_id, notes FROM event_param_versions
            WHERE strategy_id = ? AND horizon_mode = ? AND status = 'ACTIVE' AND version_id != ?
            """,
            (pv.strategy_id, pv.horizon_mode, pv.version_id),
        ).fetchall()
        archived_ids: list[str] = []
        reason = archive_reason or f"被新冠军 {pv.version_id} 替换"
        for row in prior_rows:
            old_id = row["version_id"]
            old_notes = (row["notes"] or "").strip()
            tag = f"[{archive_stamp} 归档: {reason}]"
            new_notes = f"{old_notes} | {tag}" if old_notes else tag
            self._conn.execute(
                "UPDATE event_param_versions SET status = 'ARCHIVED', notes = ? WHERE version_id = ?",
                (new_notes, old_id),
            )
            archived_ids.append(old_id)

        active_rec = EventParamVersionRecord(
            version_id=pv.version_id,
            strategy_id=pv.strategy_id,
            horizon_mode=pv.horizon_mode,
            created_at=pv.created_at or now_ms,
            saved_at_iso=pv.saved_at_iso or _fmt_cst_iso(pv.created_at or now_ms),
            params_json=pv.params_json,
            source_experiment_id=pv.source_experiment_id,
            status="ACTIVE",
            notes=pv.notes,
        )
        self.save_param_version(active_rec)
        return archived_ids

    def list_param_versions(
        self,
        status: str | None = None,
        *,
        strategy_id: str | None = None,
    ) -> list[EventParamVersionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if strategy_id:
            clauses.append("strategy_id = ?")
            params.append(strategy_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM event_param_versions {where} ORDER BY created_at DESC",
            params,
        ).fetchall()
        return [
            EventParamVersionRecord(
                version_id=r["version_id"],
                strategy_id=r["strategy_id"] if "strategy_id" in r.keys() else "ec_v1",
                horizon_mode=r["horizon_mode"],
                created_at=int(r["created_at"]),
                saved_at_iso=(
                    r["saved_at_iso"]
                    if ("saved_at_iso" in r.keys() and r["saved_at_iso"])
                    else _fmt_cst_iso(int(r["created_at"]))
                ),
                params_json=r["params_json"],
                source_experiment_id=r["source_experiment_id"],
                status=r["status"],
                notes=r["notes"],
            )
            for r in rows
        ]

    def update_param_version_status(
        self,
        version_id: str,
        status: str,
        notes: str | None = None,
    ) -> bool:
        row = self._conn.execute(
            "SELECT strategy_id, horizon_mode FROM event_param_versions WHERE version_id = ?",
            (version_id,),
        ).fetchone()
        if row is None:
            return False
        if status == "ACTIVE":
            archive_stamp = _fmt_cst_iso(int(time.time() * 1000))
            priors = self._conn.execute(
                """
                SELECT version_id, notes FROM event_param_versions
                WHERE strategy_id = ? AND horizon_mode = ? AND status = 'ACTIVE' AND version_id != ?
                """,
                (row["strategy_id"], row["horizon_mode"], version_id),
            ).fetchall()
            for pr in priors:
                old_notes = (pr["notes"] or "").strip()
                tag = f"[{archive_stamp} 归档: 被 {version_id} 替换]"
                merged = f"{old_notes} | {tag}" if old_notes else tag
                self._conn.execute(
                    "UPDATE event_param_versions SET status = 'ARCHIVED', notes = ? WHERE version_id = ?",
                    (merged, pr["version_id"]),
                )
        if notes is not None:
            cur = self._conn.execute(
                "UPDATE event_param_versions SET status = ?, notes = ? WHERE version_id = ?",
                (status, notes, version_id),
            )
        else:
            cur = self._conn.execute(
                "UPDATE event_param_versions SET status = ? WHERE version_id = ?",
                (status, version_id),
            )
        self._conn.commit()
        return cur.rowcount > 0
