from decimal import Decimal

from quant_engine.domain.enums import (
    CloseReason,
    ExitMode,
    MarketRegime,
    OrderPurpose,
    OrderType,
    PositionState,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import (
    Bar,
    EntrySpec,
    ExitPolicySpec,
    FillEvent,
    InstrumentSpec,
    TradePlan,
)
from quant_engine.oms.position_sm import PositionManager


def _bar(ts_open: int, o: str, h: str, l: str, c: str) -> Bar:
    return Bar(
        symbol="BTCUSDT",
        timeframe=Timeframe.M5,
        ts_open=ts_open,
        ts_close=ts_open + Timeframe.M5.interval_ms - 1,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(l),
        close=Decimal(c),
        volume=Decimal("10"),
    )


def test_pending_entry_ttl_cancels_order() -> None:
    inst = {"BTCUSDT": InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))}
    oms = PositionManager(inst)
    plan = TradePlan(
        signal_id="s1",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="TREND_PULLBACK",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50100"), ttl_bars=2),
        initial_stop_loss=Decimal("49800"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("50700")),
        regime=MarketRegime.TREND_PULLBACK,
    )
    ctx, entry_ord = oms.submit_plan(plan, Decimal("0.100"), 1000)
    assert ctx.state is PositionState.PENDING_ENTRY

    _, cancels1 = oms.on_5m_bar(_bar(1700006400000, "50000", "50050", "49950", "50020"), [])
    assert cancels1 == []
    _, cancels2 = oms.on_5m_bar(_bar(1700006700000, "50020", "50060", "49980", "50010"), [])
    assert cancels2 == [entry_ord.client_order_id]
    assert ctx.state is PositionState.CLOSED


def test_target_then_trail_and_mfe_mae() -> None:
    inst = {"BTCUSDT": InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))}
    oms = PositionManager(inst)
    plan = TradePlan(
        signal_id="s2",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="BREAKOUT_AIL",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(
            ExitMode.TARGET_THEN_TRAIL,
            trail_trigger_r=Decimal("1.5"),
            partial_close_pct=Decimal("0"),
            move_to_breakeven_on_trigger=True,
        ),
        regime=MarketRegime.BREAKOUT_AIL,
    )
    ctx, entry_ord = oms.submit_plan(plan, Decimal("0.200"), 1000)
    new_orders, _, _ = oms.on_fill(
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
    assert ctx.state is PositionState.OPEN_INITIAL
    assert len(new_orders) == 1
    assert new_orders[0].purpose is OrderPurpose.INITIAL_SL

    # Bar pushes +2.0R (51000) and dips -0.4R (49800) -> triggers OPEN_TRAILING & breakeven SL
    b1 = _bar(1700006400000, "50000", "51000", "49800", "50900")
    trail_orders, trail_cancels = oms.on_5m_bar(b1, [b1])
    assert ctx.state is PositionState.OPEN_TRAILING
    assert ctx.mfe_r == Decimal("2")
    assert ctx.mae_r == Decimal("-0.4")
    assert ctx.current_stop_loss == Decimal("50000.0")
    assert len(trail_cancels) == 1
    assert len(trail_orders) == 1
    assert trail_orders[0].purpose is OrderPurpose.TRAIL_SL

    # Trailing SL hit at 50000 -> CLOSED with TradeRecord
    _, _, trade = oms.on_fill(
        FillEvent(
            client_order_id=trail_orders[0].client_order_id,
            exchange_order_id="ex2",
            position_id=ctx.position_id,
            symbol="BTCUSDT",
            purpose=OrderPurpose.TRAIL_SL,
            side=Side.SHORT,
            order_type=OrderType.STOP_MARKET,
            fill_price=Decimal("50000"),
            quantity=Decimal("0.200"),
            fee=Decimal("5"),
            fee_asset="USDT",
            ts_event=1700006700000,
        )
    )
    assert trade is not None
    assert trade.close_reason is CloseReason.TRAILING_SL
    assert trade.net_pnl == Decimal("-10")
