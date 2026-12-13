"""Base dataclasses and protocol for pluggable PA_V2 L2 setup detectors."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from quant_engine.domain.enums import MarketCycle, SetupType, Side, StructureState, Timeframe
from quant_engine.domain.models import Bar, PriceZone
from quant_engine.strategy.pa_v2.structure import StructureTracker
from quant_engine.strategy.pa_v2.zones import EnhancedKeyZoneRegistry

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class SetupContext:
    """Read-only snapshot of ExecTF-primary L1 context plus selective HTF auxiliary context."""

    symbol: str
    exec_tf: Timeframe
    ctx_tf: Timeframe
    cycle: MarketCycle
    structure_state: StructureState
    trend_bias: Side | None
    structure: StructureTracker
    registry: EnhancedKeyZoneRegistry
    ctx_bars: list[Bar]
    exec_bars: list[Bar]
    ema_ctx: Decimal | None
    atr_ctx: Decimal | None
    ema_exec: Decimal | None
    atr_exec: Decimal | None
    # Selective HTF auxiliary context (Magnets, Range Edge Guard, MTR Resonance, Soft Alignment)
    ctx_structure: StructureTracker | None = None
    ctx_structure_state: StructureState = StructureState.RANGE_BOUND
    ctx_trend_bias: Side | None = None
    htf_range_high: Decimal | None = None
    htf_range_low: Decimal | None = None

    def is_htf_aligned(self, side: Side) -> bool:
        """True when ContextTF structure bias agrees with the ExecTF trade direction."""
        return self.ctx_trend_bias is side

    def is_htf_range_extreme(
        self, side: Side, price: Decimal, edge_pct: Decimal = Decimal("0.25")
    ) -> bool:
        """True when ContextTF is RANGE_BOUND and price sits in the extreme chasing zone.

        Al Brooks 80% rule: avoid buying in the top 25% or selling in the bottom 25% of an HTF range.
        """
        if self.ctx_structure_state is not StructureState.RANGE_BOUND:
            return False
        if self.htf_range_high is None or self.htf_range_low is None:
            return False
        span = self.htf_range_high - self.htf_range_low
        if span <= ZERO:
            return False
        margin = span * edge_pct
        if side is Side.LONG:
            return price >= (self.htf_range_high - margin)
        return price <= (self.htf_range_low + margin)


@dataclass(frozen=True, slots=True)
class SetupCandidate:
    """Raw setup candidate emitted by an L2 detector before L3 scoring and L4 plan building."""

    setup_type: SetupType
    side: Side
    signal_bar: Bar
    structural_sl_anchor: Decimal
    target_hint: Decimal | None
    rationale_code: str
    rationale_summary: str
    tags: tuple[str, ...] = ()
    evidence: dict[str, str] = field(default_factory=dict)
    preferred_fixed_tp: bool = False
    confluence_zone: PriceZone | None = None
    score_bonus: Decimal = ZERO


class SetupDetector(Protocol):
    setup_type: SetupType

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None: ...
