"""Strategy-to-Risk and Strategy-to-OMS port contracts (pure domain, zero IO)."""

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from quant_engine.domain.enums import Side
from quant_engine.domain.models import Bar, InstrumentSpec, PositionContext
from quant_engine.strategy.htf_context import KeyZoneRegistry


@dataclass(frozen=True, slots=True)
class OpposingLevel:
    """Nearest opposing support/resistance band blocking a prospective trade."""

    low: Decimal
    high: Decimal
    source: str = ""


@runtime_checkable
class OpposingLevelProvider(Protocol):
    """Port queried by PortfolioRiskGate Stage 4 to measure available R:R space."""

    def nearest_opposing_level(self, side: Side, entry_price: Decimal) -> OpposingLevel | None:
        """Return the nearest opposing price band ahead of entry_price, or None if unobstructed."""
        ...


class KeyZoneOpposingAdapter:
    """Adapter bridging legacy HTF KeyZoneRegistry to OpposingLevelProvider without behavior change."""

    def __init__(self, registry: KeyZoneRegistry) -> None:
        self._registry = registry

    def nearest_opposing_level(self, side: Side, entry_price: Decimal) -> OpposingLevel | None:
        zone = self._registry.nearest_opposing_zone(side, entry_price)
        if zone is None:
            return None
        return OpposingLevel(low=zone.low, high=zone.high, source=zone.zone_id)


class AdvisorActionKind(StrEnum):
    """Supported position management actions emitted by a strategy-side PositionAdvisor."""

    TIGHTEN_STOP = "TIGHTEN_STOP"
    EXIT_NOW = "EXIT_NOW"
    MOVE_TO_BE = "MOVE_TO_BE"
    TRAIL_TO = "TRAIL_TO"


@dataclass(frozen=True, slots=True)
class PositionAdvice:
    """Structured position management directive returned by PositionAdvisor to OMS."""

    action: AdvisorActionKind
    target_price: Decimal | None = None
    reason_code: str = ""
    reason_detail: str = ""
    evidence: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class PositionAdvisor(Protocol):
    """Strategy-side hook queried by PositionManager on every closed execution bar."""

    def advise(
        self,
        ctx: PositionContext,
        bar: Bar,
        instrument: InstrumentSpec,
    ) -> PositionAdvice | None:
        """Inspect an open position and optionally return a stop/exit management directive."""
        ...
