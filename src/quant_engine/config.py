"""Strongly-typed application configuration with ProxyConfig and YAML/.env loading."""

import urllib.request
from contextvars import ContextVar
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from quant_engine.domain.enums import AssetClass, EnvMode, SessionCalendar, Timeframe
from quant_engine.domain.models import FeeProfile, InstrumentSpec
from quant_engine.strategy.pa_v2_1.config import (
    PA_V21_PROFILE_META,
    PA_V21_PROFILE_ORDER,
    PaV21Config,
    default_pa_v2_1_profiles,
)

_YAML_OVERRIDES: ContextVar[dict[str, Any] | None] = ContextVar("_YAML_OVERRIDES", default=None)


def detect_system_proxy() -> str | None:
    """Detect active environment or OS registry HTTP/HTTPS/SOCKS proxy URL.

    Checks environment variables first, then explicitly falls back to OS registry
    proxies so that a standalone NO_PROXY env var cannot short-circuit Windows
    system proxy detection (a known quirk of urllib.request.getproxies()).
    """
    for getter_name in ("getproxies_environment", "getproxies_registry", "getproxies"):
        getter = getattr(urllib.request, getter_name, None)
        if getter is None:
            continue
        try:
            proxies = getter()
        except Exception:
            continue
        for key in ("https", "http", "all"):
            val = (proxies.get(key) or "").strip()
            if val:
                return val
    return None


class _DictSettingsSource(PydanticBaseSettingsSource):
    """Settings source backed by an in-memory YAML dict with lower priority than .env/env."""

    def __init__(self, settings_cls: type[BaseSettings], data: dict[str, Any]) -> None:
        super().__init__(settings_cls)
        self._data = data

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        return self._data.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._data)


class ProxyConfig(BaseModel):
    """Unified proxy configuration for REST and WebSocket adapters."""

    enabled: bool = False
    http_proxy: str | None = None
    socks5_proxy: str | None = None
    ws_proxy: str | None = None
    timeout_seconds: float = 15.0

    @property
    def httpx_proxy_url(self) -> str | None:
        if not self.enabled:
            return None
        return self.socks5_proxy or self.http_proxy

    def effective_proxy_info(self) -> tuple[str, str]:
        """Return (mode, url) where mode is 'explicit', 'system', or 'direct'."""
        if self.enabled and self.httpx_proxy_url:
            return ("explicit", self.httpx_proxy_url)
        sys_proxy = detect_system_proxy()
        if sys_proxy:
            return ("system", sys_proxy)
        return ("direct", "")


class StorageConfig(BaseModel):
    """Per-environment physical SQLite DB paths plus Parquet historical cache dir.

    Perpetual contracts (PA) and Event contracts (EC) are physically isolated into
    dedicated SQLite databases so schemas, lifecycle semantics, and audit queries
    never interfere.
    """

    backtest_db_path: Path = Path("data/backtest.db")
    demo_db_path: Path = Path("data/demo.db")
    mainnet_db_path: Path = Path("data/mainnet.db")
    event_backtest_db_path: Path = Path("data/event_backtest.db")
    event_demo_db_path: Path = Path("data/event_demo.db")
    event_mainnet_db_path: Path = Path("data/event_mainnet.db")
    parquet_dir: Path = Path("data/parquet")
    log_dir: Path = Path("logs")
    log_max_bytes: int = 10 * 1024 * 1024  # 10 MB per rotating log file
    log_backup_count: int = 10  # Retain up to 10 rotated backup files per env

    def db_path_for(self, env_mode: EnvMode) -> Path:
        if env_mode is EnvMode.BACKTEST:
            return self.backtest_db_path
        if env_mode is EnvMode.DEMO:
            return self.demo_db_path
        return self.mainnet_db_path

    def all_db_paths(self) -> dict[EnvMode, Path]:
        return {
            EnvMode.BACKTEST: self.backtest_db_path,
            EnvMode.DEMO: self.demo_db_path,
            EnvMode.MAINNET: self.mainnet_db_path,
        }

    def event_db_path_for(self, env_mode: EnvMode) -> Path:
        if env_mode is EnvMode.BACKTEST:
            return self.event_backtest_db_path
        if env_mode is EnvMode.DEMO:
            return self.event_demo_db_path
        return self.event_mainnet_db_path

    def all_event_db_paths(self) -> dict[EnvMode, Path]:
        return {
            EnvMode.BACKTEST: self.event_backtest_db_path,
            EnvMode.DEMO: self.event_demo_db_path,
            EnvMode.MAINNET: self.event_mainnet_db_path,
        }


class RiskConfig(BaseModel):
    risk_per_trade_pct: Decimal = Decimal("0.01")
    max_portfolio_risk_pct: Decimal = Decimal("0.025")
    max_correlated_risk_pct: Decimal = Decimal("0.018")
    max_positions_per_symbol: int = 1
    allow_hedge: bool = False
    min_stop_loss_pct: Decimal = Decimal("0.0025")
    min_rr_ratio: Decimal = Decimal("1.5")
    daily_loss_limit_pct: Decimal = Decimal("0.03")
    max_consecutive_losses: int = 5
    max_leverage: Decimal = Decimal("5")
    max_signal_staleness_ms: int = 10_000
    # Phase 2: friction-to-risk gate (set to "0" or >= "1" to disable; default 0.15 = 15% of 1R)
    max_fee_to_risk_ratio: Decimal = Decimal("0.15")

    def to_summary_dict(self) -> dict[str, Any]:
        """Serialize risk settings as JSON-safe primitives for APIs and run metadata."""
        return {
            "risk_per_trade_pct": str(self.risk_per_trade_pct),
            "max_portfolio_risk_pct": str(self.max_portfolio_risk_pct),
            "max_correlated_risk_pct": str(self.max_correlated_risk_pct),
            "max_positions_per_symbol": self.max_positions_per_symbol,
            "allow_hedge": self.allow_hedge,
            "min_stop_loss_pct": str(self.min_stop_loss_pct),
            "min_rr_ratio": str(self.min_rr_ratio),
            "daily_loss_limit_pct": str(self.daily_loss_limit_pct),
            "max_consecutive_losses": self.max_consecutive_losses,
            "max_leverage": str(self.max_leverage),
            "max_signal_staleness_ms": self.max_signal_staleness_ms,
            "max_fee_to_risk_ratio": str(self.max_fee_to_risk_ratio),
        }


RISK_LEVEL_ORDER: tuple[str, ...] = ("conservative", "moderate", "aggressive")

RISK_LEVEL_META: dict[str, dict[str, str]] = {
    "conservative": {
        "label": "保守 (Conservative)",
        "short_label": "保守",
        "description": "低回撤优先：单笔 0.5% / 3x 杠杆，禁同向双开，严格费损≤14% 与日熔断 -1.5%",
    },
    "moderate": {
        "label": "中等 (Moderate)",
        "short_label": "中等",
        "description": "均衡收益回撤：单笔 1.0% / 5x 杠杆，组合 2.5% / 相关性 1.8%，费损≤15% 与日熔断 -3.0%",
    },
    "aggressive": {
        "label": "激进 (Aggressive)",
        "short_label": "激进",
        "description": "高增长弹性：单笔 2.0% / 8x 杠杆，允许同向并发，费损≤15% 与日熔断 -4.0%（两笔止损封顶）",
    },
}


def default_risk_presets() -> dict[str, RiskConfig]:
    """Calibrated Conservative / Moderate / Aggressive RiskConfig presets for PA_V2.1."""
    return {
        "conservative": RiskConfig(
            risk_per_trade_pct=Decimal("0.005"),
            max_portfolio_risk_pct=Decimal("0.012"),
            max_correlated_risk_pct=Decimal("0.008"),
            max_positions_per_symbol=1,
            allow_hedge=False,
            min_stop_loss_pct=Decimal("0.0035"),
            min_rr_ratio=Decimal("1.5"),
            daily_loss_limit_pct=Decimal("0.015"),
            max_consecutive_losses=3,
            max_leverage=Decimal("3"),
            max_signal_staleness_ms=10_000,
            max_fee_to_risk_ratio=Decimal("0.14"),
        ),
        "moderate": RiskConfig(
            risk_per_trade_pct=Decimal("0.01"),
            max_portfolio_risk_pct=Decimal("0.025"),
            max_correlated_risk_pct=Decimal("0.018"),
            max_positions_per_symbol=1,
            allow_hedge=False,
            min_stop_loss_pct=Decimal("0.0025"),
            min_rr_ratio=Decimal("1.5"),
            daily_loss_limit_pct=Decimal("0.03"),
            max_consecutive_losses=5,
            max_leverage=Decimal("5"),
            max_signal_staleness_ms=10_000,
            max_fee_to_risk_ratio=Decimal("0.15"),
        ),
        "aggressive": RiskConfig(
            risk_per_trade_pct=Decimal("0.02"),
            max_portfolio_risk_pct=Decimal("0.060"),
            max_correlated_risk_pct=Decimal("0.040"),
            max_positions_per_symbol=1,
            allow_hedge=False,
            min_stop_loss_pct=Decimal("0.0025"),
            min_rr_ratio=Decimal("1.5"),
            daily_loss_limit_pct=Decimal("0.04"),
            max_consecutive_losses=6,
            max_leverage=Decimal("8"),
            max_signal_staleness_ms=10_000,
            max_fee_to_risk_ratio=Decimal("0.15"),
        ),
    }


class AssetClassProfile(BaseModel):
    """Layer 1 cross-asset parameter overrides (Crypto / US Equity / Metals / Energy)."""

    asset_class: AssetClass
    session_calendar: SessionCalendar = SessionCalendar.CRYPTO_24X7
    default_exec_tf: Timeframe = Timeframe.M15
    default_ctx_tf: Timeframe = Timeframe.H1
    overnight_gap_policy: str = "NONE"
    params: dict[str, Any] = Field(default_factory=dict)


class SymbolOverride(BaseModel):
    """Layer 2 per-symbol parameter overrides."""

    symbol: str
    exec_tf: Timeframe | None = None
    ctx_tf: Timeframe | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class StrategySymbolConfig(BaseModel):
    """Per-symbol configuration nested under a strategy (Strategy : Symbol = 1 : N)."""

    exec_tf: Timeframe | None = None
    ctx_tf: Timeframe | None = None
    risk: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)


class StrategyEntryConfig(BaseModel):
    """Unified per-strategy block: Risk (1:1) + Params + Profiles + Symbols (1:N)."""

    risk: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    symbols: dict[str, StrategySymbolConfig] = Field(default_factory=dict)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override dictionary into a copy of base."""
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


class StrategyProfileConfig(BaseModel):
    """Multi-layer strategy parameter inheritance (1xN shared base -> per-strategy -> asset -> symbol -> level/snapshot)."""

    default_strategy_id: str = "pa_v1_mvp"
    exec_tf: Timeframe = Timeframe.M5
    ctx_tf: Timeframe = Timeframe.H1
    # Layer -1 (1 x N): 跨策略共享的底层通用参数，所有策略自动继承，可被下层覆写
    base_params: dict[str, Any] = Field(
        default_factory=lambda: {
            "ema_period": 20,
            "atr_period": 14,
            "sl_buffer_atr": "0.25",
            "entry_ttl_bars": 3,
            "min_bars_between_signals": 2,
            "be_trigger_r": "1.20",
            "be_fee_buffer_r": "0.08",
            "partial_close_pct": "0.50",
            "time_stop_bars": 24,
        }
    )
    # Layer 0: 各策略专属默认参数（与 base_params 合并后构成完整策略参数基线）
    global_defaults: dict[str, dict[str, Any]] = Field(
        default_factory=lambda: {
            "pa_v1_mvp": {},
            "pa_v2.1": {
                # L0: K 线解剖与信号 K 质量
                "trend_bar_body_ratio": "0.50",
                "trend_bar_clv_min": "0.66",
                "doji_body_ratio": "0.20",
                "climax_bar_atr": "2.40",
                "min_bar_atr": "0.25",
                "signal_bar_clv_min": "0.60",
                # L1: 单周期上下文与结构
                "ema_slope_lookback": 10,
                "minor_swing_lr": 2,
                "major_swing_lr": 5,
                "tr_lookback": 24,
                "tr_overlap_threshold": "0.50",
                "tr_ema_slope_max_atr": "0.08",
                "ema_gap_streak_min": 20,
                # L2: Always-In 与 5 态市场周期
                "ai_consec_trend_bars": 2,
                "tight_channel_max_pb_atr": "1.30",
                "barbwire_lookback": 5,
                "barbwire_doji_count": 3,
                "barbwire_overlap_min": "0.62",
                # L4: 九大 Brooks Setup 开关
                "enable_h2_l2_ema": True,
                "enable_h1_l1_tight": True,
                "enable_first_ema_gap": True,
                "enable_breakout_pullback": True,
                "enable_failed_breakout": True,
                "enable_tr_fade": False,
                "enable_wedge_reversal": True,
                "enable_double_top_bottom": True,
                "enable_mtr": True,
                # L5: 交易者方程与目标规划
                "scalp_target_r": "1.50",
                "swing_target_r": "2.20",
                "min_ev_r": "0.02",
                "wr_tight_trend": "0.58",
                "wr_broad_pullback": "0.52",
                "wr_breakout_pb": "0.55",
                "wr_tr_fade": "0.56",
                "wr_failed_bo": "0.58",
                "wr_reversal_2nd": "0.42",
                # L6: PA 驱动持仓顾问
                "trail_buffer_atr": "0.15",
                "enable_weak_ft_tighten": False,
                "enable_strong_reversal_exit": True,
            },
            "pa_v2": {
                "enable_h2_l2": True,
                "enable_bo_retest": True,
                "enable_failed_bo_sweep": True,
                "enable_mtr_reversal": False,
                "allow_h1_in_strong_trend": True,
                "min_clv": "0.60",
                "min_body_ratio": "0.50",
                "min_wick_ratio": "0.45",
                "min_bar_atr": "0.35",
                "max_bar_atr": "2.4",
                "sl_buffer_atr": "0.15",
                "entry_mode": "STOP_CONFIRM",
                "be_trigger_r": "1.2",
                "be_fee_buffer_r": "0.08",
                "partial_close_pct": "0.5",
                "partial_target_r": "1.5",
                "fixed_tp_r": "1.8",
                "use_limit_partial_tp": True,
                "trail_mode": "STRUCTURE_SWING",
                "trail_lookback_bars": 4,
                "time_stop_bars": 24,
                "premise_invalid_bars": 2,
                "enable_premise_invalidation": True,
            },
        }
    )
    asset_class_profiles: dict[str, AssetClassProfile] = Field(
        default_factory=lambda: {
            AssetClass.CRYPTO_PERP.value: AssetClassProfile(
                asset_class=AssetClass.CRYPTO_PERP,
                session_calendar=SessionCalendar.CRYPTO_24X7,
                default_exec_tf=Timeframe.M15,
                default_ctx_tf=Timeframe.H1,
                overnight_gap_policy="NONE",
                params={"sl_buffer_atr": "0.15"},
            ),
            AssetClass.US_EQUITY.value: AssetClassProfile(
                asset_class=AssetClass.US_EQUITY,
                session_calendar=SessionCalendar.US_RTH,
                default_exec_tf=Timeframe.M15,
                default_ctx_tf=Timeframe.H1,
                overnight_gap_policy="FLATTEN_BEFORE_CLOSE",
                params={"sl_buffer_atr": "0.20"},
            ),
            AssetClass.PRECIOUS_METAL.value: AssetClassProfile(
                asset_class=AssetClass.PRECIOUS_METAL,
                session_calendar=SessionCalendar.COMEX_GLOBEX,
                default_exec_tf=Timeframe.M15,
                default_ctx_tf=Timeframe.H4,
                overnight_gap_policy="REDUCE_SIZE",
                params={"sl_buffer_atr": "0.18"},
            ),
            AssetClass.ENERGY_FUTURES.value: AssetClassProfile(
                asset_class=AssetClass.ENERGY_FUTURES,
                session_calendar=SessionCalendar.COMEX_GLOBEX,
                default_exec_tf=Timeframe.M15,
                default_ctx_tf=Timeframe.H4,
                overnight_gap_policy="REDUCE_SIZE",
                params={"sl_buffer_atr": "0.20"},
            ),
        }
    )
    symbol_overrides: dict[str, SymbolOverride] = Field(default_factory=dict)
    strategy_exec_tfs: dict[str, Timeframe] = Field(
        default_factory=lambda: {
            "pa_v2.1:BTCUSDT": Timeframe.H1,
            "pa_v2.1:ETHUSDT": Timeframe.M30,
        }
    )
    strategy_profiles: dict[str, dict[str, dict[str, Any]]] = Field(
        default_factory=lambda: {"pa_v2.1": default_pa_v2_1_profiles()}
    )
    active_snapshots: dict[str, dict[str, Any]] = Field(
        default_factory=lambda: {
            "pa_v2.1:BTCUSDT": {
                "enable_h2_l2_ema": True,
                "enable_h1_l1_tight": False,
                "enable_first_ema_gap": True,
                "enable_breakout_pullback": True,
                "enable_failed_breakout": True,
                "enable_tr_fade": True,
                "enable_wedge_reversal": False,
                "enable_double_top_bottom": True,
                "enable_mtr": False,
                "enable_bo_follow_through": False,
                "enable_tr_breakout": True,
                "entry_order_mode": "market_close",
                "limit_entry_retrace": "0.30",
                "entry_ttl_bars": 4,
                "min_bars_between_signals": 0,
                "ai_consec_trend_bars": 1,
                "signal_bar_clv_min": "0.56",
                "trend_bar_body_ratio": "0.58",
                "min_bar_atr": "0.30",
                "climax_bar_atr": "2.80",
                "h2_near_ema_atr": "0.50",
                "tr_discipline_mode": "relaxed",
                "tr_bo_min_bars_in_range": 6,
                "tr_bo_min_close_beyond_atr": "0.20",
                "sl_buffer_atr": "0.20",
                "min_sl_atr": "3.20",
                "max_sl_atr": "0.00",
                "opposing_cap_mode": "off",
                "opposing_min_touches": 4,
                "slow_ema_period": 0,
                "slow_ema_filter_mode": "off",
                "swing_exit_mode": "fixed_tp",
                "scalp_target_r": "2.00",
                "swing_target_r": "2.20",
                "partial_close_pct": "0.50",
                "min_ev_r": "0.00",
                "be_trigger_r": "9.90",
                "be_fee_buffer_r": "0.08",
                "trail_mode": "minor_swing",
                "trail_buffer_atr": "0.15",
                "trail_atr_mult": "2.40",
                "time_stop_bars": 72,
                "time_stop_min_mfe_r": "0.50",
                "enable_strong_reversal_exit": False,
                "enable_ai_flip_exit": False,
                "enable_weak_ft_tighten": False,
            },
            "pa_v2.1:ETHUSDT": {
                "enable_h2_l2_ema": True,
                "enable_h1_l1_tight": False,
                "enable_first_ema_gap": False,
                "enable_breakout_pullback": False,
                "enable_failed_breakout": True,
                "enable_tr_fade": False,
                "enable_wedge_reversal": True,
                "enable_double_top_bottom": True,
                "enable_mtr": True,
                "signal_bar_clv_min": "0.55",
                "sl_buffer_atr": "0.30",
                "scalp_target_r": "1.20",
                "swing_target_r": "2.60",
                "partial_close_pct": "0.50",
                "be_trigger_r": "1.80",
                "trail_buffer_atr": "0.15",
                "time_stop_bars": 20,
                "enable_strong_reversal_exit": False,
                "enable_weak_ft_tighten": False,
            },
        }
    )

    # Unified strategy-centric configuration blocks (Risk : Strategy : Symbol = 1 : 1 : N)
    strategies: dict[str, StrategyEntryConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sync_from_strategies_blocks(self) -> "StrategyProfileConfig":
        """Project nested `strategies.<id>` blocks onto legacy flat maps for seamless compatibility."""
        for sid, entry in self.strategies.items():
            if entry.params:
                existing = self.global_defaults.get(sid, {})
                self.global_defaults[sid] = _deep_merge(existing, entry.params)
            if entry.profiles:
                existing_profiles = dict(self.strategy_profiles.get(sid, {}))
                for lvl, prof in entry.profiles.items():
                    existing_profiles[lvl] = _deep_merge(existing_profiles.get(lvl, {}), prof)
                self.strategy_profiles[sid] = existing_profiles
            for sym, sym_cfg in entry.symbols.items():
                scoped_key = f"{sid}:{sym}"
                if sym_cfg.exec_tf is not None:
                    self.strategy_exec_tfs[scoped_key] = sym_cfg.exec_tf
                if sym_cfg.params:
                    self.active_snapshots[scoped_key] = dict(sym_cfg.params)
        return self

    def resolve_risk_overrides(
        self,
        strategy_id: str | None = None,
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """Collect per-strategy (1:1) and optional per-symbol (1:N) risk overrides."""
        if not strategy_id:
            return {}
        entry = self.strategies.get(strategy_id)
        if entry is None:
            return {}
        overrides = dict(entry.risk)
        if symbol and symbol in entry.symbols and entry.symbols[symbol].risk:
            overrides = _deep_merge(overrides, entry.symbols[symbol].risk)
        return overrides

    def resolve_exec_tf(
        self,
        strategy_id: str,
        symbol: str,
        explicit_tf: Timeframe | None = None,
    ) -> Timeframe:
        """Resolve per-strategy/per-symbol execution timeframe without cross-strategy leakage."""
        if explicit_tf is not None:
            return explicit_tf
        scoped_key = f"{strategy_id}:{symbol}"
        if scoped_key in self.strategy_exec_tfs:
            return self.strategy_exec_tfs[scoped_key]
        sym_override = self.symbol_overrides.get(symbol)
        if sym_override is not None and sym_override.exec_tf is not None:
            return sym_override.exec_tf
        return self.exec_tf

    def resolve_params(
        self,
        strategy_id: str,
        symbol: str,
        asset_class: AssetClass = AssetClass.CRYPTO_PERP,
        active_snapshot: dict[str, Any] | None = None,
        strategy_level: str | None = None,
    ) -> dict[str, Any]:
        """Resolve effective parameters via Base(1xN) -> Global -> AssetClass -> Symbol -> Level/Snapshot merge."""
        # Layer -1: Cross-strategy shared base_params (1 x N)
        resolved: dict[str, Any] = dict(self.base_params)

        # Layer 0: Strategy-specific global defaults
        strat_defaults = self.global_defaults.get(strategy_id, {})
        if strat_defaults:
            resolved = _deep_merge(resolved, strat_defaults)

        # Layer 1: AssetClassProfile
        ac_profile = self.asset_class_profiles.get(asset_class.value)
        if ac_profile is not None and ac_profile.params:
            resolved = _deep_merge(resolved, ac_profile.params)

        # Layer 2: SymbolOverride
        sym_override = self.symbol_overrides.get(symbol)
        if sym_override is not None and sym_override.params:
            resolved = _deep_merge(resolved, sym_override.params)

        # Layer 3: Explicit strategy_level profile overrides active_snapshots when chosen
        if strategy_level and strategy_level.strip() and strategy_level.strip().lower() != "default":
            lvl = strategy_level.strip().lower()
            profiles_for_strat = self.strategy_profiles.get(strategy_id) or (
                default_pa_v2_1_profiles() if strategy_id == "pa_v2.1" else {}
            )
            if lvl not in profiles_for_strat:
                if strategy_id == "pa_v2.1" and lvl in default_pa_v2_1_profiles():
                    profile_dict = default_pa_v2_1_profiles()[lvl]
                else:
                    allowed = ", ".join(PA_V21_PROFILE_ORDER)
                    raise ValueError(
                        f"Unsupported strategy_level '{strategy_level}' for '{strategy_id}'. Allowed: {allowed}"
                    )
            else:
                profile_dict = profiles_for_strat[lvl]
            resolved = _deep_merge(resolved, profile_dict)
        else:
            # Default Layer 3: ActiveParamSnapshot (configured or passed directly)
            snap_key = f"{strategy_id}:{symbol}"
            configured_snap = self.active_snapshots.get(snap_key) or self.active_snapshots.get(symbol)
            if configured_snap:
                resolved = _deep_merge(resolved, configured_snap)

        if active_snapshot:
            resolved = _deep_merge(resolved, active_snapshot)

        return resolved

    def all_strategy_profiles(self, strategy_id: str = "pa_v2.1") -> dict[str, dict[str, Any]]:
        """Return ordered Conservative / Moderate / Aggressive strategy parameter profiles with full PaV21 fields."""
        base_layer = _deep_merge(self.base_params, self.global_defaults.get(strategy_id, {}))
        if strategy_id != "pa_v2.1":
            return {
                k: _deep_merge(base_layer, v)
                for k, v in self.strategy_profiles.get(strategy_id, {}).items()
            }
        defaults = default_pa_v2_1_profiles()
        configured = self.strategy_profiles.get(strategy_id, {})
        ordered: dict[str, dict[str, Any]] = {}
        for key in PA_V21_PROFILE_ORDER:
            raw = configured.get(key, defaults[key])
            merged = _deep_merge(base_layer, raw)
            ordered[key] = PaV21Config.from_dict(merged).to_dict()
        return ordered


class SymbolConfig(BaseModel):
    symbol: str
    tick_size: Decimal
    step_size: Decimal
    min_notional: Decimal = Decimal("5")
    correlation_group: str = "CRYPTO_MAJOR"
    asset_class: AssetClass = AssetClass.CRYPTO_PERP
    session_calendar: SessionCalendar = SessionCalendar.CRYPTO_24X7
    maker_fee_rate: Decimal = Decimal("0.0002")
    taker_fee_rate: Decimal = Decimal("0.0005")
    slippage_bps: Decimal = Decimal("2")
    funding_rate_8h: Decimal = Decimal("0")
    overnight_gap_policy: str = "NONE"

    def to_instrument(self) -> InstrumentSpec:
        return InstrumentSpec(
            symbol=self.symbol,
            tick_size=self.tick_size,
            step_size=self.step_size,
            min_notional=self.min_notional,
            correlation_group=self.correlation_group,
            asset_class=self.asset_class,
            session_calendar=self.session_calendar,
            fee_profile=FeeProfile(
                maker_fee_rate=self.maker_fee_rate,
                taker_fee_rate=self.taker_fee_rate,
                slippage_bps=self.slippage_bps,
                funding_rate_8h=self.funding_rate_8h,
            ),
            overnight_gap_policy=self.overnight_gap_policy,
        )


class BinanceConfig(BaseModel):
    api_key: str = ""
    api_secret: str = ""
    use_demo: bool = True
    mainnet_fapi_url: str = "https://fapi.binance.com"
    demo_fapi_url: str = "https://demo-fapi.binance.com"
    # USDS-M Futures kline streams require the split `/market/stream` route (legacy `/stream` stays silent)
    mainnet_ws_url: str = "wss://fstream.binance.com/market/stream"
    ws_heartbeat_timeout_s: float = 90.0


class GateConfig(BaseModel):
    """Gate.io API v4 configuration for Event Contracts / CrossEx Prediction (Testnet by default)."""

    api_key: str = ""
    api_secret: str = ""
    use_testnet: bool = True
    testnet_base_url: str = "https://api-testnet.gateapi.io"
    mainnet_base_url: str = "https://api.gateio.ws"

    @property
    def effective_base_url(self) -> str:
        return self.testnet_base_url if self.use_testnet else self.mainnet_base_url


class EventNotifierFilterConfig(BaseModel):
    """Per-horizon and per-symbol notification filter scoped exclusively to Event Contracts (ec_v1)."""

    enabled: bool = True
    notify_on_signal: bool = True
    notify_on_settle: bool = True
    notify_on_error: bool = True
    # Empty list means "allow all" horizons / symbols
    horizons: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)

    @field_validator("horizons")
    @classmethod
    def _clean_horizons(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip().lower() for item in v if item.strip()))

    @field_validator("symbols")
    @classmethod
    def _clean_symbols(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip().upper() for item in v if item.strip()))

    def allows_event(self, horizon_tag: str, symbol: str) -> bool:
        """Return True when the given event-contract horizon and symbol pass configured filters."""
        if not self.enabled:
            return False
        if self.horizons and horizon_tag.strip().lower() not in self.horizons:
            return False
        if self.symbols and symbol.strip().upper() not in self.symbols:
            return False
        return True


class NotifierConfig(BaseModel):
    feishu_webhook_url: str = ""
    feishu_secret: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    event_contract: EventNotifierFilterConfig = Field(default_factory=EventNotifierFilterConfig)


class ReconciliationConfig(BaseModel):
    emergency_sl_pct: Decimal = Decimal("0.015")
    auto_place_emergency_sl: bool = True
    auto_restore_missing_sl: bool = True


class AppConfig(BaseSettings):
    """Top-level configuration loaded from YAML and QE_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="QE_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    risk_presets: dict[str, RiskConfig] = Field(default_factory=default_risk_presets)
    strategy: StrategyProfileConfig = Field(default_factory=StrategyProfileConfig)
    binance: BinanceConfig = Field(default_factory=BinanceConfig)
    gate: GateConfig = Field(default_factory=GateConfig)
    notifier: NotifierConfig = Field(default_factory=NotifierConfig)
    reconciliation: ReconciliationConfig = Field(default_factory=ReconciliationConfig)
    symbols: list[SymbolConfig] = Field(
        default_factory=lambda: [
            SymbolConfig(
                symbol="BTCUSDT",
                tick_size=Decimal("0.1"),
                step_size=Decimal("0.001"),
                min_notional=Decimal("5"),
                correlation_group="CRYPTO_MAJOR",
            ),
            SymbolConfig(
                symbol="ETHUSDT",
                tick_size=Decimal("0.01"),
                step_size=Decimal("0.001"),
                min_notional=Decimal("5"),
                correlation_group="CRYPTO_MAJOR",
            ),
        ]
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Priority: explicit init > OS env > .env > YAML defaults > file secrets."""
        yaml_data = _YAML_OVERRIDES.get()
        if yaml_data:
            return (
                init_settings,
                env_settings,
                dotenv_settings,
                _DictSettingsSource(settings_cls, yaml_data),
                file_secret_settings,
            )
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)

    @classmethod
    def from_yaml(cls, path: Path | str) -> "AppConfig":
        """Load YAML defaults while allowing QE_* env vars and .env to override them."""
        raw: dict[str, Any] = {}
        yaml_path = Path(path)
        if yaml_path.exists():
            loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        token = _YAML_OVERRIDES.set(raw)
        try:
            return cls()
        finally:
            _YAML_OVERRIDES.reset(token)

    def instrument_map(self) -> dict[str, InstrumentSpec]:
        return {item.symbol: item.to_instrument() for item in self.symbols}

    def resolve_risk_config(
        self,
        risk_level: str | None = None,
        *,
        strategy_id: str | None = None,
        symbol: str | None = None,
    ) -> RiskConfig:
        """Resolve RiskConfig with optional 1:1 strategy and 1:N symbol overrides.

        Priority:
          - Explicit risk_level preset (conservative | moderate | aggressive) -> symbol risk override (if any)
          - Default (None / 'default'): global self.risk -> strategy.strategies[strategy_id].risk -> symbol risk
        """
        if risk_level is not None and risk_level.strip() and risk_level.strip().lower() != "default":
            key = risk_level.strip().lower()
            defaults = default_risk_presets()
            if key in self.risk_presets:
                base = self.risk_presets[key]
            elif key in defaults:
                base = defaults[key]
            else:
                allowed = ", ".join(RISK_LEVEL_ORDER)
                raise ValueError(f"Unsupported risk_level '{risk_level}'. Allowed: {allowed}")
            # Explicit preset can still be fine-tuned by per-symbol risk overrides if configured
            if strategy_id and symbol:
                entry = self.strategy.strategies.get(strategy_id)
                if entry is not None and symbol in entry.symbols and entry.symbols[symbol].risk:
                    merged = _deep_merge(base.model_dump(), entry.symbols[symbol].risk)
                    return RiskConfig.model_validate(merged)
            return base

        overrides = self.strategy.resolve_risk_overrides(strategy_id, symbol)
        if not overrides:
            return self.risk
        merged = _deep_merge(self.risk.model_dump(), overrides)
        return RiskConfig.model_validate(merged)

    def all_risk_presets(self) -> dict[str, RiskConfig]:
        """Return ordered Conservative / Moderate / Aggressive presets (YAML overrides merged onto defaults)."""
        defaults = default_risk_presets()
        merged: dict[str, RiskConfig] = {}
        for key in RISK_LEVEL_ORDER:
            merged[key] = self.risk_presets.get(key, defaults[key])
        for key, val in self.risk_presets.items():
            if key not in merged:
                merged[key] = val
        return merged
