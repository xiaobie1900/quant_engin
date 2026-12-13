"""Strategy engine protocol, registry, and zero-regression pa_v1_mvp wrapper."""

from typing import Any, Callable, Protocol, runtime_checkable

from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar, ContextSnapshot, InstrumentSpec, TradePlan
from quant_engine.strategy.htf_context import HTFContextEngine, KeyZoneRegistry
from quant_engine.strategy.scenarios.base import ScenarioPlugin
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario
from quant_engine.strategy.scenarios.range_sweep import RangeSweepScenario
from quant_engine.strategy.scenarios.trend_pullback import TrendPullbackScenario


@runtime_checkable
class StrategyEngineProtocol(Protocol):
    """Unified interface implemented by all registered strategy engines."""

    strategy_id: str
    strategy_version: str
    exec_tf: Timeframe
    ctx_tf: Timeframe

    @property
    def timeframe_pair(self) -> str: ...

    @property
    def zone_registry(self) -> KeyZoneRegistry: ...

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


class PaV1MvpEngine:
    """Zero-regression wrapper around the original MVP 5m+1H PA strategy."""

    strategy_id: str = "pa_v1_mvp"
    strategy_version: str = "1.0"

    def __init__(
        self,
        symbol: str,
        exec_tf: Timeframe = Timeframe.M5,
        ctx_tf: Timeframe = Timeframe.H1,
        scenarios: list[ScenarioPlugin] | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.symbol = symbol
        self.exec_tf = exec_tf
        self.ctx_tf = ctx_tf
        self.params = dict(params or {})
        self.ctx = HTFContextEngine(symbol)
        self._scenarios: list[ScenarioPlugin] = (
            list(scenarios)
            if scenarios is not None
            else [
                BreakoutAILScenario(),
                TrendPullbackScenario(),
                RangeSweepScenario(),
            ]
        )

    @property
    def timeframe_pair(self) -> str:
        return f"{self.exec_tf.value}+{self.ctx_tf.value}"

    @property
    def zone_registry(self) -> KeyZoneRegistry:
        return self.ctx.registry

    @property
    def exec_bars(self) -> list[Bar]:
        return list(self.ctx.m5_bars)

    @property
    def scenario_names(self) -> list[str]:
        return [s.name for s in self._scenarios]

    def on_context_bar(self, bar: Bar) -> None:
        self.ctx.on_1h_bar(bar)

    def on_exec_bar(
        self,
        bar: Bar,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> list[TradePlan]:
        self.ctx.on_5m_bar(bar)
        plans: list[TradePlan] = []
        for plugin in self._scenarios:
            plan = plugin.evaluate(bar, self.ctx, instrument, snapshot_id)
            if plan is not None:
                plans.append(plan)
        return plans

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        return self.ctx.build_snapshot(snapshot_id, ts_event)


StrategyFactory = Callable[..., StrategyEngineProtocol]


# Standard Al Brooks / PA multi-timeframe pairing (approx. 4x~12x macro context ratio)
PA_AUTO_CTX_TIMEFRAME_MAP: dict[Timeframe, Timeframe] = {
    Timeframe.M1: Timeframe.M15,
    Timeframe.M3: Timeframe.M15,
    Timeframe.M5: Timeframe.H1,
    Timeframe.M15: Timeframe.H1,
    Timeframe.M30: Timeframe.H4,
    Timeframe.H1: Timeframe.H4,
    Timeframe.H4: Timeframe.D1,
    Timeframe.D1: Timeframe.D1,
}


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

    @staticmethod
    def resolve_context_timeframe(
        strategy_id: str,
        exec_tf: Timeframe,
        explicit_ctx_tf: Timeframe | None = None,
    ) -> Timeframe:
        """Resolve the appropriate PA context timeframe for a strategy and execution timeframe.

        When ``explicit_ctx_tf`` is None, the strategy automatically chooses a context timeframe
        following Al Brooks PA multi-timeframe conventions (4x~12x macro structure ratio).
        """
        if explicit_ctx_tf is not None:
            return explicit_ctx_tf
        if strategy_id == "pa_v1_mvp":
            return Timeframe.H1 if exec_tf.interval_ms <= Timeframe.H1.interval_ms else PA_AUTO_CTX_TIMEFRAME_MAP.get(exec_tf, Timeframe.H4)
        return PA_AUTO_CTX_TIMEFRAME_MAP.get(exec_tf, Timeframe.H1)

    @staticmethod
    def auto_ctx_map() -> dict[str, str]:
        """Serializable exec_tf -> auto ctx_tf map for workbench UI display."""
        return {k.value: v.value for k, v in PA_AUTO_CTX_TIMEFRAME_MAP.items()}

    def create(
        self,
        strategy_id: str,
        *,
        symbol: str,
        exec_tf: Timeframe = Timeframe.M5,
        ctx_tf: Timeframe | None = None,
        params: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> StrategyEngineProtocol:
        if strategy_id not in self._factories:
            available = ", ".join(self.list_strategies())
            raise KeyError(f"Unknown strategy '{strategy_id}'. Available: {available}")
        resolved_ctx = self.resolve_context_timeframe(strategy_id, exec_tf, ctx_tf)
        return self._factories[strategy_id](
            symbol=symbol,
            exec_tf=exec_tf,
            ctx_tf=resolved_ctx,
            params=params,
            **kwargs,
        )


def _create_pa_v1_mvp(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M5,
    ctx_tf: Timeframe = Timeframe.H1,
    params: dict[str, Any] | None = None,
    scenarios: list[ScenarioPlugin] | None = None,
) -> PaV1MvpEngine:
    return PaV1MvpEngine(
        symbol=symbol,
        exec_tf=exec_tf,
        ctx_tf=ctx_tf,
        scenarios=scenarios,
        params=params,
    )


def _create_pa_v2_lazy(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M15,
    ctx_tf: Timeframe = Timeframe.H1,
    params: dict[str, Any] | None = None,
) -> StrategyEngineProtocol:
    from quant_engine.strategy.pa_v2.engine import PaV2Engine

    return PaV2Engine(symbol=symbol, exec_tf=exec_tf, ctx_tf=ctx_tf, params=params)


# Default process-wide registry with both pa_v1_mvp and pa_v2 registered.
default_strategy_registry = StrategyRegistry()
default_strategy_registry.register("pa_v1_mvp", _create_pa_v1_mvp)
default_strategy_registry.register("pa_v2", _create_pa_v2_lazy)
