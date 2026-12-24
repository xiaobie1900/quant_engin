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


def resolve_adopted_stop_loss(
    entry_price: Decimal,
    side: Side,
    tick_size: Decimal,
    fallback_sl_pct: Decimal,
    existing_sl_price: Decimal | None = None,
    min_sl_dist: Decimal = Decimal("0"),
) -> tuple[Decimal, str]:
    """Compute a strictly protective stop-loss for an adopted exchange position.

    Returns (stop_loss_price, source_label). Reuses an existing exchange SL when
    it sits on the protective side of entry_price; otherwise falls back to
    max(entry_price * fallback_sl_pct, min_sl_dist).
    """
    from quant_engine.domain.models import round_price_tick

    zero = Decimal("0")
    if existing_sl_price is not None and existing_sl_price > zero:
        is_protective = (
            (side is Side.LONG and existing_sl_price < entry_price)
            or (side is Side.SHORT and existing_sl_price > entry_price)
        )
        if is_protective:
            rounded = round_price_tick(existing_sl_price, tick_size)
            if (side is Side.LONG and rounded < entry_price) or (side is Side.SHORT and rounded > entry_price):
                return rounded, "REUSED_EXCHANGE_SL"

    fallback_dist = entry_price * fallback_sl_pct
    if min_sl_dist > fallback_dist:
        sl_dist = min_sl_dist
        source = "STRATEGY_MIN_ATR_SL"
    else:
        sl_dist = fallback_dist
        source = "FALLBACK_PCT_SL"

    raw_sl = (entry_price - sl_dist) if side is Side.LONG else (entry_price + sl_dist)
    sl_price = round_price_tick(raw_sl, tick_size)
    if side is Side.LONG and sl_price >= entry_price:
        sl_price = round_price_tick(entry_price - tick_size, tick_size)
    elif side is Side.SHORT and sl_price <= entry_price:
        sl_price = round_price_tick(entry_price + tick_size, tick_size)
    return sl_price, source
