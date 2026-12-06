"""TREND_PULLBACK scenario: 1H trend + 5m pullback reversal signal bar -> STOP_MARKET entry."""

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


class TrendPullbackScenario(ScenarioPlugin):
    name = "TREND_PULLBACK"

    def evaluate(
        self,
        bar: Bar,
        ctx: HTFContextEngine,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> TradePlan | None:
        if ctx.regime is not MarketRegime.TREND_PULLBACK or ctx.trend_side is None:
            return None
        ema5 = ctx.ema20_5m.value
        atr5 = ctx.atr_5m.value
        if ema5 is None or atr5 is None or atr5 <= Decimal("0") or len(ctx.m5_bars) < 3:
            return None

        bars_list = list(ctx.m5_bars)
        prev = bars_list[-2]
        swing_window = bars_list[-4:]
        tick = instrument.tick_size

        if ctx.trend_side is Side.LONG:
            near_ema = bar.low <= ema5 + atr5 * Decimal("0.3")
            reversal_bar = bar.is_bullish and prev.is_bearish and bar.close > prev.open
            if not (near_ema and reversal_bar):
                return None
            entry_price = round_price_tick(bar.high + tick, tick)
            struct_sl = min(b.low for b in swing_window) - atr5 * Decimal("0.2")
            sl_price = round_price_tick(min(struct_sl, entry_price - atr5 * Decimal("1.2")), tick)
            cancel_price = sl_price
            risk = entry_price - sl_price
            tp_price = round_price_tick(entry_price + risk * Decimal("2.0"), tick)
            side = Side.LONG
        else:
            near_ema = bar.high >= ema5 - atr5 * Decimal("0.3")
            reversal_bar = bar.is_bearish and prev.is_bullish and bar.close < prev.open
            if not (near_ema and reversal_bar):
                return None
            entry_price = round_price_tick(bar.low - tick, tick)
            struct_sl = max(b.high for b in swing_window) + atr5 * Decimal("0.2")
            sl_price = round_price_tick(max(struct_sl, entry_price + atr5 * Decimal("1.2")), tick)
            cancel_price = sl_price
            risk = sl_price - entry_price
            tp_price = round_price_tick(entry_price - risk * Decimal("2.0"), tick)
            side = Side.SHORT

        if risk <= Decimal("0"):
            return None

        return TradePlan(
            signal_id=f"{self.name}_{bar.symbol}_{bar.ts_close}",
            symbol=bar.symbol,
            side=side,
            scenario_tag=self.name,
            source=SignalSource.PYTHON_PA,
            ts_event=bar.ts_close,
            entry_spec=EntrySpec(
                order_type=OrderType.STOP_MARKET,
                entry_price=entry_price,
                ttl_bars=3,
                cancel_if_price_breaks=cancel_price,
            ),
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
