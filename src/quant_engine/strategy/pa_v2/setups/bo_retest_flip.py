"""Setup B: Bob Volman Breakout + S/R Flip Retest (never chase the first impulse)."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class BreakoutRetestFlipDetector:
    """Detects a clean retest of a recently flipped HTF KeyZone after a valid breakout."""

    setup_type: SetupType = SetupType.BO_RETEST_FLIP

    def __init__(self, max_flip_age_ctx_bars: int = 8, retest_atr_tol: Decimal = Decimal("0.45")) -> None:
        self.max_flip_age_ctx_bars = max_flip_age_ctx_bars
        self.retest_atr_tol = retest_atr_tol

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None:
        if ctx.cycle is MarketCycle.CHOP_BARBWIRE:
            return None
        if ctx.atr_exec is None or ctx.atr_exec <= ZERO or len(ctx.exec_bars) < 4:
            return None

        max_age_ms = self.max_flip_age_ctx_bars * ctx.ctx_tf.interval_ms
        tol = ctx.atr_exec * self.retest_atr_tol
        prev_bar = ctx.exec_bars[-2]

        # Check LONG: recently flipped resistance -> support
        if ctx.trend_bias in (Side.LONG, None):
            flipped_sup = ctx.registry.recent_flipped_zones(Side.LONG, bar.ts_close, max_age_ms)
            for zone in flipped_sup:
                if zone.freshness < Decimal("0.70"):
                    continue
                # Price retested the flipped zone from above and closed back above zone.mid
                touched = min(bar.low, prev_bar.low) <= (zone.high + tol)
                held_above = bar.close >= zone.mid and bar.low >= (zone.low - tol)
                if touched and held_above and bar.is_bullish:
                    sl_anchor = min(bar.low, prev_bar.low, zone.low)
                    return SetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.LONG,
                        signal_bar=bar,
                        structural_sl_anchor=sl_anchor,
                        target_hint=None,
                        rationale_code="BO_RETEST_FLIP_LONG",
                        rationale_summary=(
                            f"有效突破{ctx.ctx_tf.value}关键阻力带并完成顶底转换(S/R Flip)，"
                            f"{ctx.exec_tf.value}回踩确认不破后企稳做多"
                        ),
                        tags=(ctx.cycle.value, "BO_RETEST", "SR_FLIP_SUPPORT"),
                        evidence={
                            "zone_id": zone.zone_id,
                            "zone_band": f"{zone.low:.2f}-{zone.high:.2f}",
                            "freshness": str(zone.freshness),
                        },
                        confluence_zone=zone,
                    )

        # Check SHORT: recently flipped support -> resistance
        if ctx.trend_bias in (Side.SHORT, None):
            flipped_res = ctx.registry.recent_flipped_zones(Side.SHORT, bar.ts_close, max_age_ms)
            for zone in flipped_res:
                if zone.freshness < Decimal("0.70"):
                    continue
                touched = max(bar.high, prev_bar.high) >= (zone.low - tol)
                held_below = bar.close <= zone.mid and bar.high <= (zone.high + tol)
                if touched and held_below and bar.is_bearish:
                    sl_anchor = max(bar.high, prev_bar.high, zone.high)
                    return SetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.SHORT,
                        signal_bar=bar,
                        structural_sl_anchor=sl_anchor,
                        target_hint=None,
                        rationale_code="BO_RETEST_FLIP_SHORT",
                        rationale_summary=(
                            f"有效跌破{ctx.ctx_tf.value}关键支撑带并完成顶底转换(S/R Flip)，"
                            f"{ctx.exec_tf.value}反抽确认受阻后做空"
                        ),
                        tags=(ctx.cycle.value, "BO_RETEST", "SR_FLIP_RESISTANCE"),
                        evidence={
                            "zone_id": zone.zone_id,
                            "zone_band": f"{zone.low:.2f}-{zone.high:.2f}",
                            "freshness": str(zone.freshness),
                        },
                        confluence_zone=zone,
                    )

        return None
