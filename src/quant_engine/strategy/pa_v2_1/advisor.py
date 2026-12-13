"""L6: PaV21PositionAdvisor — Brooks PA-driven active trade management hook for OMS."""

from decimal import Decimal
from typing import Callable

from quant_engine.domain.enums import PositionState, Side
from quant_engine.domain.models import Bar, InstrumentSpec, PositionContext
from quant_engine.strategy.pa_v2_1.anatomy import BarFeatures
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, CycleState
from quant_engine.strategy.ports import AdvisorActionKind, PositionAdvice

ZERO = Decimal("0")


class PaV21PositionAdvisor:
    """Implements PositionAdvisor using single-TF follow-through, Always-In flips, minor swings, BE, and time stop."""

    def __init__(
        self,
        cfg: PaV21Config,
        ctx: ChartContext,
        ensure_analyzed_fn: Callable[[Bar], tuple[BarFeatures, CycleState]],
    ) -> None:
        self._cfg = cfg
        self._ctx = ctx
        self._ensure_analyzed = ensure_analyzed_fn

    def advise(
        self,
        ctx: PositionContext,
        bar: Bar,
        instrument: InstrumentSpec,
    ) -> PositionAdvice | None:
        feat, cycle_state = self._ensure_analyzed(bar)
        side = ctx.plan.side
        risk_per_unit = abs(ctx.avg_entry_price - ctx.plan.initial_stop_loss)
        if risk_per_unit <= ZERO:
            return None

        # 1. Strong opposing reversal or Always-In flip -> EXIT_NOW
        if self._cfg.enable_strong_reversal_exit and ctx.bars_held >= 2:
            ai_flipped_against = (
                (side is Side.LONG and cycle_state.always_in is AlwaysInDirection.AIS)
                or (side is Side.SHORT and cycle_state.always_in is AlwaysInDirection.AIL)
            )
            strong_opp_bar = (
                (side is Side.LONG and feat.is_bear_trend_bar and bar.close < ctx.avg_entry_price)
                or (side is Side.SHORT and feat.is_bull_trend_bar and bar.close > ctx.avg_entry_price)
            )
            if ai_flipped_against:
                return PositionAdvice(
                    action=AdvisorActionKind.EXIT_NOW,
                    reason_code="ADVISOR_AI_FLIP_EXIT",
                    reason_detail=f"Always-In方向翻转为{cycle_state.always_in.value}，主动离场",
                    evidence={"always_in": cycle_state.always_in.value, "bars_held": str(ctx.bars_held)},
                )
            if strong_opp_bar and not ctx.partial_tp_filled and ctx.bars_held <= 6:
                return PositionAdvice(
                    action=AdvisorActionKind.EXIT_NOW,
                    reason_code="ADVISOR_STRONG_REVERSAL_EXIT",
                    reason_detail="入场后出现强反向趋势K线且收盘跌破成本，前提失效离场",
                    evidence={"clv": f"{feat.clv:.2f}", "body_ratio": f"{feat.body_ratio:.2f}"},
                )

        # 2. Time stop: held >= time_stop_bars without reaching +0.5R MFE
        if ctx.bars_held >= self._cfg.time_stop_bars and ctx.mfe_r < Decimal("0.5"):
            return PositionAdvice(
                action=AdvisorActionKind.EXIT_NOW,
                reason_code="ADVISOR_TIME_STOP",
                reason_detail=f"持仓达{ctx.bars_held}根单周期K线且最大浮盈({ctx.mfe_r:.2f}R)<0.5R，时间止损离场",
                evidence={"bars_held": str(ctx.bars_held), "mfe_r": f"{ctx.mfe_r:.2f}"},
            )

        # 3. Weak follow-through on bar 1~2 -> tighten stop to bar extreme
        if self._cfg.enable_weak_ft_tighten and ctx.bars_held in (1, 2) and not ctx.breakeven_moved:
            weak_ft = feat.is_doji or (
                (side is Side.LONG and feat.is_bear) or (side is Side.SHORT and feat.is_bull)
            )
            if weak_ft:
                tick = instrument.tick_size
                tight_px = (bar.low - tick) if side is Side.LONG else (bar.high + tick)
                if (side is Side.LONG and tight_px > ctx.current_stop_loss and tight_px < bar.close) or (
                    side is Side.SHORT and tight_px < ctx.current_stop_loss and tight_px > bar.close
                ):
                    return PositionAdvice(
                        action=AdvisorActionKind.TIGHTEN_STOP,
                        target_price=tight_px,
                        reason_code="ADVISOR_WEAK_FT_TIGHTEN",
                        reason_detail=f"入场后第{ctx.bars_held}根K线跟进偏弱，收紧止损至{tight_px}",
                        evidence={"bars_held": str(ctx.bars_held), "tight_sl": str(tight_px)},
                    )

        # 4. Breakeven move when MFE reaches be_trigger_r with favorable bar
        if not ctx.breakeven_moved and ctx.mfe_r >= self._cfg.be_trigger_r:
            favorable = (side is Side.LONG and feat.is_bull) or (side is Side.SHORT and feat.is_bear)
            if favorable:
                fee_buf = risk_per_unit * self._cfg.be_fee_buffer_r
                be_px = (
                    ctx.avg_entry_price + fee_buf if side is Side.LONG else ctx.avg_entry_price - fee_buf
                )
                return PositionAdvice(
                    action=AdvisorActionKind.MOVE_TO_BE,
                    target_price=be_px,
                    reason_code="ADVISOR_MOVE_TO_BE",
                    reason_detail=f"浮盈达{ctx.mfe_r:.2f}R且出现顺势跟进，移损至保本含费位({be_px:.2f})",
                    evidence={"mfe_r": f"{ctx.mfe_r:.2f}", "be_price": f"{be_px:.2f}"},
                )

        # 5. Minor swing trailing (only move SL after a new lag-confirmed minor HL / LH forms)
        if ctx.state is PositionState.OPEN_TRAILING or ctx.breakeven_moved:
            tick = instrument.tick_size
            if side is Side.LONG and self._ctx.new_minor_low is not None:
                trail_px = self._ctx.new_minor_low.price - tick
                if trail_px > ctx.current_stop_loss and trail_px < bar.close:
                    return PositionAdvice(
                        action=AdvisorActionKind.TRAIL_TO,
                        target_price=trail_px,
                        reason_code="ADVISOR_MINOR_SWING_TRAIL",
                        reason_detail=f"单周期确认新小波段低点({self._ctx.new_minor_low.price:.2f})，追踪上移止损",
                        evidence={"minor_low": f"{self._ctx.new_minor_low.price:.2f}"},
                    )
            if side is Side.SHORT and self._ctx.new_minor_high is not None:
                trail_px = self._ctx.new_minor_high.price + tick
                if trail_px < ctx.current_stop_loss and trail_px > bar.close:
                    return PositionAdvice(
                        action=AdvisorActionKind.TRAIL_TO,
                        target_price=trail_px,
                        reason_code="ADVISOR_MINOR_SWING_TRAIL",
                        reason_detail=f"单周期确认新小波段高点({self._ctx.new_minor_high.price:.2f})，追踪下移止损",
                        evidence={"minor_high": f"{self._ctx.new_minor_high.price:.2f}"},
                    )

        return None
