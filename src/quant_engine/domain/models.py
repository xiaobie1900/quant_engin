"""Pure domain models using Decimal fixed-point precision and UTC ms timestamps."""

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any

from quant_engine.domain.enums import (
    CloseReason,
    EnvMode,
    ExitMode,
    MarketRegime,
    OrderPurpose,
    OrderStatus,
    OrderType,
    PositionState,
    RiskDecision,
    Side,
    SignalSource,
    Timeframe,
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
class InstrumentSpec:
    """Exchange precision and risk grouping metadata for a trading pair."""

    symbol: str
    tick_size: Decimal
    step_size: Decimal
    min_notional: Decimal = Decimal("5")
    correlation_group: str = "DEFAULT"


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


@dataclass(frozen=True, slots=True)
class RiskEvaluation:
    """Result of PortfolioRiskGate evaluation."""

    decision: RiskDecision
    approved_quantity: Decimal = ZERO
    reject_reason: str = ""
    estimated_rr: Decimal = ZERO
    risk_amount: Decimal = ZERO


@dataclass(slots=True)
class AccountState:
    """Current account equity and daily risk tracking state."""

    equity: Decimal
    daily_realized_pnl: Decimal = ZERO
    consecutive_losses: int = 0
    daily_halted: bool = False
    current_day_utc: str = ""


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
