"""Setup D: Al Brooks Major Trend Reversal (MTR) — disabled by default for ablation."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side, StructureState
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class MajorTrendReversalDetector:
    """Detects CHoCH followed by a failed second test (Lower High / Higher Low) reversal."""

    setup_type: SetupType = SetupType.MTR_REVERSAL

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None:
        if ctx.cycle is MarketCycle.CHOP_BARBWIRE:
            return None
        if ctx.structure_state is not StructureState.TRANSITION_CHOCH:
            return None
        if ctx.atr_exec is None or ctx.atr_exec <= ZERO or len(ctx.exec_bars) < 6:
            return None

        recent = ctx.exec_bars[-6:]
        last_sh = ctx.structure.last_swing_high
        last_sl = ctx.structure.last_swing_low

        # Bullish MTR: CHOCH_UP occurred; now retesting above last_sl (Higher Low) and turning bullish
        if ctx.trend_bias is Side.LONG and last_sl is not None:
            local_low = min(b.low for b in recent[-3:])
            if local_low > last_sl.price and bar.is_bullish and bar.close > recent[-2].high:
                return SetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.LONG,
                    signal_bar=bar,
                    structural_sl_anchor=local_low,
                    target_hint=last_sh.price if last_sh is not None and last_sh.price > bar.close else None,
                    rationale_code="MTR_HL_REVERSAL_LONG",
                    rationale_summary=(
                        f"{ctx.ctx_tf.value}出现向上CHoCH结构转换，{ctx.exec_tf.value}二次测试形成Higher Low后反转做多"
                    ),
                    tags=("TRANSITION_CHOCH", "MTR_REVERSAL", "HIGHER_LOW"),
                    evidence={
                        "last_swing_low": f"{last_sl.price:.2f}",
                        "local_hl": f"{local_low:.2f}",
                    },
                )

        # Bearish MTR: CHOCH_DOWN occurred; now retesting below last_sh (Lower High) and turning bearish
        if ctx.trend_bias is Side.SHORT and last_sh is not None:
            local_high = max(b.high for b in recent[-3:])
            if local_high < last_sh.price and bar.is_bearish and bar.close < recent[-2].low:
                return SetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.SHORT,
                    signal_bar=bar,
                    structural_sl_anchor=local_high,
                    target_hint=last_sl.price if last_sl is not None and last_sl.price < bar.close else None,
                    rationale_code="MTR_LH_REVERSAL_SHORT",
                    rationale_summary=(
                        f"{ctx.ctx_tf.value}出现向下CHoCH结构转换，{ctx.exec_tf.value}二次测试形成Lower High后反转做空"
                    ),
                    tags=("TRANSITION_CHOCH", "MTR_REVERSAL", "LOWER_HIGH"),
                    evidence={
                        "last_swing_high": f"{last_sh.price:.2f}",
                        "local_lh": f"{local_high:.2f}",
                    },
                )

        return None
