"""Setup C: Liquidity Sweep / Failed Breakout at Trading Range Edge or HTF Boundary Magnet."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side, ZoneRole
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class FailedBreakoutSweepDetector:
    """Detects liquidity sweeps beyond an HTF boundary zone with rapid reclaim back inside.

    Active in ExecTF TRADING_RANGE OR when price pokes an extreme edge of a ContextTF trading range.
    """

    setup_type: SetupType = SetupType.FAILED_BO_SWEEP

    def __init__(self, min_freshness: Decimal = Decimal("0.70")) -> None:
        self.min_freshness = min_freshness

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None:
        if ctx.cycle is MarketCycle.CHOP_BARBWIRE:
            return None
        if ctx.atr_exec is None or ctx.atr_exec <= ZERO or len(ctx.exec_bars) < 3:
            return None

        in_exec_range = ctx.cycle is MarketCycle.TRADING_RANGE
        at_htf_low_edge = ctx.is_htf_range_extreme(Side.SHORT, bar.low)
        at_htf_high_edge = ctx.is_htf_range_extreme(Side.LONG, bar.high)
        if not (in_exec_range or at_htf_low_edge or at_htf_high_edge):
            return None

        prev = ctx.exec_bars[-2]
        rng_high = ctx.htf_range_high if ctx.htf_range_high is not None else ctx.structure.range_high
        rng_low = ctx.htf_range_low if ctx.htf_range_low is not None else ctx.structure.range_low
        range_mid = (
            (rng_high + rng_low) / Decimal("2")
            if rng_high is not None and rng_low is not None and rng_high > rng_low
            else None
        )

        for zone in ctx.registry.zones:
            if zone.freshness < self.min_freshness:
                continue

            # Bullish sweep: poke below support/PDL then reclaim back above zone.low
            if zone.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT) and (in_exec_range or at_htf_low_edge):
                swept = bar.low < zone.low or prev.low < zone.low
                reclaimed = bar.close > zone.low and bar.is_bullish
                if swept and reclaimed:
                    sl_anchor = min(bar.low, prev.low)
                    target = rng_high if rng_high is not None and rng_high > bar.close else range_mid
                    return SetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.LONG,
                        signal_bar=bar,
                        structural_sl_anchor=sl_anchor,
                        target_hint=target,
                        rationale_code="FAILED_BO_SWEEP_LONG",
                        rationale_summary=(
                            f"区间下沿磁铁位({zone.zone_id})假跌破扫荡止损后强势收回，"
                            f"博弈回归区间中轴/上沿"
                        ),
                        tags=("TRADING_RANGE", "LIQUIDITY_SWEEP", "FAILED_BO_LONG"),
                        evidence={
                            "zone_id": zone.zone_id,
                            "sweep_low": f"{sl_anchor:.2f}",
                            "zone_low": f"{zone.low:.2f}",
                        },
                        preferred_fixed_tp=True,
                        confluence_zone=zone,
                    )

            # Bearish sweep: poke above resistance/PDH then reclaim back below zone.high
            if zone.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE) and (in_exec_range or at_htf_high_edge):
                swept = bar.high > zone.high or prev.high > zone.high
                reclaimed = bar.close < zone.high and bar.is_bearish
                if swept and reclaimed:
                    sl_anchor = max(bar.high, prev.high)
                    target = rng_low if rng_low is not None and rng_low < bar.close else range_mid
                    return SetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.SHORT,
                        signal_bar=bar,
                        structural_sl_anchor=sl_anchor,
                        target_hint=target,
                        rationale_code="FAILED_BO_SWEEP_SHORT",
                        rationale_summary=(
                            f"区间上沿磁铁位({zone.zone_id})假突破扫荡止损后强势收回，"
                            f"博弈回归区间中轴/下沿"
                        ),
                        tags=("TRADING_RANGE", "LIQUIDITY_SWEEP", "FAILED_BO_SHORT"),
                        evidence={
                            "zone_id": zone.zone_id,
                            "sweep_high": f"{sl_anchor:.2f}",
                            "zone_high": f"{zone.high:.2f}",
                        },
                        preferred_fixed_tp=True,
                        confluence_zone=zone,
                    )

        return None
