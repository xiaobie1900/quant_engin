from decimal import Decimal
from pathlib import Path

from quant_engine.adapters.execution_base import (
    ExchangeOrder,
    ExchangePosition,
    ExchangeTrade,
    ExecutionAdapter,
)
from quant_engine.adapters.notifier import Notifier
from quant_engine.domain.enums import (
    ExitMode,
    MarketRegime,
    OrderType,
    PositionState,
    Side,
    SignalSource,
)
from quant_engine.domain.models import (
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    OrderSpec,
    PositionContext,
    TradePlan,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.oms.reconciliation import ReconciliationEngine
from quant_engine.storage.sqlite_store import SQLiteStore


class _FakeExecutor(ExecutionAdapter):
    def __init__(
        self,
        positions: list[ExchangePosition] | None = None,
        open_orders: list[ExchangeOrder] | None = None,
        user_trades: list[ExchangeTrade] | None = None,
    ) -> None:
        self._positions = positions or []
        self._open_orders = open_orders or []
        self._user_trades = user_trades or []
        self.placed_orders: list[OrderSpec] = []
        self.canceled_orders: list[tuple[str, str]] = []

    def place_order(self, order: OrderSpec) -> str:
        self.placed_orders.append(order)
        return f"ex_{len(self.placed_orders)}"

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        self.canceled_orders.append((symbol, client_order_id))

    def get_positions(self) -> list[ExchangePosition]:
        return list(self._positions)

    def get_open_orders(self, symbol: str | None = None) -> list[ExchangeOrder]:
        return [o for o in self._open_orders if symbol is None or o.symbol == symbol]

    def get_user_trades(self, symbol: str, start_time_ms: int | None = None) -> list[ExchangeTrade]:
        return [t for t in self._user_trades if t.symbol == symbol]

    def get_account_equity(self) -> Decimal:
        return Decimal("10000")


class _CaptureNotifier(Notifier):
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        self.events.append((level, title, message))


def _instruments() -> dict[str, InstrumentSpec]:
    return {"BTCUSDT": InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))}


def _open_ctx(pos_id: str, symbol: str = "BTCUSDT") -> PositionContext:
    plan = TradePlan(
        signal_id=f"sig_{pos_id}",
        symbol=symbol,
        side=Side.LONG,
        scenario_tag="TREND_PULLBACK",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(ExitMode.TARGET_THEN_TRAIL),
        regime=MarketRegime.TREND_PULLBACK,
    )
    return PositionContext(
        position_id=pos_id,
        plan=plan,
        quantity=Decimal("0.200"),
        state=PositionState.OPEN_INITIAL,
        filled_qty=Decimal("0.200"),
        avg_entry_price=Decimal("50000"),
        current_stop_loss=Decimal("49500"),
        open_ts=1000,
    )


def test_reconcile_case_a_ghost_position_places_emergency_sl() -> None:
    ex = _FakeExecutor(
        positions=[ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.1"), Decimal("50000"))]
    )
    oms = PositionManager(_instruments())
    notifier = _CaptureNotifier()
    rec = ReconciliationEngine(ex, oms, _instruments(), notifier=notifier)

    rep = rec.reconcile("STARTUP", now_ts_ms=2000)
    assert rec.is_reconciling is False
    assert len(rep.adopted_ghost_positions) == 1
    assert len(rep.restored_sl_orders) == 1
    assert len(ex.placed_orders) == 1
    assert ex.placed_orders[0].order_type is OrderType.STOP_MARKET
    assert ex.placed_orders[0].reduce_only is True
    assert len(oms.active_positions()) == 1


def test_reconcile_case_b_offline_close_settles_trade(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "rec.db")
    ex = _FakeExecutor(
        positions=[],
        user_trades=[
            ExchangeTrade(
                symbol="BTCUSDT",
                exchange_order_id="ex99",
                side=Side.SHORT,
                price=Decimal("51000"),
                quantity=Decimal("0.200"),
                fee=Decimal("5"),
                fee_asset="USDT",
                ts_event=5000,
            )
        ],
    )
    oms = PositionManager(_instruments())
    oms.positions["pos_1"] = _open_ctx("pos_1")
    rec = ReconciliationEngine(ex, oms, _instruments(), store=store)

    rep = rec.reconcile("WS_RECONNECT", now_ts_ms=6000)
    assert rep.settled_offline_closes == ["pos_1"]
    assert oms.positions["pos_1"].state is PositionState.CLOSED
    trades = store.list_trades()
    assert len(trades) == 1
    assert trades[0].net_pnl == Decimal("195")
    store.close()


def test_reconcile_case_c_missing_sl_and_case_d_stale_order() -> None:
    ex = _FakeExecutor(
        positions=[ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.200"), Decimal("50000"))],
        open_orders=[
            ExchangeOrder(
                symbol="BTCUSDT",
                client_order_id="orphan_entry_1",
                exchange_order_id="ex_10",
                side=Side.LONG,
                order_type=OrderType.STOP_MARKET,
                quantity=Decimal("0.100"),
                stop_price=Decimal("50500"),
                reduce_only=False,
            )
        ],
    )
    oms = PositionManager(_instruments())
    oms.positions["pos_1"] = _open_ctx("pos_1")
    rec = ReconciliationEngine(ex, oms, _instruments())

    rep = rec.reconcile("WS_RECONNECT", now_ts_ms=7000)
    # Case C restored protective SL
    assert len(rep.restored_sl_orders) == 1
    assert ex.placed_orders[0].stop_price == Decimal("49500")
    assert ex.placed_orders[0].reduce_only is True
    # Case D canceled orphan entry order
    assert rep.canceled_stale_orders == ["orphan_entry_1"]
    assert ex.canceled_orders == [("BTCUSDT", "orphan_entry_1")]


def test_reconcile_adopts_position_with_strategy_plan_and_places_tp() -> None:
    ex = _FakeExecutor(
        positions=[ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.079"), Decimal("47760.2"))]
    )
    oms = PositionManager(_instruments())
    notifier = _CaptureNotifier()

    def _factory(ex_pos: ExchangePosition, _orders: list[ExchangeOrder], now_ts_ms: int) -> TradePlan:
        return TradePlan(
            signal_id=f"adopt_pa21_{ex_pos.symbol}_{now_ts_ms}",
            symbol=ex_pos.symbol,
            side=ex_pos.side,
            scenario_tag="ADOPTED_POSITION",
            source=SignalSource.PYTHON_PA,
            ts_event=now_ts_ms,
            entry_spec=EntrySpec(OrderType.MARKET, ex_pos.entry_price),
            initial_stop_loss=Decimal("47043.8"),
            exit_policy=ExitPolicySpec(
                ExitMode.FIXED_LIMIT_TP,
                take_profit_price=Decimal("49336.3"),
                time_stop_bars=72,
                enable_premise_invalidation=False,
            ),
            regime=MarketRegime.TREND_PULLBACK,
            strategy_id="pa_v2.1",
            strategy_version="2.1",
            timeframe_pair="1h",
        )

    rec = ReconciliationEngine(
        ex, oms, _instruments(), notifier=notifier, adopted_plan_factory=_factory
    )
    rep = rec.reconcile("INITIAL", now_ts_ms=5000)

    assert len(rep.adopted_ghost_positions) == 1
    pos_id = rep.adopted_ghost_positions[0]
    assert pos_id.startswith("adopt_")
    ctx = oms.positions[pos_id]
    assert ctx.plan.strategy_id == "pa_v2.1"
    assert ctx.plan.timeframe_pair == "1h"
    assert ctx.plan.scenario_tag == "ADOPTED_POSITION"
    assert ctx.plan.exit_policy.exit_mode is ExitMode.FIXED_LIMIT_TP
    assert len(rep.restored_sl_orders) == 1
    assert len(rep.restored_tp_orders) == 1
    assert ctx.active_sl_order_id == rep.restored_sl_orders[0]
    assert ctx.active_tp_order_id == rep.restored_tp_orders[0]
    assert any("策略接管" in title and "BTCUSDT" in title for _, title, _ in notifier.events)


def test_reconcile_reuses_existing_sl_and_tp_orders() -> None:
    ex = _FakeExecutor(
        positions=[ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.079"), Decimal("47760.2"))],
        open_orders=[
            ExchangeOrder(
                symbol="BTCUSDT",
                client_order_id="existing_sl_1",
                exchange_order_id="algo_1",
                side=Side.SHORT,
                order_type=OrderType.STOP_MARKET,
                quantity=Decimal("0.079"),
                stop_price=Decimal("47043.8"),
                reduce_only=True,
                update_time_ms=100,
            ),
            ExchangeOrder(
                symbol="BTCUSDT",
                client_order_id="existing_tp_1",
                exchange_order_id="ord_2",
                side=Side.SHORT,
                order_type=OrderType.LIMIT,
                quantity=Decimal("0.079"),
                price=Decimal("49500.0"),
                reduce_only=True,
                update_time_ms=101,
            ),
        ],
    )
    oms = PositionManager(_instruments())
    rec = ReconciliationEngine(ex, oms, _instruments())
    rep = rec.reconcile("STARTUP", now_ts_ms=6000)

    assert len(rep.adopted_ghost_positions) == 1
    assert rep.restored_sl_orders == []
    assert rep.restored_tp_orders == []
    assert ex.placed_orders == []
    ctx = oms.positions[rep.adopted_ghost_positions[0]]
    assert ctx.active_sl_order_id == "existing_sl_1"
    assert ctx.active_tp_order_id == "existing_tp_1"
    assert ctx.current_stop_loss == Decimal("47043.8")


def test_reconcile_handles_sl_placement_error_gracefully() -> None:
    class _RejectingSlExecutor(_FakeExecutor):
        def place_order(self, order: OrderSpec) -> str:
            raise RuntimeError("APIError -2021: Order would immediately trigger.")

    ex = _RejectingSlExecutor(
        positions=[ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.079"), Decimal("47760.2"))]
    )
    oms = PositionManager(_instruments())
    notifier = _CaptureNotifier()
    rec = ReconciliationEngine(ex, oms, _instruments(), notifier=notifier)
    rep = rec.reconcile("STARTUP", now_ts_ms=7000)

    assert len(rep.adopted_ghost_positions) == 1
    assert rep.restored_sl_orders == []
    assert any(level == "CRITICAL" and "补挂止损失败" in title for level, title, _ in notifier.events)
