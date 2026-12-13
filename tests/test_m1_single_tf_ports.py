"""M1 unit tests: single-TF StrategyEngineProtocol, OpposingLevelProvider, PositionAdvisor, same-bar ambiguity."""

from decimal import Decimal

from quant_engine.adapters.paper_executor import FeeSlippageModel
from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import (
    CloseReason,
    ExitMode,
    MarketRegime,
    OrderPurpose,
    OrderType,
    PositionState,
    RiskDecision,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import (
    AccountState,
    Bar,
    ContextSnapshot,
    EntrySpec,
    ExitPolicySpec,
    FillEvent,
    InstrumentSpec,
    PositionContext,
    TradePlan,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.strategy.ports import (
    AdvisorActionKind,
    OpposingLevel,
    PositionAdvice,
)
from quant_engine.strategy.registry import default_strategy_registry


class _StaticOpposingProvider:
    def __init__(self, level: OpposingLevel | None) -> None:
        self._level = level

    def nearest_opposing_level(self, side: Side, entry_price: Decimal) -> OpposingLevel | None:
        return self._level


class _ScriptedAdvisor:
    def __init__(self, advice_by_bar: dict[int, PositionAdvice]) -> None:
        self._map = advice_by_bar

    def advise(self, ctx: PositionContext, bar: Bar, instrument: InstrumentSpec) -> PositionAdvice | None:
        return self._map.get(ctx.bars_held)


def _inst() -> InstrumentSpec:
    return InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")


def _bar(ts_open: int, o: str, h: str, l: str, c: str, tf: Timeframe = Timeframe.M5) -> Bar:
    return Bar(
        symbol="BTCUSDT",
        timeframe=tf,
        ts_open=ts_open,
        ts_close=ts_open + tf.interval_ms - 1,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(l),
        close=Decimal(c),
        volume=Decimal("10"),
    )


def test_risk_gate_uses_opposing_level_provider_and_plan_tp_fallback() -> None:
    gate = PortfolioRiskGate(RiskConfig(min_rr_ratio=Decimal("1.5")), {"BTCUSDT": _inst()})
    account = AccountState(equity=Decimal("10000"))

    plan = TradePlan(
        signal_id="s-opposing-1",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("51000")),
        regime=MarketRegime.TREND_PULLBACK,
    )

    # Opposing level too close (room=400 < 1.5 * 500)
    near_provider = _StaticOpposingProvider(OpposingLevel(low=Decimal("50400"), high=Decimal("50500"), source="swing"))
    ev_rej = gate.evaluate(plan, account, {}, None, Decimal("50000"), 1000, opposing_level_provider=near_provider)
    assert ev_rej.decision is RiskDecision.REJECTED
    assert ev_rej.reject_reason == "INSUFFICIENT_RR_SPACE"

    # No provider & no zone_registry -> falls back to plan's own TP (1000 / 500 = 2.0R >= 1.5R)
    plan2 = TradePlan(
        signal_id="s-opposing-2",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("51000")),
        regime=MarketRegime.TREND_PULLBACK,
    )
    ev_ok = gate.evaluate(plan2, account, {}, None, Decimal("50000"), 1000, opposing_level_provider=None)
    assert ev_ok.decision is RiskDecision.APPROVED
    assert ev_ok.estimated_rr == Decimal("2")

    # No provider & plan TP too tight (0.8R < 1.5R) -> rejected
    plan3 = TradePlan(
        signal_id="s-opposing-3",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("50400")),
        regime=MarketRegime.TREND_PULLBACK,
    )
    ev_tp_rej = gate.evaluate(plan3, account, {}, None, Decimal("50000"), 1000, opposing_level_provider=None)
    assert ev_tp_rej.decision is RiskDecision.REJECTED
    assert ev_tp_rej.reject_reason == "INSUFFICIENT_RR_SPACE"


def test_position_advisor_executes_four_actions_and_never_widens_sl() -> None:
    inst = {"BTCUSDT": _inst()}
    advisor = _ScriptedAdvisor(
        {
            # Bar 1: attempt to widen SL -> must be ignored
            1: PositionAdvice(AdvisorActionKind.TIGHTEN_STOP, Decimal("49000"), "BAD_WIDEN", "不应放宽止损"),
            # Bar 2: tighten SL to 49700
            2: PositionAdvice(AdvisorActionKind.TIGHTEN_STOP, Decimal("49700"), "WEAK_FT", "跟进弱收紧止损"),
            # Bar 3: move to BE at 50040
            3: PositionAdvice(AdvisorActionKind.MOVE_TO_BE, Decimal("50040"), "BE_MOVE", "移损保本"),
            # Bar 4: trail to confirmed minor swing 50300
            4: PositionAdvice(AdvisorActionKind.TRAIL_TO, Decimal("50300"), "MINOR_SWING_TRAIL", "小波段追踪"),
            # Bar 5: exit now on strong reversal
            5: PositionAdvice(AdvisorActionKind.EXIT_NOW, None, "STRONG_REVERSAL_EXIT", "强反向趋势K离场"),
        }
    )
    oms = PositionManager(inst, advisor=advisor)
    plan = TradePlan(
        signal_id="s-adv-1",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(ExitMode.STRUCTURE_TRAIL),
        regime=MarketRegime.TREND_PULLBACK,
    )
    ctx, entry_ord = oms.submit_plan(plan, Decimal("0.200"), 1000)
    oms.on_fill(
        FillEvent(
            client_order_id=entry_ord.client_order_id,
            exchange_order_id="ex1",
            position_id=ctx.position_id,
            symbol="BTCUSDT",
            purpose=OrderPurpose.ENTRY,
            side=Side.LONG,
            order_type=OrderType.MARKET,
            fill_price=Decimal("50000"),
            quantity=Decimal("0.200"),
            fee=Decimal("5"),
            fee_asset="USDT",
            ts_event=1000,
        )
    )

    t0 = 1700006400000
    o1, c1 = oms.on_bar(_bar(t0, "50000", "50100", "49900", "50050"), [])
    assert o1 == [] and c1 == []
    assert ctx.current_stop_loss == Decimal("49500")

    o2, c2 = oms.on_bar(_bar(t0 + 300_000, "50050", "50150", "49950", "50100"), [])
    assert len(o2) == 1 and o2[0].reason_code == "WEAK_FT" and o2[0].stop_price == Decimal("49700.0")
    assert len(c2) == 1

    o3, _ = oms.on_bar(_bar(t0 + 600_000, "50100", "50600", "50080", "50550"), [])
    assert len(o3) == 1 and o3[0].reason_code == "BE_MOVE" and ctx.breakeven_moved is True
    assert ctx.state is PositionState.OPEN_TRAILING

    o4, _ = oms.on_bar(_bar(t0 + 900_000, "50550", "50900", "50400", "50800"), [])
    assert len(o4) == 1 and o4[0].reason_code == "MINOR_SWING_TRAIL" and o4[0].stop_price == Decimal("50300.0")

    o5, c5 = oms.on_bar(_bar(t0 + 1_200_000, "50800", "50820", "50350", "50400"), [])
    assert len(o5) == 1 and o5[0].purpose is OrderPurpose.CLOSE and o5[0].reason_code == "STRONG_REVERSAL_EXIT"
    assert ctx.state is PositionState.CLOSING
    assert ctx.close_reason is CloseReason.PREMISE_INVALID
    assert len(c5) == 1


def test_single_tf_engine_never_invokes_on_context_bar() -> None:
    ctx_calls = 0

    class _DummySingleTfEngine:
        strategy_id = "_test_single_tf"
        strategy_version = "0.1"

        def __init__(self, symbol: str, exec_tf: Timeframe = Timeframe.M15, ctx_tf=None, params=None) -> None:
            self.symbol = symbol
            self.exec_tf = exec_tf
            self.ctx_tf = None
            self._bars: list[Bar] = []

        @property
        def timeframe_label(self) -> str:
            return self.exec_tf.value

        @property
        def timeframe_pair(self) -> str:
            return self.timeframe_label

        def required_timeframes(self) -> tuple[Timeframe, ...]:
            return (self.exec_tf,)

        @property
        def opposing_level_provider(self):
            return None

        @property
        def position_advisor(self):
            return None

        @property
        def zone_registry(self):
            return None

        @property
        def exec_bars(self) -> list[Bar]:
            return list(self._bars)

        def on_context_bar(self, bar: Bar) -> None:
            nonlocal ctx_calls
            ctx_calls += 1

        def on_exec_bar(self, bar: Bar, instrument: InstrumentSpec, snapshot_id: str) -> list[TradePlan]:
            self._bars.append(bar)
            return []

        def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
            return ContextSnapshot(snapshot_id, self.symbol, ts_event, MarketRegime.RANGE_SWEEP, [], {})

    default_strategy_registry.register("_test_single_tf", lambda **kw: _DummySingleTfEngine(**kw))
    try:
        base_ts = 1700006400000
        bars = [
            _bar(base_ts + i * 300_000, "50000", "50100", "49900", "50050", Timeframe.M5)
            for i in range(24)
        ]
        runner = BacktestRunner(
            instrument=_inst(),
            strategy_id="_test_single_tf",
            exec_tf=Timeframe.M15,
            ctx_tf=None,
            fee_model=FeeSlippageModel(funding_rate_8h=Decimal("0.0001")),
            fast_eval=True,
        )
        rep = runner.run(bars)
        assert ctx_calls == 0
        assert rep.timeframe_label == "15m"
    finally:
        default_strategy_registry._factories.pop("_test_single_tf", None)
