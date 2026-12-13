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
        atr = ev.ctx.atr_value or Decimal("0")
        bar = ev.feat.bar
        recent = list(ev.ctx.bars)[-5:]
        tol = atr * Decimal("0.20")

        # Bearish MTR: bull trendline broken + failed retest (LH or slightly-higher-high <= +0.20 ATR) + 2nd entry
        l2_ready = ev.bar_count.l2_setup_armed or (ev.bar_count.l_count >= 2 and ev.bar_count.l_triggered_now)
        if (
            ev.ctx.bull_trendline_broken
            and l2_ready
            and len(ev.ctx.major_highs) >= 1
            and bar.high <= (ev.ctx.major_highs[-1].price + tol)
            and passes_brooks_discipline(ev, Side.SHORT, allow_counter_trend_mtr=True)
        ):
            retest_peak = max((b.high for b in recent), default=bar.high)
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=max(bar.high, retest_peak),
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.94"),
                rationale_code="MTR_BEAR_SECOND_ENTRY",
                rationale_summary=(
                    f"多头趋势线已被破坏，回测前高({ev.ctx.major_highs[-1].price:.2f})失败形成L2二次入场MTR做空"
                ),
                evidence={
                    "major_high": f"{ev.ctx.major_highs[-1].price:.2f}",
                    "retest_peak": f"{retest_peak:.2f}",
                    "l_count": str(ev.bar_count.l_count),
                    "trendline_broken": "true",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        # Bullish MTR: bear trendline broken + failed retest (HL or slightly-lower-low >= -0.20 ATR) + 2nd entry
        h2_ready = ev.bar_count.h2_setup_armed or (ev.bar_count.h_count >= 2 and ev.bar_count.h_triggered_now)
        if (
            ev.ctx.bear_trendline_broken
            and h2_ready
            and len(ev.ctx.major_lows) >= 1
            and bar.low >= (ev.ctx.major_lows[-1].price - tol)
            and passes_brooks_discipline(ev, Side.LONG, allow_counter_trend_mtr=True)
        ):
            retest_trough = min((b.low for b in recent), default=bar.low)
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=min(bar.low, retest_trough),
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.94"),
                rationale_code="MTR_BULL_SECOND_ENTRY",
                rationale_summary=(
                    f"空头趋势线已被破坏，回测前低({ev.ctx.major_lows[-1].price:.2f})失败形成H2二次入场MTR做多"
                ),
                evidence={
                    "major_low": f"{ev.ctx.major_lows[-1].price:.2f}",
                    "retest_trough": f"{retest_trough:.2f}",
                    "h_count": str(ev.bar_count.h_count),
                    "trendline_broken": "true",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )
        return None
