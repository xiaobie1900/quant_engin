"""Setup 7: WEDGE_REVERSAL — 3-push wedge with channel-line overshoot and reversal signal bar."""

from decimal import Decimal

from quant_engine.domain.enums import OrderType, Side
from quant_engine.strategy.pa_v2_1.cycle import BrooksCycle
from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupType,
    TradeStyle,
    passes_brooks_discipline,
)


class WedgeReversalDetector:
    setup_type = BrooksSetupType.WEDGE_REVERSAL

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        # Never fade an active Breakout or Tight Channel
        if ev.cycle_state.cycle not in (BrooksCycle.BROAD_CHANNEL, BrooksCycle.TRADING_RANGE):
            return None
        bar = ev.feat.bar

        # Bearish wedge top (3 rising pushes + channel line overshoot + strong bear signal bar)
        if (
            ev.bar_count.bull_push_count >= 3
            and ev.ctx.bull_channel_overshoot
            and ev.feat.clv <= Decimal("0.35")
            and ev.feat.atr_ratio >= Decimal("0.35")
            and passes_brooks_discipline(ev, Side.SHORT)
        ):
            target = ev.ctx.minor_lows[-1].price if ev.ctx.minor_lows else None
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.high,
                target_hint=target,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.86"),
                rationale_code="WEDGE_TOP_SHORT",
                rationale_summary=f"三推上升楔形({ev.bar_count.bull_push_count}推)过冲通道线并现空头反转信号K",
                evidence={
                    "bull_pushes": str(ev.bar_count.bull_push_count),
                    "channel_overshoot": "true",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        # Bullish wedge bottom (3 falling pushes + channel line overshoot + strong bull signal bar)
        if (
            ev.bar_count.bear_push_count >= 3
            and ev.ctx.bear_channel_overshoot
            and ev.feat.clv >= Decimal("0.65")
            and ev.feat.atr_ratio >= Decimal("0.35")
            and passes_brooks_discipline(ev, Side.LONG)
        ):
            target = ev.ctx.minor_highs[-1].price if ev.ctx.minor_highs else None
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.low,
                target_hint=target,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.86"),
                rationale_code="WEDGE_BOTTOM_LONG",
                rationale_summary=f"三推下降楔形({ev.bar_count.bear_push_count}推)过冲通道线并现多头反转信号K",
                evidence={
                    "bear_pushes": str(ev.bar_count.bear_push_count),
                    "channel_overshoot": "true",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )
        return None
