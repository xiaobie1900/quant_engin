"""Multi-position state machine keyed by position_id (Dict[PositionId, PositionContext])."""

from decimal import Decimal

from quant_engine.domain.enums import (
    CloseReason,
    ExitMode,
    OrderPurpose,
    OrderType,
    PositionState,
    Side,
)
from quant_engine.domain.models import (
    Bar,
    FillEvent,
    InstrumentSpec,
    OrderSpec,
    PositionContext,
    TradePlan,
    TradeRecord,
    round_price_tick,
    round_to_step,
)

ZERO = Decimal("0")


class PositionManager:
    """Manages position lifecycles, entry TTL, native SL/TP orders, trailing, and MFE/MAE."""

    def __init__(self, instruments: dict[str, InstrumentSpec]) -> None:
        self._instruments = instruments
        self.positions: dict[str, PositionContext] = {}
        self._seq: int = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    def active_positions(self) -> dict[str, PositionContext]:
        return {
            pid: ctx
            for pid, ctx in self.positions.items()
            if ctx.state not in (PositionState.CLOSED, PositionState.IDLE)
        }

    def submit_plan(self, plan: TradePlan, quantity: Decimal, ts_event: int) -> tuple[PositionContext, OrderSpec]:
        position_id = self._next_id("pos")
        ctx = PositionContext(
            position_id=position_id,
            plan=plan,
            quantity=quantity,
            state=PositionState.PENDING_ENTRY,
            current_stop_loss=plan.initial_stop_loss,
        )
        entry_order_id = self._next_id("ord")
        ctx.active_entry_order_id = entry_order_id
        self.positions[position_id] = ctx

        order = OrderSpec(
            client_order_id=entry_order_id,
            position_id=position_id,
            symbol=plan.symbol,
            side=plan.side,
            purpose=OrderPurpose.ENTRY,
            order_type=plan.entry_spec.order_type,
            quantity=quantity,
            price=plan.entry_spec.entry_price if plan.entry_spec.order_type is OrderType.LIMIT else None,
            stop_price=plan.entry_spec.entry_price if plan.entry_spec.order_type is OrderType.STOP_MARKET else None,
            reduce_only=False,
            ts_event=ts_event,
        )
        return ctx, order

    def on_fill(
        self, fill: FillEvent
    ) -> tuple[list[OrderSpec], list[str], TradeRecord | None]:
        """Handle an execution fill and return (new_orders, cancel_order_ids, closed_trade)."""
        ctx = self.positions.get(fill.position_id)
        if ctx is None:
            return [], [], None

        ctx.total_fee += fill.fee
        new_orders: list[OrderSpec] = []
        cancel_ids: list[str] = []

        if fill.purpose is OrderPurpose.ENTRY:
            ctx.state = PositionState.OPEN_INITIAL
            ctx.filled_qty = fill.quantity
            ctx.avg_entry_price = fill.fill_price
            ctx.open_ts = fill.ts_event
            ctx.active_entry_order_id = None

            # Immediately place exchange-native protective stop-loss
            sl_id = self._next_id("ord")
            ctx.active_sl_order_id = sl_id
            new_orders.append(
                OrderSpec(
                    client_order_id=sl_id,
                    position_id=ctx.position_id,
                    symbol=ctx.plan.symbol,
                    side=ctx.plan.side.opposite,
                    purpose=OrderPurpose.INITIAL_SL,
                    order_type=OrderType.STOP_MARKET,
                    quantity=ctx.filled_qty,
                    stop_price=ctx.current_stop_loss,
                    reduce_only=True,
                    ts_event=fill.ts_event,
                )
            )

            # Place FixedLimitTP if configured
            tp_price = ctx.plan.exit_policy.take_profit_price
            if ctx.plan.exit_policy.exit_mode is ExitMode.FIXED_LIMIT_TP and tp_price is not None:
                tp_id = self._next_id("ord")
                ctx.active_tp_order_id = tp_id
                new_orders.append(
                    OrderSpec(
                        client_order_id=tp_id,
                        position_id=ctx.position_id,
                        symbol=ctx.plan.symbol,
                        side=ctx.plan.side.opposite,
                        purpose=OrderPurpose.LIMIT_TP,
                        order_type=OrderType.LIMIT,
                        quantity=ctx.filled_qty,
                        price=tp_price,
                        reduce_only=True,
                        ts_event=fill.ts_event,
                    )
                )
            return new_orders, cancel_ids, None

        # Exit / partial exit fill
        remaining = ctx.filled_qty - fill.quantity
        if ctx.plan.side is Side.LONG:
            pnl_piece = (fill.fill_price - ctx.avg_entry_price) * fill.quantity
        else:
            pnl_piece = (ctx.avg_entry_price - fill.fill_price) * fill.quantity
        ctx.realized_partial_pnl += pnl_piece

        if remaining > ZERO:
            ctx.filled_qty = remaining
            return new_orders, cancel_ids, None

        # Position fully closed
        ctx.filled_qty = ZERO
        ctx.state = PositionState.CLOSED
        if ctx.active_sl_order_id and ctx.active_sl_order_id != fill.client_order_id:
            cancel_ids.append(ctx.active_sl_order_id)
        if ctx.active_tp_order_id and ctx.active_tp_order_id != fill.client_order_id:
            cancel_ids.append(ctx.active_tp_order_id)
        ctx.active_sl_order_id = None
        ctx.active_tp_order_id = None

        if ctx.close_reason is None:
            if fill.purpose is OrderPurpose.INITIAL_SL:
                ctx.close_reason = CloseReason.INITIAL_SL
            elif fill.purpose is OrderPurpose.TRAIL_SL:
                ctx.close_reason = CloseReason.TRAILING_SL
            elif fill.purpose is OrderPurpose.LIMIT_TP:
                ctx.close_reason = CloseReason.LIMIT_TP
            else:
                ctx.close_reason = CloseReason.MANUAL

        gross_pnl = ctx.realized_partial_pnl
        net_pnl = gross_pnl - ctx.total_fee
        initial_risk = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss) * ctx.quantity
        realized_r = (net_pnl / initial_risk) if initial_risk > ZERO else ZERO

        trade = TradeRecord(
            position_id=ctx.position_id,
            symbol=ctx.plan.symbol,
            side=ctx.plan.side,
            open_scenario=ctx.plan.scenario_tag,
            open_ts=ctx.open_ts,
            close_ts=fill.ts_event,
            close_reason=ctx.close_reason,
            gross_pnl=gross_pnl,
            total_fee=ctx.total_fee,
            net_pnl=net_pnl,
            realized_r=realized_r,
            mfe_r=ctx.mfe_r,
            mae_r=ctx.mae_r,
        )
        return new_orders, cancel_ids, trade

    def on_5m_bar(
        self, bar: Bar, recent_bars: list[Bar]
    ) -> tuple[list[OrderSpec], list[str]]:
        """Update pending TTL, MFE/MAE, TargetThenTrail, PremiseInvalidation, and TimeStop."""
        new_orders: list[OrderSpec] = []
        cancel_ids: list[str] = []
        instrument = self._instruments.get(bar.symbol)

        for ctx in list(self.positions.values()):
            if ctx.plan.symbol != bar.symbol:
                continue

            if ctx.state is PositionState.PENDING_ENTRY:
                ctx.bars_waited += 1
                cancel_px = ctx.plan.entry_spec.cancel_if_price_breaks
                structure_broken = False
                if cancel_px is not None:
                    if ctx.plan.side is Side.LONG and bar.low <= cancel_px:
                        structure_broken = True
                    elif ctx.plan.side is Side.SHORT and bar.high >= cancel_px:
                        structure_broken = True

                if structure_broken or ctx.bars_waited >= ctx.plan.entry_spec.ttl_bars:
                    if ctx.active_entry_order_id:
                        cancel_ids.append(ctx.active_entry_order_id)
                    ctx.active_entry_order_id = None
                    ctx.state = PositionState.CLOSED
                    ctx.close_reason = CloseReason.MANUAL
                continue

            if ctx.state not in (PositionState.OPEN_INITIAL, PositionState.OPEN_TRAILING):
                continue

            ctx.bars_held += 1
            risk_per_unit = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss)
            if risk_per_unit > ZERO:
                if ctx.plan.side is Side.LONG:
                    fav_r = (bar.high - ctx.avg_entry_price) / risk_per_unit
                    adv_r = (bar.low - ctx.avg_entry_price) / risk_per_unit
                else:
                    fav_r = (ctx.avg_entry_price - bar.low) / risk_per_unit
                    adv_r = (ctx.avg_entry_price - bar.high) / risk_per_unit
                ctx.mfe_r = max(ctx.mfe_r, fav_r)
                ctx.mae_r = min(ctx.mae_r, adv_r)

            policy = ctx.plan.exit_policy

            # Premise invalidation: strong opposing bar against entry thesis
            if policy.enable_premise_invalidation and ctx.bars_held <= 4 and bar.range > ZERO:
                strong_opposing = (
                    (ctx.plan.side is Side.LONG and bar.is_bearish and bar.close < ctx.avg_entry_price and (bar.body / bar.range) > Decimal("0.7"))
                    or (ctx.plan.side is Side.SHORT and bar.is_bullish and bar.close > ctx.avg_entry_price and (bar.body / bar.range) > Decimal("0.7"))
                )
                if strong_opposing:
                    ctx.state = PositionState.CLOSING
                    ctx.close_reason = CloseReason.PREMISE_INVALID
                    if ctx.active_sl_order_id:
                        cancel_ids.append(ctx.active_sl_order_id)
                    if ctx.active_tp_order_id:
                        cancel_ids.append(ctx.active_tp_order_id)
                    new_orders.append(
                        OrderSpec(
                            client_order_id=self._next_id("ord"),
                            position_id=ctx.position_id,
                            symbol=bar.symbol,
                            side=ctx.plan.side.opposite,
                            purpose=OrderPurpose.CLOSE,
                            order_type=OrderType.MARKET,
                            quantity=ctx.filled_qty,
                            reduce_only=True,
                            ts_event=bar.ts_close,
                        )
                    )
                    continue

            # Time stop
            if policy.time_stop_bars is not None and ctx.bars_held >= policy.time_stop_bars and ctx.mfe_r < Decimal("0.5"):
                ctx.state = PositionState.CLOSING
                ctx.close_reason = CloseReason.TIME_STOP
                if ctx.active_sl_order_id:
                    cancel_ids.append(ctx.active_sl_order_id)
                if ctx.active_tp_order_id:
                    cancel_ids.append(ctx.active_tp_order_id)
                new_orders.append(
                    OrderSpec(
                        client_order_id=self._next_id("ord"),
                        position_id=ctx.position_id,
                        symbol=bar.symbol,
                        side=ctx.plan.side.opposite,
                        purpose=OrderPurpose.CLOSE,
                        order_type=OrderType.MARKET,
                        quantity=ctx.filled_qty,
                        reduce_only=True,
                        ts_event=bar.ts_close,
                    )
                )
                continue

            # TargetThenTrail transition & trailing SL update
            if policy.exit_mode is ExitMode.TARGET_THEN_TRAIL and instrument is not None:
                if ctx.state is PositionState.OPEN_INITIAL and ctx.mfe_r >= policy.trail_trigger_r:
                    ctx.state = PositionState.OPEN_TRAILING
                    ctx.trailing_activated = True
                    # Optional partial close
                    if policy.partial_close_pct > ZERO:
                        partial_qty = round_to_step(ctx.filled_qty * policy.partial_close_pct, instrument.step_size)
                        if ZERO < partial_qty < ctx.filled_qty:
                            new_orders.append(
                                OrderSpec(
                                    client_order_id=self._next_id("ord"),
                                    position_id=ctx.position_id,
                                    symbol=bar.symbol,
                                    side=ctx.plan.side.opposite,
                                    purpose=OrderPurpose.LIMIT_TP,
                                    order_type=OrderType.MARKET,
                                    quantity=partial_qty,
                                    reduce_only=True,
                                    ts_event=bar.ts_close,
                                )
                            )
                    if policy.move_to_breakeven_on_trigger:
                        be_sl = round_price_tick(ctx.avg_entry_price, instrument.tick_size)
                        if (ctx.plan.side is Side.LONG and be_sl > ctx.current_stop_loss) or (
                            ctx.plan.side is Side.SHORT and be_sl < ctx.current_stop_loss
                        ):
                            ctx.current_stop_loss = be_sl
                            if ctx.active_sl_order_id:
                                cancel_ids.append(ctx.active_sl_order_id)
                            sl_id = self._next_id("ord")
                            ctx.active_sl_order_id = sl_id
                            new_orders.append(
                                OrderSpec(
                                    client_order_id=sl_id,
                                    position_id=ctx.position_id,
                                    symbol=bar.symbol,
                                    side=ctx.plan.side.opposite,
                                    purpose=OrderPurpose.TRAIL_SL,
                                    order_type=OrderType.STOP_MARKET,
                                    quantity=ctx.filled_qty,
                                    stop_price=ctx.current_stop_loss,
                                    reduce_only=True,
                                    ts_event=bar.ts_close,
                                )
                            )

                elif ctx.state is PositionState.OPEN_TRAILING and len(recent_bars) >= policy.trail_lookback_bars:
                    lookback = recent_bars[-policy.trail_lookback_bars :]
                    if ctx.plan.side is Side.LONG:
                        candidate_sl = round_price_tick(min(b.low for b in lookback), instrument.tick_size)
                        should_move = candidate_sl > ctx.current_stop_loss
                    else:
                        candidate_sl = round_price_tick(max(b.high for b in lookback), instrument.tick_size)
                        should_move = candidate_sl < ctx.current_stop_loss
                    if should_move:
                        ctx.current_stop_loss = candidate_sl
                        if ctx.active_sl_order_id:
                            cancel_ids.append(ctx.active_sl_order_id)
                        sl_id = self._next_id("ord")
                        ctx.active_sl_order_id = sl_id
                        new_orders.append(
                            OrderSpec(
                                client_order_id=sl_id,
                                position_id=ctx.position_id,
                                symbol=bar.symbol,
                                side=ctx.plan.side.opposite,
                                purpose=OrderPurpose.TRAIL_SL,
                                order_type=OrderType.STOP_MARKET,
                                quantity=ctx.filled_qty,
                                stop_price=ctx.current_stop_loss,
                                reduce_only=True,
                                ts_event=bar.ts_close,
                            )
                        )

        return new_orders, cancel_ids
