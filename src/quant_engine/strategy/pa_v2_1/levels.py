"""Single-TF OpposingLevelProvider built strictly from execution-TF major swings and TR edges."""

from decimal import Decimal
from typing import Callable

from quant_engine.domain.enums import Side
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle, CycleState
from quant_engine.strategy.ports import OpposingLevel


class SingleTfOpposingLevelProvider:
    """Provides nearest opposing S/R level strictly from execution-TF ChartContext (zero HTF data)."""

    def __init__(
        self,
        ctx: ChartContext,
        cfg: PaV21Config | None = None,
        cycle_getter: Callable[[], CycleState] | None = None,
    ) -> None:
        self._ctx = ctx
        self._cfg = cfg or ctx.cfg
        self._cycle_getter = cycle_getter

    def _is_with_trend(self, side: Side) -> bool:
        if self._cycle_getter is None:
            return False
        cs = self._cycle_getter()
        if cs.cycle not in (BrooksCycle.BREAKOUT, BrooksCycle.TIGHT_CHANNEL, BrooksCycle.BROAD_CHANNEL):
            return False
        return (side is Side.LONG and cs.always_in is AlwaysInDirection.AIL) or (
            side is Side.SHORT and cs.always_in is AlwaysInDirection.AIS
        )

    def nearest_opposing_level(self, side: Side, entry_price: Decimal) -> OpposingLevel | None:
        mode = self._cfg.opposing_cap_mode
        if mode == "off":
            return None

        skip_weak_swings = mode == "skip_with_trend" and self._is_with_trend(side)
        min_touches = max(1, self._cfg.opposing_min_touches)
        candidates: list[OpposingLevel] = []

        # 1. Active Trading Range opposite boundary (always respected unless mode == "off")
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

        # 2. Execution-TF Major Swing levels (only levels strictly ahead of entry_price; skipped in tr_only mode)
        if mode != "tr_only":
            for lvl in self._ctx.key_levels:
                # In skip_with_trend mode, treat single/weak prior swings as trend magnets rather than walls
                if skip_weak_swings and lvl.touch_count < min_touches:
                    continue
                if side is Side.LONG and lvl.is_resistance and lvl.low > entry_price:
                    candidates.append(OpposingLevel(low=lvl.low, high=lvl.high, source=lvl.level_id))
                elif side is Side.SHORT and not lvl.is_resistance and lvl.high < entry_price:
                    candidates.append(OpposingLevel(low=lvl.low, high=lvl.high, source=lvl.level_id))

        if not candidates:
            return None

        if side is Side.LONG:
            return min(candidates, key=lambda c: c.low - entry_price)
        return min(candidates, key=lambda c: entry_price - c.high)
