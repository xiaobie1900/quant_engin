"""Setup 3: FIRST_EMA_GAP — Brooks 20-gap-bar rule (first pullback to EMA20 after 20+ gap bars)."""

from decimal import Decimal

from quant_engine.domain.enums import OrderType, Side
from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupType,
    TradeStyle,
    passes_brooks_discipline,
)


class FirstEmaGapDetector:
    setup_type = BrooksSetupType.FIRST_EMA_GAP

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        ema = ev.ctx.ema_value
        if ema is None:
            return None
        bar = ev.feat.bar

        if (
            ev.ctx.prev_bull_gap_streak >= ev.cfg.ema_gap_streak_min
            and ev.ctx.bars_since_bull_gap_streak <= 3
            and bar.low <= ema
            and bar.close >= ema
            and passes_brooks_discipline(ev, Side.LONG)
        ):
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.low,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.95"),
                rationale_code="FIRST_EMA_GAP_BULL",
                rationale_summary=f"连续{ev.ctx.prev_bull_gap_streak}根多头缺口K后首次回踩EMA20企稳顺势买点",
                evidence={
                    "gap_streak": str(ev.ctx.prev_bull_gap_streak),
                    "ema20": f"{ema:.2f}",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        if (
            ev.ctx.prev_bear_gap_streak >= ev.cfg.ema_gap_streak_min
            and ev.ctx.bars_since_bear_gap_streak <= 3
            and bar.high >= ema
            and bar.close <= ema
            and passes_brooks_discipline(ev, Side.SHORT)
        ):
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=bar.high,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.95"),
                rationale_code="FIRST_EMA_GAP_BEAR",
                rationale_summary=f"连续{ev.ctx.prev_bear_gap_streak}根空头缺口K后首次反弹EMA20受阻顺势卖点",
                evidence={
                    "gap_streak": str(ev.ctx.prev_bear_gap_streak),
                    "ema20": f"{ema:.2f}",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )
        return None
