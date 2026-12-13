"""Setup 4: BREAKOUT_PULLBACK — first pullback holding above/below a freshly broken major swing."""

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


class BreakoutPullbackDetector:
    setup_type = BrooksSetupType.BREAKOUT_PULLBACK

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle not in (
            BrooksCycle.BREAKOUT,
            BrooksCycle.TIGHT_CHANNEL,
            BrooksCycle.BROAD_CHANNEL,
        ):
            return None
        atr = ev.ctx.atr_value
        if atr is None or atr <= Decimal("0") or len(ev.ctx.bars) < 6:
            return None

        bar = ev.feat.bar
        recent = list(ev.ctx.bars)[-6:-1]

        # Bull breakout pullback: broke above a major swing high, pulled back near it without closing below
        if ev.cycle_state.always_in is AlwaysInDirection.AIL and ev.ctx.major_highs:
            bo_level = ev.ctx.major_highs[-1].price
            broke_recently = any(b.close > bo_level for b in recent)
            retested_hold = (
                abs(bar.low - bo_level) <= atr * Decimal("0.80")
                and bar.close > bo_level
                and bar.low >= bo_level - atr * Decimal("0.35")
            )
            if broke_recently and retested_hold and passes_brooks_discipline(ev, Side.LONG):
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.LONG,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.STOP_MARKET,
                    sl_anchor=min(bar.low, bo_level),
                    trade_style=TradeStyle.SWING,
                    priority=Decimal("0.90"),
                    rationale_code="BREAKOUT_PULLBACK_LONG",
                    rationale_summary=f"突破单周期大波段高点({bo_level:.2f})后首次回踩未跌破，顺势买点",
                    evidence={
                        "breakout_level": f"{bo_level:.2f}",
                        "cycle": ev.cycle_state.cycle.value,
                        "always_in": ev.cycle_state.always_in.value,
                    },
                )

        # Bear breakout pullback
        if ev.cycle_state.always_in is AlwaysInDirection.AIS and ev.ctx.major_lows:
            bo_level = ev.ctx.major_lows[-1].price
            broke_recently = any(b.close < bo_level for b in recent)
            retested_hold = (
                abs(bar.high - bo_level) <= atr * Decimal("0.80")
                and bar.close < bo_level
                and bar.high <= bo_level + atr * Decimal("0.35")
            )
            if broke_recently and retested_hold and passes_brooks_discipline(ev, Side.SHORT):
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.SHORT,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.STOP_MARKET,
                    sl_anchor=max(bar.high, bo_level),
                    trade_style=TradeStyle.SWING,
                    priority=Decimal("0.90"),
                    rationale_code="BREAKOUT_PULLBACK_SHORT",
                    rationale_summary=f"跌破单周期大波段低点({bo_level:.2f})后首次反抽未收回，顺势卖点",
                    evidence={
                        "breakout_level": f"{bo_level:.2f}",
                        "cycle": ev.cycle_state.cycle.value,
                        "always_in": ev.cycle_state.always_in.value,
                    },
                )
        return None
