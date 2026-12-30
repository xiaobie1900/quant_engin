"""L4 base contracts and unified Al Brooks hard trading disciplines."""

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from quant_engine.domain.enums import OrderType, Side
from quant_engine.strategy.pa_v2_1.anatomy import BarFeatures
from quant_engine.strategy.pa_v2_1.bar_count import BarCountState
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle, CycleState

ZERO = Decimal("0")
ONE = Decimal("1")


class BrooksSetupType(StrEnum):
    """All 12 pluggable, individually toggleable Al Brooks single-TF setups."""

    H2_L2_EMA = "H2_L2_EMA"
    H1_L1_TIGHT = "H1_L1_TIGHT"
    FIRST_EMA_GAP = "FIRST_EMA_GAP"
    BREAKOUT_PULLBACK = "BREAKOUT_PULLBACK"
    FAILED_BREAKOUT = "FAILED_BREAKOUT"
    TR_FADE = "TR_FADE"
    WEDGE_REVERSAL = "WEDGE_REVERSAL"
    DOUBLE_TOP_BOTTOM = "DOUBLE_TOP_BOTTOM"
    MTR = "MTR"
    BO_FOLLOW_THROUGH = "BO_FOLLOW_THROUGH"
    TR_BREAKOUT = "TR_BREAKOUT"
    COMPRESSION_BREAKOUT = "COMPRESSION_BREAKOUT"


class TradeStyle(StrEnum):
    """Scalp (fixed limit TP ~1R/TR edge) vs Swing (partial limit TP + minor swing trail)."""

    SCALP = "SCALP"
    SWING = "SWING"


@dataclass(frozen=True, slots=True)
class BrooksEvalContext:
    """Read-only bundle passed to all L4 setup detectors on each closed execution bar."""

    feat: BarFeatures
    ctx: ChartContext
    cycle_state: CycleState
    bar_count: BarCountState
    cfg: PaV21Config


@dataclass(frozen=True, slots=True)
class BrooksSetupCandidate:
    """Raw setup candidate emitted by an L4 detector for L5 Trader's Equation planning."""

    setup_type: BrooksSetupType
    side: Side
    signal_feat: BarFeatures
    entry_order_type: OrderType
    sl_anchor: Decimal
    trade_style: TradeStyle
    priority: Decimal
    rationale_code: str
    rationale_summary: str
    entry_price_hint: Decimal | None = None
    target_hint: Decimal | None = None
    evidence: dict[str, str] = field(default_factory=dict)


class BrooksSetupDetector(Protocol):
    """Interface for each pluggable L4 Brooks setup detector."""

    setup_type: BrooksSetupType

    def detect(self, ev: BrooksEvalContext) -> BrooksSetupCandidate | None: ...


def is_valid_signal_bar(feat: BarFeatures, side: Side, cfg: PaV21Config) -> bool:
    """Unified signal bar quality filter: reject climax, tiny bars, wrong direction, or poor close."""
    if feat.range_val <= ZERO or feat.is_climax or feat.is_too_small:
        return False

    min_body = cfg.min_signal_body_ratio if cfg.min_signal_body_ratio > ZERO else Decimal("0.30")
    allow_pin = cfg.min_signal_body_ratio <= ZERO

    if side is Side.LONG:
        strong_bull = feat.is_bull and feat.clv >= cfg.signal_bar_clv_min and feat.body_ratio >= min_body
        pin_bull = (
            allow_pin
            and feat.lower_wick_ratio >= Decimal("0.45")
            and feat.clv >= Decimal("0.55")
            and not feat.is_bear_trend_bar
        )
        return strong_bull or pin_bull

    bear_clv_max = ONE - cfg.signal_bar_clv_min
    strong_bear = feat.is_bear and feat.clv <= bear_clv_max and feat.body_ratio >= min_body
    pin_bear = (
        allow_pin
        and feat.upper_wick_ratio >= Decimal("0.45")
        and feat.clv <= Decimal("0.45")
        and not feat.is_bull_trend_bar
    )
    return strong_bear or pin_bear


def passes_trend_stack_filter(
    ev: BrooksEvalContext,
    side: Side,
    allow_counter_trend_mtr: bool = False,
) -> bool:
    """Check causal single-TF slow EMA trend filter, EMA20/SlowEMA stack alignment, slope, and small-TF quality gates."""
    slow_ema = ev.ctx.slow_ema_value
    if slow_ema is not None and ev.cfg.slow_ema_filter_mode in ("all", "trend_only"):
        apply_filter = ev.cfg.slow_ema_filter_mode == "all" or not allow_counter_trend_mtr
        if apply_filter:
            if side is Side.LONG and ev.feat.bar.close < slow_ema:
                return False
            if side is Side.SHORT and ev.feat.bar.close > slow_ema:
                return False
            if ev.cfg.slow_ema_align_ema20 and ev.ctx.ema_value is not None:
                if side is Side.LONG and ev.ctx.ema_value < slow_ema:
                    return False
                if side is Side.SHORT and ev.ctx.ema_value > slow_ema:
                    return False

    if ev.cfg.min_ema_slope_atr > ZERO and not allow_counter_trend_mtr:
        slope = ev.ctx.ema_slope_atr
        if side is Side.LONG and slope < ev.cfg.min_ema_slope_atr:
            return False
        if side is Side.SHORT and slope > -ev.cfg.min_ema_slope_atr:
            return False

    # Small-TF volatility / anti-chop / volume confirmation gates (all default 0 = off, strictly causal)
    if ev.cfg.min_atr_pct > ZERO:
        atr = ev.ctx.atr_value
        close = ev.feat.bar.close
        if atr is None or close <= ZERO or (atr / close) < ev.cfg.min_atr_pct:
            return False

    if ev.cfg.max_recent_overlap > ZERO and ev.ctx.avg_recent_overlap > ev.cfg.max_recent_overlap:
        return False

    if ev.cfg.min_volume_ratio > ZERO and ev.ctx.recent_volume_ratio < ev.cfg.min_volume_ratio:
        return False

    return True


def passes_brooks_discipline(
    ev: BrooksEvalContext,
    side: Side,
    allow_counter_trend_mtr: bool = False,
) -> bool:
    """Enforce universal Brooks trading disciplines across setup detectors."""
    # 1. Hard ban on BARBWIRE
    if ev.cycle_state.cycle is BrooksCycle.BARBWIRE:
        return False

    # 2. Signal bar quality gate
    if not is_valid_signal_bar(ev.feat, side, ev.cfg):
        return False

    # 3. Trading range location discipline: never buy high, never sell low, never trade middle third
    #    In "relaxed" mode, with-trend setups during active trend cycles are not blocked by lingering tr.active
    tr = ev.ctx.tr
    if tr.active and tr.height > ZERO:
        aligned_trend = (
            ev.cfg.tr_discipline_mode == "relaxed"
            and ev.cycle_state.cycle in (BrooksCycle.BREAKOUT, BrooksCycle.TIGHT_CHANNEL, BrooksCycle.BROAD_CHANNEL)
            and (
                (side is Side.LONG and ev.cycle_state.always_in is AlwaysInDirection.AIL)
                or (side is Side.SHORT and ev.cycle_state.always_in is AlwaysInDirection.AIS)
            )
        )
        if not aligned_trend:
            close = ev.feat.bar.close
            if side is Side.LONG and close >= tr.lower_third:
                # Allow only if price is in the lower third (not middle, not upper third)
                return False
            if side is Side.SHORT and close <= tr.upper_third:
                # Allow only if price is in the upper third (not middle, not lower third)
                return False

    # 4. Never fade a strong Breakout / Tight Channel on first attempt
    if not allow_counter_trend_mtr and ev.cycle_state.cycle in (BrooksCycle.BREAKOUT, BrooksCycle.TIGHT_CHANNEL):
        if side is Side.LONG and ev.cycle_state.always_in is AlwaysInDirection.AIS:
            return False
        if side is Side.SHORT and ev.cycle_state.always_in is AlwaysInDirection.AIL:
            return False

    # 5. Optional same-TF slow EMA trend stack & directional slope alignment (default off; strictly causal)
    if not passes_trend_stack_filter(ev, side, allow_counter_trend_mtr=allow_counter_trend_mtr):
        return False

    return True


def is_overextended_from_ema(ev: BrooksEvalContext, side: Side) -> bool:
    """Return True when bar close is stretched beyond max_ema_dist_atr * ATR from EMA20."""
    max_dist = ev.cfg.max_ema_dist_atr
    if max_dist <= ZERO:
        return False
    ema = ev.ctx.ema_value
    atr = ev.ctx.atr_value
    if ema is None or atr is None or atr <= ZERO:
        return False
    if side is Side.LONG:
        return (ev.feat.bar.close - ema) > (atr * max_dist)
    return (ema - ev.feat.bar.close) > (atr * max_dist)
