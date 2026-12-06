"""Base protocol for pluggable 5m PA scenario detectors."""

from abc import ABC, abstractmethod

from quant_engine.domain.models import Bar, InstrumentSpec, TradePlan
from quant_engine.strategy.htf_context import HTFContextEngine


class ScenarioPlugin(ABC):
    """Pure stateless/incremental PA scenario detector returning an optional TradePlan."""

    name: str

    @abstractmethod
    def evaluate(
        self,
        bar: Bar,
        ctx: HTFContextEngine,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> TradePlan | None:
        """Evaluate the closed 5m bar against HTF context."""
