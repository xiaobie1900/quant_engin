"""Setup 10: BO_FOLLOW_THROUGH — Always-In breakout / follow-through bar capturing early trend launches."""

from decimal import Decimal

from quant_engine.domain.enums import OrderType, Side
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle
from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupType,
    TradeStyle,
    is_overextended_from_ema,
    passes_brooks_discipline,
)

ZERO = Decimal("0")


class BoFollowThroughDetector:
    """Detects fresh Always-In breakout & follow-through bars to avoid missing trend launch legs."""

    setup_type = BrooksSetupType.BO_FOLLOW_THROUGH

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle is not BrooksCycle.BREAKOUT:
            return None
        if ev.cycle_state.bars_since_breakout > 1:
            return None

        atr = ev.ctx.atr_value
        if atr is None or atr <= ZERO or len(ev.ctx.bars) < 4:
            return None

        bar = ev.feat.bar
        recent3 = list(ev.ctx.bars)[-3:]

        # Bullish breakout follow-through: strong bull trend bar closing above confirmed minor swing high
        if (
            ev.cycle_state.always_in is AlwaysInDirection.AIL
            and ev.feat.is_bull_trend_bar
            and not ev.feat.is_climax
            and not is_overextended_from_ema(ev, Side.LONG)
        ):
            ref_high = (
                ev.ctx.minor_highs[-1].price
                if ev.ctx.minor_highs
                else max(b.high for b in list(ev.ctx.bars)[-6:-2])
            )
            if bar.close > ref_high and passes_brooks_discipline(ev, Side.LONG):
                impulse_low = min(b.low for b in recent3)
                target_hint: Decimal | None = None
                if ev.cfg.use_measured_move_target:
                    leg_height = max(atr, bar.high - impulse_low)
                    target_hint = bar.close + leg_height
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.LONG,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.STOP_MARKET,
                    sl_anchor=impulse_low,
                    target_hint=target_hint,
                    trade_style=TradeStyle.SWING,
                    priority=Decimal("0.90"),
                    rationale_code="BO_FOLLOW_THROUGH_LONG",
                    rationale_summary=(
                        f"AIL突破启动阶段现强多头跟进K收破前摆动高点({ref_high:.2f})，顺势追进"
                    ),
                    evidence={
                        "ref_high": f"{ref_high:.2f}",
                        "impulse_low": f"{impulse_low:.2f}",
                        "bars_since_bo": str(ev.cycle_state.bars_since_breakout),
                        "cycle": ev.cycle_state.cycle.value,
                    },
                )

        # Bearish breakout follow-through: strong bear trend bar closing below confirmed minor swing low
        if (
            ev.cycle_state.always_in is AlwaysInDirection.AIS
            and ev.feat.is_bear_trend_bar
            and not ev.feat.is_climax
            and not is_overextended_from_ema(ev, Side.SHORT)
        ):
            ref_low = (
                ev.ctx.minor_lows[-1].price
                if ev.ctx.minor_lows
                else min(b.low for b in list(ev.ctx.bars)[-6:-2])
            )
            if bar.close < ref_low and passes_brooks_discipline(ev, Side.SHORT):
                impulse_high = max(b.high for b in recent3)
                target_hint = None
                if ev.cfg.use_measured_move_target:
                    leg_height = max(atr, impulse_high - bar.low)
                    target_hint = bar.close - leg_height
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.SHORT,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.STOP_MARKET,
                    sl_anchor=impulse_high,
                    target_hint=target_hint,
                    trade_style=TradeStyle.SWING,
                    priority=Decimal("0.90"),
                    rationale_code="BO_FOLLOW_THROUGH_SHORT",
                    rationale_summary=(
                        f"AIS跌破启动阶段现强空头跟进K收破前摆动低点({ref_low:.2f})，顺势追空"
                    ),
                    evidence={
                        "ref_low": f"{ref_low:.2f}",
                        "impulse_high": f"{impulse_high:.2f}",
                        "bars_since_bo": str(ev.cycle_state.bars_since_breakout),
                        "cycle": ev.cycle_state.cycle.value,
                    },
                )

        return None
