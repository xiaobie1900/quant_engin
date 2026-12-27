"""Multi-position state machine keyed by position_id (Dict[PositionId, PositionContext])."""

import json
from decimal import Decimal

from quant_engine.domain.enums import (
    CloseReason,
    ExitMode,
    OrderPurpose,
    OrderType,
    PositionState,
    Side,
    TrailMode,
)
from quant_engine.domain.models import (
    Bar,
    DecisionRationale,
    FillEvent,
    InstrumentSpec,
    OrderSpec,
    PositionContext,
    TradePlan,
    TradeRecord,
    round_price_tick,
    round_to_step,
)
from quant_engine.strategy.ports import AdvisorActionKind, PositionAdvice, PositionAdvisor

ZERO = Decimal("0")


class PositionManager:
    """Manages position lifecycles, entry TTL, native SL/TP orders, structure trailing, and MFE/MAE."""

    def __init__(
        self,
        instruments: dict[str, InstrumentSpec],
        advisor: PositionAdvisor | None = None,
    ) -> None:
        self._instruments = instruments
        self._advisor = advisor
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

    def submit_plan(
        self, plan: TradePlan, quantity: Decimal, ts_event: int
    ) -> tuple[PositionContext, OrderSpec]:
        position_id = self._next_id("pos")
        ctx = PositionContext(
            position_id=position_id,
            plan=plan,
            quantity=quantity,
            state=PositionState.PENDING_ENTRY,
            current_stop_loss=plan.initial_stop_loss,
            entry_rationale=plan.rationale,
        )
        entry_order_id = self._next_id("ord")
        ctx.active_entry_order_id = entry_order_id
        self.positions[position_id] = ctx

        reason_code = (
            plan.rationale.entry.code
            if plan.rationale and plan.rationale.entry
            else f"{plan.scenario_tag}_ENTRY"
        )
        reason_detail = (
            plan.rationale.entry.summary
            if plan.rationale and plan.rationale.entry
            else (plan.notes or f"{plan.scenario_tag} 入场挂单")
        )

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
            reason_code=reason_code,
            reason_detail=reason_detail,
        )
        return ctx, order

    def reject_pending_entry(self, position_id: str, reason: str = "") -> bool:
        """Roll back a PENDING_ENTRY position when exchange entry order placement fails."""
        ctx = self.positions.get(position_id)
        if ctx is None or ctx.state is not PositionState.PENDING_ENTRY:
            return False
        ctx.active_entry_order_id = None
        ctx.state = PositionState.CLOSED
        ctx.close_reason = CloseReason.MANUAL
        ctx.exit_rationale = DecisionRationale(
            code="ENTRY_ORDER_REJECTED",
            summary=f"开仓挂单提交失败，已回滚本地待成交状态: {reason}" if reason else "开仓挂单提交失败，已回滚本地待成交状态",
        )
        return True

    def _replace_sl_order(
        self,
        ctx: PositionContext,
        new_sl_price: Decimal,
        quantity: Decimal,
        purpose: OrderPurpose,
        ts_event: int,
        reason_code: str,
        reason_detail: str,
    ) -> tuple[OrderSpec, list[str]]:
        cancel_ids: list[str] = []
        if ctx.active_sl_order_id:
            cancel_ids.append(ctx.active_sl_order_id)
        ctx.current_stop_loss = new_sl_price
        sl_id = self._next_id("ord")
        ctx.active_sl_order_id = sl_id
        order = OrderSpec(
            client_order_id=sl_id,
            position_id=ctx.position_id,
            symbol=ctx.plan.symbol,
            side=ctx.plan.side.opposite,
            purpose=purpose,
            order_type=OrderType.STOP_MARKET,
            quantity=quantity,
            stop_price=new_sl_price,
            reduce_only=True,
            ts_event=ts_event,
            reason_code=reason_code,
            reason_detail=reason_detail,
        )
        return order, cancel_ids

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
        instrument = self._instruments.get(ctx.plan.symbol)

        if fill.purpose is OrderPurpose.ENTRY:
            ctx.state = PositionState.OPEN_INITIAL
            ctx.filled_qty = fill.quantity
            ctx.avg_entry_price = fill.fill_price
            ctx.open_ts = fill.ts_event
            ctx.active_entry_order_id = None

            # 1. Immediately place exchange-native protective stop-loss
            sl_reason_code = (
                ctx.plan.rationale.stop_loss.code
                if ctx.plan.rationale and ctx.plan.rationale.stop_loss
                else "INITIAL_SL_PROTECT"
            )
            sl_reason_detail = (
                ctx.plan.rationale.stop_loss.summary
                if ctx.plan.rationale and ctx.plan.rationale.stop_loss
                else f"入场成交后挂初始保护止损 {ctx.current_stop_loss}"
            )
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
                    reason_code=sl_reason_code,
                    reason_detail=sl_reason_detail,
                )
            )

            policy = ctx.plan.exit_policy
            # 2a. Full FixedLimitTP if configured
            tp_price = policy.take_profit_price
            if policy.exit_mode is ExitMode.FIXED_LIMIT_TP and tp_price is not None:
                tp_id = self._next_id("ord")
                ctx.active_tp_order_id = tp_id
                tp_detail = (
                    ctx.plan.rationale.take_profit.summary
                    if ctx.plan.rationale and ctx.plan.rationale.take_profit
                    else f"挂全仓限价止盈 {tp_price}"
                )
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
                        reason_code="FIXED_LIMIT_TP",
                        reason_detail=tp_detail,
                    )
                )

            # 2b. Real server-side partial LIMIT TP (Maker fee, zero slippage)
            elif (
                policy.exit_mode is ExitMode.PARTIAL_THEN_TRAIL
                and policy.use_limit_partial_tp
                and policy.partial_tp_price is not None
                and policy.partial_close_pct > ZERO
                and instrument is not None
            ):
                partial_qty = round_to_step(ctx.filled_qty * policy.partial_close_pct, instrument.step_size)
                if ZERO < partial_qty < ctx.filled_qty:
                    tp_id = self._next_id("ord")
                    ctx.active_tp_order_id = tp_id
                    ctx.partial_tp_order_id = tp_id
                    new_orders.append(
                        OrderSpec(
                            client_order_id=tp_id,
                            position_id=ctx.position_id,
                            symbol=ctx.plan.symbol,
                            side=ctx.plan.side.opposite,
                            purpose=OrderPurpose.LIMIT_TP,
                            order_type=OrderType.LIMIT,
                            quantity=partial_qty,
                            price=policy.partial_tp_price,
                            reduce_only=True,
                            ts_event=fill.ts_event,
                            reason_code="PARTIAL_LIMIT_TP",
                            reason_detail=(
                                f"入场后挂{int(policy.partial_close_pct * 100)}%仓位Maker限价分批止盈({policy.partial_tp_price})"
                            ),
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
            # Partial LIMIT TP filled: transition to OPEN_TRAILING & resize/move SL to breakeven
            if fill.client_order_id == ctx.partial_tp_order_id or fill.purpose is OrderPurpose.LIMIT_TP:
                ctx.partial_tp_filled = True
                if ctx.active_tp_order_id == fill.client_order_id:
                    ctx.active_tp_order_id = None
                ctx.partial_tp_order_id = None
                ctx.state = PositionState.OPEN_TRAILING
                ctx.trailing_activated = True

                policy = ctx.plan.exit_policy
                target_sl = ctx.current_stop_loss
                sl_code = "RESIZE_SL_AFTER_PARTIAL"
                sl_detail = f"分批止盈成交，余仓({remaining})止损同步减量"

                if policy.move_to_breakeven_on_trigger and instrument is not None:
                    risk_per_unit = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss)
                    fee_buf = risk_per_unit * policy.be_fee_buffer_r
                    raw_be = (
                        ctx.avg_entry_price + fee_buf
                        if ctx.plan.side is Side.LONG
                        else ctx.avg_entry_price - fee_buf
                    )
                    be_sl = round_price_tick(raw_be, instrument.tick_size)
                    if (ctx.plan.side is Side.LONG and be_sl > target_sl) or (
                        ctx.plan.side is Side.SHORT and be_sl < target_sl
                    ):
                        target_sl = be_sl
                        ctx.breakeven_moved = True
                        sl_code = "MOVE_SL_BE_AFTER_PARTIAL"
                        sl_detail = f"分批止盈成交，余仓({remaining})止损移至保本含费位({be_sl})"

                sl_order, sl_cancels = self._replace_sl_order(
                    ctx=ctx,
                    new_sl_price=target_sl,
                    quantity=remaining,
                    purpose=OrderPurpose.TRAIL_SL,
                    ts_event=fill.ts_event,
                    reason_code=sl_code,
                    reason_detail=sl_detail,
                )
                cancel_ids.extend(sl_cancels)
                new_orders.append(sl_order)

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
        ctx.partial_tp_order_id = None

        if ctx.close_reason is None:
            if fill.purpose is OrderPurpose.INITIAL_SL:
                ctx.close_reason = CloseReason.INITIAL_SL
            elif fill.purpose is OrderPurpose.TRAIL_SL:
                ctx.close_reason = CloseReason.TRAILING_SL
            elif fill.purpose is OrderPurpose.LIMIT_TP:
                ctx.close_reason = CloseReason.LIMIT_TP
            else:
                ctx.close_reason = CloseReason.MANUAL

        if ctx.exit_rationale is None:
            exit_summary_map = {
                CloseReason.INITIAL_SL: f"触及初始止损位({fill.fill_price})离场",
                CloseReason.TRAILING_SL: f"触及保本/追踪止损位({fill.fill_price})离场",
                CloseReason.LIMIT_TP: f"触及限价止盈目标({fill.fill_price})离场",
                CloseReason.PREMISE_INVALID: "开仓前提失效主动平仓",
                CloseReason.TIME_STOP: "持仓超时无进展时间止损",
                CloseReason.RISK_KILL: "风控熔断强平",
                CloseReason.MANUAL: "手动/系统平仓",
            }
            ctx.exit_rationale = DecisionRationale(
                code=f"EXIT_{ctx.close_reason.value}",
                summary=exit_summary_map.get(ctx.close_reason, ctx.close_reason.value),
                evidence={"fill_price": str(fill.fill_price), "bars_held": str(ctx.bars_held)},
            )

        gross_pnl = ctx.realized_partial_pnl
        net_pnl = gross_pnl - ctx.total_fee
        initial_risk = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss) * ctx.quantity
        realized_r = (net_pnl / initial_risk) if initial_risk > ZERO else ZERO
        fee_r_cost = (ctx.total_fee / initial_risk) if initial_risk > ZERO else ZERO

        entry_rat_json = (
            json.dumps(ctx.entry_rationale.to_dict(), ensure_ascii=False)
            if ctx.entry_rationale is not None
            else "{}"
        )
        exit_rat_json = (
            json.dumps(ctx.exit_rationale.to_dict(), ensure_ascii=False)
            if ctx.exit_rationale is not None
            else "{}"
        )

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
            strategy_id=ctx.plan.strategy_id,
            strategy_version=ctx.plan.strategy_version,
            timeframe_pair=ctx.plan.timeframe_pair,
            entry_rationale_json=entry_rat_json,
            exit_rationale_json=exit_rat_json,
            fee_r_cost=fee_r_cost,
        )
        return new_orders, cancel_ids, trade

    @staticmethod
    def _detect_confirmed_swing(recent_bars: list[Bar], side: Side) -> Decimal | None:
        """Detect a lag-confirmed 5-bar fractal swing low (LONG) or high (SHORT) without lookahead."""
        if len(recent_bars) < 5:
            return None
        window = recent_bars[-5:]
        pivot = window[2]
        if side is Side.LONG:
            if all(pivot.low < b.low for i, b in enumerate(window) if i != 2):
                return pivot.low
        else:
            if all(pivot.high > b.high for i, b in enumerate(window) if i != 2):
                return pivot.high
        return None

    def _apply_advice(
        self,
        ctx: PositionContext,
        advice: PositionAdvice,
        bar: Bar,
        instrument: InstrumentSpec,
    ) -> tuple[list[OrderSpec], list[str]]:
        """Execute a strategy-side PositionAdvice directive with strict stop-tightening guards."""
        new_orders: list[OrderSpec] = []
        cancel_ids: list[str] = []
        reason_code = advice.reason_code or f"ADVISOR_{advice.action.value}"
        reason_detail = advice.reason_detail or reason_code

        if advice.action is AdvisorActionKind.EXIT_NOW:
            ctx.state = PositionState.CLOSING
            ctx.close_reason = (
                CloseReason.TIME_STOP if "TIME_STOP" in reason_code.upper() else CloseReason.PREMISE_INVALID
            )
            ctx.exit_rationale = DecisionRationale(
                code=reason_code,
                summary=reason_detail,
                evidence=dict(advice.evidence),
            )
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
                    reason_code=reason_code,
                    reason_detail=reason_detail,
                )
            )
            return new_orders, cancel_ids

        if advice.target_price is None:
            return new_orders, cancel_ids

        candidate_sl = round_price_tick(advice.target_price, instrument.tick_size)
        if ctx.plan.side is Side.LONG:
            is_tighter = candidate_sl > ctx.current_stop_loss and candidate_sl < bar.close
        else:
            is_tighter = candidate_sl < ctx.current_stop_loss and candidate_sl > bar.close

        if not is_tighter:
            return new_orders, cancel_ids

        if advice.action is AdvisorActionKind.MOVE_TO_BE:
            ctx.breakeven_moved = True
            ctx.trailing_activated = True
            ctx.state = PositionState.OPEN_TRAILING
        elif advice.action is AdvisorActionKind.TRAIL_TO:
            ctx.trailing_activated = True
            ctx.state = PositionState.OPEN_TRAILING

        sl_order, sl_cancels = self._replace_sl_order(
            ctx=ctx,
            new_sl_price=candidate_sl,
            quantity=ctx.filled_qty,
            purpose=OrderPurpose.TRAIL_SL,
            ts_event=bar.ts_close,
            reason_code=reason_code,
            reason_detail=reason_detail,
        )
        cancel_ids.extend(sl_cancels)
        new_orders.append(sl_order)
        return new_orders, cancel_ids

    def on_5m_bar(
        self,
        bar: Bar,
        recent_bars: list[Bar],
        advisor: PositionAdvisor | None = None,
    ) -> tuple[list[OrderSpec], list[str]]:
        """Backward-compatible alias delegating to timeframe-agnostic on_bar()."""
        return self.on_bar(bar, recent_bars, advisor=advisor)

    def on_bar(
        self,
        bar: Bar,
        recent_bars: list[Bar],
        advisor: PositionAdvisor | None = None,
        timeframe_filter: str | None = None,
    ) -> tuple[list[OrderSpec], list[str]]:
        """Update pending TTL, MFE/MAE, advisor hook (if registered), or legacy trailing/stops.

        When ``timeframe_filter`` is provided (multi-TF per-symbol mode), only positions whose
        ``plan.timeframe_pair`` matches ``timeframe_filter`` are updated, preventing fast TF bars
        from polluting slower TF positions' bars_held counts or advisor state.
        """
        new_orders: list[OrderSpec] = []
        cancel_ids: list[str] = []
        instrument = self._instruments.get(bar.symbol)
        active_advisor = advisor if advisor is not None else self._advisor

        for ctx in list(self.positions.values()):
            if ctx.plan.symbol != bar.symbol:
                continue
            if timeframe_filter is not None and ctx.plan.timeframe_pair != timeframe_filter:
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

            # Strategy-side PositionAdvisor hook: when registered, delegates open-position management to strategy
            if active_advisor is not None and instrument is not None:
                advice = active_advisor.advise(ctx, bar, instrument)
                if advice is not None:
                    adv_orders, adv_cancels = self._apply_advice(ctx, advice, bar, instrument)
                    new_orders.extend(adv_orders)
                    cancel_ids.extend(adv_cancels)
                continue

            policy = ctx.plan.exit_policy

            # Premise invalidation
            if policy.enable_premise_invalidation and bar.range > ZERO:
                if ctx.plan.strategy_id == "pa_v1_mvp":
                    # Preserve exact MVP single-bar premise invalidation for zero regression
                    if ctx.bars_held <= 4:
                        strong_opposing = (
                            (
                                ctx.plan.side is Side.LONG
                                and bar.is_bearish
                                and bar.close < ctx.avg_entry_price
                                and (bar.body / bar.range) > Decimal("0.7")
                            )
                            or (
                                ctx.plan.side is Side.SHORT
                                and bar.is_bullish
                                and bar.close > ctx.avg_entry_price
                                and (bar.body / bar.range) > Decimal("0.7")
                            )
                        )
                        if strong_opposing:
                            ctx.state = PositionState.CLOSING
                            ctx.close_reason = CloseReason.PREMISE_INVALID
                            ctx.exit_rationale = DecisionRationale(
                                code="PREMISE_INVALID_MVP",
                                summary="开仓后4根K线内出现反向强实体，前提失效平仓",
                            )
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
                                    reason_code="PREMISE_INVALID",
                                    reason_detail="反向强实体导致前提失效市价平仓",
                                )
                            )
                            continue
                else:
                    # PA_V2 upgraded premise invalidation: require consecutive adverse structural bars
                    if ctx.bars_held <= 6 and not ctx.partial_tp_filled:
                        adverse_bar = (
                            (
                                ctx.plan.side is Side.LONG
                                and bar.is_bearish
                                and bar.close < ctx.avg_entry_price
                                and (bar.body / bar.range) >= Decimal("0.55")
                            )
                            or (
                                ctx.plan.side is Side.SHORT
                                and bar.is_bullish
                                and bar.close > ctx.avg_entry_price
                                and (bar.body / bar.range) >= Decimal("0.55")
                            )
                        )
                        if adverse_bar:
                            ctx.consecutive_adverse_bars += 1
                        else:
                            ctx.consecutive_adverse_bars = 0

                        if ctx.consecutive_adverse_bars >= max(2, policy.premise_invalid_bars):
                            ctx.state = PositionState.CLOSING
                            ctx.close_reason = CloseReason.PREMISE_INVALID
                            ctx.exit_rationale = DecisionRationale(
                                code="PREMISE_INVALID_CONSECUTIVE",
                                summary=f"连续{ctx.consecutive_adverse_bars}根强反向K线跌破成本区，结构前提失效平仓",
                                evidence={"adverse_bars": str(ctx.consecutive_adverse_bars)},
                            )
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
                                    reason_code="PREMISE_INVALID_CONSECUTIVE",
                                    reason_detail=ctx.exit_rationale.summary,
                                )
                            )
                            continue

            # Time stop
            if (
                policy.time_stop_bars is not None
                and ctx.bars_held >= policy.time_stop_bars
                and ctx.mfe_r < Decimal("0.5")
            ):
                ctx.state = PositionState.CLOSING
                ctx.close_reason = CloseReason.TIME_STOP
                ctx.exit_rationale = DecisionRationale(
                    code="TIME_STOP_STAGNANT",
                    summary=f"持仓达{ctx.bars_held}根K线且最大浮盈({ctx.mfe_r:.2f}R)<0.5R，触发时间止损",
                    evidence={"bars_held": str(ctx.bars_held), "mfe_r": f"{ctx.mfe_r:.2f}"},
                )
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
                        reason_code="TIME_STOP",
                        reason_detail=ctx.exit_rationale.summary,
                    )
                )
                continue

            if instrument is None:
                continue

            # Legacy MVP TargetThenTrail
            if policy.exit_mode is ExitMode.TARGET_THEN_TRAIL:
                if ctx.state is PositionState.OPEN_INITIAL and ctx.mfe_r >= policy.trail_trigger_r:
                    ctx.state = PositionState.OPEN_TRAILING
                    ctx.trailing_activated = True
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
                                    reason_code="MVP_PARTIAL_CLOSE",
                                    reason_detail=f"浮盈达{policy.trail_trigger_r}R触发分批平仓",
                                )
                            )
                    if policy.move_to_breakeven_on_trigger:
                        be_sl = round_price_tick(ctx.avg_entry_price, instrument.tick_size)
                        if (ctx.plan.side is Side.LONG and be_sl > ctx.current_stop_loss) or (
                            ctx.plan.side is Side.SHORT and be_sl < ctx.current_stop_loss
                        ):
                            sl_order, sl_cancels = self._replace_sl_order(
                                ctx=ctx,
                                new_sl_price=be_sl,
                                quantity=ctx.filled_qty,
                                purpose=OrderPurpose.TRAIL_SL,
                                ts_event=bar.ts_close,
                                reason_code="MOVE_SL_BREAKEVEN",
                                reason_detail=f"浮盈达{policy.trail_trigger_r}R移损保本({be_sl})",
                            )
                            cancel_ids.extend(sl_cancels)
                            new_orders.append(sl_order)

                elif ctx.state is PositionState.OPEN_TRAILING and len(recent_bars) >= policy.trail_lookback_bars:
                    lookback = recent_bars[-policy.trail_lookback_bars :]
                    if ctx.plan.side is Side.LONG:
                        candidate_sl = round_price_tick(min(b.low for b in lookback), instrument.tick_size)
                        should_move = candidate_sl > ctx.current_stop_loss
                    else:
                        candidate_sl = round_price_tick(max(b.high for b in lookback), instrument.tick_size)
                        should_move = candidate_sl < ctx.current_stop_loss
                    if should_move:
                        sl_order, sl_cancels = self._replace_sl_order(
                            ctx=ctx,
                            new_sl_price=candidate_sl,
                            quantity=ctx.filled_qty,
                            purpose=OrderPurpose.TRAIL_SL,
                            ts_event=bar.ts_close,
                            reason_code="TRAIL_SL_BAR_EXTREME",
                            reason_detail=f"按近{policy.trail_lookback_bars}根K线极值追踪止损至{candidate_sl}",
                        )
                        cancel_ids.extend(sl_cancels)
                        new_orders.append(sl_order)

            # PA_V2 PARTIAL_THEN_TRAIL and STRUCTURE_TRAIL
            elif policy.exit_mode in (ExitMode.PARTIAL_THEN_TRAIL, ExitMode.STRUCTURE_TRAIL):
                # 1. Move to breakeven + fee buffer once MFE reaches be_trigger_r
                if (
                    not ctx.breakeven_moved
                    and policy.move_to_breakeven_on_trigger
                    and ctx.mfe_r >= policy.be_trigger_r
                    and risk_per_unit > ZERO
                ):
                    fee_buf = risk_per_unit * policy.be_fee_buffer_r
                    raw_be = (
                        ctx.avg_entry_price + fee_buf
                        if ctx.plan.side is Side.LONG
                        else ctx.avg_entry_price - fee_buf
                    )
                    be_sl = round_price_tick(raw_be, instrument.tick_size)
                    ctx.state = PositionState.OPEN_TRAILING
                    ctx.trailing_activated = True
                    ctx.breakeven_moved = True
                    if (ctx.plan.side is Side.LONG and be_sl > ctx.current_stop_loss) or (
                        ctx.plan.side is Side.SHORT and be_sl < ctx.current_stop_loss
                    ):
                        sl_order, sl_cancels = self._replace_sl_order(
                            ctx=ctx,
                            new_sl_price=be_sl,
                            quantity=ctx.filled_qty,
                            purpose=OrderPurpose.TRAIL_SL,
                            ts_event=bar.ts_close,
                            reason_code="MOVE_SL_BREAKEVEN",
                            reason_detail=f"浮盈达{policy.be_trigger_r}R，移损至保本含费位({be_sl})",
                        )
                        cancel_ids.extend(sl_cancels)
                        new_orders.append(sl_order)
                        continue

                # 2. Trailing stop updates once in OPEN_TRAILING
                if ctx.state is PositionState.OPEN_TRAILING:
                    if policy.trail_mode is TrailMode.STRUCTURE_SWING:
                        swing_px = self._detect_confirmed_swing(recent_bars, ctx.plan.side)
                        if swing_px is not None:
                            candidate_sl = round_price_tick(swing_px, instrument.tick_size)
                            if ctx.plan.side is Side.LONG:
                                should_move = candidate_sl > ctx.current_stop_loss and candidate_sl < bar.close
                                if should_move:
                                    ctx.confirmed_swing_low = candidate_sl
                            else:
                                should_move = candidate_sl < ctx.current_stop_loss and candidate_sl > bar.close
                                if should_move:
                                    ctx.confirmed_swing_high = candidate_sl
                            if should_move:
                                sl_order, sl_cancels = self._replace_sl_order(
                                    ctx=ctx,
                                    new_sl_price=candidate_sl,
                                    quantity=ctx.filled_qty,
                                    purpose=OrderPurpose.TRAIL_SL,
                                    ts_event=bar.ts_close,
                                    reason_code="TRAIL_SL_NEW_SWING",
                                    reason_detail=f"形成新确认波段结构极值({candidate_sl})，上移追踪止损",
                                )
                                cancel_ids.extend(sl_cancels)
                                new_orders.append(sl_order)
                    elif len(recent_bars) >= policy.trail_lookback_bars:
                        lookback = recent_bars[-policy.trail_lookback_bars :]
                        if ctx.plan.side is Side.LONG:
                            candidate_sl = round_price_tick(min(b.low for b in lookback), instrument.tick_size)
                            should_move = candidate_sl > ctx.current_stop_loss
                        else:
                            candidate_sl = round_price_tick(max(b.high for b in lookback), instrument.tick_size)
                            should_move = candidate_sl < ctx.current_stop_loss
                        if should_move:
                            sl_order, sl_cancels = self._replace_sl_order(
                                ctx=ctx,
                                new_sl_price=candidate_sl,
                                quantity=ctx.filled_qty,
                                purpose=OrderPurpose.TRAIL_SL,
                                ts_event=bar.ts_close,
                                reason_code="TRAIL_SL_BAR_EXTREME",
                                reason_detail=f"按近{policy.trail_lookback_bars}根K线极值追踪止损至{candidate_sl}",
                            )
                            cancel_ids.extend(sl_cancels)
                            new_orders.append(sl_order)

        return new_orders, cancel_ids
