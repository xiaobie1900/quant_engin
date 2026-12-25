"""Setup 12: COMPRESSION_BREAKOUT — Al Brooks tight-flag / ii / volatility compression breakout."""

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


class CompressionBreakoutDetector:
    """Detects decisive trend-bar breakouts out of a tight prior compression box or ii/ioi coil.

    Anti-lookahead guarantee: the compression box [box_low, box_high] is computed strictly from
    closed bars BEFORE the current breakout bar (`bars[-(lookback+1):-1]`).
    """

    setup_type = BrooksSetupType.COMPRESSION_BREAKOUT

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None:
        if ev.cycle_state.cycle is BrooksCycle.BARBWIRE:
            return None

        atr = ev.ctx.atr_value
        lookback = max(3, ev.cfg.comp_lookback)
        if atr is None or atr <= ZERO or len(ev.ctx.bars) < (lookback + 2):
            return None

        # Strictly prior closed bars (exclude current bar) to prevent lookahead
        bars_list = list(ev.ctx.bars)
        prior_box = bars_list[-(lookback + 1) : -1]
        prior_feats = list(ev.ctx.features)[-(lookback + 1) : -1]
        box_high = max(b.high for b in prior_box)
        box_low = min(b.low for b in prior_box)
        box_height = box_high - box_low
        if box_height <= ZERO:
            return None

        box_height_atr = box_height / atr
        had_ii_coil = any(f.is_ii or f.is_ioi for f in prior_feats[-3:])
        is_compressed = (box_height_atr <= ev.cfg.comp_max_height_atr) or (
            had_ii_coil and box_height_atr <= (ev.cfg.comp_max_height_atr * Decimal("1.35"))
        )
        if not is_compressed:
            return None

        bar = ev.feat.bar
        min_clear = atr * ev.cfg.comp_min_break_atr
        ema = ev.ctx.ema_value
        slow_ema = ev.ctx.slow_ema_value

        # Upside compression breakout
        if (
            ev.feat.is_bull_trend_bar
            and not ev.feat.is_climax
            and (bar.close - box_high) >= min_clear
            and is_valid_signal_bar(ev.feat, Side.LONG, ev.cfg)
            and not is_overextended_from_ema(ev, Side.LONG)
        ):
            if ema is not None and bar.close < ema:
                return None
            if (
                slow_ema is not None
                and ev.cfg.slow_ema_filter_mode in ("all", "trend_only")
                and bar.close < slow_ema
            ):
                return None
            sl_anchor = min(bar.low, box_low)
            target_hint = (box_high + max(box_height * Decimal("1.5"), atr * Decimal("2.5"))) if ev.cfg.use_measured_move_target else None
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.LONG,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=sl_anchor,
                target_hint=target_hint,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.93"),
                rationale_code="COMPRESSION_BO_LONG",
                rationale_summary=(
                    f"窄幅压缩蓄势({lookback}K,高度{box_height_atr:.2f}ATR)后强阳线向上突破上沿({box_high:.2f})"
                ),
                evidence={
                    "box_high": f"{box_high:.2f}",
                    "box_low": f"{box_low:.2f}",
                    "box_height_atr": f"{box_height_atr:.2f}",
                    "had_ii_coil": str(had_ii_coil).lower(),
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        # Downside compression breakout
        if (
            ev.feat.is_bear_trend_bar
            and not ev.feat.is_climax
            and (box_low - bar.close) >= min_clear
            and is_valid_signal_bar(ev.feat, Side.SHORT, ev.cfg)
            and not is_overextended_from_ema(ev, Side.SHORT)
        ):
            if ema is not None and bar.close > ema:
                return None
            if (
                slow_ema is not None
                and ev.cfg.slow_ema_filter_mode in ("all", "trend_only")
                and bar.close > slow_ema
            ):
                return None
            sl_anchor = max(bar.high, box_high)
            target_hint = (box_low - max(box_height * Decimal("1.5"), atr * Decimal("2.5"))) if ev.cfg.use_measured_move_target else None
            return BrooksSetupCandidate(
                setup_type=self.setup_type,
                side=Side.SHORT,
                signal_feat=ev.feat,
                entry_order_type=OrderType.STOP_MARKET,
                sl_anchor=sl_anchor,
                target_hint=target_hint,
                trade_style=TradeStyle.SWING,
                priority=Decimal("0.93"),
                rationale_code="COMPRESSION_BO_SHORT",
                rationale_summary=(
                    f"窄幅压缩蓄势({lookback}K,高度{box_height_atr:.2f}ATR)后强阴线向下跌破下沿({box_low:.2f})"
                ),
                evidence={
                    "box_high": f"{box_high:.2f}",
                    "box_low": f"{box_low:.2f}",
                    "box_height_atr": f"{box_height_atr:.2f}",
                    "had_ii_coil": str(had_ii_coil).lower(),
                    "cycle": ev.cycle_state.cycle.value,
                },
            )

        return None
