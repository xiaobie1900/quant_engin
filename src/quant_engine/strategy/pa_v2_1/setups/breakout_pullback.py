"""Setup 4: BREAKOUT_PULLBACK — first pullback holding above/below a freshly broken major swing (deduped)."""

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

    def __init__(self) -> None:
        # Dedup: each major swing (is_high, bar_index) can trigger only its FIRST breakout pullback
        self._consumed_swings: set[tuple[bool, int]] = set()

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle not in (
            BrooksCycle.BREAKOUT,
            BrooksCycle.TIGHT_CHANNEL,
            BrooksCycle.BROAD_CHANNEL,
        ):
            return None
        atr = ev.ctx.atr_value
        if atr is None or atr <= Decimal("0") or len(ev.ctx.features) < 9:
            return None

        bar = ev.feat.bar
        recent_feats = list(ev.ctx.features)[-9:-1]
        min_bo_clear = atr * ev.cfg.bo_pb_min_break_atr

        # Bull breakout pullback: strong breakout bar cleared major high >= 0.20 ATR, first retest holds
        if ev.cycle_state.always_in is AlwaysInDirection.AIL and ev.ctx.major_highs:
            sw = ev.ctx.major_highs[-1]
            key = (True, sw.bar_index)
            if key not in self._consumed_swings:
                bo_level = sw.price
                strong_bo_recently = any(
                    f.is_bull_trend_bar and (f.bar.close - bo_level) >= min_bo_clear for f in recent_feats
                )
                retested_hold = (
                    abs(bar.low - bo_level) <= atr * Decimal("0.80")
                    and bar.close > bo_level
                    and bar.low >= bo_level - atr * Decimal("0.30")
                    and ev.feat.clv >= Decimal("0.65")
                )
                if strong_bo_recently and retested_hold and passes_brooks_discipline(ev, Side.LONG):
                    self._consumed_swings.add(key)
                    return BrooksSetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.LONG,
                        signal_feat=ev.feat,
                        entry_order_type=OrderType.STOP_MARKET,
                        sl_anchor=min(bar.low, bo_level),
                        trade_style=TradeStyle.SWING,
                        priority=Decimal("0.90"),
                        rationale_code="BREAKOUT_PULLBACK_LONG",
                        rationale_summary=f"强趋势突破单周期大波段高点({bo_level:.2f})后首次回踩企稳，顺势买点",
                        evidence={
                            "breakout_level": f"{bo_level:.2f}",
                            "swing_idx": str(sw.bar_index),
                            "cycle": ev.cycle_state.cycle.value,
                            "always_in": ev.cycle_state.always_in.value,
                        },
                    )

        # Bear breakout pullback
        if ev.cycle_state.always_in is AlwaysInDirection.AIS and ev.ctx.major_lows:
            sw = ev.ctx.major_lows[-1]
            key = (False, sw.bar_index)
            if key not in self._consumed_swings:
                bo_level = sw.price
                strong_bo_recently = any(
                    f.is_bear_trend_bar and (bo_level - f.bar.close) >= min_bo_clear for f in recent_feats
                )
                retested_hold = (
                    abs(bar.high - bo_level) <= atr * Decimal("0.80")
                    and bar.close < bo_level
                    and bar.high <= bo_level + atr * Decimal("0.30")
                    and ev.feat.clv <= Decimal("0.35")
                )
                if strong_bo_recently and retested_hold and passes_brooks_discipline(ev, Side.SHORT):
                    self._consumed_swings.add(key)
                    return BrooksSetupCandidate(
                        setup_type=self.setup_type,
                        side=Side.SHORT,
                        signal_feat=ev.feat,
                        entry_order_type=OrderType.STOP_MARKET,
                        sl_anchor=max(bar.high, bo_level),
                        trade_style=TradeStyle.SWING,
                        priority=Decimal("0.90"),
                        rationale_code="BREAKOUT_PULLBACK_SHORT",
                        rationale_summary=f"强趋势跌破单周期大波段低点({bo_level:.2f})后首次反抽受阻，顺势卖点",
                        evidence={
                            "breakout_level": f"{bo_level:.2f}",
                            "swing_idx": str(sw.bar_index),
                            "cycle": ev.cycle_state.cycle.value,
                            "always_in": ev.cycle_state.always_in.value,
                        },
                    )
        return None
