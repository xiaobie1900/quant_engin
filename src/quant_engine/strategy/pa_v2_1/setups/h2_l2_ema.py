"""Setup 1: H2_L2_EMA — second-entry pullback to EMA20 in Always-In channel."""

from decimal import Decimal

from quant_engine.domain.enums import OrderType, Side
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle
from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupType,
    TradeStyle,
    passes_brooks_discipline,
)


class H2L2EmaDetector:
    setup_type = BrooksSetupType.H2_L2_EMA

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle not in (BrooksCycle.BROAD_CHANNEL, BrooksCycle.TIGHT_CHANNEL):
            return None
        ema = ev.ctx.ema_value
        atr = ev.ctx.atr_value
        if ema is None or atr is None or atr <= Decimal("0"):
            return None

        bar = ev.feat.bar
        recent = list(ev.ctx.bars)[-3:]
        near_ema_dist = atr * ev.cfg.h2_near_ema_atr

        valid_counts = (2, 3) if ev.cfg.enable_h3_l3_flag else (2,)
        h2_ready = ev.bar_count.h2_setup_armed or (
            ev.bar_count.h_count in valid_counts and ev.bar_count.h_triggered_now
        )
        if ev.cycle_state.always_in is AlwaysInDirection.AIL and h2_ready:
            touched_near_ema = any(abs(b.low - ema) <= near_ema_dist or b.low <= ema for b in recent)
            if touched_near_ema and passes_brooks_discipline(ev, Side.LONG):
                pb_low = min(b.low for b in recent)
                mode_tag = "H2信号K预挂单" if ev.bar_count.h2_setup_armed else f"H{ev.bar_count.h_count}突破确认"
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.LONG,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.STOP_MARKET,
                    sl_anchor=pb_low,
                    trade_style=TradeStyle.SWING,
                    priority=Decimal("0.93"),
                    rationale_code="H2_EMA_PULLBACK",
                    rationale_summary=f"顺AIL多头通道回踩EMA20附近形成{mode_tag}买点（CLV={ev.feat.clv:.2f}）",
                    evidence={
                        "cycle": ev.cycle_state.cycle.value,
                        "always_in": ev.cycle_state.always_in.value,
                        "h_count": str(ev.bar_count.h_count),
                        "h2_armed": str(ev.bar_count.h2_setup_armed).lower(),
                        "ema20": f"{ema:.2f}",
                    },
                )

        l2_ready = ev.bar_count.l2_setup_armed or (
            ev.bar_count.l_count in valid_counts and ev.bar_count.l_triggered_now
        )
        if ev.cycle_state.always_in is AlwaysInDirection.AIS and l2_ready:
            touched_near_ema = any(abs(b.high - ema) <= near_ema_dist or b.high >= ema for b in recent)
            if touched_near_ema and passes_brooks_discipline(ev, Side.SHORT):
                pb_high = max(b.high for b in recent)
                mode_tag = "L2信号K预挂单" if ev.bar_count.l2_setup_armed else f"L{ev.bar_count.l_count}突破确认"
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.SHORT,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.STOP_MARKET,
                    sl_anchor=pb_high,
                    trade_style=TradeStyle.SWING,
                    priority=Decimal("0.93"),
                    rationale_code="L2_EMA_PULLBACK",
                    rationale_summary=f"顺AIS空头通道回踩EMA20附近形成{mode_tag}卖点（CLV={ev.feat.clv:.2f}）",
                    evidence={
                        "cycle": ev.cycle_state.cycle.value,
                        "always_in": ev.cycle_state.always_in.value,
                        "l_count": str(ev.bar_count.l_count),
                        "l2_armed": str(ev.bar_count.l2_setup_armed).lower(),
                        "ema20": f"{ema:.2f}",
                    },
                )
        return None
