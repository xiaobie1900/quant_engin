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
