"""BREAKOUT_AIL scenario: strong momentum breakout -> MARKET entry + TargetThenTrail."""

from decimal import Decimal

from quant_engine.domain.enums import (
    ExitMode,
    MarketRegime,
    OrderType,
    Side,
    SignalSource,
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


class BreakoutAILScenario(ScenarioPlugin):
    name = "BREAKOUT_AIL"

    def evaluate(
        self,
        bar: Bar,
        ctx: HTFContextEngine,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> TradePlan | None:
        if ctx.regime is not MarketRegime.BREAKOUT_AIL or len(ctx.m5_bars) < 3:
            return None
        atr5 = ctx.atr_5m.value
        if atr5 is None or atr5 <= Decimal("0"):
            return None

        bars_list = list(ctx.m5_bars)
        prev = bars_list[-2]
        swing_window = bars_list[-3:]
        if bar.is_bullish and prev.is_bullish:
            side = Side.LONG
            struct_sl = min(b.low for b in swing_window) - atr5 * Decimal("0.3")
            sl_raw = min(struct_sl, bar.close - atr5 * Decimal("1.5"))
            risk = bar.close - sl_raw
            tp_raw = bar.close + risk * Decimal("2.0")
        elif bar.is_bearish and prev.is_bearish:
            side = Side.SHORT
            struct_sl = max(b.high for b in swing_window) + atr5 * Decimal("0.3")
            sl_raw = max(struct_sl, bar.close + atr5 * Decimal("1.5"))
            risk = sl_raw - bar.close
            tp_raw = bar.close - risk * Decimal("2.0")
        else:
            return None

        if risk <= Decimal("0"):
            return None

        entry_price = round_price_tick(bar.close, instrument.tick_size)
        sl_price = round_price_tick(sl_raw, instrument.tick_size)
        tp_price = round_price_tick(tp_raw, instrument.tick_size)

        return TradePlan(
            signal_id=f"{self.name}_{bar.symbol}_{bar.ts_close}",
            symbol=bar.symbol,
            side=side,
            scenario_tag=self.name,
            source=SignalSource.PYTHON_PA,
            ts_event=bar.ts_close,
            entry_spec=EntrySpec(order_type=OrderType.MARKET, entry_price=entry_price, ttl_bars=1),
            initial_stop_loss=sl_price,
            exit_policy=ExitPolicySpec(
                exit_mode=ExitMode.TARGET_THEN_TRAIL,
                take_profit_price=tp_price,
                trail_trigger_r=Decimal("1.0"),
                partial_close_pct=Decimal("0.5"),
            ),
            regime=ctx.regime,
            snapshot_id=snapshot_id,
        )
