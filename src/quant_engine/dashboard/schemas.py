"""Strongly-typed Pydantic request/response schemas for Quant Engine Studio workbench APIs."""

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from quant_engine.domain.enums import Timeframe

ExecTimeframeLiteral = Literal["5m", "15m", "30m", "1h", "4h", "1d"]
CtxTimeframeLiteral = Literal["1h", "4h", "1d"]
StrategyIdLiteral = Literal["pa_v1_mvp", "pa_v2", "pa_v2.1"]
SINGLE_TF_STRATEGIES = frozenset({"pa_v2.1"})
SliceModeLiteral = Literal["RECENT_ADAPTIVE", "REGIME_BALANCED", "CUSTOM_SLICE"]
JobTypeLiteral = Literal[
    "backtest",
    "evolution",
    "data_sync",
    "smoke_test",
    "event_backtest",
    "event_evolution",
    "event_data_sync",
    "event_connectivity",
]
JobStatusLiteral = Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
ParamVersionStatusLiteral = Literal["SHADOW", "ACTIVE", "ARCHIVED"]
RiskLevelLiteral = Literal["conservative", "moderate", "aggressive"]
EventHorizonModeLiteral = Literal["dual_5m_15m", "5m", "15m"]
EventTrackLiteral = Literal["SPOT_INDEX", "TWAP_60S"]
EventExecutionModeLiteral = Literal[
    "anchor_5050_hold",
    "dynamic_edge_hold",
    "intra_window_swing",
    "hybrid_ensemble",
]
EventSizingModeLiteral = Literal["fixed_pct", "fractional_kelly", "controlled_ladder"]


VALID_EXEC_TIMEFRAMES = frozenset({"5m", "15m", "30m", "1h", "4h", "1d"})


def _normalize_exec_tf_spec(v: str | None) -> str | None:
    """Validate and deduplicate single or comma-separated exec_tf string (e.g. '5m,15m')."""
    if v is None:
        return None
    cleaned = v.strip()
    if not cleaned:
        return None
    parts: list[str] = []
    for raw in cleaned.split(","):
        tok = raw.strip()
        if not tok:
            continue
        if tok not in VALID_EXEC_TIMEFRAMES:
            allowed = ", ".join(sorted(VALID_EXEC_TIMEFRAMES))
            raise ValueError(f"Unsupported exec_tf '{tok}'. Allowed: {allowed}")
        if tok not in parts:
            parts.append(tok)
    if not parts:
        return None
    return ",".join(parts)


class BacktestJobRequest(BaseModel):
    """Validated parameters for submitting a backtest or A/B comparison job."""

    symbols: list[str] = Field(
        default_factory=lambda: ["BTCUSDT", "ETHUSDT", "XAUUSDT", "XAGUSDT"], min_length=1, max_length=20
    )
    mode: Literal["single", "compare"] = "single"
    strategy: StrategyIdLiteral = "pa_v2.1"
    compare_strategies: list[StrategyIdLiteral] = Field(
        default_factory=lambda: ["pa_v1_mvp", "pa_v2"], min_length=2, max_length=4
    )
    exec_tf: str | None = "15m"
    ctx_tf: CtxTimeframeLiteral | None = "1h"
    data_mode: Literal["cache", "update", "refresh"] = "cache"
    days: int | None = Field(default=None, ge=1, le=3650)
    save_db: bool = True
    initial_equity: float = Field(default=10000.0, gt=0, le=10_000_000.0)
    risk_level: RiskLevelLiteral | None = None
    strategy_level: RiskLevelLiteral | None = None
    skip_preflight: bool = False

    @field_validator("symbols")
    @classmethod
    def _clean_symbols(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(s.strip().upper() for s in v if s.strip()))
        if not cleaned:
            raise ValueError("At least one symbol is required")
        return cleaned

    @field_validator("exec_tf")
    @classmethod
    def _clean_exec_tf(cls, v: str | None) -> str | None:
        return _normalize_exec_tf_spec(v)

    @model_validator(mode="after")
    def _normalize_single_tf(self) -> "BacktestJobRequest":
        if self.mode == "single" and self.strategy in SINGLE_TF_STRATEGIES:
            self.ctx_tf = None
        elif self.mode == "compare" and all(s in SINGLE_TF_STRATEGIES for s in self.compare_strategies):
            self.ctx_tf = None
        if self.mode == "single" and self.strategy != "pa_v2.1":
            self.strategy_level = None
        elif self.mode == "compare" and "pa_v2.1" not in self.compare_strategies:
            self.strategy_level = None
        if self.data_mode == "refresh" and self.days is None:
            self.days = 90
        return self


class EvolutionJobRequest(BaseModel):
    """Validated parameters for submitting an automated evolution pipeline job."""

    symbols: list[str] = Field(default_factory=lambda: ["BTCUSDT"], min_length=1, max_length=10)
    strategy: StrategyIdLiteral = "pa_v2"
    slice_mode: SliceModeLiteral = "RECENT_ADAPTIVE"
    days: int = Field(default=90, ge=7, le=365)
    tf_pairs: list[str] = Field(
        default_factory=lambda: ["5m+1h", "15m+1h", "15m+4h"], min_length=1, max_length=10
    )
    n_trials: int = Field(default=20, ge=1, le=200)
    n_folds: int = Field(default=3, ge=1, le=10)
    top_k: int = Field(default=2, ge=1, le=10)
    workers: int = Field(default=1, ge=1, le=16)
    min_oos_trades: int = Field(default=25, ge=1, le=500)
    save_db: bool = True

    @field_validator("symbols")
    @classmethod
    def _clean_symbols(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(s.strip().upper() for s in v if s.strip()))
        if not cleaned:
            raise ValueError("At least one symbol is required")
        return cleaned

    @field_validator("tf_pairs")
    @classmethod
    def _validate_tf_pairs(cls, v: list[str]) -> list[str]:
        valid: list[str] = []
        for item in v:
            cleaned = item.strip()
            if "+" in cleaned:
                parts = cleaned.split("+")
                if len(parts) != 2:
                    raise ValueError(f"Invalid timeframe pair '{item}', expected '<exec>+<ctx>' or '<exec>'")
                exec_tf = Timeframe(parts[0].strip())
                ctx_tf = Timeframe(parts[1].strip())
                if ctx_tf.interval_ms < exec_tf.interval_ms:
                    raise ValueError(f"Context timeframe must be >= exec timeframe in '{item}'")
                label = f"{exec_tf.value}+{ctx_tf.value}"
            else:
                exec_tf = Timeframe(cleaned)
                label = exec_tf.value
            if label not in valid:
                valid.append(label)
        if not valid:
            raise ValueError("At least one timeframe is required")
        return valid

    @model_validator(mode="after")
    def _normalize_single_tf_pairs(self) -> "EvolutionJobRequest":
        if self.strategy in SINGLE_TF_STRATEGIES:
            normalized: list[str] = []
            for item in self.tf_pairs:
                exec_only = item.split("+")[0].strip()
                if exec_only not in normalized:
                    normalized.append(exec_only)
            self.tf_pairs = normalized
        return self


class DataSyncRequest(BaseModel):
    """Validated parameters for local Parquet historical kline synchronization."""

    symbols: list[str] = Field(default_factory=lambda: ["BTCUSDT", "ETHUSDT"], min_length=1, max_length=20)
    mode: Literal["update", "refresh"] = "update"
    days: int = Field(default=90, ge=1, le=365)

    @field_validator("symbols")
    @classmethod
    def _clean_symbols(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(s.strip().upper() for s in v if s.strip()))
        if not cleaned:
            raise ValueError("At least one symbol is required")
        return cleaned


class SmokeTestRequest(BaseModel):
    """Validated parameters for 5-step Binance Futures Demo API smoke test."""

    symbol: str = "BTCUSDT"

    @field_validator("symbol")
    @classmethod
    def _clean_symbol(cls, v: str) -> str:
        s = v.strip().upper()
        if not s:
            raise ValueError("Symbol cannot be empty")
        return s


class LiveDaemonStartRequest(BaseModel):
    """Validated parameters for starting the managed live/demo engine subprocess."""

    dry_run: bool = True
    warmup_bars: int = Field(default=3000, ge=0, le=50000)
    strategy: StrategyIdLiteral = "pa_v2.1"
    exec_tf: str | None = None
    ctx_tf: CtxTimeframeLiteral | None = "1h"
    risk_level: RiskLevelLiteral | None = None
    strategy_level: RiskLevelLiteral | None = None
    skip_preflight: bool = False

    @field_validator("exec_tf")
    @classmethod
    def _clean_exec_tf(cls, v: str | None) -> str | None:
        return _normalize_exec_tf_spec(v)

    @model_validator(mode="after")
    def _normalize_single_tf(self) -> "LiveDaemonStartRequest":
        if self.strategy in SINGLE_TF_STRATEGIES:
            self.ctx_tf = None
        if self.strategy != "pa_v2.1":
            self.strategy_level = None
            if not self.exec_tf:
                self.exec_tf = "5m" if self.strategy == "pa_v1_mvp" else "15m"
        return self


class EventBacktestJobRequest(BaseModel):
    """Validated parameters for submitting an ec_v1 single/dual-horizon backtest job."""

    horizon_mode: EventHorizonModeLiteral = "dual_5m_15m"
    symbols: list[str] = Field(
        default_factory=lambda: ["ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"],
        min_length=1,
        max_length=12,
    )
    settlement_track: EventTrackLiteral = "SPOT_INDEX"
    execution_mode: EventExecutionModeLiteral = "anchor_5050_hold"
    sizing_mode: EventSizingModeLiteral = "fixed_pct"
    use_maker_entry: bool = False
    taker_half_spread: float = Field(default=0.01, ge=0.0, le=0.05)
    days: int = Field(default=30, ge=3, le=365)
    initial_equity: float = Field(default=1000.0, gt=0, le=10_000_000.0)
    min_prob_5m: float = Field(default=0.585, ge=0.50, le=0.85)
    min_prob_15m: float = Field(default=0.605, ge=0.50, le=0.85)
    min_ev: float = Field(default=0.01, ge=0.0, le=0.30)
    stake_pct_5m: float = Field(default=0.008, ge=0.002, le=0.10)
    stake_pct_15m: float = Field(default=0.022, ge=0.002, le=0.10)
    max_concurrent_5m: int = Field(default=1, ge=1, le=6)
    max_concurrent_15m: int = Field(default=2, ge=1, le=6)
    chronological_cal_split: bool = True
    center_prior_bias: bool = True
    min_window_sigma_bps: float = Field(default=0.0, ge=0.0, le=100.0)
    daily_loss_limit_pct: float = Field(default=0.05, ge=0.01, le=0.25)
    dd_half_size_pct: float = Field(default=0.09, ge=0.02, le=0.40)
    use_champion_preset: bool = True
    save_db: bool = True

    @field_validator("symbols")
    @classmethod
    def _clean_symbols(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(s.strip().upper() for s in v if s.strip()))
        if not cleaned:
            raise ValueError("At least one symbol is required")
        return cleaned


class EventDataSyncRequest(BaseModel):
    """Validated parameters for syncing 1m spot+perp rich klines to EventParquetStore."""

    symbols: list[str] = Field(
        default_factory=lambda: ["ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"],
        min_length=1,
        max_length=12,
    )
    days: int = Field(default=150, ge=1, le=365)
    markets: list[Literal["spot", "perp"]] = Field(default_factory=lambda: ["spot", "perp"], min_length=1)
    concurrency: int = Field(default=4, ge=1, le=12)

    @field_validator("symbols")
    @classmethod
    def _clean_symbols(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(s.strip().upper() for s in v if s.strip()))
        if not cleaned:
            raise ValueError("At least one symbol is required")
        return cleaned


class EventEvolutionJobRequest(BaseModel):
    """Validated parameters for submitting an ec_v1 Purged WFO / Dual-Horizon evolution job."""

    mode: Literal["dual_horizon", "single_horizon"] = "dual_horizon"
    window_minutes: Literal[5, 15] = 5
    settlement_track: EventTrackLiteral = "SPOT_INDEX"
    trials: int = Field(default=60, ge=5, le=200)
    holdout_days: int = Field(default=30, ge=7, le=90)
    save_db: bool = True


class EventLiveDaemonStartRequest(BaseModel):
    """Validated parameters for starting the independent ec_v1 Shadow / Gate Testnet / Gate Mainnet subprocess."""

    mode: Literal["shadow", "testnet", "mainnet"] | None = None
    live: bool = False
    horizon_mode: EventHorizonModeLiteral | None = None
    window_minutes: Literal[5, 15] | None = None
    equity: float = Field(default=1000.0, gt=0, le=10_000_000.0)
    params_json: str | None = None
    skip_preflight: bool = False

    @model_validator(mode="after")
    def _normalize_mode(self) -> "EventLiveDaemonStartRequest":
        if self.mode is None:
            self.mode = "testnet" if self.live else "shadow"
        self.live = self.mode in ("testnet", "mainnet")
        if self.horizon_mode is None:
            self.horizon_mode = f"{self.window_minutes}m" if self.window_minutes in (5, 15) else "dual_5m_15m"
        return self


class ParamVersionStatusRequest(BaseModel):
    """Request body for promoting or archiving a strategy parameter version."""

    status: ParamVersionStatusLiteral
    notes: str | None = Field(default=None, max_length=500)


class JobSnapshot(BaseModel):
    """Serializable point-in-time snapshot of an asynchronous workbench job."""

    job_id: str
    job_type: JobTypeLiteral
    title: str
    status: JobStatusLiteral
    progress: int = Field(default=0, ge=0, le=100)
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    cli_command: str = ""
    logs: list[dict[str, Any]] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
