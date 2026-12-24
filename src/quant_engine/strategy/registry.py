"""Strategy engine protocol, registry, and zero-regression pa_v1_mvp wrapper."""

from decimal import Decimal
from typing import Any, Callable, Protocol, runtime_checkable

from quant_engine.domain.enums import ExitMode, OrderType, Side, SignalSource, Timeframe
from quant_engine.domain.models import (
    Bar,
    ContextSnapshot,
    DecisionRationale,
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    PlanRationale,
    TradePlan,
    round_price_tick,
)
from quant_engine.strategy.htf_context import HTFContextEngine, KeyZoneRegistry
from quant_engine.strategy.ports import (
    KeyZoneOpposingAdapter,
    OpposingLevelProvider,
    PositionAdvisor,
    resolve_adopted_stop_loss,
)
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
        self._opposing_adapter = KeyZoneOpposingAdapter(self.ctx.registry)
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
    def timeframe_label(self) -> str:
        return f"{self.exec_tf.value}+{self.ctx_tf.value}"

    @property
    def timeframe_pair(self) -> str:
        return self.timeframe_label

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (self.exec_tf, self.ctx_tf)

    @property
    def opposing_level_provider(self) -> OpposingLevelProvider:
        return self._opposing_adapter

    @property
    def position_advisor(self) -> PositionAdvisor | None:
        return None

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

    def build_adopted_plan(
        self,
        symbol: str,
        side: Side,
        entry_price: Decimal,
        instrument: InstrumentSpec,
        now_ts_ms: int,
        fallback_sl_pct: Decimal = Decimal("0.015"),
        existing_sl_price: Decimal | None = None,
    ) -> TradePlan:
        """Build a pa_v1_mvp-managed TradePlan to take over an existing exchange position."""
        tick = instrument.tick_size
        sl_price, sl_source = resolve_adopted_stop_loss(
            entry_price=entry_price,
            side=side,
            tick_size=tick,
            fallback_sl_pct=fallback_sl_pct,
            existing_sl_price=existing_sl_price,
        )
        stop_dist = abs(entry_price - sl_price)
        tp_price = round_price_tick(
            entry_price + stop_dist * Decimal("2.0")
            if side is Side.LONG
            else entry_price - stop_dist * Decimal("2.0"),
            tick,
        )
        rationale = PlanRationale(
            signal=DecisionRationale(
                code="ADOPTED_BY_PA_V1_MVP",
                summary=f"启动时由 {self.strategy_id} ({self.timeframe_label}) 接管交易所已有仓位，sl_source={sl_source}",
                tags=("ADOPTED_POSITION", self.ctx.regime.value),
                evidence={
                    "entry_price": str(entry_price),
                    "sl_price": str(sl_price),
                    "sl_source": sl_source,
                },
            ),
            stop_loss=DecisionRationale(
                code=sl_source,
                summary=f"接管止损位 {sl_price}（来源：{sl_source}）",
                evidence={"sl_price": str(sl_price)},
            ),
        )
        return TradePlan(
            signal_id=f"adopt_pa1_{symbol}_{now_ts_ms}",
            symbol=symbol,
            side=side,
            scenario_tag="ADOPTED_POSITION",
            source=SignalSource.PYTHON_PA,
            ts_event=now_ts_ms,
            entry_spec=EntrySpec(OrderType.MARKET, entry_price),
            initial_stop_loss=sl_price,
            exit_policy=ExitPolicySpec(
                exit_mode=ExitMode.TARGET_THEN_TRAIL,
                take_profit_price=tp_price,
                trail_trigger_r=Decimal("1.0"),
                partial_close_pct=Decimal("0.5"),
                move_to_breakeven_on_trigger=True,
                time_stop_bars=24,
                enable_premise_invalidation=True,
            ),
            regime=self.ctx.regime,
            notes=rationale.signal.summary,
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            timeframe_pair=self.timeframe_label,
            rationale=rationale,
        )

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        return self.ctx.build_snapshot(snapshot_id, ts_event)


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


def _create_pa_v1_mvp(
    *,
    symbol: str,
    exec_tf: Timeframe = Timeframe.M5,
    ctx_tf: Timeframe | None = Timeframe.H1,
    params: dict[str, Any] | None = None,
    scenarios: list[ScenarioPlugin] | None = None,
) -> PaV1MvpEngine:
    return PaV1MvpEngine(
        symbol=symbol,
        exec_tf=exec_tf,
        ctx_tf=ctx_tf or Timeframe.H1,
        scenarios=scenarios,
        params=params,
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


# Default process-wide registry with pa_v1_mvp, pa_v2, pa_v2.1, and ec_v1 registered.
default_strategy_registry = StrategyRegistry()
default_strategy_registry.register("pa_v1_mvp", _create_pa_v1_mvp)
default_strategy_registry.register("pa_v2", _create_pa_v2_lazy)
default_strategy_registry.register("pa_v2.1", _create_pa_v2_1_lazy)
default_strategy_registry.register("ec_v1", _create_ec_v1_lazy)
