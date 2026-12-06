"""RANGE_SWEEP scenario: 5m false breakout of 1H KeyZone -> STOP_MARKET + FixedLimitTP."""

from decimal import Decimal

from quant_engine.domain.enums import (
    ExitMode,
    MarketRegime,
    OrderType,
    Side,
    SignalSource,
    ZoneRole,
)
from quant_engine.domain.models import (
    Bar,
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    TradePlan,
    round_price_tick,
)
from quant_engine.strategy.htf_context import HTFContextEngine
from quant_engine.strategy.scenarios.base import ScenarioPlugin


class RangeSweepScenario(ScenarioPlugin):
    name = "RANGE_SWEEP"

    def evaluate(
        self,
        bar: Bar,
        ctx: HTFContextEngine,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> TradePlan | None:
        if ctx.regime is not MarketRegime.RANGE_SWEEP:
            return None
        atr5 = ctx.atr_5m.value
        if atr5 is None or atr5 <= Decimal("0"):
            return None

        tick = instrument.tick_size
        zones = ctx.registry.zones_near(bar.close, atr5)
        for zone in zones:
            if zone.role in (ZoneRole.SUPPORT, ZoneRole.FLIPPED_SUPPORT):
                # Swept below support low and closed back inside/above zone
                if bar.low < zone.low and bar.close >= zone.low and bar.is_bullish:
                    entry_price = round_price_tick(bar.high + tick, tick)
                    sl_price = round_price_tick(min(bar.low - tick, entry_price - atr5 * Decimal("1.2")), tick)
                    risk = entry_price - sl_price
                    if risk <= Decimal("0"):
                        continue
                    tp_price = round_price_tick(entry_price + risk * Decimal("1.8"), tick)
                    return TradePlan(
                        signal_id=f"{self.name}_{bar.symbol}_{bar.ts_close}",
                        symbol=bar.symbol,
                        side=Side.LONG,
                        scenario_tag=self.name,
                        source=SignalSource.PYTHON_PA,
                        ts_event=bar.ts_close,
                        entry_spec=EntrySpec(
                            order_type=OrderType.STOP_MARKET,
                            entry_price=entry_price,
                            ttl_bars=3,
                            cancel_if_price_breaks=sl_price,
                        ),
                        initial_stop_loss=sl_price,
                        exit_policy=ExitPolicySpec(
                            exit_mode=ExitMode.FIXED_LIMIT_TP,
                            take_profit_price=tp_price,
                        ),
                        regime=ctx.regime,
                        snapshot_id=snapshot_id,
                    )
            elif zone.role in (ZoneRole.RESISTANCE, ZoneRole.FLIPPED_RESISTANCE):
                if bar.high > zone.high and bar.close <= zone.high and bar.is_bearish:
                    entry_price = round_price_tick(bar.low - tick, tick)
                    sl_price = round_price_tick(max(bar.high + tick, entry_price + atr5 * Decimal("1.2")), tick)
                    risk = sl_price - entry_price
                    if risk <= Decimal("0"):
                        continue
                    tp_price = round_price_tick(entry_price - risk * Decimal("1.8"), tick)
                    return TradePlan(
                        signal_id=f"{self.name}_{bar.symbol}_{bar.ts_close}",
                        symbol=bar.symbol,
                        side=Side.SHORT,
                        scenario_tag=self.name,
                        source=SignalSource.PYTHON_PA,
                        ts_event=bar.ts_close,
                        entry_spec=EntrySpec(
                            order_type=OrderType.STOP_MARKET,
                            entry_price=entry_price,
                            ttl_bars=3,
                            cancel_if_price_breaks=sl_price,
                        ),
                        initial_stop_loss=sl_price,
                        exit_policy=ExitPolicySpec(
                            exit_mode=ExitMode.FIXED_LIMIT_TP,
                            take_profit_price=tp_price,
                        ),
                        regime=ctx.regime,
                        snapshot_id=snapshot_id,
                    )
        return None
