"""Strategy engine protocol and registry."""

from typing import Any, Callable, Protocol, runtime_checkable

from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import (
    Bar,
    ContextSnapshot,
    InstrumentSpec,
    TradePlan,
)
from quant_engine.strategy.htf_context import KeyZoneRegistry
from quant_engine.strategy.ports import (
    OpposingLevelProvider,
    PositionAdvisor,
)


@runtime_checkable
class StrategyEngineProtocol(Protocol):
    """Unified interface implemented by all registered strategy engines."""

    strategy_id: str
    strategy_version: str
    exec_tf: Timeframe
    ctx_tf: Timeframe | None

    @property
    def timeframe_label(self) -> str: ...

    @property
    def timeframe_pair(self) -> str: ...

    def required_timeframes(self) -> tuple[Timeframe, ...]: ...

    @property
    def opposing_level_provider(self) -> OpposingLevelProvider | None: ...

    @property
    def position_advisor(self) -> PositionAdvisor | None: ...

    @property
    def zone_registry(self) -> KeyZoneRegistry | None: ...

    @property
    def exec_bars(self) -> list[Bar]: ...

    def on_context_bar(self, bar: Bar) -> None:
        """Consume a closed higher-timeframe context bar."""
        ...

    def on_exec_bar(
        self,
        bar: Bar,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> list[TradePlan]:
        """Consume a closed execution-timeframe bar and emit 0..N TradePlans."""
        ...

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        """Build a context snapshot for persistence and dashboard replay."""
        ...


StrategyFactory = Callable[..., StrategyEngineProtocol]


class StrategyRegistry:
    """Central registry for strategy engines supporting coexistence and A/B comparison."""

    def __init__(self) -> None:
        self._factories: dict[str, StrategyFactory] = {}

    def register(self, strategy_id: str, factory: StrategyFactory) -> None:
        self._factories[strategy_id] = factory

    def has(self, strategy_id: str) -> bool:
        return strategy_id in self._factories

    def list_strategies(self) -> list[str]:
        return sorted(self._factories.keys())

    def create(
        self,
        strategy_id: str,
        *,
        symbol: str,
        exec_tf: Timeframe = Timeframe.M5,
        ctx_tf: Timeframe | None = Timeframe.H1,
        params: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> StrategyEngineProtocol:
        if strategy_id not in self._factories:
            available = ", ".join(self.list_strategies())
            raise KeyError(f"Unknown strategy '{strategy_id}'. Available: {available}")
        return self._factories[strategy_id](
            symbol=symbol,
            exec_tf=exec_tf,
            ctx_tf=ctx_tf,
            params=params,
            **kwargs,
        )


def _create_pa_v2_lazy(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M15,
    ctx_tf: Timeframe | None = Timeframe.H1,
    params: dict[str, Any] | None = None,
) -> StrategyEngineProtocol:
    from quant_engine.strategy.pa_v2.engine import PaV2Engine

    return PaV2Engine(symbol=symbol, exec_tf=exec_tf, ctx_tf=ctx_tf or Timeframe.H1, params=params)


def _create_pa_v2_1_lazy(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M15,
    ctx_tf: Timeframe | None = None,
    params: dict[str, Any] | None = None,
) -> StrategyEngineProtocol:
    from quant_engine.strategy.pa_v2_1.engine import PaV21Engine

    return PaV21Engine(symbol=symbol, exec_tf=exec_tf, ctx_tf=None, params=params)


def _create_ec_v1_lazy(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M1,
    ctx_tf: Timeframe | None = None,
    params: dict[str, Any] | None = None,
) -> StrategyEngineProtocol:
    from quant_engine.strategy.event_contract.engine import EventContractEngine

    return EventContractEngine(symbol=symbol, exec_tf=exec_tf, ctx_tf=None, params=params)


# Default process-wide registry with pa_v2, pa_v2.1, and ec_v1 registered.
default_strategy_registry = StrategyRegistry()
default_strategy_registry.register("pa_v2", _create_pa_v2_lazy)
default_strategy_registry.register("pa_v2.1", _create_pa_v2_1_lazy)
default_strategy_registry.register("ec_v1", _create_ec_v1_lazy)
