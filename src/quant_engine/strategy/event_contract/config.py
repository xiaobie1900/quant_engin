"""Strong-typed configuration for the ec_v1 Gate 15m Event Contract strategy."""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventSettlementTrack,
    EventSizingMode,
)

# 20 orthogonal empirically validated microstructure, orderflow & cross-asset factors (strictly causal)
ALL_EVENT_FACTORS: tuple[str, ...] = (
    # Cluster A: Cross-Venue Perp-Spot Price Discovery & TWAP Microstructure
    "F01_twap_spot_lead_basis",
    "F02_perp_spot_basis_z60",
    "F03_perp_spot_basis_z240",
    "F04_perp_spot_basis_vel_3m",
    "F05_perp_minus_spot_ret_5m",
    # Cluster B: Multi-Horizon 15m/30m/60m Mean-Reversion & Channel Exhaustion
    "F06_spot_mr_15m_norm",
    "F07_spot_mr_30m_norm",
    "F08_spot_mr_60m_norm",
    "F09_mtf_ema_ribbon_alignment",
    "F10_vwap_sigma_deviation",
    "F11_bb_kc_squeeze_momentum",
    # Cluster C: True Exchange Orderflow, Whale Climax & Short-Term Exhaustion
    "F12_true_ofi_perp_minus_spot",
    "F13_whale_trade_size_shock",
    "F14_connors_rsi_exhaustion",
    # Cluster D: Volatility Regime Gate & Causal Lorentzian k-NN Analog
    "F15_har_rv_and_vr_regime",
    "F16_lorentzian_knn_prob",
    # Cluster E: Cross-Asset Crypto Lead-Lag & Idiosyncratic Residual Mean-Reversion
    "F17_basis_d1_shock",
    "F18_mkt_mr_30m_consensus",
    "F19_idio_mr_30m_residual",
    "F20_btc_lead_basis_and_ret3m",
)


class EventStrategyConfig(BaseModel):
    """Configuration for ec_v1 multi-factor probability model, execution policies, and risk gate."""

    # Contract & Settlement specification
    window_minutes: int = 15
    settlement_track: EventSettlementTrack = EventSettlementTrack.SPOT_INDEX
    execution_mode: EventExecutionMode = EventExecutionMode.ANCHOR_5050_HOLD
    sizing_mode: EventSizingMode = EventSizingMode.CONTROLLED_LADDER

    # Enabled factor subset (all 16 enabled by default; ablation can toggle individually)
    enabled_factors: tuple[str, ...] = ALL_EVENT_FACTORS

    # Orderbook execution & fee assumptions
    use_maker_entry: bool = False  # Default conservative guaranteed Taker (full 0.07*p*(1-p) fee)
    maker_half_spread: Decimal = Decimal("0.00")
    taker_half_spread: Decimal = Decimal("0.01")
    taker_fee_coeff: Decimal = Decimal("0.07")
    maker_fill_require_touch: bool = True
    maker_adverse_sigma: float = 0.25

    # Entry filtering thresholds
    min_ev_per_share: Decimal = Decimal("0.030")
    min_prob_win: Decimal = Decimal("0.575")
    min_model_agreement: Decimal = Decimal("0.50")
    anchor_price_min: Decimal = Decimal("0.47")
    anchor_price_max: Decimal = Decimal("0.53")
    dynamic_price_min: Decimal = Decimal("0.28")
    dynamic_price_max: Decimal = Decimal("0.72")
    allowed_entry_minutes: tuple[int, ...] = (0,)

    # Intra-window early exit parameters (for INTRA_WINDOW_SWING & HYBRID_ENSEMBLE)
    early_tp_gain: Decimal = Decimal("0.18")
    early_sl_drop: Decimal = Decimal("0.22")
    early_exit_min_minute: int = 3
    early_exit_max_minute: int = 13
    early_exit_use_taker: bool = True

    # Rolling ML / Calibration parameters (strictly causal)
    pool_symbols_for_training: bool = True  # Cross-symbol pooled WFO cuts variance ~3x
    train_lookback_windows: int = 4320  # 45 days of 15m windows per symbol (96/day)
    retrain_interval_windows: int = 96  # Retrain once per UTC day
    purge_windows: int = 2  # Embargo gap between train & live/val
    chronological_cal_split: bool = False  # Sort pooled rows by timestamp before 80/20 cal split
    train_half_life_days: float = 0.0  # Exponential time decay half-life in days (0 = uniform)
    center_prior_bias: bool = False  # Strongly shrink logistic & Platt intercept toward 0 (50/50 prior)
    min_window_sigma_bps: float = 0.0  # Skip low-vol windows where σ_1m*sqrt(W) < threshold (0 = disabled)
    l2_reg: float = 60.0
    gbdt_n_estimators: int = 25
    gbdt_learning_rate: float = 0.04
    gbdt_max_depth: int = 2
    gbdt_min_leaf: int = 80
    weight_logistic: float = 0.65
    weight_gated: float = 0.25
    weight_gbdt: float = 0.10
    calibration_method: str = "platt"  # "platt" | "isotonic" | "none"
    knn_lookback_windows: int = 480
    knn_k: int = 25

    # Risk Gate & Controlled 1-2 Step Recovery Ladder
    base_stake_pct: Decimal = Decimal("0.025")
    kelly_fraction: Decimal = Decimal("0.25")
    max_stake_pct: Decimal = Decimal("0.065")
    min_stake_usdt: Decimal = Decimal("1.00")
    ladder_max_steps: int = 2  # Hard-capped at 2 (zero unbounded Martingale)
    ladder_multipliers: tuple[Decimal, ...] = (
        Decimal("1.0"),
        Decimal("1.55"),
        Decimal("2.25"),
    )
    ladder_min_prob_boost: Decimal = Decimal("0.010")
    cooldown_windows_after_max_ladder_loss: int = 2
    daily_loss_limit_pct: Decimal = Decimal("0.09")
    drawdown_halve_threshold_pct: Decimal = Decimal("0.14")
    max_concurrent_correlated: int = 1  # Take only top-EV opportunity per 15m window by default
    max_window_portfolio_risk_pct: Decimal = Decimal("0.07")

    # Symbol universe
    symbols: tuple[str, ...] = ("ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")

    def to_summary_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
