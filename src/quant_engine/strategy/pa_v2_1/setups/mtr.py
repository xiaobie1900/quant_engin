"""Setup 9: MTR — Major Trend Reversal (trendline break + failed extreme retest + 2nd entry ONLY)."""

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


class MtrDetector:
    setup_type = BrooksSetupType.MTR

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle is BrooksCycle.BARBWIRE:
            return None
        bar = ev.feat.bar

        # Bearish MTR: bull trendline broken + failed retest forming LH + 2nd entry (l_count >= 2)
        if (
            ev.ctx.bull_trendline_broken
            and ev.bar_count.l_count >= 2
            and ev.bar_count.l_triggered_now
            and len(ev.ctx.major_highs) >= 1
            and bar.high <= ev.ctx.major_highs[-1].price
            and passes_brooks_discipline(ev, Side.SHORT, allow_counter_trend_mtr=True)
        ):
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.high,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.89"),
                rationale_code="MTR_BEAR_SECOND_ENTRY",
                rationale_summary=f"多头趋势线已被破坏，回测前高({ev.ctx.major_highs[-1].price:.2f})形成更低高点L2二次入场MTR做空",
                evidence={
                    "major_high": f"{ev.ctx.major_highs[-1].price:.2f}",
                    "l_count": str(ev.bar_count.l_count),
                    "trendline_broken": "true",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        # Bullish MTR: bear trendline broken + failed retest forming HL + 2nd entry (h_count >= 2)
        if (
            ev.ctx.bear_trendline_broken
            and ev.bar_count.h_count >= 2
            and ev.bar_count.h_triggered_now
            and len(ev.ctx.major_lows) >= 1
            and bar.low >= ev.ctx.major_lows[-1].price
            and passes_brooks_discipline(ev, Side.LONG, allow_counter_trend_mtr=True)
        ):
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.low,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.89"),
                rationale_code="MTR_BULL_SECOND_ENTRY",
                rationale_summary=f"空头趋势线已被破坏，回测前低({ev.ctx.major_lows[-1].price:.2f})形成更高低点H2二次入场MTR做多",
                evidence={
                    "major_low": f"{ev.ctx.major_lows[-1].price:.2f}",
                    "h_count": str(ev.bar_count.h_count),
                    "trendline_broken": "true",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )
        return None
