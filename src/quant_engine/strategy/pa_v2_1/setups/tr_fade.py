"""Setup 6: TR_FADE — buy low / sell high in upper/lower third of a Trading Range with LIMIT order."""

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


class TrFadeDetector:
    setup_type = BrooksSetupType.TR_FADE

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle is not BrooksCycle.TRADING_RANGE:
            return None
        tr = ev.ctx.tr
        if not tr.active or tr.height <= Decimal("0") or tr.bars_in_range < 4:
            return None

        bar = ev.feat.bar
        recent = list(ev.ctx.bars)[-3:]
        # Require sweep-and-reclaim confirmation near TR edge + sufficient SL room (estimated fee_r <= 0.09)
        if bar.close < tr.lower_third and passes_brooks_discipline(ev, Side.LONG):
            limit_px = (bar.open + bar.close) / Decimal("2")
            sl_anchor = min(bar.low, tr.low)
            sl_pct = abs(limit_px - sl_anchor) / limit_px if limit_px > Decimal("0") else Decimal("0")
            swept_low = any(b.low <= tr.low + tr.height * Decimal("0.08") for b in recent)
            if swept_low and sl_pct >= Decimal("0.0055"):
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.LONG,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.LIMIT,
                    entry_price_hint=limit_px,
                    sl_anchor=sl_anchor,
                    target_hint=tr.upper_third,
                    trade_style=TradeStyle.SCALP,
                    priority=Decimal("0.84"),
                    rationale_code="TR_FADE_LOWER_THIRD_LONG",
                    rationale_summary=f"交易区间下1/3({tr.low:.2f}~{tr.lower_third:.2f})刺破收回现反转K，挂Maker限价单低吸",
                    evidence={
                        "tr_low": f"{tr.low:.2f}",
                        "tr_high": f"{tr.high:.2f}",
                        "limit_price": f"{limit_px:.2f}",
                        "cycle": ev.cycle_state.cycle.value,
                    },
                )

        # Upper third -> SHORT with Maker LIMIT order
        if bar.close > tr.upper_third and passes_brooks_discipline(ev, Side.SHORT):
            limit_px = (bar.open + bar.close) / Decimal("2")
            sl_anchor = max(bar.high, tr.high)
            sl_pct = abs(sl_anchor - limit_px) / limit_px if limit_px > Decimal("0") else Decimal("0")
            swept_high = any(b.high >= tr.high - tr.height * Decimal("0.08") for b in recent)
            if swept_high and sl_pct >= Decimal("0.0055"):
                return BrooksSetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.SHORT,
                    signal_feat=ev.feat,
                    entry_order_type=OrderType.LIMIT,
                    entry_price_hint=limit_px,
                    sl_anchor=sl_anchor,
                    target_hint=tr.lower_third,
                    trade_style=TradeStyle.SCALP,
                    priority=Decimal("0.84"),
                    rationale_code="TR_FADE_UPPER_THIRD_SHORT",
                    rationale_summary=f"交易区间上1/3({tr.upper_third:.2f}~{tr.high:.2f})刺破收回现反转K，挂Maker限价单高抛",
                    evidence={
                        "tr_low": f"{tr.low:.2f}",
                        "tr_high": f"{tr.high:.2f}",
                        "limit_price": f"{limit_px:.2f}",
                        "cycle": ev.cycle_state.cycle.value,
                    },
                )
        return None
