"""Setup A: Al Brooks H2/L2 Two-Legged Pullback (ExecTF-primary + selective HTF edge guard & alignment)."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side, StructureState
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class H2L2PullbackDetector:
    """Detects 2-legged ABC pullbacks (H2/L2) on ExecTF with selective HTF safeguards.

    - Primary trend & cycle come from ExecTF (trade the chart in front of you).
    - Selective HTF Scenario 2 (Range Edge Guard): blocks buying in top 25% / selling in bottom 25%
      of a ContextTF trading range.
    - Selective HTF Scenario 4 (Soft Alignment): HTF alignment grants a score bonus and permits
      H1/L1 in STRONG_TREND; counter-HTF requires full 2-leg H2/L2 confirmation.
    """

    setup_type: SetupType = SetupType.H2_L2_PULLBACK

    def __init__(
        self,
        allow_h1_in_strong_trend: bool = True,
        ema_touch_atr_tol: Decimal = Decimal("0.55"),
        lookback_bars: int = 12,
    ) -> None:
        self.allow_h1_in_strong_trend = allow_h1_in_strong_trend
        self.ema_touch_atr_tol = ema_touch_atr_tol
        self.lookback_bars = lookback_bars

    @staticmethod
    def _count_pullback_legs(bars: list[Bar], side: Side) -> int:
        """Count distinct counter-trend pullback legs (1 = H1/L1, 2+ = H2/L2) before the signal bar."""
        prior = bars[:-1]
        if len(prior) < 2:
            return 0

        legs = 0
        in_pullback = False
        for i in range(1, len(prior)):
            prev, curr = prior[i - 1], prior[i]
            if side is Side.LONG:
                is_pb_bar = curr.low < prev.low or curr.is_bearish
                is_resume = curr.is_bullish and (curr.high > prev.high or curr.low >= prev.low)
            else:
                is_pb_bar = curr.high > prev.high or curr.is_bullish
                is_resume = curr.is_bearish and (curr.low < prev.low or curr.high <= prev.high)

            if is_pb_bar and not in_pullback:
                in_pullback = True
                legs += 1
            elif is_resume and in_pullback:
                in_pullback = False
        return legs

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None:
        if ctx.cycle not in (MarketCycle.STRONG_TREND, MarketCycle.BROAD_CHANNEL):
            return None
        if ctx.trend_bias is None or ctx.ema_exec is None or ctx.atr_exec is None or ctx.atr_exec <= ZERO:
            return None
        if len(ctx.exec_bars) < 6:
            return None

        side = ctx.trend_bias

        # Selective HTF Scenario 2: block buying high / selling low at ContextTF range extremes
        if ctx.is_htf_range_extreme(side, bar.close):
            return None

        # Hard counter-HTF guard: allow ExecTF-primary in HTF RANGE_BOUND/CHOCH or aligned trend,
        # but never open H2/L2 directly against an established ContextTF BULL/BEAR trend.
        if (
            ctx.ctx_structure_state in (StructureState.BULL_STRUCTURE, StructureState.BEAR_STRUCTURE)
            and ctx.ctx_trend_bias is side.opposite
        ):
            return None

        window = ctx.exec_bars[-self.lookback_bars :]
        legs = self._count_pullback_legs(window, side)

        # Selective HTF Scenario 4: only allow H1/L1 when not trading directly against HTF bias
        htf_aligned = ctx.is_htf_aligned(side)
        htf_opposing = ctx.ctx_trend_bias is side.opposite
        can_use_h1 = (
            ctx.cycle is MarketCycle.STRONG_TREND
            and self.allow_h1_in_strong_trend
            and not htf_opposing
        )
        min_legs = 1 if can_use_h1 else 2
        if legs < min_legs:
            return None

        tol = ctx.atr_exec * self.ema_touch_atr_tol
        prev_bar = window[-2]
        score_bonus = Decimal("0.08") if htf_aligned else ZERO
        htf_note = f"（{ctx.ctx_tf.value}同向共振）" if htf_aligned else ""
        htf_tags = ("HTF_ALIGNED",) if htf_aligned else ()

        if side is Side.LONG:
            touched_ema = min(bar.low, prev_bar.low) <= (ctx.ema_exec + tol) and bar.close >= (ctx.ema_exec - tol)
            zones = ctx.registry.support_zones_near(min(bar.low, prev_bar.low), tol)
            zone = zones[0] if zones else None
            if not (touched_ema or zone is not None):
                return None
            if bar.close <= prev_bar.low:
                return None
            pb_low = min(b.low for b in window[-4:])
            recent_high = max(b.high for b in window)
            impulse = max(recent_high - pb_low, ctx.atr_exec * Decimal("2"))
            target_hint = bar.high + impulse
            leg_tag = "H1_PULLBACK" if legs == 1 else "H2_PULLBACK"
            confluence_desc = "S/R Flip/支撑带" if zone is not None else "EMA20"
            return SetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_bar=bar,
                structural_sl_anchor=min(bar.low, pb_low),
                target_hint=target_hint,
                rationale_code=f"{leg_tag}_LONG",
                rationale_summary=(
                    f"{ctx.exec_tf.value}多头{ctx.cycle.value}形成{legs}段回调"
                    f"回踩{confluence_desc}企稳反攻{htf_note}"
                ),
                tags=(ctx.structure_state.value, ctx.cycle.value, leg_tag, "SR_CONFLUENCE" if zone else "EMA_TOUCH")
                + htf_tags,
                evidence={
                    "pullback_legs": str(legs),
                    "ema_exec": f"{ctx.ema_exec:.2f}",
                    "zone": zone.zone_id if zone else "NONE",
                    "htf_aligned": str(htf_aligned),
                },
                confluence_zone=zone,
                score_bonus=score_bonus,
            )

        # SHORT side
        touched_ema = max(bar.high, prev_bar.high) >= (ctx.ema_exec - tol) and bar.close <= (ctx.ema_exec + tol)
        zones = ctx.registry.resistance_zones_near(max(bar.high, prev_bar.high), tol)
        zone = zones[0] if zones else None
        if not (touched_ema or zone is not None):
            return None
        if bar.close >= prev_bar.high:
            return None

        pb_high = max(b.high for b in window[-4:])
        recent_low = min(b.low for b in window)
        impulse = max(pb_high - recent_low, ctx.atr_exec * Decimal("2"))
        target_hint = bar.low - impulse
        leg_tag = "L1_PULLBACK" if legs == 1 else "L2_PULLBACK"
        confluence_desc = "S/R Flip/阻力带" if zone is not None else "EMA20"
        return SetupCandidate(
            setup_type=self.setup_type,
            side=Side.SHORT,
            signal_bar=bar,
            structural_sl_anchor=max(bar.high, pb_high),
            target_hint=target_hint,
            rationale_code=f"{leg_tag}_SHORT",
            rationale_summary=(
                f"{ctx.exec_tf.value}空头{ctx.cycle.value}形成{legs}段反弹"
                f"回踩{confluence_desc}遇阻回落{htf_note}"
            ),
            tags=(ctx.structure_state.value, ctx.cycle.value, leg_tag, "SR_CONFLUENCE" if zone else "EMA_TOUCH")
            + htf_tags,
            evidence={
                "pullback_legs": str(legs),
                "ema_exec": f"{ctx.ema_exec:.2f}",
                "zone": zone.zone_id if zone else "NONE",
                "htf_aligned": str(htf_aligned),
            },
            confluence_zone=zone,
            score_bonus=score_bonus,
        )
