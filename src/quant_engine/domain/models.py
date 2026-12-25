"""Pure domain models using Decimal fixed-point precision and UTC ms timestamps."""

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any

from quant_engine.domain.enums import (
    AssetClass,
    CloseReason,
    EnvMode,
    ExitMode,
    MarketRegime,
    OrderPurpose,
    OrderStatus,
    OrderType,
    PositionState,
    RiskDecision,
    SessionCalendar,
    Side,
    SignalSource,
    Timeframe,
    TrailMode,
    ZoneKind,
    ZoneRole,
)

ZERO = Decimal("0")


def round_to_step(value: Decimal, step: Decimal, rounding: str = ROUND_DOWN) -> Decimal:
    """Round a Decimal value to the nearest exchange tick_size or step_size."""
    if step <= ZERO:
        return value
    return (value / step).quantize(Decimal("1"), rounding=rounding) * step


def round_price_tick(price: Decimal, tick_size: Decimal) -> Decimal:
    """Round price to exchange tick_size using standard half-up rounding."""
    return round_to_step(price, tick_size, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class FeeProfile:
    """Per-instrument fee, slippage, and optional funding cost profile."""

    maker_fee_rate: Decimal = Decimal("0.0002")
    taker_fee_rate: Decimal = Decimal("0.0005")
    slippage_bps: Decimal = Decimal("2")
    funding_rate_8h: Decimal = ZERO
    commission_per_unit: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class DecisionRationale:
    """Structured explanation attached to signals, orders, and trade exits."""

    code: str
    summary: str
    tags: tuple[str, ...] = ()
    evidence: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "summary": self.summary,
            "tags": list(self.tags),
            "evidence": dict(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class PlanRationale:
    """Full decision rationale bundle for a TradePlan."""

    signal: DecisionRationale
    entry: DecisionRationale | None = None
    stop_loss: DecisionRationale | None = None
    take_profit: DecisionRationale | None = None
    signal_bar_score: Decimal = ZERO

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal": self.signal.to_dict(),
            "entry": self.entry.to_dict() if self.entry is not None else None,
            "stop_loss": self.stop_loss.to_dict() if self.stop_loss is not None else None,
            "take_profit": self.take_profit.to_dict() if self.take_profit is not None else None,
            "signal_bar_score": str(self.signal_bar_score),
        }


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """Exchange precision, asset class, session calendar, and risk grouping metadata."""

    symbol: str
    tick_size: Decimal
    step_size: Decimal
    min_notional: Decimal = Decimal("5")
    correlation_group: str = "DEFAULT"
    asset_class: AssetClass = AssetClass.CRYPTO_PERP
    session_calendar: SessionCalendar = SessionCalendar.CRYPTO_24X7
    fee_profile: FeeProfile | None = None
    overnight_gap_policy: str = "NONE"


@dataclass(frozen=True, slots=True)
class Bar:
    """Standardized OHLCV candlestick bar. All timestamps are UTC milliseconds."""

    symbol: str
    timeframe: Timeframe
    ts_open: int
    ts_close: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    is_closed: bool = True

    @property
    def ts_event(self) -> int:
        return self.ts_close

    @property
    def range(self) -> Decimal:
        return self.high - self.low

    @property
    def body(self) -> Decimal:
        return abs(self.close - self.open)

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open


@dataclass(slots=True)
class PriceZone:
    """HTF support/resistance price band with confluence and S/R flip tracking."""

    zone_id: str
    symbol: str
    low: Decimal
    high: Decimal
    kind: ZoneKind
    role: ZoneRole
    strength: Decimal
    created_ts: int
    touch_count: int = 0
    flipped: bool = False
    sources: list[str] = field(default_factory=list)

    @property
    def mid(self) -> Decimal:
        return (self.low + self.high) / Decimal("2")

    @property
    def freshness(self) -> Decimal:
        """Zone freshness decays with repeated touches (first/second tests are strongest)."""
        if self.touch_count <= 1:
            return Decimal("1.0")
        if self.touch_count == 2:
            return Decimal("0.85")
        if self.touch_count == 3:
            return Decimal("0.70")
        return Decimal("0.40")

    @property
    def effective_strength(self) -> Decimal:
        return self.strength * self.freshness

    def contains(self, price: Decimal) -> bool:
        return self.low <= price <= self.high

    def overlaps(self, other: "PriceZone") -> bool:
        return self.low <= other.high and other.low <= self.high


@dataclass(frozen=True, slots=True)
class EntrySpec:
    """Entry order specification supporting MARKET, STOP_MARKET, and LIMIT."""

    order_type: OrderType
    entry_price: Decimal
    ttl_bars: int = 3
    cancel_if_price_breaks: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ExitPolicySpec:
    """Composable exit policy for a TradePlan."""

    exit_mode: ExitMode
    take_profit_price: Decimal | None = None
    trail_trigger_r: Decimal = Decimal("1.5")
    partial_close_pct: Decimal = Decimal("0.5")
    move_to_breakeven_on_trigger: bool = True
    trail_lookback_bars: int = 3
    time_stop_bars: int | None = 24
    enable_premise_invalidation: bool = True
    # Phase 2 extensions (defaults preserve pa_v1_mvp behavior)
    be_trigger_r: Decimal = Decimal("1.2")
    be_fee_buffer_r: Decimal = Decimal("0.08")
    partial_tp_price: Decimal | None = None
    use_limit_partial_tp: bool = False
    trail_mode: TrailMode = TrailMode.BAR_EXTREME
    premise_invalid_bars: int = 2


@dataclass(frozen=True, slots=True)
class TradePlan:
    """Unified trade intent produced by Python PA scenarios or TV Webhook."""

    signal_id: str
    symbol: str
    side: Side
    scenario_tag: str
    source: SignalSource
    ts_event: int
    entry_spec: EntrySpec
    initial_stop_loss: Decimal
    exit_policy: ExitPolicySpec
    regime: MarketRegime
    snapshot_id: str = ""
    notes: str = ""
    strategy_id: str = "pa_v1_mvp"
    strategy_version: str = "1.0"
    timeframe_pair: str = "5m+1h"
    rationale: PlanRationale | None = None

    @property
    def stop_distance(self) -> Decimal:
        return abs(self.entry_spec.entry_price - self.initial_stop_loss)


@dataclass(frozen=True, slots=True)
class OrderSpec:
    """Concrete order request emitted by PositionManager to ExecutionAdapter."""

    client_order_id: str
    position_id: str
    symbol: str
    side: Side
    purpose: OrderPurpose
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    stop_price: Decimal | None = None
    reduce_only: bool = False
    ts_event: int = 0
    reason_code: str = ""
    reason_detail: str = ""


@dataclass(frozen=True, slots=True)
class FillEvent:
    """Order execution fill reported back by PaperExecutor or exchange adapter."""

    client_order_id: str
    exchange_order_id: str
    position_id: str
    symbol: str
    purpose: OrderPurpose
    side: Side
    order_type: OrderType
    fill_price: Decimal
    quantity: Decimal
    fee: Decimal
    fee_asset: str
    ts_event: int
    expected_price: Decimal | None = None
    status: OrderStatus = OrderStatus.FILLED

    @property
    def slippage_bps(self) -> Decimal:
        if self.expected_price is None or self.expected_price <= ZERO:
            return ZERO
        diff = abs(self.fill_price - self.expected_price)
        return (diff / self.expected_price) * Decimal("10000")


@dataclass(slots=True)
class PositionContext:
    """Per-position state machine context keyed by position_id (multi-position ready)."""

    position_id: str
    plan: TradePlan
    quantity: Decimal
    state: PositionState = PositionState.IDLE
    filled_qty: Decimal = ZERO
    avg_entry_price: Decimal = ZERO
    current_stop_loss: Decimal = ZERO
    active_entry_order_id: str | None = None
    active_sl_order_id: str | None = None
    active_tp_order_id: str | None = None
    bars_waited: int = 0
    bars_held: int = 0
    open_ts: int = 0
    total_fee: Decimal = ZERO
    realized_partial_pnl: Decimal = ZERO
    mfe_r: Decimal = ZERO
    mae_r: Decimal = ZERO
    trailing_activated: bool = False
    close_reason: CloseReason | None = None
    # Phase 2 extensions for structured rationale, server-side partial LIMIT TP, and swing trailing
    entry_rationale: PlanRationale | None = None
    exit_rationale: DecisionRationale | None = None
    partial_tp_order_id: str | None = None
    partial_tp_filled: bool = False
    breakeven_moved: bool = False
    confirmed_swing_low: Decimal | None = None
    confirmed_swing_high: Decimal | None = None
    consecutive_adverse_bars: int = 0


@dataclass(frozen=True, slots=True)
class RiskEvaluation:
    """Result of PortfolioRiskGate evaluation."""

    decision: RiskDecision
    approved_quantity: Decimal = ZERO
    reject_reason: str = ""
    estimated_rr: Decimal = ZERO
    risk_amount: Decimal = ZERO
    fee_to_risk_ratio: Decimal = ZERO
    details: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class AccountState:
    """Current account equity, drawdown watermark, and causal trade R history."""

    equity: Decimal
    daily_realized_pnl: Decimal = ZERO
    consecutive_losses: int = 0
    daily_halted: bool = False
    current_day_utc: str = ""
    peak_equity: Decimal = ZERO
    recent_r_history: list[Decimal] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.peak_equity <= ZERO and self.equity > ZERO:
            self.peak_equity = self.equity

    @property
    def current_drawdown_pct(self) -> Decimal:
        """Current peak-to-trough equity drawdown ratio in [0, 1]."""
        if self.peak_equity <= ZERO:
            return ZERO
        dd = (self.peak_equity - self.equity) / self.peak_equity
        return dd if dd > ZERO else ZERO

    def record_trade_result(
        self,
        net_pnl: Decimal,
        realized_r: Decimal,
        max_history: int = 100,
    ) -> None:
        """Update equity, daily PnL, peak watermark, streak, and causal R history on trade close."""
        self.equity += net_pnl
        if self.equity > self.peak_equity:
            self.peak_equity = self.equity
        self.daily_realized_pnl += net_pnl
        if net_pnl < ZERO:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        self.recent_r_history.append(realized_r)
        if len(self.recent_r_history) > max_history:
            del self.recent_r_history[:-max_history]


@dataclass(frozen=True, slots=True)
class ContextSnapshot:
    """HTF context snapshot persisted for replay and chart review."""

    snapshot_id: str
    symbol: str
    ts_event: int
    regime: MarketRegime
    htf_zones: list[dict[str, Any]]
    indicators: dict[str, str]


@dataclass(frozen=True, slots=True)
class SignalRecord:
    """Audit record for both approved and rejected signals."""

    signal_id: str
    ts_event: int
    symbol: str
    source: SignalSource
    scenario_tag: str
    plan_json: str
    risk_decision: RiskDecision
    reject_reason: str = ""
    strategy_id: str = "pa_v1_mvp"
    strategy_version: str = "1.0"
    timeframe_pair: str = "5m+1h"
    signal_rationale_json: str = "{}"


@dataclass(frozen=True, slots=True)
class TradeRecord:
    """Closed trade summary with net PnL, realized R, MFE_R, and MAE_R."""

    position_id: str
    symbol: str
    side: Side
    open_scenario: str
    open_ts: int
    close_ts: int
    close_reason: CloseReason
    gross_pnl: Decimal
    total_fee: Decimal
    net_pnl: Decimal
    realized_r: Decimal
    mfe_r: Decimal
    mae_r: Decimal
    strategy_id: str = "pa_v1_mvp"
    strategy_version: str = "1.0"
    timeframe_pair: str = "5m+1h"
    entry_rationale_json: str = "{}"
    exit_rationale_json: str = "{}"
    fee_r_cost: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Metadata describing an isolated backtest round or live/demo session."""

    run_id: str
    env_mode: EnvMode
    name: str
    symbol: str
    started_at: int
    finished_at: int | None = None
    params_json: str = "{}"
    summary_json: str = "{}"
    created_at: int | None = None


@dataclass(frozen=True, slots=True)
class ExperimentRecord:
    """Metadata and metrics for an automated evolution experiment."""

    experiment_id: str
    strategy_id: str
    symbol: str
    timeframe_pair: str
    slice_mode: str
    created_at: int
    params_json: str
    is_metrics_json: str = "{}"
    oos_metrics_json: str = "{}"
    gate_passed: bool = False
    gate_report_json: str = "{}"
    status: str = "CANDIDATE"


@dataclass(frozen=True, slots=True)
class ParamVersionRecord:
    """Versioned parameter snapshot produced by evolution or manual curation."""

    version_id: str
    strategy_id: str
    symbol: str
    timeframe_pair: str
    created_at: int
    params_json: str
    source_experiment_id: str = ""
    status: str = "SHADOW"  # CANDIDATE | SHADOW | ACTIVE | ARCHIVED
    notes: str = ""
