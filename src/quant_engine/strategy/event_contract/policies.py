"""Four hot-swappable redundant EventExecutionPolicy implementations for 15m Event Contracts.

1. ANCHOR_5050_HOLD   : Anchor near 50:50 (~$0.50), enter on high-conviction P_win, hold to expiry.
2. DYNAMIC_EDGE_HOLD  : Dynamic net-EV entry across [0.28, 0.72] odds, hold to expiry.
3. INTRA_WINDOW_SWING : Intra-window mispricing swing with early Maker TP / structural SL.
4. HYBRID_ENSEMBLE    : 50:50 primary + intra-window discount sniper + catastrophe early protection.
"""

from decimal import Decimal
from typing import Protocol
from uuid import uuid4

from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventOrderBookQuote,
    EventOutcome,
    EventSignalPlan,
    GateEventFeeModel,
    ONE,
    ZERO,
)
from quant_engine.strategy.event_contract.config import EventStrategyConfig


class EventExecutionPolicy(Protocol):
    """Unified hot-swappable execution policy contract."""

    mode: EventExecutionMode

    def evaluate_entry(
        self,
        *,
        symbol: str,
        minute_in_window: int,
        quote: EventOrderBookQuote,
        prob_up: float,
        agreement: float,
        config: EventStrategyConfig,
        fee_model: GateEventFeeModel,
        regime_tag: str = "NEUTRAL",
        top_factors: dict[str, float] | None = None,
    ) -> EventSignalPlan | None:
        ...


def _best_side_decision(
    *,
    quote: EventOrderBookQuote,
    prob_up: float,
    is_maker: bool,
    fee_model: GateEventFeeModel,
) -> tuple[EventOutcome, Decimal, Decimal, Decimal]:
    """Select the higher net-EV outcome side (UP vs DOWN).

    Returns (outcome, entry_price, model_prob_win, net_ev_per_share).
    """
    p_up = Decimal(f"{prob_up:.6f}")
    p_dn = ONE - p_up

    # Maker enters at bid/mid (0% fee); Taker crosses ask (+ 0.07*p*(1-p) fee)
    up_price = quote.up_bid if is_maker else quote.up_ask
    dn_price = quote.down_bid if is_maker else quote.down_ask

    up_eff = fee_model.effective_cost_per_share(up_price, is_maker=is_maker)
    dn_eff = fee_model.effective_cost_per_share(dn_price, is_maker=is_maker)

    ev_up = p_up - up_eff
    ev_dn = p_dn - dn_eff

    if ev_up >= ev_dn:
        return EventOutcome.UP, up_price, p_up, ev_up
    return EventOutcome.DOWN, dn_price, p_dn, ev_dn


class Anchor5050HoldPolicy:
    """Mode A: Enter near 50:50 odds ($0.47-$0.53) on high calibrated P_win; hold cleanly to expiry."""

    mode = EventExecutionMode.ANCHOR_5050_HOLD

    def evaluate_entry(
        self,
        *,
        symbol: str,
        minute_in_window: int,
        quote: EventOrderBookQuote,
        prob_up: float,
        agreement: float,
        config: EventStrategyConfig,
        fee_model: GateEventFeeModel,
        regime_tag: str = "NEUTRAL",
        top_factors: dict[str, float] | None = None,
    ) -> EventSignalPlan | None:
        if minute_in_window not in config.allowed_entry_minutes:
            return None
        if Decimal(f"{agreement:.4f}") < config.min_model_agreement:
            return None

        outcome, entry_price, prob_win, net_ev = _best_side_decision(
            quote=quote,
            prob_up=prob_up,
            is_maker=config.use_maker_entry,
            fee_model=fee_model,
        )
        if not (config.anchor_price_min <= entry_price <= config.anchor_price_max):
            return None
        if prob_win < config.min_prob_win or net_ev < config.min_ev_per_share:
            return None

        return EventSignalPlan(
            signal_id=f"ev_{uuid4().hex[:12]}",
            symbol=symbol,
            window_start_ts=quote.window_start_ts,
            window_end_ts=quote.window_end_ts,
            ts_event=quote.ts_event,
            minute_in_window=minute_in_window,
            outcome=outcome,
            execution_mode=self.mode,
            settlement_track=config.settlement_track,
            is_maker_entry=config.use_maker_entry,
            limit_price=entry_price,
            model_prob_win=prob_win,
            market_implied_prob=entry_price,
            net_ev_per_share=net_ev,
            confidence_agreement=Decimal(f"{agreement:.4f}"),
            early_tp_price=None,
            early_sl_price=None,
            regime_tag=regime_tag,
            top_factors=top_factors or {},
            rationale_summary=(
                f"50:50锚定持有({outcome.value}) @ {entry_price} | "
                f"P_win={prob_win:.3f}, EV=+{net_ev:.3f}/sh, 共识={agreement:.2f}"
            ),
        )


class DynamicEdgeHoldPolicy:
    """Mode B: Enter across [dynamic_price_min, dynamic_price_max] whenever net EV >= threshold; hold to expiry."""

    mode = EventExecutionMode.DYNAMIC_EDGE_HOLD

    def evaluate_entry(
        self,
        *,
        symbol: str,
        minute_in_window: int,
        quote: EventOrderBookQuote,
        prob_up: float,
        agreement: float,
        config: EventStrategyConfig,
        fee_model: GateEventFeeModel,
        regime_tag: str = "NEUTRAL",
        top_factors: dict[str, float] | None = None,
    ) -> EventSignalPlan | None:
        if minute_in_window not in config.allowed_entry_minutes:
            return None
        if Decimal(f"{agreement:.4f}") < config.min_model_agreement:
            return None

        outcome, entry_price, prob_win, net_ev = _best_side_decision(
            quote=quote,
            prob_up=prob_up,
            is_maker=config.use_maker_entry,
            fee_model=fee_model,
        )
        if not (config.dynamic_price_min <= entry_price <= config.dynamic_price_max):
            return None
        if net_ev < config.min_ev_per_share:
            return None
        # Require sensible positive ROI relative to stake cost
        if entry_price > Decimal("0.55") and prob_win < max(config.min_prob_win, entry_price + config.min_ev_per_share):
            return None

        return EventSignalPlan(
            signal_id=f"ev_{uuid4().hex[:12]}",
            symbol=symbol,
            window_start_ts=quote.window_start_ts,
            window_end_ts=quote.window_end_ts,
            ts_event=quote.ts_event,
            minute_in_window=minute_in_window,
            outcome=outcome,
            execution_mode=self.mode,
            settlement_track=config.settlement_track,
            is_maker_entry=config.use_maker_entry,
            limit_price=entry_price,
            model_prob_win=prob_win,
            market_implied_prob=entry_price,
            net_ev_per_share=net_ev,
            confidence_agreement=Decimal(f"{agreement:.4f}"),
            early_tp_price=None,
            early_sl_price=None,
            regime_tag=regime_tag,
            top_factors=top_factors or {},
            rationale_summary=(
                f"全赔率动态Edge({outcome.value}) @ {entry_price} | "
                f"P_win={prob_win:.3f}, EV=+{net_ev:.3f}/sh"
            ),
        )


class IntraWindowSwingPolicy:
    """Mode C: Intra-window mispricing sniper with explicit early TP and early SL levels."""

    mode = EventExecutionMode.INTRA_WINDOW_SWING

    def evaluate_entry(
        self,
        *,
        symbol: str,
        minute_in_window: int,
        quote: EventOrderBookQuote,
        prob_up: float,
        agreement: float,
        config: EventStrategyConfig,
        fee_model: GateEventFeeModel,
        regime_tag: str = "NEUTRAL",
        top_factors: dict[str, float] | None = None,
    ) -> EventSignalPlan | None:
        if minute_in_window not in config.allowed_entry_minutes or minute_in_window > 11:
            return None
        if Decimal(f"{agreement:.4f}") < config.min_model_agreement:
            return None

        outcome, entry_price, prob_win, net_ev = _best_side_decision(
            quote=quote,
            prob_up=prob_up,
            is_maker=config.use_maker_entry,
            fee_model=fee_model,
        )
        if not (config.dynamic_price_min <= entry_price <= config.dynamic_price_max):
            return None
        if net_ev < config.min_ev_per_share:
            return None

        tp_price = fee_model.round_price(min(entry_price + config.early_tp_gain, Decimal("0.92")))
        sl_price = fee_model.round_price(max(entry_price - config.early_sl_drop, Decimal("0.08")))
        return EventSignalPlan(
            signal_id=f"ev_{uuid4().hex[:12]}",
            symbol=symbol,
            window_start_ts=quote.window_start_ts,
            window_end_ts=quote.window_end_ts,
            ts_event=quote.ts_event,
            minute_in_window=minute_in_window,
            outcome=outcome,
            execution_mode=self.mode,
            settlement_track=config.settlement_track,
            is_maker_entry=config.use_maker_entry,
            limit_price=entry_price,
            model_prob_win=prob_win,
            market_implied_prob=entry_price,
            net_ev_per_share=net_ev,
            confidence_agreement=Decimal(f"{agreement:.4f}"),
            early_tp_price=tp_price,
            early_sl_price=sl_price,
            regime_tag=regime_tag,
            top_factors=top_factors or {},
            rationale_summary=(
                f"盘中波段({outcome.value}) @ {entry_price} | TP={tp_price}, SL={sl_price}, EV=+{net_ev:.3f}"
            ),
        )


class HybridEnsemblePolicy:
    """Mode D: 50:50 open primary + intra-window discount sniper + catastrophe early SL."""

    mode = EventExecutionMode.HYBRID_ENSEMBLE

    def __init__(self) -> None:
        self._anchor = Anchor5050HoldPolicy()
        self._dynamic = DynamicEdgeHoldPolicy()

    def evaluate_entry(
        self,
        *,
        symbol: str,
        minute_in_window: int,
        quote: EventOrderBookQuote,
        prob_up: float,
        agreement: float,
        config: EventStrategyConfig,
        fee_model: GateEventFeeModel,
        regime_tag: str = "NEUTRAL",
        top_factors: dict[str, float] | None = None,
    ) -> EventSignalPlan | None:
        if minute_in_window == 0:
            base_plan = self._anchor.evaluate_entry(
                symbol=symbol,
                minute_in_window=minute_in_window,
                quote=quote,
                prob_up=prob_up,
                agreement=agreement,
                config=config,
                fee_model=fee_model,
                regime_tag=regime_tag,
                top_factors=top_factors,
            )
            if base_plan is None:
                return None
            # Attach catastrophe-only early stop loss (deep adverse blow-out) while preserving hold-to-expiry profit
            catastrophe_sl = fee_model.round_price(max(base_plan.limit_price - Decimal("0.32"), Decimal("0.10")))
            return EventSignalPlan(
                signal_id=base_plan.signal_id,
                symbol=base_plan.symbol,
                window_start_ts=base_plan.window_start_ts,
                window_end_ts=base_plan.window_end_ts,
                ts_event=base_plan.ts_event,
                minute_in_window=base_plan.minute_in_window,
                outcome=base_plan.outcome,
                execution_mode=self.mode,
                settlement_track=base_plan.settlement_track,
                is_maker_entry=base_plan.is_maker_entry,
                limit_price=base_plan.limit_price,
                model_prob_win=base_plan.model_prob_win,
                market_implied_prob=base_plan.market_implied_prob,
                net_ev_per_share=base_plan.net_ev_per_share,
                confidence_agreement=base_plan.confidence_agreement,
                early_tp_price=None,
                early_sl_price=catastrophe_sl,
                regime_tag=base_plan.regime_tag,
                top_factors=base_plan.top_factors,
                rationale_summary=f"混合主仓({base_plan.outcome.value}) @ {base_plan.limit_price} | EV=+{base_plan.net_ev_per_share:.3f}",
            )

        # Intra-window discount sniper requires slightly stricter edge (+0.015) to avoid noise chasing
        plan = self._dynamic.evaluate_entry(
            symbol=symbol,
            minute_in_window=minute_in_window,
            quote=quote,
            prob_up=prob_up,
            agreement=agreement,
            config=config,
            fee_model=fee_model,
            regime_tag=regime_tag,
            top_factors=top_factors,
        )
        if plan is None or plan.net_ev_per_share < (config.min_ev_per_share + Decimal("0.015")):
            return None
        return EventSignalPlan(
            signal_id=plan.signal_id,
            symbol=plan.symbol,
            window_start_ts=plan.window_start_ts,
            window_end_ts=plan.window_end_ts,
            ts_event=plan.ts_event,
            minute_in_window=plan.minute_in_window,
            outcome=plan.outcome,
            execution_mode=self.mode,
            settlement_track=plan.settlement_track,
            is_maker_entry=plan.is_maker_entry,
            limit_price=plan.limit_price,
            model_prob_win=plan.model_prob_win,
            market_implied_prob=plan.market_implied_prob,
            net_ev_per_share=plan.net_ev_per_share,
            confidence_agreement=plan.confidence_agreement,
            early_tp_price=None,
            early_sl_price=None,
            regime_tag=plan.regime_tag,
            top_factors=plan.top_factors,
            rationale_summary=f"混合盘中狙击({plan.outcome.value}) @ {plan.limit_price} | EV=+{plan.net_ev_per_share:.3f}",
        )


def create_execution_policy(mode: EventExecutionMode) -> EventExecutionPolicy:
    """Factory resolving any of the 4 redundant execution policies."""
    if mode is EventExecutionMode.ANCHOR_5050_HOLD:
        return Anchor5050HoldPolicy()
    if mode is EventExecutionMode.DYNAMIC_EDGE_HOLD:
        return DynamicEdgeHoldPolicy()
    if mode is EventExecutionMode.INTRA_WINDOW_SWING:
        return IntraWindowSwingPolicy()
    if mode is EventExecutionMode.HYBRID_ENSEMBLE:
        return HybridEnsemblePolicy()
    raise ValueError(f"Unsupported EventExecutionMode: {mode}")
