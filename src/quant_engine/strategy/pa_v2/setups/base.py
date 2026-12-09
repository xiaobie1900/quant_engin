"""Base dataclasses and protocol for pluggable PA_V2 L2 setup detectors."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from quant_engine.domain.enums import MarketCycle, SetupType, Side, StructureState, Timeframe
from quant_engine.domain.models import Bar, PriceZone
from quant_engine.strategy.pa_v2.structure import StructureTracker
from quant_engine.strategy.pa_v2.zones import EnhancedKeyZoneRegistry


@dataclass(frozen=True, slots=True)
class SetupContext:
    """Read-only snapshot of L1 context passed to L2 setup detectors."""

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


class SetupDetector(Protocol):
    setup_type: SetupType

    def detect(self, bar: Bar, ctx: SetupContext) -> SetupCandidate | None: ...
