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
    min_signal_body_ratio: Decimal = Decimal("0")  # >0: require signal bar body_ratio >= X and disable weak pin-bar entries

    # L1: Single-TF Context
    ema_period: int = 20
    slow_ema_period: int = 0  # 0 = disabled; >0 enables same-TF slow EMA trend filter
    slow_ema_filter_mode: str = "off"  # off | all | trend_only
    require_slow_ema_warmup: bool = False  # True: block signals while slow_ema is still warming up (None)
    slow_ema_align_ema20: bool = False  # True: require EMA20 >= SlowEMA (LONG) and EMA20 <= SlowEMA (SHORT)
    min_ema_slope_atr: Decimal = Decimal("0")  # >0: require directional EMA20 slope >= X*ATR/bar for trend entries
    min_atr_pct: Decimal = Decimal("0")  # >0: require ATR14 / close >= X to avoid fee-dominated dead regimes on small TFs
    max_recent_overlap: Decimal = Decimal("0")  # >0: reject entries when avg 10-bar overlap > X (anti-chop filter)
    min_volume_ratio: Decimal = Decimal("0")  # >0: require causal bar volume / prior-20-bar mean volume >= X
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
    single_bar_bo_atr: Decimal = Decimal("0")  # >0: single decisive trend bar with body>=X*ATR flips Always-In immediately
    preserve_ai_with_slow_ema: bool = False  # True: do not wipe Always-In to NEUTRAL during shallow flag aligned with slow EMA
    tight_channel_max_pb_atr: Decimal = Decimal("1.30")
    barbwire_lookback: int = 5
    barbwire_doji_count: int = 3
    barbwire_overlap_min: Decimal = Decimal("0.62")

    # L4: 12 Brooks Setups (9 classic + 2 breakout + 1 compression breakout, individually toggleable)
    enable_h2_l2_ema: bool = True
    enable_h1_l1_tight: bool = True
    enable_first_ema_gap: bool = True
    enable_breakout_pullback: bool = True
    enable_failed_breakout: bool = True
    enable_tr_fade: bool = False
    enable_wedge_reversal: bool = True
    enable_double_top_bottom: bool = True
    enable_mtr: bool = True
    enable_bo_follow_through: bool = False
    enable_tr_breakout: bool = False
    enable_compression_breakout: bool = False
    min_bars_between_signals: int = 2
    entry_ttl_bars: int = 3
    # Setup-internal tunable thresholds (defaults match legacy hardcoded constants)
    h2_near_ema_atr: Decimal = Decimal("0.85")
    enable_h3_l3_flag: bool = False  # True: allow 3rd pullback leg (H3/L3 wedge flag) in H2_L2_EMA
    h1_max_bars_since_bo: int = 8
    bo_pb_min_break_atr: Decimal = Decimal("0.20")
    fbo_min_range_atr: Decimal = Decimal("0.35")
    tr_discipline_mode: str = "strict"  # strict | relaxed
    tr_bo_min_bars_in_range: int = 12
    tr_bo_min_close_beyond_atr: Decimal = Decimal("0.20")
    comp_lookback: int = 6
    comp_max_height_atr: Decimal = Decimal("2.40")
    comp_min_break_atr: Decimal = Decimal("0.15")
    max_ema_dist_atr: Decimal = Decimal("0")  # >0: reject over-extended momentum entries far from EMA20

    # L5: Trader's Equation, SL Geometry, Opposing Cap & Execution Style
    sl_buffer_atr: Decimal = Decimal("0.25")
    min_sl_atr: Decimal = Decimal("0")  # >0 enforces minimum SL distance = min_sl_atr * ATR
    max_sl_atr: Decimal = Decimal("0")  # >0 rejects plans with SL distance > max_sl_atr * ATR
    opposing_cap_mode: str = "nearest"  # nearest | skip_with_trend | tr_only | off
    opposing_min_touches: int = 1
    use_measured_move_target: bool = False
    entry_order_mode: str = "stop"  # stop | market_close | limit_pullback
    limit_entry_retrace: Decimal = Decimal("0.38")
    swing_exit_mode: str = "partial_trail"  # partial_trail | fixed_tp
    scalp_target_r: Decimal = Decimal("1.50")
    swing_target_r: Decimal = Decimal("2.20")
    partial_close_pct: Decimal = Decimal("0.50")
    partial_r_min: Decimal = Decimal("1.20")
    partial_r_frac: Decimal = Decimal("0.65")
    min_ev_r: Decimal = Decimal("0.02")
    min_prior_win_rate: Decimal = Decimal("0")  # >0: require Setup x Cycle prior win rate P >= X
    max_fee_r: Decimal = Decimal("0")  # >0: per-TF cap on round-trip fee+slippage as fraction of 1R
    # Prior win-rate tiers (calibrated within bounds by evolution engine)
    wr_tight_trend: Decimal = Decimal("0.58")
    wr_broad_pullback: Decimal = Decimal("0.52")
    wr_breakout_pb: Decimal = Decimal("0.55")
    wr_tr_fade: Decimal = Decimal("0.56")
    wr_failed_bo: Decimal = Decimal("0.58")
    wr_reversal_2nd: Decimal = Decimal("0.42")
    wr_bo_follow: Decimal = Decimal("0.50")
    wr_tr_breakout: Decimal = Decimal("0.48")
    wr_comp_breakout: Decimal = Decimal("0.52")

    # L6: PA-Driven Position Advisor
    be_trigger_r: Decimal = Decimal("1.20")
    be_fee_buffer_r: Decimal = Decimal("0.08")
    profit_lock_trigger_r: Decimal = Decimal("0")  # >0: lock profit at +profit_lock_sl_r*R once MFE reaches threshold
    profit_lock_sl_r: Decimal = Decimal("0.40")
    trail_mode: str = "minor_swing"  # minor_swing | atr | ema
    trail_buffer_atr: Decimal = Decimal("0.15")
    trail_atr_mult: Decimal = Decimal("2.50")
    time_stop_bars: int = 24
    time_stop_min_mfe_r: Decimal = Decimal("0.5")
    enable_weak_ft_tighten: bool = False
    enable_strong_reversal_exit: bool = True
    enable_ai_flip_exit: bool = True
    reversal_exit_adverse_bars: int = 2
    reversal_exit_max_bars_held: int = 8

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
            min_signal_body_ratio=_dec(p.get("min_signal_body_ratio"), "0"),
            ema_period=int(p.get("ema_period", 20)),
            slow_ema_period=int(p.get("slow_ema_period", 0)),
            slow_ema_filter_mode=str(p.get("slow_ema_filter_mode", "off")).strip().lower(),
            require_slow_ema_warmup=_bool(p.get("require_slow_ema_warmup"), False),
            slow_ema_align_ema20=_bool(p.get("slow_ema_align_ema20"), False),
            min_ema_slope_atr=_dec(p.get("min_ema_slope_atr"), "0"),
            min_atr_pct=_dec(p.get("min_atr_pct"), "0"),
            max_recent_overlap=_dec(p.get("max_recent_overlap"), "0"),
            min_volume_ratio=_dec(p.get("min_volume_ratio"), "0"),
            atr_period=int(p.get("atr_period", 14)),
            ema_slope_lookback=int(p.get("ema_slope_lookback", 10)),
            minor_swing_lr=int(p.get("minor_swing_lr", 2)),
            major_swing_lr=int(p.get("major_swing_lr", 5)),
            tr_lookback=int(p.get("tr_lookback", 24)),
            tr_overlap_threshold=_dec(p.get("tr_overlap_threshold"), "0.50"),
            tr_ema_slope_max_atr=_dec(p.get("tr_ema_slope_max_atr"), "0.08"),
            ema_gap_streak_min=int(p.get("ema_gap_streak_min", 20)),
            ai_consec_trend_bars=int(p.get("ai_consec_trend_bars", 2)),
            single_bar_bo_atr=_dec(p.get("single_bar_bo_atr"), "0"),
            preserve_ai_with_slow_ema=_bool(p.get("preserve_ai_with_slow_ema"), False),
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
            enable_bo_follow_through=_bool(p.get("enable_bo_follow_through"), False),
            enable_tr_breakout=_bool(p.get("enable_tr_breakout"), False),
            enable_compression_breakout=_bool(p.get("enable_compression_breakout"), False),
            min_bars_between_signals=int(p.get("min_bars_between_signals", 2)),
            entry_ttl_bars=int(p.get("entry_ttl_bars", 3)),
            h2_near_ema_atr=_dec(p.get("h2_near_ema_atr"), "0.85"),
            enable_h3_l3_flag=_bool(p.get("enable_h3_l3_flag"), False),
            h1_max_bars_since_bo=int(p.get("h1_max_bars_since_bo", 8)),
            bo_pb_min_break_atr=_dec(p.get("bo_pb_min_break_atr"), "0.20"),
            fbo_min_range_atr=_dec(p.get("fbo_min_range_atr"), "0.35"),
            tr_discipline_mode=str(p.get("tr_discipline_mode", "strict")).strip().lower(),
            tr_bo_min_bars_in_range=int(p.get("tr_bo_min_bars_in_range", 12)),
            tr_bo_min_close_beyond_atr=_dec(p.get("tr_bo_min_close_beyond_atr"), "0.20"),
            comp_lookback=int(p.get("comp_lookback", 6)),
            comp_max_height_atr=_dec(p.get("comp_max_height_atr"), "2.40"),
            comp_min_break_atr=_dec(p.get("comp_min_break_atr"), "0.15"),
            max_ema_dist_atr=_dec(p.get("max_ema_dist_atr"), "0"),
            sl_buffer_atr=_dec(p.get("sl_buffer_atr"), "0.25"),
            min_sl_atr=_dec(p.get("min_sl_atr"), "0"),
            max_sl_atr=_dec(p.get("max_sl_atr"), "0"),
            opposing_cap_mode=str(p.get("opposing_cap_mode", "nearest")).strip().lower(),
            opposing_min_touches=int(p.get("opposing_min_touches", 1)),
            use_measured_move_target=_bool(p.get("use_measured_move_target"), False),
            entry_order_mode=str(p.get("entry_order_mode", "stop")).strip().lower(),
            limit_entry_retrace=_dec(p.get("limit_entry_retrace"), "0.38"),
            swing_exit_mode=str(p.get("swing_exit_mode", "partial_trail")).strip().lower(),
            scalp_target_r=_dec(p.get("scalp_target_r"), "1.50"),
            swing_target_r=_dec(p.get("swing_target_r"), "2.20"),
            partial_close_pct=_dec(p.get("partial_close_pct"), "0.50"),
            partial_r_min=_dec(p.get("partial_r_min"), "1.20"),
            partial_r_frac=_dec(p.get("partial_r_frac"), "0.65"),
            min_ev_r=_dec(p.get("min_ev_r"), "0.02"),
            min_prior_win_rate=_dec(p.get("min_prior_win_rate"), "0"),
            max_fee_r=_dec(p.get("max_fee_r"), "0"),
            wr_tight_trend=_dec(p.get("wr_tight_trend"), "0.58"),
            wr_broad_pullback=_dec(p.get("wr_broad_pullback"), "0.52"),
            wr_breakout_pb=_dec(p.get("wr_breakout_pb"), "0.55"),
            wr_tr_fade=_dec(p.get("wr_tr_fade"), "0.56"),
            wr_failed_bo=_dec(p.get("wr_failed_bo"), "0.58"),
            wr_reversal_2nd=_dec(p.get("wr_reversal_2nd"), "0.42"),
            wr_bo_follow=_dec(p.get("wr_bo_follow"), "0.50"),
            wr_tr_breakout=_dec(p.get("wr_tr_breakout"), "0.48"),
            wr_comp_breakout=_dec(p.get("wr_comp_breakout"), "0.52"),
            be_trigger_r=_dec(p.get("be_trigger_r"), "1.20"),
            be_fee_buffer_r=_dec(p.get("be_fee_buffer_r"), "0.08"),
            profit_lock_trigger_r=_dec(p.get("profit_lock_trigger_r"), "0"),
            profit_lock_sl_r=_dec(p.get("profit_lock_sl_r"), "0.40"),
            trail_mode=str(p.get("trail_mode", "minor_swing")).strip().lower(),
            trail_buffer_atr=_dec(p.get("trail_buffer_atr"), "0.15"),
            trail_atr_mult=_dec(p.get("trail_atr_mult"), "2.50"),
            time_stop_bars=int(p.get("time_stop_bars", 24)),
            time_stop_min_mfe_r=_dec(p.get("time_stop_min_mfe_r"), "0.5"),
            enable_weak_ft_tighten=_bool(p.get("enable_weak_ft_tighten"), False),
            enable_strong_reversal_exit=_bool(p.get("enable_strong_reversal_exit"), True),
            enable_ai_flip_exit=_bool(p.get("enable_ai_flip_exit"), True),
            reversal_exit_adverse_bars=int(p.get("reversal_exit_adverse_bars", 2)),
            reversal_exit_max_bars_held=int(p.get("reversal_exit_max_bars_held", 8)),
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
            "min_signal_body_ratio": str(self.min_signal_body_ratio),
            "ema_period": self.ema_period,
            "slow_ema_period": self.slow_ema_period,
            "slow_ema_filter_mode": self.slow_ema_filter_mode,
            "require_slow_ema_warmup": self.require_slow_ema_warmup,
            "slow_ema_align_ema20": self.slow_ema_align_ema20,
            "min_ema_slope_atr": str(self.min_ema_slope_atr),
            "min_atr_pct": str(self.min_atr_pct),
            "max_recent_overlap": str(self.max_recent_overlap),
            "min_volume_ratio": str(self.min_volume_ratio),
            "atr_period": self.atr_period,
            "ema_slope_lookback": self.ema_slope_lookback,
            "minor_swing_lr": self.minor_swing_lr,
            "major_swing_lr": self.major_swing_lr,
            "tr_lookback": self.tr_lookback,
            "tr_overlap_threshold": str(self.tr_overlap_threshold),
            "tr_ema_slope_max_atr": str(self.tr_ema_slope_max_atr),
            "ema_gap_streak_min": self.ema_gap_streak_min,
            "ai_consec_trend_bars": self.ai_consec_trend_bars,
            "single_bar_bo_atr": str(self.single_bar_bo_atr),
            "preserve_ai_with_slow_ema": self.preserve_ai_with_slow_ema,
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
            "enable_bo_follow_through": self.enable_bo_follow_through,
            "enable_tr_breakout": self.enable_tr_breakout,
            "enable_compression_breakout": self.enable_compression_breakout,
            "min_bars_between_signals": self.min_bars_between_signals,
            "entry_ttl_bars": self.entry_ttl_bars,
            "h2_near_ema_atr": str(self.h2_near_ema_atr),
            "enable_h3_l3_flag": self.enable_h3_l3_flag,
            "h1_max_bars_since_bo": self.h1_max_bars_since_bo,
            "bo_pb_min_break_atr": str(self.bo_pb_min_break_atr),
            "fbo_min_range_atr": str(self.fbo_min_range_atr),
            "tr_discipline_mode": self.tr_discipline_mode,
            "tr_bo_min_bars_in_range": self.tr_bo_min_bars_in_range,
            "tr_bo_min_close_beyond_atr": str(self.tr_bo_min_close_beyond_atr),
            "comp_lookback": self.comp_lookback,
            "comp_max_height_atr": str(self.comp_max_height_atr),
            "comp_min_break_atr": str(self.comp_min_break_atr),
            "max_ema_dist_atr": str(self.max_ema_dist_atr),
            "sl_buffer_atr": str(self.sl_buffer_atr),
            "min_sl_atr": str(self.min_sl_atr),
            "max_sl_atr": str(self.max_sl_atr),
            "opposing_cap_mode": self.opposing_cap_mode,
            "opposing_min_touches": self.opposing_min_touches,
            "use_measured_move_target": self.use_measured_move_target,
            "entry_order_mode": self.entry_order_mode,
            "limit_entry_retrace": str(self.limit_entry_retrace),
            "swing_exit_mode": self.swing_exit_mode,
            "scalp_target_r": str(self.scalp_target_r),
            "swing_target_r": str(self.swing_target_r),
            "partial_close_pct": str(self.partial_close_pct),
            "partial_r_min": str(self.partial_r_min),
            "partial_r_frac": str(self.partial_r_frac),
            "min_ev_r": str(self.min_ev_r),
            "min_prior_win_rate": str(self.min_prior_win_rate),
            "max_fee_r": str(self.max_fee_r),
            "wr_tight_trend": str(self.wr_tight_trend),
            "wr_broad_pullback": str(self.wr_broad_pullback),
            "wr_breakout_pb": str(self.wr_breakout_pb),
            "wr_tr_fade": str(self.wr_tr_fade),
            "wr_failed_bo": str(self.wr_failed_bo),
            "wr_reversal_2nd": str(self.wr_reversal_2nd),
            "wr_bo_follow": str(self.wr_bo_follow),
            "wr_tr_breakout": str(self.wr_tr_breakout),
            "wr_comp_breakout": str(self.wr_comp_breakout),
            "be_trigger_r": str(self.be_trigger_r),
            "be_fee_buffer_r": str(self.be_fee_buffer_r),
            "profit_lock_trigger_r": str(self.profit_lock_trigger_r),
            "profit_lock_sl_r": str(self.profit_lock_sl_r),
            "trail_mode": self.trail_mode,
            "trail_buffer_atr": str(self.trail_buffer_atr),
            "trail_atr_mult": str(self.trail_atr_mult),
            "time_stop_bars": self.time_stop_bars,
            "time_stop_min_mfe_r": str(self.time_stop_min_mfe_r),
            "enable_weak_ft_tighten": self.enable_weak_ft_tighten,
            "enable_strong_reversal_exit": self.enable_strong_reversal_exit,
            "enable_ai_flip_exit": self.enable_ai_flip_exit,
            "reversal_exit_adverse_bars": self.reversal_exit_adverse_bars,
            "reversal_exit_max_bars_held": self.reversal_exit_max_bars_held,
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
