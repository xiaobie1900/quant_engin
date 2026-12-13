"""PortfolioRiskGate: 6-stage pre-trade validation and risk-based position sizing."""

from decimal import Decimal

from quant_engine.config import RiskConfig
from quant_engine.domain.enums import ExitMode, OrderType, PositionState, RiskDecision, Side, SignalSource
from quant_engine.domain.models import (
    AccountState,
    FeeProfile,
    InstrumentSpec,
    PositionContext,
    RiskEvaluation,
    TradePlan,
    round_to_step,
)
from quant_engine.strategy.htf_context import KeyZoneRegistry
from quant_engine.strategy.ports import KeyZoneOpposingAdapter, OpposingLevelProvider

ZERO = Decimal("0")


class PortfolioRiskGate:
    """Enforces 6 hard risk checks on every TradePlan regardless of signal source."""

    def __init__(self, config: RiskConfig, instruments: dict[str, InstrumentSpec]) -> None:
        self._cfg = config
        self._instruments = instruments
        self._seen_signals: set[str] = set()

    def evaluate(
        self,
        plan: TradePlan,
        account: AccountState,
        active_positions: dict[str, PositionContext],
        zone_registry: KeyZoneRegistry | None = None,
        current_price: Decimal = ZERO,
        now_ts_ms: int = 0,
        opposing_level_provider: OpposingLevelProvider | None = None,
    ) -> RiskEvaluation:
        # 1. Deduplication & staleness
        if plan.signal_id in self._seen_signals:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="DUPLICATE_SIGNAL")
        self._seen_signals.add(plan.signal_id)

        if plan.source is SignalSource.TV_WEBHOOK:
            if (now_ts_ms - plan.ts_event) > self._cfg.max_signal_staleness_ms:
                return RiskEvaluation(RiskDecision.REJECTED, reject_reason="STALE_WEBHOOK_SIGNAL")

        instrument = self._instruments.get(plan.symbol)
        if instrument is None:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="UNKNOWN_SYMBOL")

        # 2. Daily circuit breaker
        if account.daily_halted or account.equity <= ZERO:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="DAILY_HALT")
        if account.daily_realized_pnl <= -(account.equity * self._cfg.daily_loss_limit_pct):
            account.daily_halted = True
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="DAILY_LOSS_LIMIT")
        if account.consecutive_losses >= self._cfg.max_consecutive_losses:
            account.daily_halted = True
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="MAX_CONSECUTIVE_LOSSES")

        # 3. Minimum stop-loss distance (fee/slippage guard)
        entry_price = plan.entry_spec.entry_price
        stop_dist = plan.stop_distance
        if entry_price <= ZERO or stop_dist <= ZERO:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="INVALID_SL_DISTANCE")
        sl_pct = stop_dist / entry_price
        if sl_pct < self._cfg.min_stop_loss_pct:
            return RiskEvaluation(
                RiskDecision.REJECTED,
                reject_reason="SL_TOO_TIGHT",
                details={"sl_pct": f"{sl_pct:.5f}", "min_sl_pct": str(self._cfg.min_stop_loss_pct)},
            )

        # 3b. Phase 2 friction-to-risk gate (estimated round-trip fee + slippage vs 1R)
        fee_profile = instrument.fee_profile or FeeProfile()
        slip_rate = fee_profile.slippage_bps / Decimal("10000")
        entry_cost_rate = (
            fee_profile.maker_fee_rate
            if plan.entry_spec.order_type is OrderType.LIMIT
            else (fee_profile.taker_fee_rate + slip_rate)
        )
        # Worst-case exit is protective SL (taker + slippage), or maker for fixed limit TP average
        exit_cost_rate = (
            fee_profile.maker_fee_rate
            if plan.exit_policy.exit_mode is ExitMode.FIXED_LIMIT_TP
            else (fee_profile.taker_fee_rate + slip_rate)
        )
        round_trip_cost_pct = entry_cost_rate + exit_cost_rate
        fee_to_risk_ratio = round_trip_cost_pct / sl_pct
        if (
            ZERO < self._cfg.max_fee_to_risk_ratio < Decimal("1")
            and fee_to_risk_ratio > self._cfg.max_fee_to_risk_ratio
        ):
            return RiskEvaluation(
                RiskDecision.REJECTED,
                reject_reason="FEE_TO_RISK_TOO_HIGH",
                fee_to_risk_ratio=fee_to_risk_ratio,
                details={
                    "fee_to_risk_ratio": f"{fee_to_risk_ratio:.4f}",
                    "max_fee_to_risk_ratio": str(self._cfg.max_fee_to_risk_ratio),
                    "sl_pct": f"{sl_pct:.5f}",
                },
            )

        # 4. R:R space via OpposingLevelProvider (falls back to legacy zone_registry or plan TP)
        provider = opposing_level_provider
        if provider is None and zone_registry is not None:
            provider = KeyZoneOpposingAdapter(zone_registry)

        estimated_rr = Decimal("99")
        if provider is not None:
            opposing = provider.nearest_opposing_level(plan.side, entry_price)
            if opposing is not None:
                room = (opposing.low - entry_price) if plan.side is Side.LONG else (entry_price - opposing.high)
                if room <= ZERO:
                    return RiskEvaluation(RiskDecision.REJECTED, reject_reason="BLOCKED_BY_HTF_ZONE")
                estimated_rr = room / stop_dist
                if estimated_rr < self._cfg.min_rr_ratio:
                    return RiskEvaluation(
                        RiskDecision.REJECTED,
                        reject_reason="INSUFFICIENT_RR_SPACE",
                        estimated_rr=estimated_rr,
                    )
        else:
            # No opposing level provider: evaluate R:R using the plan's own take-profit target
            plan_tp = plan.exit_policy.take_profit_price or plan.exit_policy.partial_tp_price
            if plan_tp is not None:
                room = (plan_tp - entry_price) if plan.side is Side.LONG else (entry_price - plan_tp)
                if room <= ZERO:
                    return RiskEvaluation(RiskDecision.REJECTED, reject_reason="INSUFFICIENT_RR_SPACE")
                estimated_rr = room / stop_dist
                if estimated_rr < self._cfg.min_rr_ratio:
                    return RiskEvaluation(
                        RiskDecision.REJECTED,
                        reject_reason="INSUFFICIENT_RR_SPACE",
                        estimated_rr=estimated_rr,
                    )

        # 5. Risk-based position sizing + leverage/minNotional caps
        risk_amount = account.equity * self._cfg.risk_per_trade_pct
        raw_qty = risk_amount / stop_dist
        max_notional_qty = (account.equity * self._cfg.max_leverage) / entry_price
        qty = round_to_step(min(raw_qty, max_notional_qty), instrument.step_size)
        if qty <= ZERO or (qty * entry_price) < instrument.min_notional:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="BELOW_MIN_NOTIONAL")

        actual_risk = qty * stop_dist
        actual_risk_pct = actual_risk / account.equity

        # 6. Concurrency & portfolio / correlation risk caps
        open_states = {
            PositionState.PENDING_ENTRY,
            PositionState.OPEN_INITIAL,
            PositionState.OPEN_TRAILING,
            PositionState.CLOSING,
        }
        symbol_positions = [
            p for p in active_positions.values() if p.plan.symbol == plan.symbol and p.state in open_states
        ]
        if len(symbol_positions) >= self._cfg.max_positions_per_symbol:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="MAX_POSITIONS_PER_SYMBOL")
        if not self._cfg.allow_hedge and any(p.plan.side is not plan.side for p in symbol_positions):
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="HEDGE_NOT_ALLOWED")

        total_open_risk = ZERO
        corr_open_risk = ZERO
        target_group = instrument.correlation_group
        for pos in active_positions.values():
            if pos.state not in open_states:
                continue
            pos_qty = pos.filled_qty if pos.filled_qty > ZERO else pos.quantity
            pos_entry = pos.avg_entry_price if pos.avg_entry_price > ZERO else pos.plan.entry_spec.entry_price
            pos_sl = pos.current_stop_loss if pos.current_stop_loss > ZERO else pos.plan.initial_stop_loss
            # Potential loss if SL is hit (0 if SL already trailed past entry in profit)
            if pos.plan.side is Side.LONG:
                pos_risk = max(ZERO, (pos_entry - pos_sl) * pos_qty)
            else:
                pos_risk = max(ZERO, (pos_sl - pos_entry) * pos_qty)
            total_open_risk += pos_risk

            pos_inst = self._instruments.get(pos.plan.symbol)
            if pos_inst is not None and pos_inst.correlation_group == target_group and pos.plan.side is plan.side:
                corr_open_risk += pos_risk

        if ((total_open_risk + actual_risk) / account.equity) > self._cfg.max_portfolio_risk_pct:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="PORTFOLIO_RISK_CAP")

        if ((corr_open_risk + actual_risk) / account.equity) > self._cfg.max_correlated_risk_pct:
            return RiskEvaluation(RiskDecision.REJECTED, reject_reason="CORRELATED_RISK_CAP")

        return RiskEvaluation(
            decision=RiskDecision.APPROVED,
            approved_quantity=qty,
            estimated_rr=estimated_rr,
            risk_amount=actual_risk,
            fee_to_risk_ratio=fee_to_risk_ratio,
            details={
                "sl_pct": f"{sl_pct:.5f}",
                "fee_to_risk_ratio": f"{fee_to_risk_ratio:.4f}",
                "estimated_rr": f"{estimated_rr:.2f}",
                "risk_pct": f"{actual_risk_pct:.4f}",
            },
        )
