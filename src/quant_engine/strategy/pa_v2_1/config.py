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
    sl_buffer_atr: Decimal = Decimal("0.25")
    scalp_target_r: Decimal = Decimal("1.50")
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
    be_trigger_r: Decimal = Decimal("1.20")
    be_fee_buffer_r: Decimal = Decimal("0.08")
    trail_buffer_atr: Decimal = Decimal("0.15")
    time_stop_bars: int = 24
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
            sl_buffer_atr=_dec(p.get("sl_buffer_atr"), "0.25"),
            scalp_target_r=_dec(p.get("scalp_target_r"), "1.50"),
            swing_target_r=_dec(p.get("swing_target_r"), "2.20"),
            partial_close_pct=_dec(p.get("partial_close_pct"), "0.50"),
            min_ev_r=_dec(p.get("min_ev_r"), "0.02"),
            wr_tight_trend=_dec(p.get("wr_tight_trend"), "0.58"),
            wr_broad_pullback=_dec(p.get("wr_broad_pullback"), "0.52"),
            wr_breakout_pb=_dec(p.get("wr_breakout_pb"), "0.55"),
            wr_tr_fade=_dec(p.get("wr_tr_fade"), "0.56"),
            wr_failed_bo=_dec(p.get("wr_failed_bo"), "0.58"),
            wr_reversal_2nd=_dec(p.get("wr_reversal_2nd"), "0.42"),
            be_trigger_r=_dec(p.get("be_trigger_r"), "1.20"),
            be_fee_buffer_r=_dec(p.get("be_fee_buffer_r"), "0.08"),
            trail_buffer_atr=_dec(p.get("trail_buffer_atr"), "0.15"),
            time_stop_bars=int(p.get("time_stop_bars", 24)),
            enable_weak_ft_tighten=_bool(p.get("enable_weak_ft_tighten"), False),
            enable_strong_reversal_exit=_bool(p.get("enable_strong_reversal_exit"), True),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize PaV21Config fields into JSON/YAML-friendly primitives."""
        return {
            "trend_bar_body_ratio": str(self.trend_bar_body_ratio),
            "trend_bar_clv_min": str(self.trend_bar_clv_min),
            "doji_body_ratio": str(self.doji_body_ratio),
            "climax_bar_atr": str(self.climax_bar_atr),
            "min_bar_atr": str(self.min_bar_atr),
            "signal_bar_clv_min": str(self.signal_bar_clv_min),
            "ema_period": self.ema_period,
            "atr_period": self.atr_period,
            "ema_slope_lookback": self.ema_slope_lookback,
            "minor_swing_lr": self.minor_swing_lr,
            "major_swing_lr": self.major_swing_lr,
            "tr_lookback": self.tr_lookback,
            "tr_overlap_threshold": str(self.tr_overlap_threshold),
            "tr_ema_slope_max_atr": str(self.tr_ema_slope_max_atr),
            "ema_gap_streak_min": self.ema_gap_streak_min,
            "ai_consec_trend_bars": self.ai_consec_trend_bars,
            "tight_channel_max_pb_atr": str(self.tight_channel_max_pb_atr),
            "barbwire_lookback": self.barbwire_lookback,
            "barbwire_doji_count": self.barbwire_doji_count,
            "barbwire_overlap_min": str(self.barbwire_overlap_min),
            "enable_h2_l2_ema": self.enable_h2_l2_ema,
            "enable_h1_l1_tight": self.enable_h1_l1_tight,
            "enable_first_ema_gap": self.enable_first_ema_gap,
            "enable_breakout_pullback": self.enable_breakout_pullback,
            "enable_failed_breakout": self.enable_failed_breakout,
            "enable_tr_fade": self.enable_tr_fade,
            "enable_wedge_reversal": self.enable_wedge_reversal,
            "enable_double_top_bottom": self.enable_double_top_bottom,
            "enable_mtr": self.enable_mtr,
            "min_bars_between_signals": self.min_bars_between_signals,
            "entry_ttl_bars": self.entry_ttl_bars,
            "sl_buffer_atr": str(self.sl_buffer_atr),
            "scalp_target_r": str(self.scalp_target_r),
            "swing_target_r": str(self.swing_target_r),
            "partial_close_pct": str(self.partial_close_pct),
            "min_ev_r": str(self.min_ev_r),
            "wr_tight_trend": str(self.wr_tight_trend),
            "wr_broad_pullback": str(self.wr_broad_pullback),
            "wr_breakout_pb": str(self.wr_breakout_pb),
            "wr_tr_fade": str(self.wr_tr_fade),
            "wr_failed_bo": str(self.wr_failed_bo),
            "wr_reversal_2nd": str(self.wr_reversal_2nd),
            "be_trigger_r": str(self.be_trigger_r),
            "be_fee_buffer_r": str(self.be_fee_buffer_r),
            "trail_buffer_atr": str(self.trail_buffer_atr),
            "time_stop_bars": self.time_stop_bars,
            "enable_weak_ft_tighten": self.enable_weak_ft_tighten,
            "enable_strong_reversal_exit": self.enable_strong_reversal_exit,
        }


PA_V21_PROFILE_ORDER: tuple[str, ...] = ("conservative", "moderate", "aggressive")

PA_V21_PROFILE_META: dict[str, dict[str, str]] = {
    "conservative": {
        "label": "保守 (Conservative)",
        "short_label": "保守",
        "description": "高胜率低回撤：6大核心Setup，严选强趋势K(实体≥60%)与信号K(CLV≥0.62)，70%分批锁盈+16K快停",
    },
    "moderate": {
        "label": "中等 (Moderate)",
        "short_label": "中等",
        "description": "最佳卡玛与期望：6大核心Setup，均衡过滤(CLV≥0.58)，1.6R保本+0.12ATR紧密追踪，IS/OOS双稳",
    },
    "aggressive": {
        "label": "激进 (Aggressive)",
        "short_label": "激进",
        "description": "高交易频次与波段弹性：启用8大Setup(含TR_FADE/双顶底)，放宽过滤(CLV≥0.52)与2.6R目标",
    },
}


def default_pa_v2_1_profiles() -> dict[str, dict[str, Any]]:
    """Calibrated Conservative / Moderate / Aggressive PaV21Config parameter profiles."""
    return {
        "conservative": {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": True,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": False,
            "enable_failed_breakout": True,
            "enable_tr_fade": False,
            "enable_wedge_reversal": True,
            "enable_double_top_bottom": False,
            "enable_mtr": True,
            "trend_bar_body_ratio": "0.60",
            "trend_bar_clv_min": "0.64",
            "signal_bar_clv_min": "0.62",
            "min_ev_r": "0.05",
            "sl_buffer_atr": "0.15",
            "scalp_target_r": "1.60",
            "swing_target_r": "2.20",
            "partial_close_pct": "0.70",
            "be_trigger_r": "1.40",
            "be_fee_buffer_r": "0.10",
            "trail_buffer_atr": "0.15",
            "time_stop_bars": 16,
            "entry_ttl_bars": 2,
            "min_bars_between_signals": 3,
            "enable_strong_reversal_exit": False,
            "enable_weak_ft_tighten": True,
        },
        "moderate": {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": True,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": False,
            "enable_failed_breakout": True,
            "enable_tr_fade": False,
            "enable_wedge_reversal": True,
            "enable_double_top_bottom": False,
            "enable_mtr": True,
            "trend_bar_body_ratio": "0.60",
            "trend_bar_clv_min": "0.60",
            "signal_bar_clv_min": "0.58",
            "min_ev_r": "0.02",
            "sl_buffer_atr": "0.15",
            "scalp_target_r": "1.80",
            "swing_target_r": "2.40",
            "partial_close_pct": "0.60",
            "be_trigger_r": "1.60",
            "be_fee_buffer_r": "0.10",
            "trail_buffer_atr": "0.12",
            "time_stop_bars": 20,
            "entry_ttl_bars": 2,
            "min_bars_between_signals": 2,
            "enable_strong_reversal_exit": False,
            "enable_weak_ft_tighten": True,
        },
        "aggressive": {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": True,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": False,
            "enable_failed_breakout": True,
            "enable_tr_fade": True,
            "enable_wedge_reversal": True,
            "enable_double_top_bottom": True,
            "enable_mtr": True,
            "trend_bar_body_ratio": "0.48",
            "trend_bar_clv_min": "0.60",
            "signal_bar_clv_min": "0.52",
            "min_ev_r": "0.00",
            "sl_buffer_atr": "0.20",
            "scalp_target_r": "2.00",
            "swing_target_r": "2.60",
            "partial_close_pct": "0.50",
            "be_trigger_r": "1.60",
            "be_fee_buffer_r": "0.08",
            "trail_buffer_atr": "0.15",
            "time_stop_bars": 28,
            "entry_ttl_bars": 3,
            "min_bars_between_signals": 1,
            "enable_strong_reversal_exit": False,
            "enable_weak_ft_tighten": False,
        },
    }
