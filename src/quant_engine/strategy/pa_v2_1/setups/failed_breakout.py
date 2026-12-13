"""Setup 5: FAILED_BREAKOUT — failed trading-range breakout snapping back inside within 1~2 bars."""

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


class FailedBreakoutDetector:
    setup_type = BrooksSetupType.FAILED_BREAKOUT

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle is not BrooksCycle.TRADING_RANGE:
            return None
        tr = ev.ctx.tr
        if not tr.active or tr.height <= Decimal("0") or len(ev.ctx.bars) < 6:
            return None

        # Reference range boundaries excluding the last 2 bars so the breakout poke is visible
        prior_bars = list(ev.ctx.bars)[-ev.cfg.tr_lookback : -2]
        if len(prior_bars) < 8:
            return None
        ref_high = max(b.high for b in prior_bars)
        ref_low = min(b.low for b in prior_bars)
        last2 = list(ev.ctx.bars)[-2:]
        bar = ev.feat.bar

        # Failed upside breakout -> SHORT back toward TR low (require strong close CLV <= 0.35 & range >= 0.35 ATR)
        poked_high = any(b.high > ref_high for b in last2)
        if (
            poked_high
            and bar.close < ref_high
            and ev.feat.clv <= Decimal("0.35")
            and ev.feat.atr_ratio >= Decimal("0.35")
            and passes_brooks_discipline(ev, Side.SHORT)
        ):
            sweep_high = max(b.high for b in last2)
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=sweep_high,
                target_hint=ref_low,
                trade_style=TradeStyle.SCALP,
                priority=Decimal("0.91"),
                rationale_code="FAILED_BO_HIGH_SHORT",
                rationale_summary=f"交易区间上沿({ref_high:.2f})假突破后1~2根内收回，反向做空回归区间对边",
                evidence={
                    "ref_high": f"{ref_high:.2f}",
                    "sweep_high": f"{sweep_high:.2f}",
                    "target_low": f"{ref_low:.2f}",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        # Failed downside breakout -> LONG back toward TR high (require strong close CLV >= 0.65 & range >= 0.35 ATR)
        poked_low = any(b.low < ref_low for b in last2)
        if (
            poked_low
            and bar.close > ref_low
            and ev.feat.clv >= Decimal("0.65")
            and ev.feat.atr_ratio >= Decimal("0.35")
            and passes_brooks_discipline(ev, Side.LONG)
        ):
            sweep_low = min(b.low for b in last2)
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=sweep_low,
                target_hint=ref_high,
                trade_style=TradeStyle.SCALP,
                priority=Decimal("0.91"),
                rationale_code="FAILED_BO_LOW_LONG",
                rationale_summary=f"交易区间下沿({ref_low:.2f})假跌破后1~2根内收回，反向做多回归区间对边",
                evidence={
                    "ref_low": f"{ref_low:.2f}",
                    "sweep_low": f"{sweep_low:.2f}",
                    "target_high": f"{ref_high:.2f}",
                    "cycle": ev.cycle_state.cycle.value,
                },
            )
        return None
