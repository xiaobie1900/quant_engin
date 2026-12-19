"""Pure domain models for Gate-style binary cryptocurrency Event Contracts.

Strict domain boundary: zero external IO, no system clock calls, Decimal fixed-point
precision for all prices, quantities, fees, and PnL calculations.
"""

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any

ZERO = Decimal("0")
ONE = Decimal("1")
CENT = Decimal("0.01")


class EventOutcome(StrEnum):
    """Binary outcome side for a directional event contract."""

    UP = "UP"
    DOWN = "DOWN"

    @property
    def opposite(self) -> "EventOutcome":
        return EventOutcome.DOWN if self is EventOutcome.UP else EventOutcome.UP


class EventSettlementTrack(StrEnum):
    """Gate Event Contract settlement benchmark track."""

    # Chainlink 60s TWAP: End TWAP >= Start TWAP settles UP
    TWAP_60S = "TWAP_60S"
    # Chainlink Top-of-Book Spot midpoint: End > Start UP, End < Start DOWN, exact tie 50-50
    SPOT_INDEX = "SPOT_INDEX"


class EventExecutionMode(StrEnum):
    """Hot-swappable redundant execution & exit policies for 15m event contracts."""

    # Mode A: Anchor near 50:50 (~$0.50), enter on high-conviction P_win, hold to expiry
    ANCHOR_5050_HOLD = "anchor_5050_hold"
    # Mode B: Dynamic net-EV entry across [0.25, 0.75] odds, hold to expiry
    DYNAMIC_EDGE_HOLD = "dynamic_edge_hold"
    # Mode C: Intra-window mispricing swing with early Maker TP / structural SL
    INTRA_WINDOW_SWING = "intra_window_swing"
    # Mode D: 50:50 primary + intra-window pullback/discount sniper + catastrophe early exit
    HYBRID_ENSEMBLE = "hybrid_ensemble"


class EventSizingMode(StrEnum):
    """Position sizing mode for EventRiskGate."""

    FIXED_PCT = "fixed_pct"
    FRACTIONAL_KELLY = "fractional_kelly"
    CONTROLLED_LADDER = "controlled_ladder"


class EventCloseReason(StrEnum):
    """Settlement or early exit reason for an event contract position."""

    EXPIRY_WIN = "EXPIRY_WIN"
    EXPIRY_LOSS = "EXPIRY_LOSS"
    EXPIRY_TIE_HALF = "EXPIRY_TIE_HALF"
    EARLY_TP = "EARLY_TP"
    EARLY_SL = "EARLY_SL"
    EARLY_THESIS_EXIT = "EARLY_THESIS_EXIT"


@dataclass(frozen=True, slots=True)
class RichBar:
    """1m OHLCV bar enriched with exchange-recorded aggressive taker flow & trade count."""

    symbol: str
    market: str  # "spot" | "perp"
    ts_open: int
    ts_close: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal
    trade_count: int
    taker_buy_base_vol: Decimal
    taker_buy_quote_vol: Decimal
    is_closed: bool = True

    @property
    def ts_event(self) -> int:
        return self.ts_close

    @property
    def taker_sell_base_vol(self) -> Decimal:
        rem = self.volume - self.taker_buy_base_vol
        return rem if rem > ZERO else ZERO

    @property
    def net_taker_delta(self) -> Decimal:
        """Signed aggressive orderflow delta: buy_vol - sell_vol = 2*buy_vol - total_vol."""
        return self.taker_buy_base_vol * Decimal("2") - self.volume


@dataclass(frozen=True, slots=True)
class GateEventFeeModel:
    """Exact Gate.io Event Contract fee model verified on live Gate trade-events.

    - Maker limit order fee: 0%
    - Settlement payout fee: 0% (winning shares redeem at full 1.00 USDT)
    - Taker order fee: qty * taker_fee_coeff * p * (1 - p), rounded to 0.01 USDT
      where taker_fee_coeff = 0.07 (at p=0.50 -> 0.0175 USDT/share = 3.5% of stake).
    """

    maker_fee_rate: Decimal = ZERO
    taker_fee_coeff: Decimal = Decimal("0.07")
    settlement_fee_rate: Decimal = ZERO
    tick_size: Decimal = CENT

    def round_price(self, price: Decimal) -> Decimal:
        clamped = min(max(price, Decimal("0.01")), Decimal("0.99"))
        return clamped.quantize(self.tick_size, rounding=ROUND_HALF_UP)

    def fee_per_share(self, share_price: Decimal, *, is_maker: bool) -> Decimal:
        """Exact per-share fee before order-level rounding."""
        if is_maker:
            return share_price * self.maker_fee_rate
        p = min(max(share_price, Decimal("0.01")), Decimal("0.99"))
        return self.taker_fee_coeff * p * (ONE - p)

    def order_fee(self, share_price: Decimal, shares: Decimal, *, is_maker: bool) -> Decimal:
        """Total fee in USDT for a fill of `shares` at `share_price`."""
        if shares <= ZERO:
            return ZERO
        raw = self.fee_per_share(share_price, is_maker=is_maker) * shares
        return raw.quantize(CENT, rounding=ROUND_HALF_UP)

    def effective_cost_per_share(self, share_price: Decimal, *, is_maker: bool) -> Decimal:
        """All-in entry cost per share (= break-even win probability if held to expiry)."""
        return share_price + self.fee_per_share(share_price, is_maker=is_maker)


@dataclass(frozen=True, slots=True)
class EventOrderBookQuote:
    """Top-of-book quote for Up and Down shares of an active 15m event contract."""

    window_start_ts: int
    window_end_ts: int
    ts_event: int
    up_bid: Decimal
    up_ask: Decimal
    down_bid: Decimal
    down_ask: Decimal
    mid_prob_up: Decimal
    is_synthetic: bool = True

    def ask_for(self, outcome: EventOutcome) -> Decimal:
        return self.up_ask if outcome is EventOutcome.UP else self.down_ask

    def bid_for(self, outcome: EventOutcome) -> Decimal:
        return self.up_bid if outcome is EventOutcome.UP else self.down_bid


@dataclass(frozen=True, slots=True)
class EventSignalPlan:
    """Actionable binary event contract signal emitted by an EventExecutionPolicy."""

    signal_id: str
    symbol: str
    window_start_ts: int
    window_end_ts: int
    ts_event: int
    minute_in_window: int
    outcome: EventOutcome
    execution_mode: EventExecutionMode
    settlement_track: EventSettlementTrack
    is_maker_entry: bool
    limit_price: Decimal
    model_prob_win: Decimal
    market_implied_prob: Decimal
    net_ev_per_share: Decimal
    confidence_agreement: Decimal
    early_tp_price: Decimal | None = None
    early_sl_price: Decimal | None = None
    regime_tag: str = "NEUTRAL"
    top_factors: dict[str, float] = field(default_factory=dict)
    rationale_summary: str = ""


@dataclass(frozen=True, slots=True)
class EventTradeRecord:
    """Settled or early-closed binary event contract trade record."""

    trade_id: str
    symbol: str
    window_start_ts: int
    window_end_ts: int
    entry_ts: int
    exit_ts: int
    minute_in_window: int
    outcome: EventOutcome
    execution_mode: EventExecutionMode
    settlement_track: EventSettlementTrack
    is_maker_entry: bool
    entry_price: Decimal
    exit_price: Decimal  # 1.00 win, 0.00 loss, 0.50 exact tie, or early exit price
    shares: Decimal
    stake_usdt: Decimal
    entry_fee_usdt: Decimal
    exit_fee_usdt: Decimal
    gross_pnl_usdt: Decimal
    net_pnl_usdt: Decimal
    roi_on_stake: Decimal
    model_prob_win: Decimal
    net_ev_predicted: Decimal
    ladder_step: int
    close_reason: EventCloseReason
    equity_after: Decimal
    regime_tag: str = "NEUTRAL"
    metadata: dict[str, Any] = field(default_factory=dict)
