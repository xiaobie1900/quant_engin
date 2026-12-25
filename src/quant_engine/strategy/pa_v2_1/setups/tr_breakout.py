"""Setup 11: TR_BREAKOUT — decisive breakout from a mature single-TF Trading Range (strictly anti-lookahead)."""

from decimal import Decimal

from quant_engine.domain.enums import OrderType, Side
from quant_engine.strategy.pa_v2_1.cycle import BrooksCycle
from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupType,
    TradeStyle,
    is_overextended_from_ema,
    is_valid_signal_bar,
)

ZERO = Decimal("0")


class TrBreakoutDetector:
    """Detects strong trend-bar breakouts beyond the PRIOR bar's mature Trading Range box."""

    setup_type = BrooksSetupType.TR_BREAKOUT

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle is BrooksCycle.BARBWIRE:
            return None

        # Strictly use prev_tr (snapshotted BEFORE current bar arrived) to prevent lookahead
        prev_tr = ev.ctx.prev_tr
        atr = ev.ctx.atr_value
        if (
            not prev_tr.active
            or prev_tr.bars_in_range < ev.cfg.tr_bo_min_bars_in_range
            or prev_tr.height <= ZERO
            or atr is None
            or atr <= ZERO
        ):
            return None

        bar = ev.feat.bar
        min_clear = atr * ev.cfg.tr_bo_min_close_beyond_atr
        slow_ema = ev.ctx.slow_ema_value

        # Upside TR breakout
        if (
            ev.feat.is_bull_trend_bar
            and not ev.feat.is_climax
            and (bar.close - prev_tr.high) >= min_clear
            and is_valid_signal_bar(ev.feat, Side.LONG, ev.cfg)
            and not is_overextended_from_ema(ev, Side.LONG)
        ):
            if (
                slow_ema is not None
                and ev.cfg.slow_ema_filter_mode in ("all", "trend_only")
                and bar.close < slow_ema
            ):
                return None
            # Anchor SL structurally below the signal bar (clamped no wider than TR midpoint if bar spanned whole box)
            sl_anchor = max(prev_tr.mid, bar.low) if bar.low < prev_tr.mid < bar.close else bar.low
            target_hint = (prev_tr.high + prev_tr.height) if ev.cfg.use_measured_move_target else None
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=sl_anchor,
                target_hint=target_hint,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.92"),
                rationale_code="TR_BREAKOUT_LONG",
                rationale_summary=(
                    f"成熟震荡区间({prev_tr.bars_in_range}K,上沿{prev_tr.high:.2f})被强阳线有效突破，顺势做多"
                ),
                evidence={
                    "prev_tr_high": f"{prev_tr.high:.2f}",
                    "prev_tr_low": f"{prev_tr.low:.2f}",
                    "bars_in_range": str(prev_tr.bars_in_range),
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        # Downside TR breakout
        if (
            ev.feat.is_bear_trend_bar
            and not ev.feat.is_climax
            and (prev_tr.low - bar.close) >= min_clear
            and is_valid_signal_bar(ev.feat, Side.SHORT, ev.cfg)
            and not is_overextended_from_ema(ev, Side.SHORT)
        ):
            if (
                slow_ema is not None
                and ev.cfg.slow_ema_filter_mode in ("all", "trend_only")
                and bar.close > slow_ema
            ):
                return None
            sl_anchor = min(prev_tr.mid, bar.high) if bar.close < prev_tr.mid < bar.high else bar.high
            target_hint = (prev_tr.low - prev_tr.height) if ev.cfg.use_measured_move_target else None
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=sl_anchor,
                target_hint=target_hint,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.92"),
                rationale_code="TR_BREAKOUT_SHORT",
                rationale_summary=(
                    f"成熟震荡区间({prev_tr.bars_in_range}K,下沿{prev_tr.low:.2f})被强阴线有效跌破，顺势做空"
                ),
                evidence={
                    "prev_tr_high": f"{prev_tr.high:.2f}",
                    "prev_tr_low": f"{prev_tr.low:.2f}",
                    "bars_in_range": str(prev_tr.bars_in_range),
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        return None
