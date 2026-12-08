"""Startup and WebSocket-reconnect ReconciliationEngine (Cases A / B / C / D)."""

from dataclasses import dataclass, field
from decimal import Decimal

from quant_engine.adapters.execution_base import (
    ExchangeOrder,
    ExchangePosition,
    ExecutionAdapter,
)
from quant_engine.adapters.notifier import ConsoleNotifier, Notifier
from quant_engine.config import ReconciliationConfig
from quant_engine.domain.enums import (
    CloseReason,
    ExitMode,
    MarketRegime,
    OrderPurpose,
    OrderType,
    PositionState,
    Side,
    SignalSource,
)
from quant_engine.domain.models import (
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    OrderSpec,
    PositionContext,
    TradePlan,
    TradeRecord,
    round_price_tick,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.storage.sqlite_store import SQLiteStore

ZERO = Decimal("0")


@dataclass(slots=True)
class ReconciliationReport:
    reason: str
    adopted_ghost_positions: list[str] = field(default_factory=list)
    settled_offline_closes: list[str] = field(default_factory=list)
    restored_sl_orders: list[str] = field(default_factory=list)
    canceled_stale_orders: list[str] = field(default_factory=list)


class ReconciliationEngine:
    """Reconciles local PositionManager & SQLite state against exchange truth ledger."""

    def __init__(
        self,
        executor: ExecutionAdapter,
        oms: PositionManager,
        instruments: dict[str, InstrumentSpec],
        config: ReconciliationConfig | None = None,
        store: SQLiteStore | None = None,
        notifier: Notifier | None = None,
        run_id: str = "default",
    ) -> None:
        self._executor = executor
        self._oms = oms
        self._instruments = instruments
        self._cfg = config or ReconciliationConfig()
        self._store = store
        self._notifier = notifier or ConsoleNotifier()
        self._run_id = run_id
        self.is_reconciling: bool = False

    def reconcile(self, reason: str, now_ts_ms: int) -> ReconciliationReport:
        """Enter RECONCILING lock, resolve all 4 divergence cases, and release lock."""
        self.is_reconciling = True
        report = ReconciliationReport(reason=reason)
        try:
            ex_positions = {p.symbol: p for p in self._executor.get_positions()}
            ex_orders = self._executor.get_open_orders()

            open_states = {PositionState.OPEN_INITIAL, PositionState.OPEN_TRAILING, PositionState.CLOSING}
            local_open_by_symbol: dict[str, list[PositionContext]] = {}
            tracked_pending_ids: set[str] = set()

            for ctx in self._oms.positions.values():
                if ctx.state in open_states:
                    local_open_by_symbol.setdefault(ctx.plan.symbol, []).append(ctx)
                elif ctx.state is PositionState.PENDING_ENTRY and ctx.active_entry_order_id:
                    tracked_pending_ids.add(ctx.active_entry_order_id)

            # Case A: Exchange has position, local has none (Ghost Position)
            for symbol, ex_pos in ex_positions.items():
                if symbol not in local_open_by_symbol:
                    self._handle_ghost_position(ex_pos, ex_orders, now_ts_ms, report)

            # Case B: Local has open position, exchange position is gone (Closed while offline)
            for symbol, local_list in list(local_open_by_symbol.items()):
                if symbol not in ex_positions:
                    for ctx in local_list:
                        self._handle_offline_close(ctx, now_ts_ms, report)

            # Case C: Exchange has position & local tracks it, but protective SL order is missing
            for symbol, ex_pos in ex_positions.items():
                for ctx in local_open_by_symbol.get(symbol, []):
                    if not self._has_active_sl(symbol, ex_orders):
                        self._handle_missing_sl(ctx, ex_pos, now_ts_ms, report)

            # Case D: Stale or untracked entry orders resting on exchange
            for ex_ord in ex_orders:
                if ex_ord.reduce_only:
                    continue
                if ex_ord.client_order_id not in tracked_pending_ids:
                    self._executor.cancel_order(ex_ord.symbol, ex_ord.client_order_id)
                    report.canceled_stale_orders.append(ex_ord.client_order_id)

            return report
        finally:
            self.is_reconciling = False

    @staticmethod
    def _has_active_sl(symbol: str, ex_orders: list[ExchangeOrder]) -> bool:
        return any(
            o.symbol == symbol and o.reduce_only and o.order_type is OrderType.STOP_MARKET
            for o in ex_orders
        )

    def _handle_ghost_position(
        self,
        ex_pos: ExchangePosition,
        ex_orders: list[ExchangeOrder],
        now_ts_ms: int,
        report: ReconciliationReport,
    ) -> None:
        inst = self._instruments.get(ex_pos.symbol)
        tick = inst.tick_size if inst else Decimal("0.1")
        if ex_pos.side is Side.LONG:
            emergency_sl = round_price_tick(
                ex_pos.entry_price * (Decimal("1") - self._cfg.emergency_sl_pct), tick
            )
        else:
            emergency_sl = round_price_tick(
                ex_pos.entry_price * (Decimal("1") + self._cfg.emergency_sl_pct), tick
            )

        pos_id = f"ghost_{ex_pos.symbol}_{now_ts_ms}"
        plan = TradePlan(
            signal_id=f"reconcile_{pos_id}",
            symbol=ex_pos.symbol,
            side=ex_pos.side,
            scenario_tag="RECONCILED_GHOST",
            source=SignalSource.PYTHON_PA,
            ts_event=now_ts_ms,
            entry_spec=EntrySpec(OrderType.MARKET, ex_pos.entry_price),
            initial_stop_loss=emergency_sl,
            exit_policy=ExitPolicySpec(ExitMode.TARGET_THEN_TRAIL),
            regime=MarketRegime.RANGE_SWEEP,
        )
        ctx = PositionContext(
            position_id=pos_id,
            plan=plan,
            quantity=ex_pos.quantity,
            state=PositionState.OPEN_INITIAL,
            filled_qty=ex_pos.quantity,
            avg_entry_price=ex_pos.entry_price,
            current_stop_loss=emergency_sl,
            open_ts=now_ts_ms,
        )

        if not self._has_active_sl(ex_pos.symbol, ex_orders) and self._cfg.auto_place_emergency_sl:
            sl_cid = f"emg_sl_{ex_pos.symbol}_{now_ts_ms}"
            sl_order = OrderSpec(
                client_order_id=sl_cid,
                position_id=pos_id,
                symbol=ex_pos.symbol,
                side=ex_pos.side.opposite,
                purpose=OrderPurpose.INITIAL_SL,
                order_type=OrderType.STOP_MARKET,
                quantity=ex_pos.quantity,
                stop_price=emergency_sl,
                reduce_only=True,
                ts_event=now_ts_ms,
            )
            self._executor.place_order(sl_order)
            ctx.active_sl_order_id = sl_cid
            if self._store is not None:
                self._store.save_order(sl_order, run_id=self._run_id)
            report.restored_sl_orders.append(sl_cid)

        self._oms.positions[pos_id] = ctx
        report.adopted_ghost_positions.append(pos_id)
        self._notifier.send(
            "对账告警: 发现并接管幽灵仓位",
            f"symbol={ex_pos.symbol} side={ex_pos.side.value} qty={ex_pos.quantity} entry={ex_pos.entry_price} emergency_sl={emergency_sl}",
            level="WARNING",
        )

    def _handle_offline_close(
        self, ctx: PositionContext, now_ts_ms: int, report: ReconciliationReport
    ) -> None:
        trades = self._executor.get_user_trades(ctx.plan.symbol, start_time_ms=ctx.open_ts)
        closing_side = ctx.plan.side.opposite
        exit_trades = [t for t in trades if t.side is closing_side]

        if exit_trades:
            total_qty = sum((t.quantity for t in exit_trades), ZERO)
            weighted_px = (
                sum((t.price * t.quantity for t in exit_trades), ZERO) / total_qty
                if total_qty > ZERO
                else ctx.avg_entry_price
            )
            exit_fee = sum((t.fee for t in exit_trades), ZERO)
            close_ts = max(t.ts_event for t in exit_trades)
        else:
            weighted_px = ctx.current_stop_loss or ctx.avg_entry_price
            exit_fee = ZERO
            close_ts = now_ts_ms

        qty = ctx.filled_qty if ctx.filled_qty > ZERO else ctx.quantity
        gross_pnl = (
            (weighted_px - ctx.avg_entry_price) * qty
            if ctx.plan.side is Side.LONG
            else (ctx.avg_entry_price - weighted_px) * qty
        ) + ctx.realized_partial_pnl
        total_fee = ctx.total_fee + exit_fee
        net_pnl = gross_pnl - total_fee
        init_risk = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss) * ctx.quantity
        realized_r = (net_pnl / init_risk) if init_risk > ZERO else ZERO

        ctx.filled_qty = ZERO
        ctx.state = PositionState.CLOSED
        ctx.active_sl_order_id = None
        ctx.active_tp_order_id = None
        ctx.close_reason = CloseReason.INITIAL_SL if net_pnl <= ZERO else CloseReason.LIMIT_TP

        record = TradeRecord(
            position_id=ctx.position_id,
            symbol=ctx.plan.symbol,
            side=ctx.plan.side,
            open_scenario=ctx.plan.scenario_tag,
            open_ts=ctx.open_ts,
            close_ts=close_ts,
            close_reason=ctx.close_reason,
            gross_pnl=gross_pnl,
            total_fee=total_fee,
            net_pnl=net_pnl,
            realized_r=realized_r,
            mfe_r=ctx.mfe_r,
            mae_r=ctx.mae_r,
        )
        if self._store is not None:
            self._store.save_trade(record, run_id=self._run_id)
        report.settled_offline_closes.append(ctx.position_id)
        self._notifier.send(
            "对账结算: 断线期间已平仓",
            f"position={ctx.position_id} symbol={ctx.plan.symbol} net_pnl={net_pnl:.2f} realized_r={realized_r:.2f}",
            level="INFO",
        )

    def _handle_missing_sl(
        self,
        ctx: PositionContext,
        ex_pos: ExchangePosition,
        now_ts_ms: int,
        report: ReconciliationReport,
    ) -> None:
        if not self._cfg.auto_restore_missing_sl:
            self._notifier.send(
                "对账告警: 原生止损单丢失（未开启自动补单）",
                f"position={ctx.position_id} symbol={ex_pos.symbol}",
                level="CRITICAL",
            )
            return

        sl_price = ctx.current_stop_loss if ctx.current_stop_loss > ZERO else ctx.plan.initial_stop_loss
        sl_cid = f"restore_sl_{ctx.position_id}_{now_ts_ms}"
        sl_order = OrderSpec(
            client_order_id=sl_cid,
            position_id=ctx.position_id,
            symbol=ex_pos.symbol,
            side=ex_pos.side.opposite,
            purpose=OrderPurpose.INITIAL_SL,
            order_type=OrderType.STOP_MARKET,
            quantity=ex_pos.quantity,
            stop_price=sl_price,
            reduce_only=True,
            ts_event=now_ts_ms,
        )
        self._executor.place_order(sl_order)
        ctx.active_sl_order_id = sl_cid
        if self._store is not None:
            self._store.save_order(sl_order, run_id=self._run_id)
        report.restored_sl_orders.append(sl_cid)
        self._notifier.send(
            "对账补单: 已恢复原生止损单",
            f"position={ctx.position_id} symbol={ex_pos.symbol} stop_price={sl_price}",
            level="WARNING",
        )
