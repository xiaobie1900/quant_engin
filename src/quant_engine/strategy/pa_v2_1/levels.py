"""Single-TF OpposingLevelProvider built strictly from execution-TF major swings and TR edges."""

from decimal import Decimal

from quant_engine.domain.enums import Side
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.ports import OpposingLevel


class SingleTfOpposingLevelProvider:
    """Provides nearest opposing S/R level strictly from execution-TF ChartContext (zero HTF data)."""

    def __init__(self, ctx: ChartContext) -> None:
        self._ctx = ctx

    def nearest_opposing_level(self, side: Side, entry_price: Decimal) -> OpposingLevel | None:
        candidates: list[OpposingLevel] = []

        # 1. Active Trading Range opposite boundary
        if self._ctx.tr.active:
            atr = self._ctx.atr_value or Decimal("0")
            pad = atr * Decimal("0.10")
            if side is Side.LONG and self._ctx.tr.high > entry_price:
                candidates.append(
                    OpposingLevel(low=self._ctx.tr.high - pad, high=self._ctx.tr.high + pad, source="TR_HIGH")
                )
            elif side is Side.SHORT and self._ctx.tr.low < entry_price:
                candidates.append(
                    OpposingLevel(low=self._ctx.tr.low - pad, high=self._ctx.tr.low + pad, source="TR_LOW")
                )

        # 2. Execution-TF Major Swing levels (only levels strictly ahead of entry_price)
        for lvl in self._ctx.key_levels:
            if side is Side.LONG and lvl.is_resistance and lvl.low > entry_price:
                candidates.append(OpposingLevel(low=lvl.low, high=lvl.high, source=lvl.level_id))
            elif side is Side.SHORT and not lvl.is_resistance and lvl.high < entry_price:
                candidates.append(OpposingLevel(low=lvl.low, high=lvl.high, source=lvl.level_id))

        if not candidates:
            return None

        if side is Side.LONG:
            return min(candidates, key=lambda c: c.low - entry_price)
        return min(candidates, key=lambda c: entry_price - c.high)
