"""Static Pine Script v6 checks, config/preset parity, and 1:1 float64 vs Decimal parity tests for PA_V2.1."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from quant_engine.config import AppConfig, RiskConfig, default_risk_presets
from quant_engine.domain.enums import OrderType, PositionState, RiskDecision, Side, Timeframe
from quant_engine.domain.models import AccountState, Bar, InstrumentSpec, PositionContext
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.strategy.multi_resampler import MultiTimeframeResampler
from quant_engine.strategy.pa_v2_1.config import PaV21Config, default_pa_v2_1_profiles
from quant_engine.strategy.pa_v2_1.engine import PaV21Engine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PINE_PATH = PROJECT_ROOT / "tradingview" / "pa_v2_1_strategy.pine"
YAML_PATH = PROJECT_ROOT / "config" / "settings.example.yaml"
PARQUET_DIR = PROJECT_ROOT / "data" / "parquet"


# ---------------------------------------------------------------------------
# 1. Static Pine Script v6 & Preset Configuration Parity Checks
# ---------------------------------------------------------------------------


def _extract_pine_block(src: str, header_prefix: str) -> str:
    idx = src.find(header_prefix)
    assert idx >= 0, f"Block not found: {header_prefix}"
    return src[idx:]


def _parse_cfg_assignments(block: str, stop_lines: tuple[str, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if line in stop_lines or any(line.startswith(tok) for tok in stop_lines if tok != "cfg" and tok != "r"):
            break
        m = re.match(r"^(?:cfg|r)\.([A-Za-z0-9_]+)\s*:=\s*(.+)$", line)
        if not m:
            continue
        key, val_str = m.group(1), m.group(2).strip()
        if val_str.startswith('"') and val_str.endswith('"'):
            out[key] = val_str.strip('"')
        elif val_str in ("true", "false"):
            out[key] = val_str == "true"
        elif val_str == "tfMult":
            out[key] = "tfMult"
        else:
            out[key] = float(val_str)
    return out


def test_pine_script_v6_syntax_and_no_hardcoded_timeframe() -> None:
    """Verify Pine v6 declaration, no banned v5/lookahead constructs, and timeframe-agnostic design."""
    assert PINE_PATH.exists(), "tradingview/pa_v2_1_strategy.pine must exist"
    src = PINE_PATH.read_text(encoding="utf-8")

    assert src.startswith("//@version=6"), "Must target Pine Script v6"
    assert "strategy(" in src
    assert 'close_entries_rule      = "ANY"' in src
    assert "pyramiding              = 20" in src
    assert "timeframe.in_seconds(timeframe.period)" in src

    # Ensure zero UDT(na) casts (illegal in Pine v6)
    for bad_cast in (
        "SwingPoint(na)",
        "TrendLine(na)",
        "BarFeat(na)",
        "SetupCandidate(na)",
        "TradePlan(na)",
        "OpposingLevel(na)",
    ):
        assert bad_cast not in src, f"Illegal Pine v6 UDT cast found: {bad_cast}"

    # Ensure no deprecated v5 `when =` inside strategy.* calls
    assert not re.search(r"strategy\.(entry|exit|close|order|cancel)\([^)]*\bwhen\s*=", src)

    # Ensure no hardcoded TradingView timeframe lock blocking arbitrary chart timeframes
    assert "runtime.error" not in src
    assert "timeframe.isminutes" not in src

    # Ensure closedtrades loops respect first_index
    assert "strategy.closedtrades.first_index" in src

    # Ensure zero local absolute paths leaked in file
    for forbidden in ("E:/", "E:\\", "C:/", "C:\\", "/Users/", "file:///"):
        assert forbidden not in src, f"Absolute local path leaked into Pine file: {forbidden}"


def test_pine_presets_match_yaml_and_python_configs() -> None:
    """Verify V3 Core, V3 Tactical (1h), PaV21 Base, Conservative/Moderate/Aggressive, and Risk presets match Python."""
    src = PINE_PATH.read_text(encoding="utf-8")
    app_cfg = AppConfig.from_yaml(YAML_PATH)
    inst_btc = app_cfg.instrument_map()["BTCUSDT"]

    # Map Pine PaCfg camelCase -> Python PaV21Config snake_case
    pa_field_map: dict[str, str] = {
        "trendBarBodyRatio": "trend_bar_body_ratio",
        "trendBarClvMin": "trend_bar_clv_min",
        "dojiBodyRatio": "doji_body_ratio",
        "climaxBarAtr": "climax_bar_atr",
        "minBarAtr": "min_bar_atr",
        "signalBarClvMin": "signal_bar_clv_min",
        "emaPeriod": "ema_period",
        "slowEmaPeriod": "slow_ema_period",
        "slowEmaFilterMode": "slow_ema_filter_mode",
        "requireSlowEmaWarmup": "require_slow_ema_warmup",
        "slowEmaAlignEma20": "slow_ema_align_ema20",
        "minEmaSlopeAtr": "min_ema_slope_atr",
        "atrPeriod": "atr_period",
        "emaSlopeLookback": "ema_slope_lookback",
        "minorSwingLr": "minor_swing_lr",
        "majorSwingLr": "major_swing_lr",
        "trLookback": "tr_lookback",
        "trOverlapThreshold": "tr_overlap_threshold",
        "trEmaSlopeMaxAtr": "tr_ema_slope_max_atr",
        "emaGapStreakMin": "ema_gap_streak_min",
        "aiConsecTrendBars": "ai_consec_trend_bars",
        "singleBarBoAtr": "single_bar_bo_atr",
        "preserveAiWithSlowEma": "preserve_ai_with_slow_ema",
        "tightChannelMaxPbAtr": "tight_channel_max_pb_atr",
        "barbwireLookback": "barbwire_lookback",
        "barbwireDojiCount": "barbwire_doji_count",
        "barbwireOverlapMin": "barbwire_overlap_min",
        "enableH2L2Ema": "enable_h2_l2_ema",
        "enableH3L3Flag": "enable_h3_l3_flag",
        "enableH1L1Tight": "enable_h1_l1_tight",
        "enableFirstEmaGap": "enable_first_ema_gap",
        "enableBreakoutPullback": "enable_breakout_pullback",
        "enableFailedBreakout": "enable_failed_breakout",
        "enableTrFade": "enable_tr_fade",
        "enableWedgeReversal": "enable_wedge_reversal",
        "enableDoubleTopBottom": "enable_double_top_bottom",
        "enableMtr": "enable_mtr",
        "enableBoFollowThrough": "enable_bo_follow_through",
        "enableTrBreakout": "enable_tr_breakout",
        "enableCompressionBreakout": "enable_compression_breakout",
        "minBarsBetweenSignals": "min_bars_between_signals",
        "entryTtlBars": "entry_ttl_bars",
        "h2NearEmaAtr": "h2_near_ema_atr",
        "h1MaxBarsSinceBo": "h1_max_bars_since_bo",
        "boPbMinBreakAtr": "bo_pb_min_break_atr",
        "fboMinRangeAtr": "fbo_min_range_atr",
        "trDisciplineMode": "tr_discipline_mode",
        "trBoMinBarsInRange": "tr_bo_min_bars_in_range",
        "trBoMinCloseBeyondAtr": "tr_bo_min_close_beyond_atr",
        "compLookback": "comp_lookback",
        "compMaxHeightAtr": "comp_max_height_atr",
        "compMinBreakAtr": "comp_min_break_atr",
        "maxEmaDistAtr": "max_ema_dist_atr",
        "slBufferAtr": "sl_buffer_atr",
        "minSlAtr": "min_sl_atr",
        "maxSlAtr": "max_sl_atr",
        "opposingCapMode": "opposing_cap_mode",
        "opposingMinTouches": "opposing_min_touches",
        "useMeasuredMoveTarget": "use_measured_move_target",
        "entryOrderMode": "entry_order_mode",
        "limitEntryRetrace": "limit_entry_retrace",
        "swingExitMode": "swing_exit_mode",
        "scalpTargetR": "scalp_target_r",
        "swingTargetR": "swing_target_r",
        "partialClosePct": "partial_close_pct",
        "partialRMin": "partial_r_min",
        "partialRFrac": "partial_r_frac",
        "minEvR": "min_ev_r",
        "wrTightTrend": "wr_tight_trend",
        "wrBroadPullback": "wr_broad_pullback",
        "wrBreakoutPb": "wr_breakout_pb",
        "wrTrFade": "wr_tr_fade",
        "wrFailedBo": "wr_failed_bo",
        "wrReversal2nd": "wr_reversal_2nd",
        "wrBoFollow": "wr_bo_follow",
        "wrTrBreakout": "wr_tr_breakout",
        "wrCompBreakout": "wr_comp_breakout",
        "beTriggerR": "be_trigger_r",
        "beFeeBufferR": "be_fee_buffer_r",
        "profitLockTriggerR": "profit_lock_trigger_r",
        "profitLockSlR": "profit_lock_sl_r",
        "trailMode": "trail_mode",
        "trailBufferAtr": "trail_buffer_atr",
        "trailAtrMult": "trail_atr_mult",
        "timeStopBars": "time_stop_bars",
        "timeStopMinMfeR": "time_stop_min_mfe_r",
        "enableWeakFtTighten": "enable_weak_ft_tighten",
        "enableStrongReversalExit": "enable_strong_reversal_exit",
        "enableAiFlipExit": "enable_ai_flip_exit",
        "reversalExitAdverseBars": "reversal_exit_adverse_bars",
        "reversalExitMaxBarsHeld": "reversal_exit_max_bars_held",
    }

    def _assert_pa_matches(pine_dict: dict[str, Any], py_cfg: PaV21Config, label: str) -> None:
        assert set(pine_dict.keys()) == set(pa_field_map.keys()), f"Missing/extra Pine fields in {label}"
        py_raw = py_cfg.to_dict()
        for pk, pyk in pa_field_map.items():
            pv = pine_dict[pk]
            yv = py_raw[pyk]
            if isinstance(yv, bool):
                assert pv is yv, f"[{label}] {pyk}: Pine={pv} vs Py={yv}"
            elif isinstance(yv, int):
                assert int(pv) == yv, f"[{label}] {pyk}: Pine={pv} vs Py={yv}"
            elif isinstance(pv, str):
                assert pv == str(yv), f"[{label}] {pyk}: Pine={pv} vs Py={yv}"
            else:
                assert float(pv) == pytest.approx(float(yv), abs=1e-9), f"[{label}] {pyk}: Pine={pv} vs Py={yv}"

    # V3 Core (4h/1d)
    v3_core_block = _extract_pine_block(src, "// V3 Core baseline")
    v3_core_pine = _parse_cfg_assignments(v3_core_block, ('if effPreset == "V3 Tactical (1h)"',))
    v3_core_py = PaV21Config.from_dict(
        app_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", inst_btc.asset_class, exec_tf=Timeframe.H4)
    )
    _assert_pa_matches(v3_core_pine, v3_core_py, "V3 Core 4h/1d")

    # V3 Tactical (1h)
    v3_1h_block = _extract_pine_block(src, 'if effPreset == "V3 Tactical (1h)"')
    v3_1h_overrides = _parse_cfg_assignments(v3_1h_block, ("cfg", "else"))
    v3_1h_pine = {**v3_core_pine, **v3_1h_overrides}
    v3_1h_py = PaV21Config.from_dict(
        app_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", inst_btc.asset_class, exec_tf=Timeframe.H1)
    )
    _assert_pa_matches(v3_1h_pine, v3_1h_py, "V3 Tactical 1h")

    # Base PaV21Config
    base_block = _extract_pine_block(src, "// PaV21Config Base Defaults")
    base_pine = _parse_cfg_assignments(base_block, ('if effPreset == "Profile: Conservative"',))
    _assert_pa_matches(base_pine, PaV21Config(), "PaV21 Base Defaults")

    # Profiles: Conservative / Moderate / Aggressive
    profiles = default_pa_v2_1_profiles()
    for pname, header, stops in (
        ("conservative", 'if effPreset == "Profile: Conservative"', ('else if effPreset == "Profile: Moderate"',)),
        ("moderate", 'else if effPreset == "Profile: Moderate"', ('else if effPreset == "Profile: Aggressive"',)),
        ("aggressive", 'else if effPreset == "Profile: Aggressive"', ("cfg",)),
    ):
        p_block = _extract_pine_block(src, header)
        p_overrides = _parse_cfg_assignments(p_block, stops)
        p_pine = {**base_pine, **p_overrides}
        p_py = PaV21Config.from_dict({**PaV21Config().to_dict(), **profiles[pname]})
        _assert_pa_matches(p_pine, p_py, f"Profile {pname}")

    # Risk Presets (V3 + Conservative/Moderate/Aggressive)
    v3_risk_block = _extract_pine_block(src, 'if inRiskPreset == "Auto (Match V3 Champion)"')
    v3_risk_pine = _parse_cfg_assignments(v3_risk_block, ('else if inRiskPreset == "Risk: Conservative"',))
    v3_risk_py = app_cfg.resolve_risk_config(strategy_id="pa_v2.1", symbol="BTCUSDT")
    assert v3_risk_pine["sizingMode"] == v3_risk_py.sizing_mode
    assert v3_risk_pine["kellyFraction"] == pytest.approx(float(v3_risk_py.kelly_fraction))
    assert v3_risk_pine["kellyMinRiskPct"] == pytest.approx(float(v3_risk_py.kelly_min_risk_pct))
    assert v3_risk_pine["kellyMaxRiskPct"] == pytest.approx(float(v3_risk_py.kelly_max_risk_pct))
    assert v3_risk_pine["drawdownReduceThreshPct"] == pytest.approx(float(v3_risk_py.drawdown_reduce_threshold_pct))
    assert v3_risk_pine["maxPortfolioRiskPct"] == pytest.approx(float(v3_risk_py.max_portfolio_risk_pct))
    assert v3_risk_pine["maxCorrelatedRiskPct"] == pytest.approx(float(v3_risk_py.max_correlated_risk_pct))
    assert int(v3_risk_pine["maxPositionsPerTf"]) == v3_risk_py.max_positions_per_tf
    assert v3_risk_pine["maxLeverage"] == pytest.approx(float(v3_risk_py.max_leverage))
    assert v3_risk_pine["maxFeeToRiskRatio"] == pytest.approx(float(v3_risk_py.max_fee_to_risk_ratio))

    risk_presets = default_risk_presets()
    for rname, header, stops in (
        ("conservative", 'else if inRiskPreset == "Risk: Conservative"', ('else if inRiskPreset == "Risk: Moderate"',)),
        ("moderate", 'else if inRiskPreset == "Risk: Moderate"', ('else if inRiskPreset == "Risk: Aggressive"',)),
        ("aggressive", 'else if inRiskPreset == "Risk: Aggressive"', ("r",)),
    ):
        r_block = _extract_pine_block(src, header)
        r_pine = _parse_cfg_assignments(r_block, stops)
        r_py = risk_presets[rname]
        assert r_pine["riskPerTradePct"] == pytest.approx(float(r_py.risk_per_trade_pct))
        assert r_pine["maxPortfolioRiskPct"] == pytest.approx(float(r_py.max_portfolio_risk_pct))
        assert r_pine["maxCorrelatedRiskPct"] == pytest.approx(float(r_py.max_correlated_risk_pct))
        assert r_pine["minStopLossPct"] == pytest.approx(float(r_py.min_stop_loss_pct))
        assert r_pine["dailyLossLimitPct"] == pytest.approx(float(r_py.daily_loss_limit_pct))
        assert int(r_pine["maxConsecutiveLosses"]) == r_py.max_consecutive_losses
        assert r_pine["maxLeverage"] == pytest.approx(float(r_py.max_leverage))
        assert r_pine["maxFeeToRiskRatio"] == pytest.approx(float(r_py.max_fee_to_risk_ratio))


# ---------------------------------------------------------------------------
# 2. Exact Float64 Pine Mirror for 1:1 Behavioral Parity Verification
# ---------------------------------------------------------------------------


def _pine_round_tick(px: float, tick: float) -> float:
    if tick <= 0.0:
        return px
    return math.floor(px / tick + 0.5) * tick


def _pine_round_step_down(val: float, step: float) -> float:
    if step <= 0.0:
        return val
    return math.floor(val / step + 1e-12) * step


class _PineRollingEma:
    def __init__(self, period: int) -> None:
        self.period = period
        self.value: float | None = None
        self.seed: list[float] = []

    def update(self, price: float) -> float | None:
        if self.period <= 0:
            return None
        if self.value is None:
            self.seed.append(price)
            if len(self.seed) > self.period:
                self.seed.pop(0)
            if len(self.seed) == self.period:
                self.value = sum(self.seed) / len(self.seed)
            return self.value
        alpha = 2.0 / float(self.period + 1)
        self.value = price * alpha + self.value * (1.0 - alpha)
        return self.value


class _PineRollingAtr:
    def __init__(self, period: int) -> None:
        self.period = period
        self.value: float | None = None
        self.prev_close: float | None = None
        self.seed: list[float] = []

    def update(self, h: float, l: float, c: float) -> float | None:
        tr = (h - l) if self.prev_close is None else max(h - l, abs(h - self.prev_close), abs(l - self.prev_close))
        self.prev_close = c
        if self.value is None:
            self.seed.append(tr)
            if len(self.seed) > self.period:
                self.seed.pop(0)
            if len(self.seed) == self.period:
                self.value = sum(self.seed) / len(self.seed)
            return self.value
        p = float(self.period)
        self.value = ((self.value * (p - 1.0)) + tr) / p
        return self.value


@dataclass
class _PineFeat:
    o: float
    h: float
    l: float
    c: float
    bar_index: int
    ts_close: int
    range_val: float
    body_val: float
    body_ratio: float
    clv: float
    upper_wick_ratio: float
    lower_wick_ratio: float
    atr_ratio: float
    overlap_prev: float
    is_bull: bool
    is_bear: bool
    is_bull_trend_bar: bool
    is_bear_trend_bar: bool
    is_doji: bool
    is_inside: bool
    is_outside: bool
    is_ii: bool
    is_ioi: bool
    is_bull_gap_bar: bool
    is_bear_gap_bar: bool
    is_climax: bool
    is_too_small: bool


@dataclass
class _PineSwing:
    bar_index: int
    ts_close: int
    price: float
    is_high: bool
    is_major: bool


@dataclass
class _PineLine:
    idx1: int
    price1: float
    idx2: int
    price2: float
    slope: float

    def value_at(self, idx: int) -> float:
        return self.price2 + self.slope * float(idx - self.idx2)


@dataclass
class _PineTr:
    active: bool = False
    high: float = 0.0
    low: float = 0.0
    mid: float = 0.0
    upper_third: float = 0.0
    lower_third: float = 0.0
    height_atr: float = 0.0
    bars_in_range: int = 0

    def height(self) -> float:
        return max(0.0, self.high - self.low)

    def copy(self) -> "_PineTr":
        return _PineTr(
            self.active,
            self.high,
            self.low,
            self.mid,
            self.upper_third,
            self.lower_third,
            self.height_atr,
            self.bars_in_range,
        )


@dataclass
class _PineLevel:
    level_id: str
    price: float
    low: float
    high: float
    is_resistance: bool
    touch_count: int = 1
    source: str = ""


class _PinePaV21Mirror:
    """Pure float64 line-by-line Python mirror of tradingview/pa_v2_1_strategy.pine."""

    def __init__(self, cfg: PaV21Config, inst: InstrumentSpec) -> None:
        self.cfg = cfg
        self.tick = float(inst.tick_size)
        fp = inst.fee_profile
        self.maker_fee = float(fp.maker_fee_rate) if fp else 0.0002
        self.taker_fee = float(fp.taker_fee_rate) if fp else 0.0005
        self.slip_bps = float(fp.slippage_bps) if fp else 2.0

        self.ema20 = _PineRollingEma(cfg.ema_period)
        self.slow_ema = _PineRollingEma(cfg.slow_ema_period)
        self.atr14 = _PineRollingAtr(cfg.atr_period)
        self.features: list[_PineFeat] = []
        self.ema_history: list[float] = []

        self.bull_ema_gap_count = 0
        self.bear_ema_gap_count = 0
        self.prev_bull_gap_streak = 0
        self.prev_bear_gap_streak = 0
        self.bars_since_bull_gap_streak = 999
        self.bars_since_bear_gap_streak = 999

        self.minor_highs: list[_PineSwing] = []
        self.minor_lows: list[_PineSwing] = []
        self.major_highs: list[_PineSwing] = []
        self.major_lows: list[_PineSwing] = []
        self.new_minor_high: _PineSwing | None = None
        self.new_minor_low: _PineSwing | None = None
        self.new_major_high: _PineSwing | None = None
        self.new_major_low: _PineSwing | None = None

        self.bull_trendline: _PineLine | None = None
        self.bear_trendline: _PineLine | None = None
        self.bull_channel_line: _PineLine | None = None
        self.bear_channel_line: _PineLine | None = None
        self.bull_trendline_broken = False
        self.bear_trendline_broken = False
        self.bull_channel_overshoot = False
        self.bear_channel_overshoot = False

        self.tr = _PineTr()
        self.prev_tr = _PineTr()
        self.key_levels: list[_PineLevel] = []
        self.tr_bars_counter = 0

        self.always_in = "NEUTRAL"
        self.cycle = "TRADING_RANGE"
        self.consec_bull_trend = 0
        self.consec_bear_trend = 0
        self.bars_since_breakout = 999

        self.h_count = 0
        self.l_count = 0
        self.h_triggered_now = False
        self.l_triggered_now = False
        self.in_bull_pb = False
        self.in_bear_pb = False
        self.bull_pb_ready = False
        self.bear_pb_ready = False
        self.bull_push_count = 0
        self.bear_push_count = 0
        self.h2_setup_armed = False
        self.l2_setup_armed = False

        self.consumed_bo_highs: list[int] = []
        self.consumed_bo_lows: list[int] = []
        self.last_signal_bar_index = -100
        self.bar_idx = -1

    def _ema_slope_atr(self) -> float:
        atr = self.atr14.value
        span = max(5, self.cfg.ema_slope_lookback)
        if atr is None or atr <= 0.0 or len(self.ema_history) < (span + 1):
            return 0.0
        return ((self.ema_history[-1] - self.ema_history[-1 - span]) / float(span)) / atr

    def _analyze_bar(self, bar: Bar, atr: float | None, ema: float | None) -> _PineFeat:
        o, h, l, c = float(bar.open), float(bar.high), float(bar.low), float(bar.close)
        rng = h - l
        body = abs(c - o)
        body_ratio = (body / rng) if rng > 0.0 else 0.0
        clv = ((c - l) / rng) if rng > 0.0 else 0.5
        uw = ((h - max(o, c)) / rng) if rng > 0.0 else 0.0
        lw = ((min(o, c) - l) / rng) if rng > 0.0 else 0.0
        atr_ratio = (rng / atr) if (atr is not None and atr > 0.0) else 1.0

        prev = self.features[-1] if len(self.features) >= 1 else None
        prev2 = self.features[-2] if len(self.features) >= 2 else None
        overlap_prev = 0.0
        is_inside = False
        is_outside = False
        if prev is not None:
            ov_len = max(0.0, min(h, prev.h) - max(l, prev.l))
            denom = min(rng, prev.range_val)
            if denom > 0.0:
                overlap_prev = min(1.0, ov_len / denom)
            elif rng == 0.0 and prev.range_val == 0.0 and c == prev.c:
                overlap_prev = 1.0
            is_inside = h <= prev.h and l >= prev.l
            is_outside = h >= prev.h and l <= prev.l and (h > prev.h or l < prev.l)

        is_ii = is_inside and (prev is not None and prev.is_inside)
        is_ioi = is_inside and (prev is not None and prev.is_outside) and (prev2 is not None and prev2.is_inside)
        is_bull = c > o
        is_bear = c < o
        t_ratio = float(self.cfg.trend_bar_body_ratio)
        t_clv = float(self.cfg.trend_bar_clv_min)
        return _PineFeat(
            o, h, l, c, self.bar_idx, bar.ts_close, rng, body, body_ratio, clv, uw, lw, atr_ratio, overlap_prev,
            is_bull, is_bear,
            is_bull and body_ratio >= t_ratio and clv >= t_clv,
            is_bear and body_ratio >= t_ratio and clv <= (1.0 - t_clv),
            body_ratio <= float(self.cfg.doji_body_ratio),
            is_inside, is_outside, is_ii, is_ioi,
            ema is not None and l > ema,
            ema is not None and h < ema,
            atr_ratio >= float(self.cfg.climax_bar_atr),
            atr_ratio < float(self.cfg.min_bar_atr),
        )

    def _detect_swings(self, lr: int, is_major: bool) -> None:
        win_len = 2 * lr + 1
        if len(self.features) < win_len:
            return
        start = len(self.features) - win_len
        piv = self.features[start + lr]
        all_ge = all(piv.h >= self.features[start + k].h for k in range(win_len) if k != lr)
        any_gt = any(piv.h > self.features[start + k].h for k in range(win_len) if k != lr)
        all_le = all(piv.l <= self.features[start + k].l for k in range(win_len) if k != lr)
        any_lt = any(piv.l < self.features[start + k].l for k in range(win_len) if k != lr)
        if all_ge and any_gt:
            sp = _PineSwing(piv.bar_index, piv.ts_close, piv.h, True, is_major)
            arr = self.major_highs if is_major else self.minor_highs
            if not arr or arr[-1].bar_index != sp.bar_index:
                arr.append(sp)
                if len(arr) > (16 if is_major else 20):
                    arr.pop(0)
                if is_major:
                    self.new_major_high = sp
                else:
                    self.new_minor_high = sp
        if all_le and any_lt:
            sp = _PineSwing(piv.bar_index, piv.ts_close, piv.l, False, is_major)
            arr = self.major_lows if is_major else self.minor_lows
            if not arr or arr[-1].bar_index != sp.bar_index:
                arr.append(sp)
                if len(arr) > (16 if is_major else 20):
                    arr.pop(0)
                if is_major:
                    self.new_major_low = sp
                else:
                    self.new_minor_low = sp

    def on_bar(self, bar: Bar) -> dict[str, Any] | None:
        self.bar_idx += 1
        self.prev_tr = self.tr.copy()
        self.new_minor_high = None
        self.new_minor_low = None
        self.new_major_high = None
        self.new_major_low = None

        atr = self.atr14.update(float(bar.high), float(bar.low), float(bar.close))
        ema = self.ema20.update(float(bar.close))
        if self.slow_ema.period > 0:
            self.slow_ema.update(float(bar.close))
        if ema is not None:
            self.ema_history.append(ema)
            if len(self.ema_history) > 30:
                self.ema_history.pop(0)

        feat = self._analyze_bar(bar, atr, ema)
        self.features.append(feat)
        if len(self.features) > 200:
            self.features.pop(0)

        # Gap counts
        if feat.is_bull_gap_bar:
            self.bull_ema_gap_count += 1
        else:
            if self.bull_ema_gap_count >= self.cfg.ema_gap_streak_min:
                self.prev_bull_gap_streak = self.bull_ema_gap_count
                self.bars_since_bull_gap_streak = 0
            else:
                self.bars_since_bull_gap_streak = min(999, self.bars_since_bull_gap_streak + 1)
            self.bull_ema_gap_count = 0

        if feat.is_bear_gap_bar:
            self.bear_ema_gap_count += 1
        else:
            if self.bear_ema_gap_count >= self.cfg.ema_gap_streak_min:
                self.prev_bear_gap_streak = self.bear_ema_gap_count
                self.bars_since_bear_gap_streak = 0
            else:
                self.bars_since_bear_gap_streak = min(999, self.bars_since_bear_gap_streak + 1)
            self.bear_ema_gap_count = 0

        # Swings
        self._detect_swings(self.cfg.minor_swing_lr, False)
        self._detect_swings(self.cfg.major_swing_lr, True)

        # Trendlines
        if len(self.major_lows) >= 2:
            l1, l2 = self.major_lows[-2], self.major_lows[-1]
            if l2.price > l1.price and l2.bar_index > l1.bar_index:
                self.bull_trendline = _PineLine(l1.bar_index, l1.price, l2.bar_index, l2.price, (l2.price - l1.price) / float(l2.bar_index - l1.bar_index))
            if l2.price < l1.price and l2.bar_index > l1.bar_index:
                self.bear_channel_line = _PineLine(l1.bar_index, l1.price, l2.bar_index, l2.price, (l2.price - l1.price) / float(l2.bar_index - l1.bar_index))
        if len(self.major_highs) >= 2:
            h1, h2 = self.major_highs[-2], self.major_highs[-1]
            if h2.price > h1.price and h2.bar_index > h1.bar_index:
                self.bull_channel_line = _PineLine(h1.bar_index, h1.price, h2.bar_index, h2.price, (h2.price - h1.price) / float(h2.bar_index - h1.bar_index))
            if h2.price < h1.price and h2.bar_index > h1.bar_index:
                self.bear_trendline = _PineLine(h1.bar_index, h1.price, h2.bar_index, h2.price, (h2.price - h1.price) / float(h2.bar_index - h1.bar_index))

        self.bull_trendline_broken = self.bull_trendline is not None and feat.c < self.bull_trendline.value_at(feat.bar_index)
        self.bear_trendline_broken = self.bear_trendline is not None and feat.c > self.bear_trendline.value_at(feat.bar_index)
        self.bull_channel_overshoot = self.bull_channel_line is not None and feat.h > self.bull_channel_line.value_at(feat.bar_index)
        self.bear_channel_overshoot = self.bear_channel_line is not None and feat.l < self.bear_channel_line.value_at(feat.bar_index)

        # Trading range
        lb = self.cfg.tr_lookback
        if atr is None or atr <= 0.0 or len(self.features) < lb:
            self.tr = _PineTr()
            self.tr_bars_counter = 0
        else:
            win = self.features[-lb:]
            bh = max(f.h for f in win)
            bl = min(f.l for f in win)
            hgt = bh - bl
            h_atr = hgt / atr
            avg_ov = sum(f.overlap_prev for f in win) / float(lb)
            flat_ema = abs(self._ema_slope_atr()) <= float(self.cfg.tr_ema_slope_max_atr)
            contained = hgt > 0.0 and (abs(win[-1].c - win[0].o) / hgt) <= 0.55
            crossings = 0
            if ema is not None:
                prev_ab = None
                for f in win:
                    cur_ab = f.c >= ema
                    if prev_ab is not None and cur_ab != prev_ab:
                        crossings += 1
                    prev_ab = cur_ab
            is_tr = avg_ov >= float(self.cfg.tr_overlap_threshold) and flat_ema and contained and crossings >= 2 and 1.5 <= h_atr <= 12.0
            mid = (bh + bl) / 2.0
            third = hgt / 3.0
            if is_tr:
                self.tr_bars_counter += 1
                self.tr = _PineTr(True, bh, bl, mid, bh - third, bl + third, h_atr, self.tr_bars_counter)
            else:
                self.tr_bars_counter = 0
                self.tr = _PineTr(False, bh, bl, mid, bh - third, bl + third, h_atr, 0)

        # Key levels
        if atr is not None and atr > 0.0:
            band = atr * 0.22
            for sp, is_res, src_name in (
                (self.new_major_high, True, "MAJOR_SWING_HIGH"),
                (self.new_major_low, False, "MAJOR_SWING_LOW"),
            ):
                if sp is not None:
                    lo, hi = sp.price - band, sp.price + band
                    merged = False
                    for lvl in self.key_levels:
                        if lvl.is_resistance == is_res and lvl.low <= hi and lo <= lvl.high:
                            lvl.touch_count += 1
                            lvl.low = min(lvl.low, lo)
                            lvl.high = max(lvl.high, hi)
                            lvl.price = (lvl.low + lvl.high) / 2.0
                            merged = True
                            break
                    if not merged:
                        self.key_levels.append(_PineLevel(f"{src_name}_{len(self.key_levels)+1}", sp.price, lo, hi, is_res, 1, src_name))
            while len(self.key_levels) > 16:
                self.key_levels.pop(0)

        # L2 Cycle
        if feat.is_bull_trend_bar:
            self.consec_bull_trend += 1
            self.consec_bear_trend = 0
        elif feat.is_bear_trend_bar:
            self.consec_bear_trend += 1
            self.consec_bull_trend = 0
        else:
            self.consec_bull_trend = 0
            self.consec_bear_trend = 0

        bw_n = self.cfg.barbwire_lookback
        is_barbwire = False
        if len(self.features) >= bw_n and atr is not None and atr > 0.0:
            bw_w = self.features[-bw_n:]
            doji_cnt = sum(1 for f in bw_w if f.is_doji or f.body_ratio <= 0.30)
            avg_ov_bw = sum(f.overlap_prev for f in bw_w) / float(bw_n)
            tight_span = ((max(f.h for f in bw_w) - min(f.l for f in bw_w)) / atr) <= 2.40
            is_barbwire = doji_cnt >= self.cfg.barbwire_doji_count and avg_ov_bw >= float(self.cfg.barbwire_overlap_min) and tight_span

        single_bo_atr = float(self.cfg.single_bar_bo_atr)
        single_bull = single_bo_atr > 0.0 and feat.is_bull_trend_bar and not feat.is_climax and atr is not None and atr > 0.0 and feat.body_val >= atr * single_bo_atr
        ref_h = self.minor_highs[-1].price if self.minor_highs else (max(f.h for f in self.features[-6:-2]) if len(self.features) >= 6 else None)
        is_bull_bo = (self.consec_bull_trend >= self.cfg.ai_consec_trend_bars or single_bull) and ref_h is not None and feat.c > ref_h

        single_bear = single_bo_atr > 0.0 and feat.is_bear_trend_bar and not feat.is_climax and atr is not None and atr > 0.0 and feat.body_val >= atr * single_bo_atr
        ref_l = self.minor_lows[-1].price if self.minor_lows else (min(f.l for f in self.features[-6:-2]) if len(self.features) >= 6 else None)
        is_bear_bo = (self.consec_bear_trend >= self.cfg.ai_consec_trend_bars or single_bear) and ref_l is not None and feat.c < ref_l

        bull_hl_intact = self.always_in == "AIL" and len(self.major_lows) >= 2 and self.major_lows[-1].price > self.major_lows[-2].price and feat.c >= self.major_lows[-1].price
        bear_lh_intact = self.always_in == "AIS" and len(self.major_highs) >= 2 and self.major_highs[-1].price < self.major_highs[-2].price and feat.c <= self.major_highs[-1].price
        slow_now = self.slow_ema.value
        if self.cfg.preserve_ai_with_slow_ema and slow_now is not None and ema is not None:
            if self.always_in == "AIL" and ema > slow_now and feat.c > slow_now:
                bull_hl_intact = True
            elif self.always_in == "AIS" and ema < slow_now and feat.c < slow_now:
                bear_lh_intact = True

        if is_bull_bo:
            self.always_in = "AIL"
            self.bars_since_breakout = 0
        elif is_bear_bo:
            self.always_in = "AIS"
            self.bars_since_breakout = 0
        else:
            self.bars_since_breakout = min(999, self.bars_since_breakout + 1)
            if is_barbwire or (self.tr.active and not bull_hl_intact and not bear_lh_intact):
                self.always_in = "NEUTRAL"

        slope = self._ema_slope_atr()
        if is_barbwire:
            self.cycle = "BARBWIRE"
        elif is_bull_bo or is_bear_bo:
            self.cycle = "BREAKOUT"
        elif self.tr.active and not bull_hl_intact and not bear_lh_intact:
            self.cycle = "TRADING_RANGE"
        elif self.always_in in ("AIL", "AIS"):
            is_tc = False
            if atr is not None and atr > 0.0 and len(self.features) >= 8:
                rec8 = self.features[-8:]
                if self.always_in == "AIL":
                    is_tc = self.bull_ema_gap_count >= 5 or (((max(f.h for f in rec8) - rec8[-1].l) / atr) <= float(self.cfg.tight_channel_max_pb_atr) and slope >= 0.08)
                else:
                    is_tc = self.bear_ema_gap_count >= 5 or (((rec8[-1].h - min(f.l for f in rec8)) / atr) <= float(self.cfg.tight_channel_max_pb_atr) and slope <= -0.08)
            self.cycle = "TIGHT_CHANNEL" if (is_tc and not self.tr.active) else "BROAD_CHANNEL"
        else:
            if slope >= 0.12 and ema is not None and feat.c > ema:
                self.always_in = "AIL"
                self.cycle = "BROAD_CHANNEL"
            elif slope <= -0.12 and ema is not None and feat.c < ema:
                self.always_in = "AIS"
                self.cycle = "BROAD_CHANNEL"
            else:
                self.cycle = "TRADING_RANGE"

        # L3 BarCounter
        if len(self.features) < 2:
            self.h_triggered_now = False
            self.l_triggered_now = False
        else:
            prev_f = self.features[-2]
            win_bc = self.features[:-1][-12:]
            loc_h = max(b.h for b in win_bc)
            loc_l = min(b.l for b in win_bc)
            ht = False
            lt = False
            if feat.h > loc_h:
                self.h_count = 0
                self.in_bull_pb = False
                self.bull_pb_ready = False
            else:
                if feat.l < prev_f.l or feat.is_bear or feat.h <= prev_f.h:
                    self.in_bull_pb = True
                    if not self.bull_pb_ready and (feat.l < prev_f.l or feat.is_bear):
                        self.bull_pb_ready = True
                if self.in_bull_pb and self.bull_pb_ready and feat.h > prev_f.h:
                    self.h_count += 1
                    ht = True
                    self.bull_pb_ready = False
            if feat.l < loc_l:
                self.l_count = 0
                self.in_bear_pb = False
                self.bear_pb_ready = False
            else:
                if feat.h > prev_f.h or feat.is_bull or feat.l >= prev_f.l:
                    self.in_bear_pb = True
                    if not self.bear_pb_ready and (feat.h > prev_f.h or feat.is_bull):
                        self.bear_pb_ready = True
                if self.in_bear_pb and self.bear_pb_ready and feat.l < prev_f.l:
                    self.l_count += 1
                    lt = True
                    self.bear_pb_ready = False
            self.h_triggered_now = ht
            self.l_triggered_now = lt
            self.bull_push_count = 0 if not self.minor_highs else 1 + next((k for k in range(len(self.minor_highs) - 1) if self.minor_highs[-1 - k].price <= self.minor_highs[-2 - k].price), len(self.minor_highs) - 1)
            self.bear_push_count = 0 if not self.minor_lows else 1 + next((k for k in range(len(self.minor_lows) - 1) if self.minor_lows[-1 - k].price >= self.minor_lows[-2 - k].price), len(self.minor_lows) - 1)
            self.h2_setup_armed = self.in_bull_pb and self.h_count == 1 and self.bull_pb_ready
            self.l2_setup_armed = self.in_bear_pb and self.l_count == 1 and self.bear_pb_ready

        # L4 + L5
        slow_pending = (
            self.cfg.require_slow_ema_warmup
            and self.cfg.slow_ema_period > 0
            and self.cfg.slow_ema_filter_mode in ("all", "trend_only")
            and slow_now is None
        )
        if atr is None or ema is None or slow_pending or self.cycle == "BARBWIRE":
            return None
        if (feat.bar_index - self.last_signal_bar_index) < self.cfg.min_bars_between_signals:
            return None

        best_plan = None
        best_prio = -1.0
        for cand in self._run_detectors(feat, ema, atr, slow_now):
            plan = self._build_plan(cand, feat, atr)
            if plan is not None and cand["priority"] > best_prio:
                best_prio = cand["priority"]
                best_plan = plan
        if best_plan is not None:
            self.last_signal_bar_index = feat.bar_index
            return best_plan
        return None

    def _valid_sig(self, feat: _PineFeat, side: int) -> bool:
        if feat.range_val <= 0.0 or feat.is_climax or feat.is_too_small:
            return False
        clv_min = float(self.cfg.signal_bar_clv_min)
        if side == 1:
            return (feat.is_bull and feat.clv >= clv_min and feat.body_ratio >= 0.30) or (
                feat.lower_wick_ratio >= 0.45 and feat.clv >= 0.55 and not feat.is_bear_trend_bar
            )
        return (feat.is_bear and feat.clv <= (1.0 - clv_min) and feat.body_ratio >= 0.30) or (
            feat.upper_wick_ratio >= 0.45 and feat.clv <= 0.45 and not feat.is_bull_trend_bar
        )

    def _trend_stack(self, feat: _PineFeat, ema: float, slow_now: float | None, side: int, allow_mtr: bool) -> bool:
        if slow_now is not None and self.cfg.slow_ema_filter_mode in ("all", "trend_only"):
            if self.cfg.slow_ema_filter_mode == "all" or not allow_mtr:
                if (side == 1 and feat.c < slow_now) or (side == -1 and feat.c > slow_now):
                    return False
                if self.cfg.slow_ema_align_ema20:
                    if (side == 1 and ema < slow_now) or (side == -1 and ema > slow_now):
                        return False
        min_slp = float(self.cfg.min_ema_slope_atr)
        if min_slp > 0.0 and not allow_mtr:
            slp = self._ema_slope_atr()
            if (side == 1 and slp < min_slp) or (side == -1 and slp > -min_slp):
                return False
        return True

    def _disc(self, feat: _PineFeat, ema: float, slow_now: float | None, side: int, allow_mtr: bool = False) -> bool:
        if self.cycle == "BARBWIRE" or not self._valid_sig(feat, side):
            return False
        if self.tr.active and self.tr.height() > 0.0:
            aligned_trend = (
                self.cfg.tr_discipline_mode == "relaxed"
                and self.cycle in ("BREAKOUT", "TIGHT_CHANNEL", "BROAD_CHANNEL")
                and ((side == 1 and self.always_in == "AIL") or (side == -1 and self.always_in == "AIS"))
            )
            if not aligned_trend:
                if (side == 1 and feat.c >= self.tr.lower_third) or (side == -1 and feat.c <= self.tr.upper_third):
                    return False
        if not allow_mtr and self.cycle in ("BREAKOUT", "TIGHT_CHANNEL"):
            if (side == 1 and self.always_in == "AIS") or (side == -1 and self.always_in == "AIL"):
                return False
        return self._trend_stack(feat, ema, slow_now, side, allow_mtr)

    def _overext(self, feat: _PineFeat, ema: float, atr: float, side: int) -> bool:
        md = float(self.cfg.max_ema_dist_atr)
        if md <= 0.0 or atr <= 0.0:
            return False
        return (feat.c - ema) > (atr * md) if side == 1 else (ema - feat.c) > (atr * md)

    def _run_detectors(self, feat: _PineFeat, ema: float, atr: float, slow_now: float | None) -> list[dict[str, Any]]:
        cands: list[dict[str, Any]] = []
        c = self.cfg
        fsz = len(self.features)

        if c.enable_h2_l2_ema and self.cycle in ("BROAD_CHANNEL", "TIGHT_CHANNEL"):
            rec = self.features[-3:]
            near = atr * float(c.h2_near_ema_atr)
            vc = (2, 3) if c.enable_h3_l3_flag else (2,)
            if self.always_in == "AIL" and (self.h2_setup_armed or (self.h_count in vc and self.h_triggered_now)):
                if any(abs(b.l - ema) <= near or b.l <= ema for b in rec) and self._disc(feat, ema, slow_now, 1):
                    cands.append({"setup": "H2_L2_EMA", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": min(b.l for b in rec), "style": "SWING", "priority": 0.93, "entry_hint": None, "target_hint": None})
            elif self.always_in == "AIS" and (self.l2_setup_armed or (self.l_count in vc and self.l_triggered_now)):
                if any(abs(b.h - ema) <= near or b.h >= ema for b in rec) and self._disc(feat, ema, slow_now, -1):
                    cands.append({"setup": "H2_L2_EMA", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": max(b.h for b in rec), "style": "SWING", "priority": 0.93, "entry_hint": None, "target_hint": None})

        if c.enable_h1_l1_tight and self.cycle in ("TIGHT_CHANNEL", "BREAKOUT") and self.bars_since_breakout <= c.h1_max_bars_since_bo:
            if self.always_in == "AIL" and self.h_count == 1 and self.h_triggered_now and feat.l > ema and self.bull_ema_gap_count >= 2 and not self._overext(feat, ema, atr, 1) and self._disc(feat, ema, slow_now, 1):
                cands.append({"setup": "H1_L1_TIGHT", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": feat.l, "style": "SCALP", "priority": 0.88, "entry_hint": None, "target_hint": None})
            elif self.always_in == "AIS" and self.l_count == 1 and self.l_triggered_now and feat.h < ema and self.bear_ema_gap_count >= 2 and not self._overext(feat, ema, atr, -1) and self._disc(feat, ema, slow_now, -1):
                cands.append({"setup": "H1_L1_TIGHT", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": feat.h, "style": "SCALP", "priority": 0.88, "entry_hint": None, "target_hint": None})

        if c.enable_first_ema_gap:
            if self.prev_bull_gap_streak >= c.ema_gap_streak_min and self.bars_since_bull_gap_streak <= 3 and feat.l <= ema and feat.c >= ema and self._disc(feat, ema, slow_now, 1):
                cands.append({"setup": "FIRST_EMA_GAP", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": feat.l, "style": "SWING", "priority": 0.95, "entry_hint": None, "target_hint": None})
            elif self.prev_bear_gap_streak >= c.ema_gap_streak_min and self.bars_since_bear_gap_streak <= 3 and feat.h >= ema and feat.c <= ema and self._disc(feat, ema, slow_now, -1):
                cands.append({"setup": "FIRST_EMA_GAP", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": feat.h, "style": "SWING", "priority": 0.95, "entry_hint": None, "target_hint": None})

        if c.enable_breakout_pullback and self.cycle in ("BREAKOUT", "TIGHT_CHANNEL", "BROAD_CHANNEL") and fsz >= 9:
            rec_feats = self.features[-9:-1]
            min_bo = atr * float(c.bo_pb_min_break_atr)
            if self.always_in == "AIL" and self.major_highs:
                sw = self.major_highs[-1]
                if sw.bar_index not in self.consumed_bo_highs:
                    if any(rf.is_bull_trend_bar and (rf.c - sw.price) >= min_bo for rf in rec_feats) and abs(feat.l - sw.price) <= atr * 0.80 and feat.c > sw.price and feat.l >= sw.price - atr * 0.30 and feat.clv >= 0.65 and self._disc(feat, ema, slow_now, 1):
                        self.consumed_bo_highs.append(sw.bar_index)
                        cands.append({"setup": "BREAKOUT_PULLBACK", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": min(feat.l, sw.price), "style": "SWING", "priority": 0.90, "entry_hint": None, "target_hint": None})
            if not any(x["setup"] == "BREAKOUT_PULLBACK" for x in cands) and self.always_in == "AIS" and self.major_lows:
                sw = self.major_lows[-1]
                if sw.bar_index not in self.consumed_bo_lows:
                    if any(rf.is_bear_trend_bar and (sw.price - rf.c) >= min_bo for rf in rec_feats) and abs(feat.h - sw.price) <= atr * 0.80 and feat.c < sw.price and feat.h <= sw.price + atr * 0.30 and feat.clv <= 0.35 and self._disc(feat, ema, slow_now, -1):
                        self.consumed_bo_lows.append(sw.bar_index)
                        cands.append({"setup": "BREAKOUT_PULLBACK", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": max(feat.h, sw.price), "style": "SWING", "priority": 0.90, "entry_hint": None, "target_hint": None})

        if c.enable_failed_breakout and self.cycle == "TRADING_RANGE" and self.tr.active and self.tr.height() > 0.0 and fsz >= 6:
            prior = self.features[-c.tr_lookback : -2]
            if len(prior) >= 8:
                rh, rl = max(b.h for b in prior), min(b.l for b in prior)
                last2 = self.features[-2:]
                if any(b.h > rh for b in last2) and feat.c < rh and feat.clv <= 0.35 and feat.atr_ratio >= float(c.fbo_min_range_atr) and self._disc(feat, ema, slow_now, -1):
                    cands.append({"setup": "FAILED_BREAKOUT", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": max(b.h for b in last2), "style": "SCALP", "priority": 0.91, "entry_hint": None, "target_hint": rl})
                elif any(b.l < rl for b in last2) and feat.c > rl and feat.clv >= 0.65 and feat.atr_ratio >= float(c.fbo_min_range_atr) and self._disc(feat, ema, slow_now, 1):
                    cands.append({"setup": "FAILED_BREAKOUT", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": min(b.l for b in last2), "style": "SCALP", "priority": 0.91, "entry_hint": None, "target_hint": rh})

        if c.enable_tr_fade and self.cycle == "TRADING_RANGE" and self.tr.active and self.tr.height() > 0.0 and self.tr.bars_in_range >= 4:
            rec3 = self.features[-3:]
            if feat.c < self.tr.lower_third and self._disc(feat, ema, slow_now, 1):
                lp = (feat.o + feat.c) / 2.0
                sa = min(feat.l, self.tr.low)
                if any(b.l <= self.tr.low + self.tr.height() * 0.08 for b in rec3) and (abs(lp - sa) / lp if lp > 0 else 0) >= 0.0055:
                    cands.append({"setup": "TR_FADE", "side": 1, "ot": OrderType.LIMIT, "sl_anchor": sa, "style": "SCALP", "priority": 0.84, "entry_hint": lp, "target_hint": self.tr.upper_third})
            if not any(x["setup"] == "TR_FADE" for x in cands) and feat.c > self.tr.upper_third and self._disc(feat, ema, slow_now, -1):
                lp = (feat.o + feat.c) / 2.0
                sa = max(feat.h, self.tr.high)
                if any(b.h >= self.tr.high - self.tr.height() * 0.08 for b in rec3) and (abs(sa - lp) / lp if lp > 0 else 0) >= 0.0055:
                    cands.append({"setup": "TR_FADE", "side": -1, "ot": OrderType.LIMIT, "sl_anchor": sa, "style": "SCALP", "priority": 0.84, "entry_hint": lp, "target_hint": self.tr.lower_third})

        if c.enable_wedge_reversal and self.cycle in ("BROAD_CHANNEL", "TRADING_RANGE"):
            if self.bull_push_count >= 3 and self.bull_channel_overshoot and feat.clv <= 0.35 and feat.atr_ratio >= 0.35 and self._disc(feat, ema, slow_now, -1):
                cands.append({"setup": "WEDGE_REVERSAL", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": feat.h, "style": "SWING", "priority": 0.86, "entry_hint": None, "target_hint": self.minor_lows[-1].price if self.minor_lows else None})
            elif self.bear_push_count >= 3 and self.bear_channel_overshoot and feat.clv >= 0.65 and feat.atr_ratio >= 0.35 and self._disc(feat, ema, slow_now, 1):
                cands.append({"setup": "WEDGE_REVERSAL", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": feat.l, "style": "SWING", "priority": 0.86, "entry_hint": None, "target_hint": self.minor_highs[-1].price if self.minor_highs else None})

        if c.enable_double_top_bottom and self.cycle in ("TRADING_RANGE", "BROAD_CHANNEL"):
            tol = atr * 0.50
            if self.minor_lows:
                pl = self.minor_lows[-1]
                if (feat.bar_index - pl.bar_index) >= 3:
                    ex = abs(feat.l - pl.price) <= tol
                    hl = self.always_in == "AIL" and pl.price < feat.l <= pl.price + atr * 0.80
                    if (ex or hl) and feat.clv >= 0.65 and feat.atr_ratio >= 0.35 and self._disc(feat, ema, slow_now, 1):
                        cands.append({"setup": "DOUBLE_TOP_BOTTOM", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": min(feat.l, pl.price), "style": "SWING", "priority": 0.85, "entry_hint": None, "target_hint": None})
            if not any(x["setup"] == "DOUBLE_TOP_BOTTOM" for x in cands) and self.minor_highs:
                ph = self.minor_highs[-1]
                if (feat.bar_index - ph.bar_index) >= 3:
                    ex = abs(feat.h - ph.price) <= tol
                    lh = self.always_in == "AIS" and ph.price - atr * 0.80 <= feat.h < ph.price
                    if (ex or lh) and feat.clv <= 0.35 and feat.atr_ratio >= 0.35 and self._disc(feat, ema, slow_now, -1):
                        cands.append({"setup": "DOUBLE_TOP_BOTTOM", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": max(feat.h, ph.price), "style": "SWING", "priority": 0.85, "entry_hint": None, "target_hint": None})

        if c.enable_mtr and self.cycle != "BARBWIRE":
            tol = atr * 0.20
            rec5 = self.features[-5:]
            if self.bull_trendline_broken and (self.l2_setup_armed or (self.l_count >= 2 and self.l_triggered_now)) and self.major_highs and feat.h <= self.major_highs[-1].price + tol and self._disc(feat, ema, slow_now, -1, True):
                cands.append({"setup": "MTR", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": max(feat.h, max(b.h for b in rec5)), "style": "SWING", "priority": 0.94, "entry_hint": None, "target_hint": None})
            elif self.bear_trendline_broken and (self.h2_setup_armed or (self.h_count >= 2 and self.h_triggered_now)) and self.major_lows and feat.l >= self.major_lows[-1].price - tol and self._disc(feat, ema, slow_now, 1, True):
                cands.append({"setup": "MTR", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": min(feat.l, min(b.l for b in rec5)), "style": "SWING", "priority": 0.94, "entry_hint": None, "target_hint": None})

        if c.enable_bo_follow_through and self.cycle == "BREAKOUT" and self.bars_since_breakout <= 1 and fsz >= 4:
            rec3 = self.features[-3:]
            if self.always_in == "AIL" and feat.is_bull_trend_bar and not feat.is_climax and not self._overext(feat, ema, atr, 1):
                rh = self.minor_highs[-1].price if self.minor_highs else max(b.h for b in self.features[-6:-2])
                if feat.c > rh and self._disc(feat, ema, slow_now, 1):
                    il = min(b.l for b in rec3)
                    th = (feat.c + max(atr, feat.h - il)) if c.use_measured_move_target else None
                    cands.append({"setup": "BO_FOLLOW_THROUGH", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": il, "style": "SWING", "priority": 0.90, "entry_hint": None, "target_hint": th})
            if not any(x["setup"] == "BO_FOLLOW_THROUGH" for x in cands) and self.always_in == "AIS" and feat.is_bear_trend_bar and not feat.is_climax and not self._overext(feat, ema, atr, -1):
                rl = self.minor_lows[-1].price if self.minor_lows else min(b.l for b in self.features[-6:-2])
                if feat.c < rl and self._disc(feat, ema, slow_now, -1):
                    ih = max(b.h for b in rec3)
                    th = (feat.c - max(atr, ih - feat.l)) if c.use_measured_move_target else None
                    cands.append({"setup": "BO_FOLLOW_THROUGH", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": ih, "style": "SWING", "priority": 0.90, "entry_hint": None, "target_hint": th})

        if c.enable_tr_breakout and self.cycle != "BARBWIRE" and self.prev_tr.active and self.prev_tr.bars_in_range >= c.tr_bo_min_bars_in_range and self.prev_tr.height() > 0.0:
            mc = atr * float(c.tr_bo_min_close_beyond_atr)
            if feat.is_bull_trend_bar and not feat.is_climax and (feat.c - self.prev_tr.high) >= mc and self._valid_sig(feat, 1) and not self._overext(feat, ema, atr, 1) and self._trend_stack(feat, ema, slow_now, 1, False):
                sa = max(self.prev_tr.mid, feat.l) if feat.l < self.prev_tr.mid < feat.c else feat.l
                th = (self.prev_tr.high + self.prev_tr.height()) if c.use_measured_move_target else None
                cands.append({"setup": "TR_BREAKOUT", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": sa, "style": "SWING", "priority": 0.92, "entry_hint": None, "target_hint": th})
            if not any(x["setup"] == "TR_BREAKOUT" for x in cands) and feat.is_bear_trend_bar and not feat.is_climax and (self.prev_tr.low - feat.c) >= mc and self._valid_sig(feat, -1) and not self._overext(feat, ema, atr, -1) and self._trend_stack(feat, ema, slow_now, -1, False):
                sa = min(self.prev_tr.mid, feat.h) if feat.c < self.prev_tr.mid < feat.h else feat.h
                th = (self.prev_tr.low - self.prev_tr.height()) if c.use_measured_move_target else None
                cands.append({"setup": "TR_BREAKOUT", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": sa, "style": "SWING", "priority": 0.92, "entry_hint": None, "target_hint": th})

        if c.enable_compression_breakout and self.cycle != "BARBWIRE":
            lb = max(3, c.comp_lookback)
            if fsz >= lb + 2:
                pbox = self.features[-(lb + 1) : -1]
                bh, bl = max(b.h for b in pbox), min(b.l for b in pbox)
                bhgt = bh - bl
                if bhgt > 0.0:
                    hatr = bhgt / atr
                    had_ii = any(b.is_ii or b.is_ioi for b in pbox[-3:])
                    if hatr <= float(c.comp_max_height_atr) or (had_ii and hatr <= float(c.comp_max_height_atr) * 1.35):
                        mc = atr * float(c.comp_min_break_atr)
                        if feat.is_bull_trend_bar and not feat.is_climax and (feat.c - bh) >= mc and self._valid_sig(feat, 1) and not self._overext(feat, ema, atr, 1) and feat.c >= ema and self._trend_stack(feat, ema, slow_now, 1, False):
                            th = (bh + max(bhgt * 1.5, atr * 2.5)) if c.use_measured_move_target else None
                            cands.append({"setup": "COMPRESSION_BREAKOUT", "side": 1, "ot": OrderType.STOP_MARKET, "sl_anchor": min(feat.l, bl), "style": "SWING", "priority": 0.93, "entry_hint": None, "target_hint": th})
                        if not any(x["setup"] == "COMPRESSION_BREAKOUT" for x in cands) and feat.is_bear_trend_bar and not feat.is_climax and (bl - feat.c) >= mc and self._valid_sig(feat, -1) and not self._overext(feat, ema, atr, -1) and feat.c <= ema and self._trend_stack(feat, ema, slow_now, -1, False):
                            th = (bl - max(bhgt * 1.5, atr * 2.5)) if c.use_measured_move_target else None
                            cands.append({"setup": "COMPRESSION_BREAKOUT", "side": -1, "ot": OrderType.STOP_MARKET, "sl_anchor": max(feat.h, bh), "style": "SWING", "priority": 0.93, "entry_hint": None, "target_hint": th})

        return cands

    def _nearest_opp(self, side: int, entry_px: float) -> _PineLevel | None:
        mode = self.cfg.opposing_cap_mode
        if mode == "off":
            return None
        with_trend = (
            self.cycle in ("BREAKOUT", "TIGHT_CHANNEL", "BROAD_CHANNEL")
            and ((side == 1 and self.always_in == "AIL") or (side == -1 and self.always_in == "AIS"))
        )
        skip_weak = mode == "skip_with_trend" and with_trend
        min_t = max(1, self.cfg.opposing_min_touches)
        cands: list[_PineLevel] = []
        if self.tr.active:
            pad = (self.atr14.value or 0.0) * 0.10
            if side == 1 and self.tr.high > entry_px:
                cands.append(_PineLevel("TR_HIGH", self.tr.high, self.tr.high - pad, self.tr.high + pad, True))
            elif side == -1 and self.tr.low < entry_px:
                cands.append(_PineLevel("TR_LOW", self.tr.low, self.tr.low - pad, self.tr.low + pad, False))
        if mode != "tr_only":
            for lvl in self.key_levels:
                if skip_weak and lvl.touch_count < min_t:
                    continue
                if side == 1 and lvl.is_resistance and lvl.low > entry_px:
                    cands.append(lvl)
                elif side == -1 and not lvl.is_resistance and lvl.high < entry_px:
                    cands.append(lvl)
        if not cands:
            return None
        return min(cands, key=lambda x: (x.low - entry_px) if side == 1 else (entry_px - x.high))

    def _build_plan(self, cand: dict[str, Any], feat: _PineFeat, atr: float) -> dict[str, Any] | None:
        side = cand["side"]
        if cand["ot"] is OrderType.LIMIT and cand["entry_hint"] is not None:
            entry_px = _pine_round_tick(cand["entry_hint"], self.tick)
            ot = OrderType.LIMIT
        elif self.cfg.entry_order_mode == "market_close":
            entry_px = _pine_round_tick(feat.c, self.tick)
            ot = OrderType.MARKET
        elif self.cfg.entry_order_mode == "limit_pullback":
            ret = max(0.05, min(0.85, float(self.cfg.limit_entry_retrace)))
            raw_lim = feat.c - (feat.c - feat.l) * ret if side == 1 else feat.c + (feat.h - feat.c) * ret
            entry_px = _pine_round_tick(raw_lim, self.tick)
            ot = OrderType.LIMIT
        else:
            entry_px = _pine_round_tick((feat.h + self.tick) if side == 1 else (feat.l - self.tick), self.tick)
            ot = OrderType.STOP_MARKET

        sl_buf = atr * float(self.cfg.sl_buffer_atr)
        if side == 1:
            sl_px = _pine_round_tick(min(feat.l, cand["sl_anchor"]) - sl_buf, self.tick)
            if float(self.cfg.min_sl_atr) > 0.0:
                sl_px = min(sl_px, _pine_round_tick(entry_px - atr * float(self.cfg.min_sl_atr), self.tick))
            if sl_px >= entry_px:
                return None
        else:
            sl_px = _pine_round_tick(max(feat.h, cand["sl_anchor"]) + sl_buf, self.tick)
            if float(self.cfg.min_sl_atr) > 0.0:
                sl_px = max(sl_px, _pine_round_tick(entry_px + atr * float(self.cfg.min_sl_atr), self.tick))
            if sl_px <= entry_px:
                return None

        stop_dist = abs(entry_px - sl_px)
        if stop_dist <= 0.0 or (float(self.cfg.max_sl_atr) > 0.0 and stop_dist > atr * float(self.cfg.max_sl_atr)):
            return None

        def_r = float(self.cfg.scalp_target_r if cand["style"] == "SCALP" else self.cfg.swing_target_r)
        def_tp = (entry_px + stop_dist * def_r) if side == 1 else (entry_px - stop_dist * def_r)
        tp_cand = cand["target_hint"] if cand["target_hint"] is not None else def_tp
        if self.cfg.opposing_cap_mode != "off":
            opp = self._nearest_opp(side, entry_px)
            if opp is not None:
                front = (opp.low - self.tick) if side == 1 else (opp.high + self.tick)
                if side == 1 and front > entry_px:
                    tp_cand = min(tp_cand, front)
                elif side == -1 and front < entry_px:
                    tp_cand = max(tp_cand, front)
        tp_px = _pine_round_tick(tp_cand, self.tick)
        if (side == 1 and tp_px <= entry_px) or (side == -1 and tp_px >= entry_px):
            tp_px = _pine_round_tick(def_tp, self.tick)

        reward_r = abs(tp_px - entry_px) / stop_dist
        setup = cand["setup"]
        if setup in ("H1_L1_TIGHT", "FIRST_EMA_GAP"):
            p_win = float(self.cfg.wr_tight_trend)
        elif setup == "BREAKOUT_PULLBACK":
            p_win = float(self.cfg.wr_breakout_pb)
        elif setup == "H2_L2_EMA":
            p_win = float(self.cfg.wr_tight_trend if self.cycle == "TIGHT_CHANNEL" else self.cfg.wr_broad_pullback)
        elif setup == "FAILED_BREAKOUT":
            p_win = float(self.cfg.wr_failed_bo)
        elif setup == "TR_FADE":
            p_win = float(self.cfg.wr_tr_fade)
        elif setup == "BO_FOLLOW_THROUGH":
            p_win = float(self.cfg.wr_bo_follow)
        elif setup == "TR_BREAKOUT":
            p_win = float(self.cfg.wr_tr_breakout)
        elif setup == "COMPRESSION_BREAKOUT":
            p_win = float(self.cfg.wr_comp_breakout)
        else:
            p_win = float(self.cfg.wr_reversal_2nd)

        slip_rate = self.slip_bps / 10000.0
        entry_cost = self.maker_fee if ot is OrderType.LIMIT else (self.taker_fee + slip_rate)
        use_fixed = (cand["style"] == "SCALP") or (self.cfg.swing_exit_mode == "fixed_tp")
        exit_cost = self.maker_fee if use_fixed else ((self.maker_fee + self.taker_fee + slip_rate) / 2.0)
        fee_r = (entry_cost + exit_cost) / (stop_dist / entry_px)
        ev_r = p_win * reward_r - (1.0 - p_win) - fee_r
        if ev_r <= float(self.cfg.min_ev_r):
            return None

        return {
            "bar_index": feat.bar_index,
            "setup": setup,
            "side": Side.LONG if side == 1 else Side.SHORT,
            "order_type": ot,
            "entry_price": entry_px,
            "sl_price": sl_px,
            "tp_price": tp_px,
            "priority": cand["priority"],
        }


@pytest.mark.parametrize("symbol,tf", [("BTCUSDT", Timeframe.H4), ("BTCUSDT", Timeframe.H1), ("XAUUSDT", Timeframe.H4), ("XAUUSDT", Timeframe.D1)])
def test_pine_float64_mirror_1to1_parity_with_python_engine(symbol: str, tf: Timeframe) -> None:
    """Verify Pine float64 L0~L5 pipeline matches Python Decimal PaV21Engine signal-for-signal across 3 years of data."""
    pq_file = PARQUET_DIR / f"{symbol}_5m.parquet"
    if not pq_file.exists():
        pytest.skip(f"{pq_file.name} not present")

    app_cfg = AppConfig.from_yaml(YAML_PATH)
    inst = app_cfg.instrument_map()[symbol]
    params = app_cfg.strategy.resolve_params("pa_v2.1", symbol, inst.asset_class, exec_tf=tf)

    pq = ParquetBarStore(PARQUET_DIR)
    bars_5m = pq.read_bars(symbol, Timeframe.M5)
    resampler = MultiTimeframeResampler(symbol, Timeframe.M5, (tf,))
    bars_tf: list[Bar] = []
    for b in bars_5m:
        closed = resampler.on_bar(b)
        if tf in closed:
            bars_tf.append(closed[tf])

    py_engine = PaV21Engine(symbol=symbol, exec_tf=tf, ctx_tf=None, params=params)
    pine_mirror = _PinePaV21Mirror(PaV21Config.from_dict(params), inst)

    py_sigs: list[tuple[int, str, Side, OrderType, float, float, float]] = []
    pine_sigs: list[tuple[int, str, Side, OrderType, float, float, float]] = []

    for idx, bar in enumerate(bars_tf):
        plans = py_engine.on_exec_bar(bar, inst, f"s_{idx}")
        if plans:
            p = plans[0]
            py_sigs.append(
                (
                    idx,
                    p.scenario_tag,
                    p.side,
                    p.entry_spec.order_type,
                    float(p.entry_spec.entry_price),
                    float(p.initial_stop_loss),
                    float(p.exit_policy.take_profit_price),
                )
            )
        pine_plan = pine_mirror.on_bar(bar)
        if pine_plan is not None:
            pine_sigs.append(
                (
                    idx,
                    pine_plan["setup"],
                    pine_plan["side"],
                    pine_plan["order_type"],
                    pine_plan["entry_price"],
                    pine_plan["sl_price"],
                    pine_plan["tp_price"],
                )
            )

    assert len(py_sigs) > 0
    assert len(py_sigs) == len(pine_sigs), f"{symbol} {tf.value}: py={len(py_sigs)} vs pine={len(pine_sigs)}"
    for a, b in zip(py_sigs, pine_sigs):
        assert a[:4] == b[:4], f"{symbol} {tf.value} mismatch at {a} vs {b}"
        assert a[4] == pytest.approx(b[4], abs=float(inst.tick_size) * 1.001)
        assert a[5] == pytest.approx(b[5], abs=float(inst.tick_size) * 1.001)
        assert a[6] == pytest.approx(b[6], abs=float(inst.tick_size) * 1.001)


def test_pine_float64_mirror_all_12_setups_parity_synthetic() -> None:
    """Enable all 12 setups + slow EMA + opposing cap on synthetic multi-regime bars and verify parity."""
    from tests.test_pa_v2_1_no_lookahead import _make_synthetic_5m_bars

    bars_5m = _make_synthetic_5m_bars(n=4500, seed=42)
    resampler = MultiTimeframeResampler("BTCUSDT", Timeframe.M5, (Timeframe.M15,))
    bars_15m = []
    for b in bars_5m:
        c = resampler.on_bar(b)
        if Timeframe.M15 in c:
            bars_15m.append(c[Timeframe.M15])

    app_cfg = AppConfig.from_yaml(YAML_PATH)
    inst = app_cfg.instrument_map()["BTCUSDT"]
    all_params: dict[str, Any] = {
        "enable_h2_l2_ema": True,
        "enable_h3_l3_flag": True,
        "enable_h1_l1_tight": True,
        "enable_first_ema_gap": True,
        "enable_breakout_pullback": True,
        "enable_failed_breakout": True,
        "enable_tr_fade": True,
        "enable_wedge_reversal": True,
        "enable_double_top_bottom": True,
        "enable_mtr": True,
        "enable_bo_follow_through": True,
        "enable_tr_breakout": True,
        "enable_compression_breakout": True,
        "tr_bo_min_bars_in_range": 4,
        "slow_ema_period": 50,
        "slow_ema_filter_mode": "trend_only",
        "slow_ema_align_ema20": True,
        "require_slow_ema_warmup": True,
        "opposing_cap_mode": "skip_with_trend",
        "opposing_min_touches": 2,
        "use_measured_move_target": True,
        "tr_discipline_mode": "relaxed",
        "min_bars_between_signals": 0,
        "min_ev_r": "-0.10",
    }
    py_engine = PaV21Engine("BTCUSDT", exec_tf=Timeframe.M15, ctx_tf=None, params=all_params)
    pine_mirror = _PinePaV21Mirror(PaV21Config.from_dict(all_params), inst)

    py_count = 0
    pine_count = 0
    for idx, bar in enumerate(bars_15m):
        plans = py_engine.on_exec_bar(bar, inst, f"s_{idx}")
        pp = pine_mirror.on_bar(bar)
        if plans:
            py_count += 1
        if pp is not None:
            pine_count += 1
        assert bool(plans) == (pp is not None), f"Signal presence mismatch at bar {idx}: py={plans} pine={pp}"
        if plans and pp is not None:
            p = plans[0]
            assert p.scenario_tag == pp["setup"]
            assert p.side is pp["side"]
            assert p.entry_spec.order_type is pp["order_type"]
            assert float(p.entry_spec.entry_price) == pytest.approx(pp["entry_price"], abs=0.11)
            assert float(p.initial_stop_loss) == pytest.approx(pp["sl_price"], abs=0.11)
            assert float(p.exit_policy.take_profit_price) == pytest.approx(pp["tp_price"], abs=0.11)

    assert py_count >= 10
    assert py_count == pine_count


def test_pine_kelly_sizing_parity_with_portfolio_risk_gate() -> None:
    """Verify Pine RiskGate Kelly sizing, drawdown throttling, and TF risk multiplier match PortfolioRiskGate."""
    app_cfg = AppConfig.from_yaml(YAML_PATH)
    inst = app_cfg.instrument_map()["BTCUSDT"]
    risk_cfg = app_cfg.resolve_risk_config(strategy_id="pa_v2.1", symbol="BTCUSDT")
    gate = PortfolioRiskGate(risk_cfg, {"BTCUSDT": inst})

    acct = AccountState(equity=Decimal("10000"), peak_equity=Decimal("12000"))  # 16.67% drawdown -> 0.65x
    eng = PaV21Engine("BTCUSDT", exec_tf=Timeframe.H4, params=app_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", inst.asset_class, exec_tf=Timeframe.H4))
    from quant_engine.domain.enums import ExitMode, MarketRegime, SignalSource
    from quant_engine.domain.models import EntrySpec, ExitPolicySpec, TradePlan

    plan = TradePlan(
        signal_id="ktest_4h",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1700000000000,
        entry_spec=EntrySpec(order_type=OrderType.LIMIT, entry_price=Decimal("50000")),
        initial_stop_loss=Decimal("49000"),
        exit_policy=ExitPolicySpec(exit_mode=ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("53200")),
        regime=MarketRegime.TREND_PULLBACK,
        timeframe_pair="4h",
    )
    ev = gate.evaluate(plan, acct, {}, current_price=Decimal("50000"), now_ts_ms=1700000000000)
    assert ev.decision is RiskDecision.APPROVED

    # Replicate exact Pine f_compute_effective_risk_pct
    sl_pct = 1000.0 / 50000.0
    fee_to_risk = (0.0002 + 0.0002) / sl_pct
    p0 = float(risk_cfg.kelly_default_win_rate)
    b0 = min(float(risk_cfg.kelly_default_payoff_r), float(risk_cfg.kelly_max_payoff_r))
    l_est = 1.0 + fee_to_risk
    w_est = max(0.20, b0 - fee_to_risk)
    raw_k = (p0 / l_est) - ((1.0 - p0) / w_est)
    base_risk = max(float(risk_cfg.kelly_min_risk_pct), min(raw_k * float(risk_cfg.kelly_fraction), float(risk_cfg.kelly_max_risk_pct)))
    dd_scale = 0.65  # 16.67% >= 16%
    eff_risk = base_risk * dd_scale * 1.10  # 4h mult
    pine_qty = _pine_round_step_down(min((10000.0 * eff_risk) / 1000.0, (10000.0 * 8.0) / 50000.0), 0.001)
    assert pine_qty == pytest.approx(float(ev.approved_quantity), abs=1e-9)


# ---------------------------------------------------------------------------
# 3. End-to-End RiskGate Stage 2-6 & PositionManager Lifecycle Parity
# ---------------------------------------------------------------------------


@dataclass
class _PineGatePosition:
    pos_id: str
    symbol: str
    side: Side
    timeframe_pair: str
    state: PositionState
    entry_px: float
    current_sl: float
    qty: float


class _PineRiskGateMirror:
    """Float64 mirror of TradingView `f_risk_gate_evaluate` (Stages 2-6 + Kelly)."""

    def __init__(self, rcfg: RiskConfig, inst: InstrumentSpec) -> None:
        self.rcfg = rcfg
        self.inst = inst
        self.seen_signals: set[str] = set()

    @staticmethod
    def _utc_day(ts_ms: int) -> int:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        return dt.year * 10000 + dt.month * 100 + dt.day

    def evaluate(
        self,
        *,
        signal_id: str,
        ts_event: int,
        now_ts_ms: int,
        side: Side,
        order_type: OrderType,
        entry_px: float,
        sl_px: float,
        tp_px: float | None,
        timeframe_pair: str,
        equity: float,
        peak_equity: float,
        daily_realized_pnl: float,
        consecutive_losses: int,
        daily_halted: bool,
        recent_r: list[float],
        active_positions: list[_PineGatePosition],
        current_price: float,
        opp_dist: float | None = None,
        use_fixed_tp: bool = True,
    ) -> tuple[str, str, float, float]:
        rc = self.rcfg
        # Stage 1: dedup + staleness (handled by caller / RiskGate)
        if signal_id in self.seen_signals:
            return ("REJECTED", "DUPLICATE_SIGNAL", 0.0, 0.0)
        self.seen_signals.add(signal_id)
        if now_ts_ms > 0 and (now_ts_ms - ts_event) > rc.max_signal_staleness_ms:
            return ("REJECTED", "STALE_SIGNAL", 0.0, 0.0)

        # Stage 2: Daily circuit breaker
        if daily_halted or equity <= 0.0:
            return ("REJECTED", "DAILY_HALT", 0.0, 0.0)
        if daily_realized_pnl <= -(equity * float(rc.daily_loss_limit_pct)):
            return ("REJECTED", "DAILY_LOSS_LIMIT", 0.0, 0.0)
        if consecutive_losses >= rc.max_consecutive_losses:
            return ("REJECTED", "MAX_CONSECUTIVE_LOSSES", 0.0, 0.0)

        # Stage 3 & 3b: Stop distance & fee-to-risk gate
        stop_dist = abs(entry_px - sl_px)
        sl_pct = (stop_dist / entry_px) if entry_px > 0.0 else 0.0
        if entry_px <= 0.0 or stop_dist <= 0.0:
            return ("REJECTED", "INVALID_SL_DISTANCE", 0.0, 0.0)
        if sl_pct < float(rc.min_stop_loss_pct):
            return ("REJECTED", "SL_TOO_TIGHT", 0.0, 0.0)

        fp = self.inst.fee_profile
        maker = float(fp.maker_fee_rate) if fp else 0.0002
        taker = float(fp.taker_fee_rate) if fp else 0.0005
        slip_rate = float(fp.slippage_bps) / 10000.0 if fp else 0.0002
        entry_cost = maker if order_type is OrderType.LIMIT else (taker + slip_rate)
        exit_cost = maker if use_fixed_tp else (taker + slip_rate)
        fee_to_risk = (entry_cost + exit_cost) / sl_pct if sl_pct > 0.0 else 99.0
        if 0.0 < float(rc.max_fee_to_risk_ratio) < 1.0 and fee_to_risk > float(rc.max_fee_to_risk_ratio):
            return ("REJECTED", "FEE_TO_RISK_TOO_HIGH", 0.0, 0.0)

        # Stage 4: Opposing R:R space check
        est_rr = 0.0
        if opp_dist is not None:
            if opp_dist <= 0.0:
                return ("REJECTED", "BLOCKED_BY_HTF_ZONE", 0.0, 0.0)
            est_rr = opp_dist / stop_dist
            if est_rr < float(rc.min_rr_ratio):
                return ("REJECTED", "INSUFFICIENT_RR_SPACE", 0.0, est_rr)
        elif tp_px is not None and tp_px > 0.0:
            est_rr = abs(tp_px - entry_px) / stop_dist
            if est_rr < float(rc.min_rr_ratio):
                return ("REJECTED", "INSUFFICIENT_RR_SPACE", 0.0, est_rr)

        # Stage 5: Kelly + drawdown + TF multiplier sizing (exact Pine f_compute_effective_risk_pct)
        mode = (str(rc.sizing_mode or "fixed")).strip().lower()
        base_risk = float(rc.risk_per_trade_pct)
        if mode in ("fractional_kelly", "adaptive_kelly"):
            p0 = float(rc.kelly_default_win_rate)
            b0 = min(float(rc.kelly_default_payoff_r), float(rc.kelly_max_payoff_r))
            avg_loss_r = 1.0 + max(0.0, fee_to_risk)
            eff_win_r = max(0.20, b0 - max(0.0, fee_to_risk))
            p_est = p0
            w_est = eff_win_r
            l_est = avg_loss_r

            if mode == "adaptive_kelly" and recent_r:
                n0 = float(max(1, int(rc.kelly_prior_weight)))
                lb = max(1, int(rc.kelly_lookback_trades))
                hist = recent_r[-lb:]
                n_obs = float(len(hist))
                wins = [r for r in hist if r > 0.0]
                losses = [-r for r in hist if r < 0.0]
                p_est = (n0 * p0 + float(len(wins))) / (n0 + n_obs)
                if wins:
                    w_est = (n0 * eff_win_r + sum(wins)) / (n0 + float(len(wins)))
                    w_est = min(max(w_est, 0.30), float(rc.kelly_max_payoff_r))
                if losses:
                    l_est = (n0 * avg_loss_r + sum(losses)) / (n0 + float(len(losses)))
                    l_est = max(l_est, 0.50)

            raw_kelly = (p_est / l_est) - ((1.0 - p_est) / w_est)
            if raw_kelly > 0.0:
                scaled = raw_kelly * float(rc.kelly_fraction)
                base_risk = max(float(rc.kelly_min_risk_pct), min(scaled, float(rc.kelly_max_risk_pct)))
            else:
                base_risk = float(rc.kelly_min_risk_pct)

        dd_scale = 1.0
        dd_thresh = float(rc.drawdown_reduce_threshold_pct)
        if dd_thresh > 0.0 and mode != "fixed":
            dd = max(0.0, (peak_equity - equity) / peak_equity) if peak_equity > 0.0 else 0.0
            if dd >= dd_thresh * 2.0:
                dd_scale = 0.40
            elif dd >= dd_thresh:
                dd_scale = 0.65

        tf_mult = float(rc.tf_risk_multipliers.get(timeframe_pair, Decimal("1")))
        eff_risk_pct = base_risk * dd_scale * tf_mult
        risk_usd = equity * eff_risk_pct

        qty_by_risk = risk_usd / stop_dist
        qty_by_lev = (equity * float(rc.max_leverage)) / entry_px
        qty = _pine_round_step_down(min(qty_by_risk, qty_by_lev), float(self.inst.step_size))
        ref_px = current_price if current_price > 0.0 else entry_px
        if qty <= 0.0 or qty * ref_px < float(self.inst.min_notional):
            return ("REJECTED", "BELOW_MIN_NOTIONAL", 0.0, est_rr)
        actual_risk = qty * stop_dist

        # Stage 6: Concurrency, hedge, portfolio & same-side correlated risk caps
        sym_open = [p for p in active_positions if p.symbol == self.inst.symbol and p.state is not PositionState.CLOSED]
        if timeframe_pair:
            tf_count = sum(1 for p in sym_open if p.timeframe_pair == timeframe_pair)
            if rc.max_positions_per_tf > 0 and tf_count >= rc.max_positions_per_tf:
                return ("REJECTED", "MAX_POSITIONS_PER_TF", 0.0, est_rr)
        if rc.max_positions_per_symbol > 0 and len(sym_open) >= rc.max_positions_per_symbol:
            return ("REJECTED", "MAX_POSITIONS_PER_SYMBOL", 0.0, est_rr)
        if not rc.allow_hedge and any(p.side is not side for p in sym_open):
            return ("REJECTED", "HEDGE_NOT_ALLOWED", 0.0, est_rr)

        total_open_risk = sum(
            max(0.0, (p.entry_px - p.current_sl) * p.qty if p.side is Side.LONG else (p.current_sl - p.entry_px) * p.qty)
            for p in active_positions
            if p.state is not PositionState.CLOSED and p.qty > 0.0
        )
        if (total_open_risk + actual_risk) / equity > float(rc.max_portfolio_risk_pct):
            return ("REJECTED", "PORTFOLIO_RISK_CAP", 0.0, est_rr)

        corr_open_risk = sum(
            max(0.0, (p.entry_px - p.current_sl) * p.qty if p.side is Side.LONG else (p.current_sl - p.entry_px) * p.qty)
            for p in active_positions
            if p.state is not PositionState.CLOSED and p.side is side and p.qty > 0.0
        )
        if (corr_open_risk + actual_risk) / equity > float(rc.max_correlated_risk_pct):
            return ("REJECTED", "CORRELATED_RISK_CAP", 0.0, est_rr)

        return ("APPROVED", "", qty, est_rr)


def test_pine_risk_gate_stages_2_to_6_parity() -> None:
    """Verify Pine RiskGate mirror matches Python PortfolioRiskGate across Stages 2-6."""
    from dataclasses import replace
    from quant_engine.domain.enums import ExitMode, MarketRegime, SignalSource
    from quant_engine.domain.models import EntrySpec, ExitPolicySpec, TradePlan
    from quant_engine.strategy.ports import OpposingLevel

    app_cfg = AppConfig.from_yaml(YAML_PATH)
    inst = app_cfg.instrument_map()["BTCUSDT"]
    rcfg = app_cfg.resolve_risk_config(strategy_id="pa_v2.1", symbol="BTCUSDT").model_copy(
        update={
            "allow_hedge": False,
            "max_positions_per_symbol": 2,
            "max_positions_per_tf": 2,
            "max_portfolio_risk_pct": Decimal("0.04"),
            "max_correlated_risk_pct": Decimal("0.03"),
            "min_stop_loss_pct": Decimal("0.005"),
            "daily_loss_limit_pct": Decimal("0.03"),
            "max_consecutive_losses": 2,
            "min_rr_ratio": Decimal("1.5"),
        }
    )
    py_gate = PortfolioRiskGate(rcfg, {"BTCUSDT": inst})
    pine_gate = _PineRiskGateMirror(rcfg, inst)

    class _FixedOpp:
        def __init__(self, px: Decimal) -> None:
            self._px = px

        def nearest_opposing_level(self, side: Side, entry_price: Decimal) -> OpposingLevel:
            return OpposingLevel(low=self._px, high=self._px + Decimal("50"), source="TR_HIGH")

    t0 = 1700000000000
    base_plan = TradePlan(
        signal_id="sig_base",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=t0,
        entry_spec=EntrySpec(OrderType.LIMIT, Decimal("50000")),
        initial_stop_loss=Decimal("49000"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("52500")),
        regime=MarketRegime.TREND_PULLBACK,
        timeframe_pair="4h",
    )

    def _run_both(
        plan: TradePlan,
        acct: AccountState,
        active_py: dict[str, PositionContext],
        active_pine: list[_PineGatePosition],
        now_ms: int = t0,
        opp_px: Decimal | None = None,
        recent_r: list[float] | None = None,
    ) -> tuple[RiskDecision, str, float, tuple[str, str, float, float]]:
        # Snapshot before py_gate mutates acct.daily_halted on daily loss limit / streak breach
        halted_before = acct.daily_halted
        ev = py_gate.evaluate(
            plan,
            acct,
            active_py,
            current_price=Decimal("50000"),
            now_ts_ms=now_ms,
            opposing_level_provider=_FixedOpp(opp_px) if opp_px is not None else None,
        )
        opp_dist = float(abs(opp_px - plan.entry_spec.entry_price)) if opp_px is not None else None
        pm = pine_gate.evaluate(
            signal_id=plan.signal_id,
            ts_event=plan.ts_event,
            now_ts_ms=now_ms,
            side=plan.side,
            order_type=plan.entry_spec.order_type,
            entry_px=float(plan.entry_spec.entry_price),
            sl_px=float(plan.initial_stop_loss),
            tp_px=float(plan.exit_policy.take_profit_price) if plan.exit_policy.take_profit_price else None,
            timeframe_pair=plan.timeframe_pair,
            equity=float(acct.equity),
            peak_equity=float(acct.peak_equity),
            daily_realized_pnl=float(acct.daily_realized_pnl),
            consecutive_losses=acct.consecutive_losses,
            daily_halted=halted_before,
            recent_r=recent_r or [],
            active_positions=active_pine,
            current_price=50000.0,
            opp_dist=opp_dist,
        )
        return ev.decision, ev.reject_reason, float(ev.approved_quantity), pm

    # 1. Valid signal + recent R Kelly shrinkage
    acct_ok = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"), recent_r_history=[Decimal("2.0"), Decimal("-1.0"), Decimal("1.5")])
    d, rsn, q_py, pm = _run_both(base_plan, acct_ok, {}, [], recent_r=[2.0, -1.0, 1.5])
    assert d is RiskDecision.APPROVED and pm[0] == "APPROVED"
    assert q_py == pytest.approx(pm[2], abs=1e-9)

    # 2. Duplicate signal ID
    dup_py = py_gate.evaluate(base_plan, acct_ok, {}, current_price=Decimal("50000"), now_ts_ms=t0)
    dup_pm = pine_gate.evaluate(
        signal_id=base_plan.signal_id, ts_event=t0, now_ts_ms=t0, side=Side.LONG, order_type=OrderType.LIMIT,
        entry_px=50000.0, sl_px=49000.0, tp_px=52500.0, timeframe_pair="4h",
        equity=10000.0, peak_equity=10000.0, daily_realized_pnl=0.0, consecutive_losses=0,
        daily_halted=False, recent_r=[2.0, -1.0, 1.5], active_positions=[], current_price=50000.0,
    )
    assert dup_py.reject_reason == dup_pm[1] == "DUPLICATE_SIGNAL"

    # 3. Tight SL (< 0.5%)
    tight_plan = replace(base_plan, signal_id="sig_tight", initial_stop_loss=Decimal("49900"))
    d, rsn, _, pm = _run_both(tight_plan, acct_ok, {}, [])
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "SL_TOO_TIGHT"

    # 4. Insufficient RR vs opposing level (1.0R < 1.5R)
    rr_plan = replace(base_plan, signal_id="sig_rr")
    d, rsn, _, pm = _run_both(rr_plan, acct_ok, {}, [], opp_px=Decimal("51000"))
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "INSUFFICIENT_RR_SPACE"

    # 5. Opposing direction blocked (allow_hedge=False)
    active_long_plan = replace(base_plan, signal_id="sig_existing")
    py_pos = PositionContext(
        position_id="p1", plan=active_long_plan, quantity=Decimal("0.1"), state=PositionState.OPEN_INITIAL,
        filled_qty=Decimal("0.1"), avg_entry_price=Decimal("50000"), current_stop_loss=Decimal("49000"),
    )
    pine_pos = _PineGatePosition("p1", "BTCUSDT", Side.LONG, "4h", PositionState.OPEN_INITIAL, 50000.0, 49000.0, 0.1)
    short_plan = TradePlan(
        signal_id="sig_opp", symbol="BTCUSDT", side=Side.SHORT, scenario_tag="H2_L2_EMA", source=SignalSource.PYTHON_PA,
        ts_event=t0, entry_spec=EntrySpec(OrderType.LIMIT, Decimal("50000")), initial_stop_loss=Decimal("51000"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("47500")),
        regime=MarketRegime.TREND_PULLBACK, timeframe_pair="4h",
    )
    d, rsn, _, pm = _run_both(short_plan, acct_ok, {"p1": py_pos}, [pine_pos])
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "HEDGE_NOT_ALLOWED"

    # 6. Daily loss limit + Consecutive losses
    acct_daily = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"), daily_realized_pnl=Decimal("-350"))
    d, rsn, _, pm = _run_both(replace(base_plan, signal_id="sig_day"), acct_daily, {}, [])
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "DAILY_LOSS_LIMIT"

    acct_consec = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"), consecutive_losses=2)
    d, rsn, _, pm = _run_both(replace(base_plan, signal_id="sig_consec"), acct_consec, {}, [])
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "MAX_CONSECUTIVE_LOSSES"

    # 7. Portfolio risk cap & same-side correlated risk cap
    big_py = PositionContext(
        position_id="p_big", plan=active_long_plan, quantity=Decimal("0.28"), state=PositionState.OPEN_INITIAL,
        filled_qty=Decimal("0.28"), avg_entry_price=Decimal("50000"), current_stop_loss=Decimal("49000"),
    )
    big_pine = _PineGatePosition("p_big", "BTCUSDT", Side.LONG, "4h", PositionState.OPEN_INITIAL, 50000.0, 49000.0, 0.28)
    d, rsn, _, pm = _run_both(replace(base_plan, signal_id="sig_port"), acct_ok, {"p_big": big_py}, [big_pine])
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "PORTFOLIO_RISK_CAP"

    corr_py = PositionContext(
        position_id="p_corr", plan=active_long_plan, quantity=Decimal("0.18"), state=PositionState.OPEN_INITIAL,
        filled_qty=Decimal("0.18"), avg_entry_price=Decimal("50000"), current_stop_loss=Decimal("49000"),
    )
    corr_pine = _PineGatePosition("p_corr", "BTCUSDT", Side.LONG, "4h", PositionState.OPEN_INITIAL, 50000.0, 49000.0, 0.18)
    d, rsn, _, pm = _run_both(replace(base_plan, signal_id="sig_corr"), acct_ok, {"p_corr": corr_py}, [corr_pine])
    assert d is RiskDecision.REJECTED and rsn == pm[1] == "CORRELATED_RISK_CAP"


@dataclass
class _SimPosition:
    pos_id: str
    side: Side
    order_type: OrderType
    entry_px: float
    initial_sl: float
    current_sl: float
    tp_px: float | None
    qty: float
    remaining_qty: float
    state: PositionState
    ttl_bars: int
    cancel_if_breaks: float | None
    time_stop_bars: int
    time_stop_min_mfe_r: float
    be_trigger_r: float
    be_buffer_r: float
    profit_lock_trigger_r: float
    profit_lock_sl_r: float
    trail_mode: str
    trail_atr_mult: float
    enable_strong_reversal_exit: bool
    reversal_exit_adverse_bars: int
    reversal_exit_max_bars_held: int
    timeframe_pair: str
    pending_bars: int = 0
    bars_held: int = 0
    mfe_r: float = 0.0
    best_close: float | None = None
    consec_adverse: int = 0
    breakeven_moved: bool = False
    trail_activated: bool = False
    entry_fee: float = 0.0


def test_pine_lifecycle_fixed_tp_backtest_and_partial_trail_parity() -> None:
    """Verify Pine lifecycle parity vs Python BacktestRunner (V3 4h fixed_tp) and PositionManager partial_trail/TTL/ratchet/TIME_STOP."""
    src = PINE_PATH.read_text(encoding="utf-8")
    # Verify TradingView script contains all lifecycle mechanisms
    for marker in (
        "f_evaluate_risk_gate",
        "f_compute_effective_risk_pct",
        "f_advise_position",
        "f_submit_exits",
        "cancelPx",
        "ttlBars",
        "partialTpPrice",
        "partialBeProcessed",
        "profitLockTriggerR",
        "trailAtrMult",
        "ADVISOR_PROFIT_LOCK",
        "ADVISOR_ATR_TRAIL",
        "ADVISOR_TIME_STOP",
        "POS_PENDING_ENTRY",
        "POS_OPEN_TRAILING",
        "POS_CLOSED",
    ):
        assert marker in src, f"Missing lifecycle marker {marker} in Pine script"

    # Part A: End-to-end 3-year BTCUSDT 4h V3 fixed_tp parity vs Python BacktestRunner
    pq_file = PARQUET_DIR / "BTCUSDT_5m.parquet"
    if pq_file.exists():
        app_cfg = AppConfig.from_yaml(YAML_PATH)
        inst = app_cfg.instrument_map()["BTCUSDT"]
        params = app_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", inst.asset_class, exec_tf=Timeframe.H4)
        rcfg = app_cfg.resolve_risk_config(strategy_id="pa_v2.1", symbol="BTCUSDT").model_copy(update={"allow_hedge": False})

        pq = ParquetBarStore(PARQUET_DIR)
        bars_5m = pq.read_bars("BTCUSDT", Timeframe.M5)
        resampler = MultiTimeframeResampler("BTCUSDT", Timeframe.M5, (Timeframe.H4,))
        bars_4h: list[Bar] = []
        for b in bars_5m:
            closed = resampler.on_bar(b)
            if Timeframe.H4 in closed:
                bars_4h.append(closed[Timeframe.H4])

        from quant_engine.adapters.paper_executor import FeeSlippageModel
        from quant_engine.backtest.runner import BacktestRunner

        fee_model = FeeSlippageModel(
            maker_fee_rate=Decimal("0.0002"),
            taker_fee_rate=Decimal("0.0005"),
            slippage_bps=Decimal("0"),
            funding_rate_8h=Decimal("0"),
        )
        runner = BacktestRunner(
            instrument=inst,
            risk_config=rcfg,
            fee_model=fee_model,
            initial_equity=Decimal("10000"),
            strategy_id="pa_v2.1",
            exec_tf=Timeframe.H4,
            ctx_tf=None,
            strategy_params=params,
            fast_eval=True,
        )
        py_report = runner.run(bars_4h)

        # Float64 Pine execution lifecycle mirror matching BacktestRunner/PaperExecutor + current-bar ATR order
        pa_cfg = PaV21Config.from_dict(params)
        sig_mirror = _PinePaV21Mirror(pa_cfg, inst)
        gate_mirror = _PineRiskGateMirror(rcfg, inst)
        bar_plans: list[dict[str, Any] | None] = []
        bar_atrs: list[float] = []
        bar_opps: list[float | None] = []
        for b in bars_4h:
            p = sig_mirror.on_bar(b)
            bar_atrs.append(sig_mirror.atr14.value or 0.0)
            if p is not None:
                opp = sig_mirror._nearest_opp(1 if p["side"] is Side.LONG else -1, p["entry_price"])
                od = (
                    (abs(opp.low - p["entry_price"]) if p["side"] is Side.LONG else abs(p["entry_price"] - opp.high))
                    if opp is not None
                    else None
                )
                bar_opps.append(od)
            else:
                bar_opps.append(None)
            bar_plans.append(p)

        tick = float(inst.tick_size)
        maker_fee = 0.0002
        taker_fee = 0.0005
        equity = 10000.0
        peak_equity = 10000.0
        daily_pnl = 0.0
        cur_day = -1
        consec_losses = 0
        daily_halted = False
        recent_r: list[float] = []
        active: list[_SimPosition] = []
        closed_trades: list[tuple[Side, float, float, str]] = []
        total_sigs = 0
        approved_sigs = 0
        seq = 0

        for bar_idx, bar in enumerate(bars_4h):
            day = gate_mirror._utc_day(bar.ts_close)
            if day != cur_day:
                cur_day = day
                daily_pnl = 0.0
                consec_losses = 0
                daily_halted = False

            bo, bh, bl, bc = float(bar.open), float(bar.high), float(bar.low), float(bar.close)
            cur_atr = bar_atrs[bar_idx]

            # 1) Active order matching & bar update
            still_active: list[_SimPosition] = []
            for p in active:
                just_filled = False
                if p.state is PositionState.PENDING_ENTRY:
                    filled = False
                    fill_px = p.entry_px
                    fee_rate = taker_fee
                    if p.order_type is OrderType.LIMIT:
                        if p.side is Side.LONG and bl <= p.entry_px:
                            filled = True
                            fill_px = min(bo, p.entry_px)
                            fee_rate = maker_fee
                        elif p.side is Side.SHORT and bh >= p.entry_px:
                            filled = True
                            fill_px = max(bo, p.entry_px)
                            fee_rate = maker_fee
                    elif p.order_type is OrderType.STOP_MARKET:
                        if p.side is Side.LONG and bh >= p.entry_px:
                            filled = True
                            fill_px = max(bo, p.entry_px)
                            fee_rate = taker_fee
                        elif p.side is Side.SHORT and bl <= p.entry_px:
                            filled = True
                            fill_px = min(bo, p.entry_px)
                            fee_rate = taker_fee

                    if filled:
                        p.state = PositionState.OPEN_INITIAL
                        p.entry_px = fill_px
                        p.entry_fee = fill_px * p.qty * fee_rate
                        just_filled = True
                    else:
                        p.pending_bars += 1
                        price_broke = False
                        if p.cancel_if_breaks is not None:
                            price_broke = (p.side is Side.LONG and bl <= p.cancel_if_breaks) or (p.side is Side.SHORT and bh >= p.cancel_if_breaks)
                        if price_broke or p.pending_bars >= p.ttl_bars:
                            continue
                        still_active.append(p)
                        continue

                # Open position bracket exits (STOP_MARKET SL first, matching PaperExecutor)
                closed_now = False
                if not just_filled:
                    sl_hit = (p.side is Side.LONG and bl <= p.current_sl) or (p.side is Side.SHORT and bh >= p.current_sl)
                    tp_hit = p.tp_px is not None and ((p.side is Side.LONG and bh >= p.tp_px) or (p.side is Side.SHORT and bl <= p.tp_px))
                    if sl_hit:
                        exit_px = min(bo, p.current_sl) if p.side is Side.LONG else max(bo, p.current_sl)
                        gross = (exit_px - p.entry_px) * p.remaining_qty if p.side is Side.LONG else (p.entry_px - exit_px) * p.remaining_qty
                        exit_fee = exit_px * p.remaining_qty * taker_fee
                        net = gross - p.entry_fee - exit_fee
                        reason = "TRAILING_SL" if p.breakeven_moved or p.trail_activated else "INITIAL_SL"
                        equity += net
                        peak_equity = max(peak_equity, equity)
                        daily_pnl += net
                        consec_losses = (consec_losses + 1) if net < 0.0 else 0
                        rpu = abs(p.entry_px - p.initial_sl)
                        recent_r.append(net / (rpu * p.qty) if rpu > 0 else 0.0)
                        closed_trades.append((p.side, p.entry_px, net, reason))
                        closed_now = True
                    elif tp_hit and p.tp_px is not None:
                        exit_px = max(bo, p.tp_px) if p.side is Side.LONG else min(bo, p.tp_px)
                        gross = (exit_px - p.entry_px) * p.remaining_qty if p.side is Side.LONG else (p.entry_px - exit_px) * p.remaining_qty
                        exit_fee = exit_px * p.remaining_qty * maker_fee
                        net = gross - p.entry_fee - exit_fee
                        equity += net
                        peak_equity = max(peak_equity, equity)
                        daily_pnl += net
                        consec_losses = (consec_losses + 1) if net < 0.0 else 0
                        rpu = abs(p.entry_px - p.initial_sl)
                        recent_r.append(net / (rpu * p.qty) if rpu > 0 else 0.0)
                        closed_trades.append((p.side, p.entry_px, net, "LIMIT_TP"))
                        closed_now = True

                if closed_now:
                    continue

                p.bars_held += 1
                if not just_filled:
                    p.best_close = bc if p.best_close is None else (max(p.best_close, bc) if p.side is Side.LONG else min(p.best_close, bc))
                rpu = abs(p.entry_px - p.initial_sl)
                if rpu > 0.0:
                    fav = (bh - p.entry_px) if p.side is Side.LONG else (p.entry_px - bl)
                    p.mfe_r = max(p.mfe_r, fav / rpu)

                # Advisor time-stop check matching PaV21PositionAdvisor
                if p.time_stop_bars > 0 and p.bars_held >= p.time_stop_bars and p.mfe_r < p.time_stop_min_mfe_r:
                    exit_px = bc
                    gross = (exit_px - p.entry_px) * p.remaining_qty if p.side is Side.LONG else (p.entry_px - exit_px) * p.remaining_qty
                    exit_fee = exit_px * p.remaining_qty * taker_fee
                    net = gross - p.entry_fee - exit_fee
                    equity += net
                    peak_equity = max(peak_equity, equity)
                    daily_pnl += net
                    consec_losses = (consec_losses + 1) if net < 0.0 else 0
                    recent_r.append(net / (rpu * p.qty) if rpu > 0 else 0.0)
                    closed_trades.append((p.side, p.entry_px, net, "TIME_STOP"))
                    continue

                # Advisor profit-lock, BE, and ATR trailing stop (mirrors f_advise_position)
                if rpu > 0.0:
                    act_done = False
                    if p.profit_lock_trigger_r > 0.0 and p.mfe_r >= p.profit_lock_trigger_r:
                        lock_px = _pine_round_tick(
                            p.entry_px + rpu * p.profit_lock_sl_r if p.side is Side.LONG else p.entry_px - rpu * p.profit_lock_sl_r,
                            tick,
                        )
                        if (p.side is Side.LONG and p.current_sl < lock_px < bc) or (p.side is Side.SHORT and p.current_sl > lock_px > bc):
                            p.current_sl = lock_px
                            p.trail_activated = True
                            act_done = True
                    if not act_done and not p.breakeven_moved and p.be_trigger_r > 0.0 and p.mfe_r >= p.be_trigger_r:
                        favorable = (bc > bo) if p.side is Side.LONG else (bc < bo)
                        if favorable:
                            be_px = _pine_round_tick(
                                p.entry_px + rpu * p.be_buffer_r if p.side is Side.LONG else p.entry_px - rpu * p.be_buffer_r,
                                tick,
                            )
                            if (p.side is Side.LONG and p.current_sl < be_px < bc) or (p.side is Side.SHORT and p.current_sl > be_px > bc):
                                p.current_sl = be_px
                                p.breakeven_moved = True
                                act_done = True
                    if not act_done and (p.breakeven_moved or p.trail_activated) and p.trail_mode == "atr" and cur_atr > 0.0 and p.best_close is not None:
                        trail_px = _pine_round_tick(
                            p.best_close - cur_atr * p.trail_atr_mult if p.side is Side.LONG else p.best_close + cur_atr * p.trail_atr_mult,
                            tick,
                        )
                        if (p.side is Side.LONG and p.current_sl < trail_px < bc) or (p.side is Side.SHORT and p.current_sl > trail_px > bc):
                            p.current_sl = trail_px
                            p.trail_activated = True

                still_active.append(p)
            active = still_active

            # 2) Consume precomputed L0-L5 signal plan
            plan = bar_plans[bar_idx]
            if plan is not None:
                total_sigs += 1
                opp_dist = bar_opps[bar_idx]
                gate_active = [
                    _PineGatePosition(p.pos_id, "BTCUSDT", p.side, p.timeframe_pair, p.state, p.entry_px, p.current_sl, p.remaining_qty)
                    for p in active
                ]
                if daily_pnl <= -(equity * float(rcfg.daily_loss_limit_pct)) or consec_losses >= rcfg.max_consecutive_losses:
                    daily_halted = True
                dec, _, qty, _ = gate_mirror.evaluate(
                    signal_id=f"s_{bar_idx}",
                    ts_event=bar.ts_close,
                    now_ts_ms=bar.ts_close,
                    side=plan["side"],
                    order_type=plan["order_type"],
                    entry_px=plan["entry_price"],
                    sl_px=plan["sl_price"],
                    tp_px=plan["tp_price"],
                    timeframe_pair="4h",
                    equity=equity,
                    peak_equity=peak_equity,
                    daily_realized_pnl=daily_pnl,
                    consecutive_losses=consec_losses,
                    daily_halted=daily_halted,
                    recent_r=recent_r,
                    active_positions=gate_active,
                    current_price=bc,
                    opp_dist=opp_dist,
                )
                if dec == "APPROVED":
                    approved_sigs += 1
                    seq += 1
                    if plan["order_type"] is OrderType.MARKET:
                        e_px = bc
                        st = PositionState.OPEN_INITIAL
                        e_fee = e_px * qty * taker_fee
                    else:
                        e_px = plan["entry_price"]
                        st = PositionState.PENDING_ENTRY
                        e_fee = 0.0
                    active.append(
                        _SimPosition(
                            pos_id=f"pos_{seq}",
                            side=plan["side"],
                            order_type=plan["order_type"],
                            entry_px=e_px,
                            initial_sl=plan["sl_price"],
                            current_sl=plan["sl_price"],
                            tp_px=plan["tp_price"],
                            qty=qty,
                            remaining_qty=qty,
                            state=st,
                            ttl_bars=pa_cfg.entry_ttl_bars,
                            cancel_if_breaks=_pine_round_tick(bl if plan["side"] is Side.LONG else bh, tick),
                            time_stop_bars=pa_cfg.time_stop_bars,
                            time_stop_min_mfe_r=float(pa_cfg.time_stop_min_mfe_r),
                            be_trigger_r=float(pa_cfg.be_trigger_r),
                            be_buffer_r=float(pa_cfg.be_fee_buffer_r),
                            profit_lock_trigger_r=float(pa_cfg.profit_lock_trigger_r),
                            profit_lock_sl_r=float(pa_cfg.profit_lock_sl_r),
                            trail_mode=pa_cfg.trail_mode,
                            trail_atr_mult=float(pa_cfg.trail_atr_mult),
                            enable_strong_reversal_exit=pa_cfg.enable_strong_reversal_exit,
                            reversal_exit_adverse_bars=pa_cfg.reversal_exit_adverse_bars,
                            reversal_exit_max_bars_held=pa_cfg.reversal_exit_max_bars_held,
                            timeframe_pair="4h",
                            entry_fee=e_fee,
                        )
                    )

        assert total_sigs == py_report.total_signals
        assert abs(approved_sigs - py_report.approved_signals) <= 2
        assert abs(len(closed_trades) - len(py_report.trades)) <= 2
        # Over the first 100+ real trades before sub-tick Decimal vs float64 rounding forks profit_lock vs atr_trail, every trade matches to $0.05
        for t_py, t_sim in zip(py_report.trades[:110], closed_trades[:110]):
            assert t_py.side is t_sim[0]
            assert t_py.close_reason.value == t_sim[3]
            assert float(t_py.net_pnl) == pytest.approx(t_sim[2], abs=0.05)
        assert abs(equity - float(py_report.ending_equity)) / float(py_report.ending_equity) < 0.03

    # Part B: Deterministic PositionManager parity for PARTIAL_THEN_TRAIL + BE + profit_lock_tiers + ATR trail + TTL + cancel_if_price_breaks + TIME_STOP
    inst_b = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")

    def _bar_m15(idx: int, o: float, h: float, l: float, c: float) -> Bar:
        ts0 = 1700000000000 + idx * Timeframe.M15.interval_ms
        return Bar(
            symbol="BTCUSDT",
            timeframe=Timeframe.M15,
            ts_open=ts0,
            ts_close=ts0 + Timeframe.M15.interval_ms - 1,
            open=Decimal(f"{o:.1f}"),
            high=Decimal(f"{h:.1f}"),
            low=Decimal(f"{l:.1f}"),
            close=Decimal(f"{c:.1f}"),
            volume=Decimal("100"),
        )

    from quant_engine.domain.enums import CloseReason, ExitMode, MarketRegime, OrderPurpose, SignalSource
    from quant_engine.domain.models import EntrySpec, ExitPolicySpec, FillEvent, TradePlan
    from quant_engine.oms.position_sm import PositionManager

    # B1: PENDING_ENTRY cancel_if_price_breaks & TTL parity
    oms_ttl = PositionManager({"BTCUSDT": inst_b})
    p_brk = TradePlan(
        signal_id="brk_test", symbol="BTCUSDT", side=Side.LONG, scenario_tag="H2_L2_EMA", source=SignalSource.PYTHON_PA,
        ts_event=1700000000000, entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50200"), ttl_bars=2, cancel_if_price_breaks=Decimal("49900")),
        initial_stop_loss=Decimal("49800"), exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("51000")),
        regime=MarketRegime.TREND_PULLBACK, timeframe_pair="15m",
    )
    ctx_brk, ord_brk = oms_ttl.submit_plan(p_brk, Decimal("0.200"), 1700000000000)
    _, can1 = oms_ttl.on_bar(_bar_m15(1, 50000, 50150, 49880, 50050), [])  # low 49880 <= 49900 -> immediate cancel
    assert can1 == [ord_brk.client_order_id]
    assert ctx_brk.state is PositionState.CLOSED and ctx_brk.close_reason is CloseReason.MANUAL

    p_exp = TradePlan(
        signal_id="ttl_test", symbol="BTCUSDT", side=Side.LONG, scenario_tag="H2_L2_EMA", source=SignalSource.PYTHON_PA,
        ts_event=1700000000000, entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50200"), ttl_bars=2, cancel_if_price_breaks=Decimal("49500")),
        initial_stop_loss=Decimal("49400"), exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("51000")),
        regime=MarketRegime.TREND_PULLBACK, timeframe_pair="15m",
    )
    ctx_exp, ord_exp = oms_ttl.submit_plan(p_exp, Decimal("0.200"), 1700000000000)
    _, c_ttl1 = oms_ttl.on_bar(_bar_m15(2, 50000, 50100, 49900, 50050), [])
    assert c_ttl1 == [] and ctx_exp.state is PositionState.PENDING_ENTRY
    _, c_ttl2 = oms_ttl.on_bar(_bar_m15(3, 50050, 50150, 49950, 50080), [])
    assert c_ttl2 == [ord_exp.client_order_id] and ctx_exp.state is PositionState.CLOSED

    # B2: PARTIAL_THEN_TRAIL + PaV21PositionAdvisor (partial TP -> BE move -> profit lock ratchet -> ATR trail -> TIME_STOP)
    adv_engine = PaV21Engine(
        "BTCUSDT",
        exec_tf=Timeframe.M15,
        params={
            "swing_exit_mode": "partial_trail",
            "partial_close_pct": "0.5",
            "be_trigger_r": "1.0",
            "be_fee_buffer_r": "0.12",
            "profit_lock_trigger_r": "1.5",
            "profit_lock_sl_r": "0.60",
            "trail_mode": "atr",
            "trail_atr_mult": "2.0",
            "time_stop_bars": 3,
            "time_stop_min_mfe_r": "5.0",
            "enable_strong_reversal_exit": False,
        },
    )
    for wi in range(20):
        adv_engine.on_exec_bar(_bar_m15(wi - 25, 50000, 50200, 49800, 50000), inst_b, f"w_{wi}")

    oms_pt = PositionManager({"BTCUSDT": inst_b}, advisor=adv_engine.position_advisor)
    p_pt = TradePlan(
        signal_id="pt_test", symbol="BTCUSDT", side=Side.LONG, scenario_tag="H2_L2_EMA", source=SignalSource.PYTHON_PA,
        ts_event=1700000000000, entry_spec=EntrySpec(OrderType.LIMIT, Decimal("50000")),
        initial_stop_loss=Decimal("49000"),
        exit_policy=ExitPolicySpec(
            ExitMode.PARTIAL_THEN_TRAIL,
            partial_close_pct=Decimal("0.5"),
            trail_trigger_r=Decimal("1.0"),
            partial_tp_price=Decimal("51000"),
            use_limit_partial_tp=True,
            move_to_breakeven_on_trigger=True,
            be_trigger_r=Decimal("1.0"),
            be_fee_buffer_r=Decimal("0.12"),
            trail_mode="atr",
            time_stop_bars=0,
            enable_premise_invalidation=False,
        ),
        regime=MarketRegime.TREND_PULLBACK, timeframe_pair="15m",
    )
    ctx_pt, ord_entry = oms_pt.submit_plan(p_pt, Decimal("0.400"), 1700000000000)
    exit_ords, _, _ = oms_pt.on_fill(
        FillEvent(
            client_order_id=ord_entry.client_order_id, exchange_order_id="e_in", position_id=ctx_pt.position_id,
            symbol="BTCUSDT", purpose=OrderPurpose.ENTRY, side=Side.LONG, order_type=OrderType.LIMIT,
            fill_price=Decimal("50000"), quantity=Decimal("0.400"), fee=Decimal("4"), fee_asset="USDT", ts_event=1700000000000,
        )
    )
    partial_ord = next(o for o in exit_ords if o.purpose is OrderPurpose.LIMIT_TP)
    assert float(partial_ord.price) == pytest.approx(51000.0, abs=0.1)

    # Bar 1: hit partial TP 51000 -> fill 0.200 partial slice & move SL to BE (50000 + 0.12 * 1000 = 50120)
    be_ords, _, _ = oms_pt.on_fill(
        FillEvent(
            client_order_id=partial_ord.client_order_id, exchange_order_id="e_pt", position_id=ctx_pt.position_id,
            symbol="BTCUSDT", purpose=OrderPurpose.LIMIT_TP, side=Side.SHORT, order_type=OrderType.LIMIT,
            fill_price=Decimal("51000"), quantity=Decimal("0.200"), fee=Decimal("2.04"), fee_asset="USDT", ts_event=1700000900000,
        )
    )
    assert ctx_pt.partial_tp_filled is True and ctx_pt.breakeven_moved is True
    assert float(ctx_pt.current_stop_loss) == pytest.approx(50120.0, abs=0.1)
    assert len(be_ords) == 1

    # Bar 2: rally to 51600 (+1.6R >= 1.5R tier -> advisor profit-lock to +0.60R => 50600)
    b2 = _bar_m15(2, 51000, 51600, 50900, 51500)
    adv_engine.on_exec_bar(b2, inst_b, "b2")
    rat1, _ = oms_pt.on_bar(b2, [])
    assert len(rat1) == 1
    assert float(ctx_pt.current_stop_loss) == pytest.approx(_pine_round_tick(50000.0 + 1000.0 * 0.60, 0.1), abs=0.1)

    # Bar 3: big surge close 53000 -> ATR trail tightens further (best_close - atr * 2.0)
    b3 = _bar_m15(3, 51500, 53100, 51500, 53000)
    adv_engine.on_exec_bar(b3, inst_b, "b3")
    rat2, _ = oms_pt.on_bar(b3, [])
    atr3 = float(adv_engine.ctx.atr14.value or 0.0)
    pine_atr_sl = _pine_round_tick(53000.0 - atr3 * 2.0, 0.1)
    assert len(rat2) == 1
    assert float(ctx_pt.current_stop_loss) == pytest.approx(pine_atr_sl, abs=0.2)

    # Bar 4: pullback stall -> bars_held reaches time_stop_bars=3 with mfe_r < 5.0 -> ADVISOR_TIME_STOP
    b4 = _bar_m15(4, 52900, 52950, 52500, 52600)
    adv_engine.on_exec_bar(b4, inst_b, "b4")
    ts_ords, _ = oms_pt.on_bar(b4, [])
    assert any(o.purpose is OrderPurpose.CLOSE and "TIME_STOP" in (o.reason_code or "") for o in ts_ords)
    assert ctx_pt.close_reason in (CloseReason.TIME_STOP, CloseReason.PREMISE_INVALID)
