"""Setup 8: DOUBLE_TOP_BOTTOM — double top / double bottom (including higher-low DB / lower-high DT)."""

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


class DoubleTopBottomDetector:
    setup_type = BrooksSetupType.DOUBLE_TOP_BOTTOM

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle not in (BrooksCycle.TRADING_RANGE, BrooksCycle.BROAD_CHANNEL):
            return None
        atr = ev.ctx.atr_value
        if atr is None or atr <= Decimal("0"):
            return None

        bar = ev.feat.bar
        tol = atr * Decimal("0.50")

        # Double Bottom (or Higher-Low Double Bottom bull flag in AIL)
        if ev.ctx.minor_lows:
            prev_low = ev.ctx.minor_lows[-1]
            # Must be separated by at least 3 bars so it's a real second test
            if (ev.feat.bar_index - prev_low.bar_index) >= 3:
                exact_db = abs(bar.low - prev_low.price) <= tol
                hl_db = (
                    ev.cycle_state.always_in is AlwaysInDirection.AIL
                    and prev_low.price < bar.low <= prev_low.price + atr * Decimal("0.80")
                )
                if (
                    (exact_db or hl_db)
                    and ev.feat.clv >= Decimal("0.65")
                    and ev.feat.atr_ratio >= Decimal("0.35")
                    and passes_brooks_discipline(ev, Side.LONG)
                ):
                    variant = "更高低点双底回调" if (hl_db and not exact_db) else "双底测试失败反转"
                    return BrooksSetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.LONG,
                        signal_feat=ev.feat,
                        entry_order_type=OrderType.STOP_MARKET,
                        sl_anchor=min(bar.low, prev_low.price),
                        trade_style=TradeStyle.SWING,
                        priority=Decimal("0.85"),
                        rationale_code="DOUBLE_BOTTOM_LONG",
                        rationale_summary=f"单周期二次测试低点({prev_low.price:.2f})形成{variant}，现多头信号K",
                        evidence={
                            "prior_low": f"{prev_low.price:.2f}",
                            "bar_low": f"{bar.low:.2f}",
                            "cycle": ev.cycle_state.cycle.value,
                        },
                    )

        # Double Top (or Lower-High Double Top bear flag in AIS)
        if ev.ctx.minor_highs:
            prev_high = ev.ctx.minor_highs[-1]
            if (ev.feat.bar_index - prev_high.bar_index) >= 3:
                exact_dt = abs(bar.high - prev_high.price) <= tol
                lh_dt = (
                    ev.cycle_state.always_in is AlwaysInDirection.AIS
                    and prev_high.price - atr * Decimal("0.80") <= bar.high < prev_high.price
                )
                if (
                    (exact_dt or lh_dt)
                    and ev.feat.clv <= Decimal("0.35")
                    and ev.feat.atr_ratio >= Decimal("0.35")
                    and passes_brooks_discipline(ev, Side.SHORT)
                ):
                    variant = "更低高点双顶回调" if (lh_dt and not exact_dt) else "双顶测试失败反转"
                    return BrooksSetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.SHORT,
                        signal_feat=ev.feat,
                        entry_order_type=OrderType.STOP_MARKET,
                        sl_anchor=max(bar.high, prev_high.price),
                        trade_style=TradeStyle.SWING,
                        priority=Decimal("0.85"),
                        rationale_code="DOUBLE_TOP_SHORT",
                        rationale_summary=f"单周期二次测试高点({prev_high.price:.2f})形成{variant}，现空头信号K",
                        evidence={
                            "prior_high": f"{prev_high.price:.2f}",
                            "bar_high": f"{bar.high:.2f}",
                            "cycle": ev.cycle_state.cycle.value,
                        },
                    )
        return None
