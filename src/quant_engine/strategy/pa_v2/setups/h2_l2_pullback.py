"""Setup A: Al Brooks H2/L2 Two-Legged Pullback (with optional H1/L1 in STRONG_TREND)."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class H2L2PullbackDetector:
    """Detects 2-legged ABC pullbacks (H2/L2) into EMA20 or S/R Flip zone in trending markets.

    In ``STRONG_TREND`` cycles, optionally permits ``H1/L1`` first pullback entries when
    ``allow_h1_in_strong_trend=True``.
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
        # Exclude the current signal bar itself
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
        window = ctx.exec_bars[-self.lookback_bars :]
        legs = self._count_pullback_legs(window, side)
        min_legs = 1 if (ctx.cycle is MarketCycle.STRONG_TREND and self.allow_h1_in_strong_trend) else 2
        if legs < min_legs:
            return None

        tol = ctx.atr_exec * self.ema_touch_atr_tol
        prev_bar = window[-2]

        # Check pullback reached EMA20_exec or a fresh HTF support/resistance (or S/R Flip) zone
        if side is Side.LONG:
            touched_ema = min(bar.low, prev_bar.low) <= (ctx.ema_exec + tol) and bar.close >= (ctx.ema_exec - tol)
            zones = ctx.registry.support_zones_near(min(bar.low, prev_bar.low), tol)
            zone = zones[0] if zones else None
            if not (touched_ema or zone is not None):
                return None
            # Signal bar must turn bullish / reject lower prices
            if bar.close <= prev_bar.low:
                return None
            pb_low = min(b.low for b in window[-4:])
            # Measured move AB=CD hint: prior impulse high + leg distance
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
                    f"{ctx.ctx_tf.value}多头{ctx.cycle.value}，{ctx.exec_tf.value}形成{legs}段回调"
                    f"回踩{confluence_desc}后企稳反攻"
                ),
                tags=(ctx.structure_state.value, ctx.cycle.value, leg_tag, "SR_CONFLUENCE" if zone else "EMA_TOUCH"),
                evidence={
                    "pullback_legs": str(legs),
                    "ema_exec": f"{ctx.ema_exec:.2f}",
                    "zone": zone.zone_id if zone else "NONE",
                },
                confluence_zone=zone,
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
                f"{ctx.ctx_tf.value}空头{ctx.cycle.value}，{ctx.exec_tf.value}形成{legs}段反弹"
                f"回踩{confluence_desc}后遇阻回落"
            ),
            tags=(ctx.structure_state.value, ctx.cycle.value, leg_tag, "SR_CONFLUENCE" if zone else "EMA_TOUCH"),
            evidence={
                "pullback_legs": str(legs),
                "ema_exec": f"{ctx.ema_exec:.2f}",
                "zone": zone.zone_id if zone else "NONE",
            },
            confluence_zone=zone,
        )
