"""Typed configuration for PA_V2.1 pure single-timeframe Al Brooks price action engine."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


def _dec(val: Any, default: str) -> Decimal:
    if val is None:
        return Decimal(default)
    return Decimal(str(val))


def _bool(val: Any, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True, slots=True)
class PaV21Config:
    """All tunable parameters for PA_V2.1 L0~L6 (supports YAML / CLI / Optuna overrides)."""

    # L0: Bar Anatomy
    trend_bar_body_ratio: Decimal = Decimal("0.50")
    trend_bar_clv_min: Decimal = Decimal("0.66")
    doji_body_ratio: Decimal = Decimal("0.20")
    climax_bar_atr: Decimal = Decimal("2.40")
    min_bar_atr: Decimal = Decimal("0.25")
    signal_bar_clv_min: Decimal = Decimal("0.60")

    # L1: Single-TF Context
    ema_period: int = 20
    atr_period: int = 14
    ema_slope_lookback: int = 10
    minor_swing_lr: int = 2
    major_swing_lr: int = 5
    tr_lookback: int = 24
    tr_overlap_threshold: Decimal = Decimal("0.50")
    tr_ema_slope_max_atr: Decimal = Decimal("0.08")
    ema_gap_streak_min: int = 20

    # L2: Always-In & 5-State Cycle
    ai_consec_trend_bars: int = 2
    tight_channel_max_pb_atr: Decimal = Decimal("1.30")
    barbwire_lookback: int = 5
    barbwire_doji_count: int = 3
    barbwire_overlap_min: Decimal = Decimal("0.62")

    # L4: 9 Brooks Setups (individually toggleable for ablation)
    enable_h2_l2_ema: bool = True
    enable_h1_l1_tight: bool = True
    enable_first_ema_gap: bool = True
    enable_breakout_pullback: bool = True
    enable_failed_breakout: bool = True
    enable_tr_fade: bool = False
    enable_wedge_reversal: bool = True
    enable_double_top_bottom: bool = True
    enable_mtr: bool = True
    min_bars_between_signals: int = 2
    entry_ttl_bars: int = 3

    # L5: Trader's Equation & Risk/Reward Planning
    sl_buffer_atr: Decimal = Decimal("0.15")
    scalp_target_r: Decimal = Decimal("1.30")
    swing_target_r: Decimal = Decimal("2.20")
    partial_close_pct: Decimal = Decimal("0.50")
    min_ev_r: Decimal = Decimal("0.02")
    # Prior win-rate tiers (calibrated within bounds by evolution engine)
    wr_tight_trend: Decimal = Decimal("0.58")
    wr_broad_pullback: Decimal = Decimal("0.52")
    wr_breakout_pb: Decimal = Decimal("0.55")
    wr_tr_fade: Decimal = Decimal("0.56")
    wr_failed_bo: Decimal = Decimal("0.58")
    wr_reversal_2nd: Decimal = Decimal("0.42")

    # L6: PA-Driven Position Advisor
    be_trigger_r: Decimal = Decimal("1.10")
    be_fee_buffer_r: Decimal = Decimal("0.08")
    trail_buffer_atr: Decimal = Decimal("0.10")
    time_stop_bars: int = 20
    enable_weak_ft_tighten: bool = False
    enable_strong_reversal_exit: bool = True

    @classmethod
    def from_dict(cls, params: dict[str, Any] | None) -> "PaV21Config":
        p = params or {}
        return cls(
            trend_bar_body_ratio=_dec(p.get("trend_bar_body_ratio"), "0.50"),
            trend_bar_clv_min=_dec(p.get("trend_bar_clv_min"), "0.66"),
            doji_body_ratio=_dec(p.get("doji_body_ratio"), "0.20"),
            climax_bar_atr=_dec(p.get("climax_bar_atr"), "2.40"),
            min_bar_atr=_dec(p.get("min_bar_atr"), "0.25"),
            signal_bar_clv_min=_dec(p.get("signal_bar_clv_min"), "0.60"),
            ema_period=int(p.get("ema_period", 20)),
            atr_period=int(p.get("atr_period", 14)),
            ema_slope_lookback=int(p.get("ema_slope_lookback", 10)),
            minor_swing_lr=int(p.get("minor_swing_lr", 2)),
            major_swing_lr=int(p.get("major_swing_lr", 5)),
            tr_lookback=int(p.get("tr_lookback", 24)),
            tr_overlap_threshold=_dec(p.get("tr_overlap_threshold"), "0.50"),
            tr_ema_slope_max_atr=_dec(p.get("tr_ema_slope_max_atr"), "0.08"),
            ema_gap_streak_min=int(p.get("ema_gap_streak_min", 20)),
            ai_consec_trend_bars=int(p.get("ai_consec_trend_bars", 2)),
            tight_channel_max_pb_atr=_dec(p.get("tight_channel_max_pb_atr"), "1.30"),
            barbwire_lookback=int(p.get("barbwire_lookback", 5)),
            barbwire_doji_count=int(p.get("barbwire_doji_count", 3)),
            barbwire_overlap_min=_dec(p.get("barbwire_overlap_min"), "0.62"),
            enable_h2_l2_ema=_bool(p.get("enable_h2_l2_ema"), True),
            enable_h1_l1_tight=_bool(p.get("enable_h1_l1_tight"), True),
            enable_first_ema_gap=_bool(p.get("enable_first_ema_gap"), True),
            enable_breakout_pullback=_bool(p.get("enable_breakout_pullback"), True),
            enable_failed_breakout=_bool(p.get("enable_failed_breakout"), True),
            enable_tr_fade=_bool(p.get("enable_tr_fade"), False),
            enable_wedge_reversal=_bool(p.get("enable_wedge_reversal"), True),
            enable_double_top_bottom=_bool(p.get("enable_double_top_bottom"), True),
            enable_mtr=_bool(p.get("enable_mtr"), True),
            min_bars_between_signals=int(p.get("min_bars_between_signals", 2)),
            entry_ttl_bars=int(p.get("entry_ttl_bars", 3)),
            sl_buffer_atr=_dec(p.get("sl_buffer_atr"), "0.15"),
            scalp_target_r=_dec(p.get("scalp_target_r"), "1.30"),
            swing_target_r=_dec(p.get("swing_target_r"), "2.20"),
            partial_close_pct=_dec(p.get("partial_close_pct"), "0.50"),
            min_ev_r=_dec(p.get("min_ev_r"), "0.02"),
            wr_tight_trend=_dec(p.get("wr_tight_trend"), "0.58"),
            wr_broad_pullback=_dec(p.get("wr_broad_pullback"), "0.52"),
            wr_breakout_pb=_dec(p.get("wr_breakout_pb"), "0.55"),
            wr_tr_fade=_dec(p.get("wr_tr_fade"), "0.56"),
            wr_failed_bo=_dec(p.get("wr_failed_bo"), "0.58"),
            wr_reversal_2nd=_dec(p.get("wr_reversal_2nd"), "0.42"),
            be_trigger_r=_dec(p.get("be_trigger_r"), "1.10"),
            be_fee_buffer_r=_dec(p.get("be_fee_buffer_r"), "0.08"),
            trail_buffer_atr=_dec(p.get("trail_buffer_atr"), "0.10"),
            time_stop_bars=int(p.get("time_stop_bars", 20)),
            enable_weak_ft_tighten=_bool(p.get("enable_weak_ft_tighten"), False),
            enable_strong_reversal_exit=_bool(p.get("enable_strong_reversal_exit"), True),
        )
