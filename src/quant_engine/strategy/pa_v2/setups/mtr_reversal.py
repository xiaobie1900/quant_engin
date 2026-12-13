"""Setup D: Al Brooks Major Trend Reversal (MTR) — requires ExecTF CHoCH + HTF magnet/exhaustion resonance."""

from decimal import Decimal

from quant_engine.domain.enums import MarketCycle, SetupType, Side, StructureState
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext

ZERO = Decimal("0")


class MajorTrendReversalDetector:
    """Detects ExecTF CHoCH + failed second test validated by HTF magnet or HTF CHoCH resonance.

    Selective HTF Scenario 3: counter-trend reversals on ExecTF alone have low win rate (80% fail),
    so MTR requires confluence with an HTF KeyZone, HTF range edge, or HTF CHoCH.
    """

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
        tol = ctx.atr_exec * Decimal("1.0")

        # Bullish MTR: ExecTF CHOCH_UP + Higher Low + HTF support magnet / HTF CHoCH resonance
        if ctx.trend_bias is Side.LONG and last_sl is not None:
            local_low = min(b.low for b in recent[-3:])
            htf_support = ctx.registry.support_zones_near(local_low, tol)
            has_htf_resonance = (
                bool(htf_support)
                or ctx.ctx_structure_state is StructureState.TRANSITION_CHOCH
                or ctx.is_htf_range_extreme(Side.SHORT, local_low)
            )
            if has_htf_resonance and local_low > last_sl.price and bar.is_bullish and bar.close > recent[-2].high:
                return SetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.LONG,
                    signal_bar=bar,
                    structural_sl_anchor=local_low,
                    target_hint=last_sh.price if last_sh is not None and last_sh.price > bar.close else None,
                    rationale_code="MTR_HL_REVERSAL_LONG",
                    rationale_summary=(
                        f"{ctx.exec_tf.value}出现向上CHoCH并形成Higher Low，"
                        f"叠加{ctx.ctx_tf.value}关键位/结构共振反转做多"
                    ),
                    tags=("TRANSITION_CHOCH", "MTR_REVERSAL", "HIGHER_LOW", "HTF_RESONANCE"),
                    evidence={
                        "last_swing_low": f"{last_sl.price:.2f}",
                        "local_hl": f"{local_low:.2f}",
                        "htf_zone": htf_support[0].zone_id if htf_support else "CHOCH_OR_EDGE",
                    },
                    confluence_zone=htf_support[0] if htf_support else None,
                )

        # Bearish MTR: ExecTF CHOCH_DOWN + Lower High + HTF resistance magnet / HTF CHoCH resonance
        if ctx.trend_bias is Side.SHORT and last_sh is not None:
            local_high = max(b.high for b in recent[-3:])
            htf_res = ctx.registry.resistance_zones_near(local_high, tol)
            has_htf_resonance = (
                bool(htf_res)
                or ctx.ctx_structure_state is StructureState.TRANSITION_CHOCH
                or ctx.is_htf_range_extreme(Side.LONG, local_high)
            )
            if has_htf_resonance and local_high < last_sh.price and bar.is_bearish and bar.close < recent[-2].low:
                return SetupCandidate(
                    setup_type=self.setup_type,
                    side=Side.SHORT,
                    signal_bar=bar,
                    structural_sl_anchor=local_high,
                    target_hint=last_sl.price if last_sl is not None and last_sl.price < bar.close else None,
                    rationale_code="MTR_LH_REVERSAL_SHORT",
                    rationale_summary=(
                        f"{ctx.exec_tf.value}出现向下CHoCH并形成Lower High，"
                        f"叠加{ctx.ctx_tf.value}关键位/结构共振反转做空"
                    ),
                    tags=("TRANSITION_CHOCH", "MTR_REVERSAL", "LOWER_HIGH", "HTF_RESONANCE"),
                    evidence={
                        "last_swing_high": f"{last_sh.price:.2f}",
                        "local_lh": f"{local_high:.2f}",
                        "htf_zone": htf_res[0].zone_id if htf_res else "CHOCH_OR_EDGE",
                    },
                    confluence_zone=htf_res[0] if htf_res else None,
                )

        return None
