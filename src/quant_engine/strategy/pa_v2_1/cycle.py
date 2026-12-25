"""L2: Always-In direction + Al Brooks 5-state market cycle state machine."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from quant_engine.strategy.pa_v2_1.anatomy import BarFeatures
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext

ZERO = Decimal("0")


class AlwaysInDirection(StrEnum):
    """Brooks Always-In market direction."""

    AIL = "AIL"  # Always-In Long
    AIS = "AIS"  # Always-In Short
    NEUTRAL = "NEUTRAL"


class BrooksCycle(StrEnum):
    """Al Brooks 5-state market cycle: Breakout -> Tight Channel -> Broad Channel -> TR <-> Barbwire."""

    BREAKOUT = "BREAKOUT"
    TIGHT_CHANNEL = "TIGHT_CHANNEL"
    BROAD_CHANNEL = "BROAD_CHANNEL"
    TRADING_RANGE = "TRADING_RANGE"
    BARBWIRE = "BARBWIRE"


@dataclass(frozen=True, slots=True)
class CycleState:
    always_in: AlwaysInDirection
    cycle: BrooksCycle
    transition_reason: str
    consec_bull_trend: int
    consec_bear_trend: int
    bars_since_breakout: int = 999


class MarketCycleEngine:
    """Maintains Always-In direction and 5-state Brooks cycle purely from single-TF ChartContext."""

    def __init__(self, cfg: PaV21Config) -> None:
        self._cfg = cfg
        self.always_in: AlwaysInDirection = AlwaysInDirection.NEUTRAL
        self.cycle: BrooksCycle = BrooksCycle.TRADING_RANGE
        self.last_transition_reason: str = "初始状态"
        self._consec_bull_trend: int = 0
        self._consec_bear_trend: int = 0
        self._bars_since_breakout: int = 999

    def update(self, feat: BarFeatures, ctx: ChartContext) -> CycleState:
        """Update Always-In direction and 5-state market cycle on a closed bar."""
        if feat.is_bull_trend_bar:
            self._consec_bull_trend += 1
            self._consec_bear_trend = 0
        elif feat.is_bear_trend_bar:
            self._consec_bear_trend += 1
            self._consec_bull_trend = 0
        else:
            self._consec_bull_trend = 0
            self._consec_bear_trend = 0

        # 1. Check BARBWIRE first (hard no-trade safety gate)
        is_barbwire = self._detect_barbwire(ctx)

        # 2. Check Breakout & Always-In flip (with structure-first protection against TR mis-wipe)
        prev_ai = self.always_in
        ai_reason = ""
        is_bull_bo = self._is_bull_breakout(feat, ctx)
        is_bear_bo = self._is_bear_breakout(feat, ctx)

        bull_hl_intact = (
            self.always_in is AlwaysInDirection.AIL
            and len(ctx.major_lows) >= 2
            and ctx.major_lows[-1].price > ctx.major_lows[-2].price
            and feat.bar.close >= ctx.major_lows[-1].price
        )
        bear_lh_intact = (
            self.always_in is AlwaysInDirection.AIS
            and len(ctx.major_highs) >= 2
            and ctx.major_highs[-1].price < ctx.major_highs[-2].price
            and feat.bar.close <= ctx.major_highs[-1].price
        )
        # Optional slow-EMA macro trend flag protection: avoid falsely wiping Always-In during a shallow pullback flag
        if self._cfg.preserve_ai_with_slow_ema and ctx.slow_ema_value is not None and ctx.ema_value is not None:
            if (
                self.always_in is AlwaysInDirection.AIL
                and ctx.ema_value > ctx.slow_ema_value
                and feat.bar.close > ctx.slow_ema_value
            ):
                bull_hl_intact = True
            elif (
                self.always_in is AlwaysInDirection.AIS
                and ctx.ema_value < ctx.slow_ema_value
                and feat.bar.close < ctx.slow_ema_value
            ):
                bear_lh_intact = True

        if is_bull_bo:
            self.always_in = AlwaysInDirection.AIL
            self._bars_since_breakout = 0
            ai_reason = f"连续{self._consec_bull_trend}根多头强趋势K突破近期波段高点，翻转AIL"
        elif is_bear_bo:
            self.always_in = AlwaysInDirection.AIS
            self._bars_since_breakout = 0
            ai_reason = f"连续{self._consec_bear_trend}根空头强趋势K跌破近期波段低点，翻转AIS"
        else:
            self._bars_since_breakout = min(999, self._bars_since_breakout + 1)
            if is_barbwire:
                self.always_in = AlwaysInDirection.NEUTRAL
                ai_reason = "进入密集重叠铁丝网，Always-In归中性"
            elif ctx.tr.active and not bull_hl_intact and not bear_lh_intact:
                self.always_in = AlwaysInDirection.NEUTRAL
                ai_reason = "大波段结构已走平且双向穿越EMA，进入交易区间，Always-In归中性"

        # 3. Classify 5-state market cycle
        prev_cycle = self.cycle
        reason = self.last_transition_reason

        if is_barbwire:
            new_cycle = BrooksCycle.BARBWIRE
            reason = "近5根K线十字星密集且高度重叠，进入铁丝网禁入区"
        elif is_bull_bo or is_bear_bo:
            new_cycle = BrooksCycle.BREAKOUT
            reason = ai_reason
        elif ctx.tr.active and not bull_hl_intact and not bear_lh_intact:
            new_cycle = BrooksCycle.TRADING_RANGE
            reason = f"重叠度高且EMA走平(斜率={ctx.ema_slope_atr:+.3f}ATR)，进入交易区间"
        elif self.always_in in (AlwaysInDirection.AIL, AlwaysInDirection.AIS):
            if self._is_tight_channel(ctx) and not ctx.tr.active:
                new_cycle = BrooksCycle.TIGHT_CHANNEL
                reason = "顺势回调浅、缺口K活跃且EMA斜率稳健，维持窄通道"
            else:
                new_cycle = BrooksCycle.BROAD_CHANNEL
                reason = "大波段HL/LH结构完好，维持Always-In趋势宽通道回调"
        else:
            # Neutral without active TR box: check if EMA slope indicates a directional channel
            if ctx.ema_slope_atr >= Decimal("0.12") and ctx.ema_value is not None and feat.bar.close > ctx.ema_value:
                self.always_in = AlwaysInDirection.AIL
                new_cycle = BrooksCycle.BROAD_CHANNEL
                reason = "价格站稳上升EMA上方，转入多头宽通道"
            elif ctx.ema_slope_atr <= Decimal("-0.12") and ctx.ema_value is not None and feat.bar.close < ctx.ema_value:
                self.always_in = AlwaysInDirection.AIS
                new_cycle = BrooksCycle.BROAD_CHANNEL
                reason = "价格位于下降EMA下方，转入空头宽通道"
            else:
                new_cycle = BrooksCycle.TRADING_RANGE
                reason = "无明确Always-In方向，按交易区间处理"

        if new_cycle != prev_cycle or self.always_in != prev_ai:
            self.last_transition_reason = reason
        self.cycle = new_cycle

        return CycleState(
            always_in=self.always_in,
            cycle=self.cycle,
            transition_reason=self.last_transition_reason,
            consec_bull_trend=self._consec_bull_trend,
            consec_bear_trend=self._consec_bear_trend,
            bars_since_breakout=self._bars_since_breakout,
        )

    def _detect_barbwire(self, ctx: ChartContext) -> bool:
        n = self._cfg.barbwire_lookback
        if len(ctx.features) < n or ctx.atr_value is None or ctx.atr_value <= ZERO:
            return False
        window = list(ctx.features)[-n:]
        doji_or_small = sum(1 for f in window if f.is_doji or f.body_ratio <= Decimal("0.30"))
        avg_ov = sum((f.overlap_prev for f in window), ZERO) / Decimal(n)
        total_span = max(f.bar.high for f in window) - min(f.bar.low for f in window)
        tight_span = (total_span / ctx.atr_value) <= Decimal("2.40")
        return (
            doji_or_small >= self._cfg.barbwire_doji_count
            and avg_ov >= self._cfg.barbwire_overlap_min
            and tight_span
        )

    def _is_bull_breakout(self, feat: BarFeatures, ctx: ChartContext) -> bool:
        single_bar_ok = (
            self._cfg.single_bar_bo_atr > ZERO
            and feat.is_bull_trend_bar
            and not feat.is_climax
            and ctx.atr_value is not None
            and ctx.atr_value > ZERO
            and feat.body_val >= (ctx.atr_value * self._cfg.single_bar_bo_atr)
        )
        if self._consec_bull_trend < self._cfg.ai_consec_trend_bars and not single_bar_ok:
            return False
        ref_high: Decimal | None = None
        if ctx.minor_highs:
            ref_high = ctx.minor_highs[-1].price
        elif len(ctx.features) >= 6:
            ref_high = max(f.bar.high for f in list(ctx.features)[-6:-2])
        return ref_high is not None and feat.bar.close > ref_high

    def _is_bear_breakout(self, feat: BarFeatures, ctx: ChartContext) -> bool:
        single_bar_ok = (
            self._cfg.single_bar_bo_atr > ZERO
            and feat.is_bear_trend_bar
            and not feat.is_climax
            and ctx.atr_value is not None
            and ctx.atr_value > ZERO
            and feat.body_val >= (ctx.atr_value * self._cfg.single_bar_bo_atr)
        )
        if self._consec_bear_trend < self._cfg.ai_consec_trend_bars and not single_bar_ok:
            return False
        ref_low: Decimal | None = None
        if ctx.minor_lows:
            ref_low = ctx.minor_lows[-1].price
        elif len(ctx.features) >= 6:
            ref_low = min(f.bar.low for f in list(ctx.features)[-6:-2])
        return ref_low is not None and feat.bar.close < ref_low

    def _is_tight_channel(self, ctx: ChartContext) -> bool:
        atr = ctx.atr_value
        if atr is None or atr <= ZERO or len(ctx.features) < 8:
            return False
        recent = list(ctx.features)[-8:]
        if self.always_in is AlwaysInDirection.AIL:
            if ctx.bull_ema_gap_count >= 5:
                return True
            peak = max(f.bar.high for f in recent)
            pb_depth = (peak - recent[-1].bar.low) / atr
            return pb_depth <= self._cfg.tight_channel_max_pb_atr and ctx.ema_slope_atr >= Decimal("0.08")
        if self.always_in is AlwaysInDirection.AIS:
            if ctx.bear_ema_gap_count >= 5:
                return True
            trough = min(f.bar.low for f in recent)
            pb_depth = (recent[-1].bar.high - trough) / atr
            return pb_depth <= self._cfg.tight_channel_max_pb_atr and ctx.ema_slope_atr <= Decimal("-0.08")
        return False
