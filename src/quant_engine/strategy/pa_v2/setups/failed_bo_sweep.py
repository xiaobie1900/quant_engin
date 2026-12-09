"""Setup C: Liquidity Sweep / Failed Breakout at Trading Range Edge or PDH/PDL."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side, ZoneRole
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class FailedBreakoutSweepDetector:
    """Detects liquidity sweeps beyond an HTF boundary zone with rapid reclaim back inside."""

    setup_type: SetupType = SetupType.FAILED_BO_SWEEP

    def __init__(self, min_freshness: Decimal = Decimal("0.70")) -> None:
        self.min_freshness = min_freshness

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None:
        if ctx.cycle is not MarketCycle.TRADING_RANGE:
            return None
        if ctx.atr_exec is None or ctx.atr_exec <= ZERO or len(ctx.exec_bars) < 3:
            return None

        prev = ctx.exec_bars[-2]
        rng_high = ctx.structure.range_high
        rng_low = ctx.structure.range_low
        range_mid = (
            (rng_high + rng_low) / Decimal("2")
            if rng_high is not None and rng_low is not None and rng_high > rng_low
            else None
        )

        # Avoid opening in the middle of the trading range
        for zone in ctx.registry.zones:
            if zone.freshness < self.min_freshness:
                continue

            # Bullish sweep: poke below support/PDL then reclaim back above zone.low
            if zone.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT):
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
                            f"震荡区间下沿({zone.zone_id})假跌破扫荡止损后强势收回，"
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
            if zone.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE):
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
                            f"震荡区间上沿({zone.zone_id})假突破扫荡止损后强势收回，"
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
