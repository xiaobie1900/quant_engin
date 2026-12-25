"""Setup 2: H1_L1_TIGHT — first shallow pullback in tight channel or post-breakout."""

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


class H1L1TightDetector:
    setup_type = BrooksSetupType.H1_L1_TIGHT

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle not in (BrooksCycle.TIGHT_CHANNEL, BrooksCycle.BREAKOUT):
            return None
        # Restrict H1/L1 to early breakout phase (<= h1_max_bars_since_bo bars since breakout); avoid late exhaustion
        if ev.cycle_state.bars_since_breakout > ev.cfg.h1_max_bars_since_bo:
            return None
        ema = ev.ctx.ema_value
        if ema is None:
            return None

        bar = ev.feat.bar
        if (
            ev.cycle_state.always_in is AlwaysInDirection.AIL
            and ev.bar_count.h_count == 1
            and ev.bar_count.h_triggered_now
            and bar.low > ema
            and ev.ctx.bull_ema_gap_count >= 2
            and not is_overextended_from_ema(ev, Side.LONG)
            and passes_brooks_discipline(ev, Side.LONG)
        ):
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.low,
                trade_style=TradeStyle.SCALP,
                priority=Decimal("0.88"),
                rationale_code="H1_TIGHT_CHANNEL",
                rationale_summary=f"强多头窄通道内不碰EMA20的首次浅回调H1买点（缺口K={ev.ctx.bull_ema_gap_count}）",
                evidence={
                    "cycle": ev.cycle_state.cycle.value,
                    "always_in": ev.cycle_state.always_in.value,
                    "h_count": "1",
                    "bull_gap_bars": str(ev.ctx.bull_ema_gap_count),
                },
            )

        if (
            ev.cycle_state.always_in is AlwaysInDirection.AIS
            and ev.bar_count.l_count == 1
            and ev.bar_count.l_triggered_now
            and bar.high < ema
            and ev.ctx.bear_ema_gap_count >= 2
            and not is_overextended_from_ema(ev, Side.SHORT)
            and passes_brooks_discipline(ev, Side.SHORT)
        ):
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.high,
                trade_style=TradeStyle.SCALP,
                priority=Decimal("0.88"),
                rationale_code="L1_TIGHT_CHANNEL",
                rationale_summary=f"强空头窄通道内不碰EMA20的首次浅回调L1卖点（缺口K={ev.ctx.bear_ema_gap_count}）",
                evidence={
                    "cycle": ev.cycle_state.cycle.value,
                    "always_in": ev.cycle_state.always_in.value,
                    "l_count": "1",
                    "bear_gap_bars": str(ev.ctx.bear_ema_gap_count),
                },
            )
        return None
