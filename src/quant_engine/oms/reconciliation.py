"""Startup and WebSocket-reconnect ReconciliationEngine (Cases A / B / C / D)."""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from quant_engine.adapters.execution_base import (
    ExchangeOrder,
    ExchangePosition,
    ExecutionAdapter,
)
from quant_engine.adapters.notifier import (
    ConsoleNotifier,
    Notifier,
    format_perp_adopt_alert,
    format_perp_offline_close_alert,
    format_perp_order_alert,
)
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
    round_to_step,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.storage.sqlite_store import SQLiteStore

ZERO = Decimal("0")


AdoptedPlanFactory = Callable[[ExchangePosition, list[ExchangeOrder], int], TradePlan | None]


@dataclass(slots=True)
class ReconciliationReport:
    reason: str
    adopted_ghost_positions: list[str] = field(default_factory=list)
    settled_offline_closes: list[str] = field(default_factory=list)
    restored_sl_orders: list[str] = field(default_factory=list)
    restored_tp_orders: list[str] = field(default_factory=list)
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
        adopted_plan_factory: AdoptedPlanFactory | None = None,
        mode_label: str = "",
        default_leverage: Decimal | None = None,
    ) -> None:
        self._executor = executor
        self._oms = oms
        self._instruments = instruments
        self._cfg = config or ReconciliationConfig()
        self._store = store
        self._notifier = notifier or ConsoleNotifier()
        self._run_id = run_id
        self._adopted_plan_factory = adopted_plan_factory
        self._mode_label = mode_label
        self._default_leverage = default_leverage
        self.is_reconciling: bool = False

    def reconcile(self, reason: str, now_ts_ms: int) -> ReconciliationReport:
        """Enter RECONCILING lock, resolve all 4 divergence cases, and release lock."""
        self.is_reconciling = True
        report = ReconciliationReport(reason=reason)
        try:
            ex_positions = {p.symbol: p for p in self._executor.get_positions()}
            ex_orders = self._executor.get_open_orders()
            account_equity: Decimal | None = None
            try:
                eq_val = self._executor.get_account_equity()
                if eq_val > ZERO:
                    account_equity = eq_val
            except Exception:
                account_equity = None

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
                    self._handle_ghost_position(ex_pos, ex_orders, now_ts_ms, report, account_equity=account_equity)

            # Case B: Local has open position, exchange position is gone (Closed while offline)
            for symbol, local_list in list(local_open_by_symbol.items()):
                if symbol not in ex_positions:
                    for ctx in local_list:
                        self._handle_offline_close(ctx, now_ts_ms, report, account_equity=account_equity)

            # Case C: Exchange has position & local tracks it, but protective SL order is missing
            ex_sl_cids = {
                o.client_order_id
                for o in ex_orders
                if o.reduce_only and o.order_type is OrderType.STOP_MARKET
            }
            for symbol, ex_pos in ex_positions.items():
                local_list = local_open_by_symbol.get(symbol, [])
                multi_pos = len(local_list) > 1
                for ctx in local_list:
                    has_sl = (
                        (ctx.active_sl_order_id in ex_sl_cids)
                        if (multi_pos and ctx.active_sl_order_id)
                        else self._has_active_sl(symbol, ex_orders)
                    )
                    if not has_sl:
                        self._handle_missing_sl(ctx, ex_pos, now_ts_ms, report, account_equity=account_equity)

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
    def _find_active_sl(
        symbol: str, ex_orders: list[ExchangeOrder], pos_side: Side | None = None
    ) -> ExchangeOrder | None:
        matches = [
            o
            for o in ex_orders
            if o.symbol == symbol
            and o.reduce_only
            and o.order_type is OrderType.STOP_MARKET
            and (pos_side is None or o.side is pos_side.opposite)
        ]
        if not matches:
            return None
        return max(matches, key=lambda o: o.update_time_ms)

    @staticmethod
    def _find_active_tp(
        symbol: str, ex_orders: list[ExchangeOrder], pos_side: Side | None = None
    ) -> ExchangeOrder | None:
        matches = [
            o
            for o in ex_orders
            if o.symbol == symbol
            and o.reduce_only
            and o.order_type is OrderType.LIMIT
            and (pos_side is None or o.side is pos_side.opposite)
        ]
        if not matches:
            return None
        return max(matches, key=lambda o: o.update_time_ms)

    @staticmethod
    def _has_active_sl(symbol: str, ex_orders: list[ExchangeOrder]) -> bool:
        return ReconciliationEngine._find_active_sl(symbol, ex_orders) is not None

    @staticmethod
    def _is_protective_sl(side: Side, entry_price: Decimal, sl_price: Decimal | None) -> bool:
        if sl_price is None or sl_price <= ZERO:
            return False
        return (side is Side.LONG and sl_price < entry_price) or (
            side is Side.SHORT and sl_price > entry_price
        )

    def _resolve_leverage(self, ex_pos: ExchangePosition | None = None) -> tuple[Decimal | None, str]:
        if ex_pos is not None and ex_pos.leverage is not None and ex_pos.leverage > ZERO:
            return ex_pos.leverage, "交易所"
        if self._default_leverage is not None and self._default_leverage > ZERO:
            return self._default_leverage, "配置"
        return None, ""

    def _handle_ghost_position(
        self,
        ex_pos: ExchangePosition,
        ex_orders: list[ExchangeOrder],
        now_ts_ms: int,
        report: ReconciliationReport,
        account_equity: Decimal | None = None,
    ) -> None:
        lev, lev_src = self._resolve_leverage(ex_pos)
        inst = self._instruments.get(ex_pos.symbol)
        tick = inst.tick_size if inst else Decimal("0.1")
        existing_sl = self._find_active_sl(ex_pos.symbol, ex_orders, ex_pos.side)
        existing_tp = self._find_active_tp(ex_pos.symbol, ex_orders, ex_pos.side)

        adopted_plan: TradePlan | None = None
        if self._adopted_plan_factory is not None:
            adopted_plan = self._adopted_plan_factory(ex_pos, ex_orders, now_ts_ms)

        if adopted_plan is not None:
            adopted_by_strategy = True
            pos_id = f"adopt_{ex_pos.symbol}_{now_ts_ms}"
            plan = adopted_plan
            initial_sl = plan.initial_stop_loss
        else:
            adopted_by_strategy = False
            if ex_pos.side is Side.LONG:
                initial_sl = round_price_tick(
                    ex_pos.entry_price * (Decimal("1") - self._cfg.emergency_sl_pct), tick
                )
            else:
                initial_sl = round_price_tick(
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
                initial_stop_loss=initial_sl,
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
            current_stop_loss=initial_sl,
            open_ts=now_ts_ms,
            entry_rationale=plan.rationale,
        )

        # 1. Bind existing protective SL order or place a new one
        sl_failed = False
        if existing_sl is not None:
            ctx.active_sl_order_id = existing_sl.client_order_id
            if self._is_protective_sl(ex_pos.side, ex_pos.entry_price, existing_sl.stop_price):
                ctx.current_stop_loss = existing_sl.stop_price  # type: ignore[assignment]
            sl_status = f"reused:{ctx.current_stop_loss}"
        elif self._cfg.auto_place_emergency_sl:
            sl_cid = f"emg_sl_{ex_pos.symbol}_{now_ts_ms}"
            sl_order = OrderSpec(
                client_order_id=sl_cid,
                position_id=pos_id,
                symbol=ex_pos.symbol,
                side=ex_pos.side.opposite,
                purpose=OrderPurpose.INITIAL_SL,
                order_type=OrderType.STOP_MARKET,
                quantity=ex_pos.quantity,
                stop_price=ctx.current_stop_loss,
                reduce_only=True,
                ts_event=now_ts_ms,
                reason_code="ADOPT_SL_PROTECT" if adopted_by_strategy else "EMERGENCY_SL_PROTECT",
                reason_detail=(
                    f"策略 {plan.strategy_id} 接管已有仓位，补挂保护止损 {ctx.current_stop_loss}"
                    if adopted_by_strategy
                    else f"接管幽灵仓位，补挂应急止损 {ctx.current_stop_loss}"
                ),
            )
            try:
                self._executor.place_order(sl_order)
                ctx.active_sl_order_id = sl_cid
                if self._store is not None:
                    self._store.save_order(sl_order, run_id=self._run_id)
                report.restored_sl_orders.append(sl_cid)
                sl_status = f"placed:{ctx.current_stop_loss}"
            except Exception as exc:
                sl_failed = True
                sl_status = f"failed:{ctx.current_stop_loss}"
                err_title, err_body = format_perp_order_alert(
                    kind="sl_failed",
                    symbol=ex_pos.symbol,
                    side=ex_pos.side.value,
                    quantity=ex_pos.quantity,
                    price=ctx.current_stop_loss,
                    position_id=pos_id,
                    error=str(exc),
                    ts_event=now_ts_ms,
                    entry_price=ex_pos.entry_price,
                    equity=account_equity,
                    leverage=lev,
                    leverage_source=lev_src,
                )
                self._notifier.send(err_title, err_body, level="CRITICAL")
        else:
            sl_status = "none"

        # 2. Bind existing LIMIT TP order or place strategy TP when applicable
        tp_status = "none"
        policy = plan.exit_policy
        if existing_tp is not None:
            ctx.active_tp_order_id = existing_tp.client_order_id
            if policy.exit_mode is ExitMode.PARTIAL_THEN_TRAIL and policy.use_limit_partial_tp:
                ctx.partial_tp_order_id = existing_tp.client_order_id
            tp_status = f"reused:{existing_tp.price if existing_tp.price is not None else ''}"
        elif adopted_by_strategy:
            tp_order: OrderSpec | None = None
            is_partial_tp = False
            if policy.exit_mode is ExitMode.FIXED_LIMIT_TP and policy.take_profit_price is not None:
                tp_cid = f"adopt_tp_{ex_pos.symbol}_{now_ts_ms}"
                tp_order = OrderSpec(
                    client_order_id=tp_cid,
                    position_id=pos_id,
                    symbol=ex_pos.symbol,
                    side=ex_pos.side.opposite,
                    purpose=OrderPurpose.LIMIT_TP,
                    order_type=OrderType.LIMIT,
                    quantity=ex_pos.quantity,
                    price=policy.take_profit_price,
                    reduce_only=True,
                    ts_event=now_ts_ms,
                    reason_code="ADOPT_FIXED_LIMIT_TP",
                    reason_detail=f"策略 {plan.strategy_id} 接管已有仓位，补挂全仓限价止盈 {policy.take_profit_price}",
                )
            elif (
                policy.exit_mode is ExitMode.PARTIAL_THEN_TRAIL
                and policy.use_limit_partial_tp
                and policy.partial_tp_price is not None
                and policy.partial_close_pct > ZERO
                and inst is not None
            ):
                partial_qty = round_to_step(ex_pos.quantity * policy.partial_close_pct, inst.step_size)
                if ZERO < partial_qty < ex_pos.quantity:
                    is_partial_tp = True
                    tp_cid = f"adopt_tp_{ex_pos.symbol}_{now_ts_ms}"
                    tp_order = OrderSpec(
                        client_order_id=tp_cid,
                        position_id=pos_id,
                        symbol=ex_pos.symbol,
                        side=ex_pos.side.opposite,
                        purpose=OrderPurpose.LIMIT_TP,
                        order_type=OrderType.LIMIT,
                        quantity=partial_qty,
                        price=policy.partial_tp_price,
                        reduce_only=True,
                        ts_event=now_ts_ms,
                        reason_code="ADOPT_PARTIAL_LIMIT_TP",
                        reason_detail=(
                            f"策略 {plan.strategy_id} 接管已有仓位，补挂分批限价止盈 {policy.partial_tp_price}"
                        ),
                    )
            if tp_order is not None:
                try:
                    self._executor.place_order(tp_order)
                    ctx.active_tp_order_id = tp_order.client_order_id
                    if is_partial_tp:
                        ctx.partial_tp_order_id = tp_order.client_order_id
                    if self._store is not None:
                        self._store.save_order(tp_order, run_id=self._run_id)
                    report.restored_tp_orders.append(tp_order.client_order_id)
                    tp_status = f"placed:{tp_order.price}"
                except Exception as exc:
                    tp_status = f"failed:{tp_order.price}"
                    tp_err_title, tp_err_body = format_perp_order_alert(
                        kind="tp_failed",
                        symbol=ex_pos.symbol,
                        side=ex_pos.side.value,
                        quantity=tp_order.quantity,
                        price=tp_order.price,
                        position_id=pos_id,
                        error=str(exc),
                        ts_event=now_ts_ms,
                        entry_price=ex_pos.entry_price,
                        equity=account_equity,
                        leverage=lev,
                        leverage_source=lev_src,
                    )
                    self._notifier.send(tp_err_title, tp_err_body, level="WARNING")

        self._oms.positions[pos_id] = ctx
        report.adopted_ghost_positions.append(pos_id)
        adopt_title, adopt_body = format_perp_adopt_alert(
            mode_label=self._mode_label,
            adopted_by_strategy=adopted_by_strategy,
            strategy_id=plan.strategy_id,
            timeframe_label=plan.timeframe_pair,
            symbol=ex_pos.symbol,
            side=ex_pos.side.value,
            quantity=ex_pos.quantity,
            entry_price=ex_pos.entry_price,
            sl_status=sl_status,
            tp_status=tp_status,
            exit_mode=policy.exit_mode.value,
            ts_event=now_ts_ms,
            equity=account_equity,
            leverage=lev,
            leverage_source=lev_src,
        )
        level = ("CRITICAL" if sl_failed else "INFO") if adopted_by_strategy else "WARNING"
        self._notifier.send(adopt_title, adopt_body, level=level)

    def _handle_offline_close(
        self,
        ctx: PositionContext,
        now_ts_ms: int,
        report: ReconciliationReport,
        account_equity: Decimal | None = None,
    ) -> None:
        lev, lev_src = self._resolve_leverage()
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
        close_title, close_body = format_perp_offline_close_alert(
            mode_label=self._mode_label,
            symbol=ctx.plan.symbol,
            side=ctx.plan.side.value,
            position_id=ctx.position_id,
            entry_price=ctx.avg_entry_price,
            exit_price=weighted_px,
            net_pnl=net_pnl,
            realized_r=realized_r,
            total_fee=total_fee,
            close_ts=close_ts,
            quantity=qty,
            equity=account_equity,
            leverage=lev,
            leverage_source=lev_src,
        )
        self._notifier.send(close_title, close_body, level="INFO")

    def _handle_missing_sl(
        self,
        ctx: PositionContext,
        ex_pos: ExchangePosition,
        now_ts_ms: int,
        report: ReconciliationReport,
        account_equity: Decimal | None = None,
    ) -> None:
        lev, lev_src = self._resolve_leverage(ex_pos)
        if not self._cfg.auto_restore_missing_sl:
            miss_title, miss_body = format_perp_order_alert(
                kind="sl_missing",
                symbol=ex_pos.symbol,
                side=ex_pos.side.value,
                quantity=ex_pos.quantity,
                position_id=ctx.position_id,
                ts_event=now_ts_ms,
                entry_price=ex_pos.entry_price,
                equity=account_equity,
                leverage=lev,
                leverage_source=lev_src,
            )
            self._notifier.send(miss_title, miss_body, level="CRITICAL")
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
        res_title, res_body = format_perp_order_alert(
            kind="sl_restored",
            symbol=ex_pos.symbol,
            side=ex_pos.side.value,
            quantity=ex_pos.quantity,
            price=sl_price,
            position_id=ctx.position_id,
            ts_event=now_ts_ms,
            entry_price=ex_pos.entry_price,
            equity=account_equity,
            leverage=lev,
            leverage_source=lev_src,
        )
        self._notifier.send(res_title, res_body, level="WARNING")
