from decimal import Decimal
from pathlib import Path

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar, InstrumentSpec
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario
from quant_engine.strategy.scenarios.range_sweep import RangeSweepScenario
from quant_engine.strategy.scenarios.trend_pullback import TrendPullbackScenario


def _synthetic_5m_series(count: int = 120) -> list[Bar]:
    bars: list[Bar] = []
    base_ts = 1700006400000
    m5 = Timeframe.M5.interval_ms
    price = Decimal("50000")
    for i in range(count):
        if i < 20:
            delta = Decimal("20") if i % 2 == 0 else Decimal("-15")
        elif 20 <= i < 25:
            # Strong bullish breakout sequence
            delta = Decimal("280")
        elif 25 <= i < 50:
            delta = Decimal("30") if i % 3 != 0 else Decimal("-60")
        else:
            delta = Decimal("-25") if i % 2 == 0 else Decimal("35")
        o = price
        c = price + delta
        h = max(o, c) + Decimal("40")
        l = min(o, c) - Decimal("40")
        bars.append(
            Bar(
                symbol="BTCUSDT",
                timeframe=Timeframe.M5,
                ts_open=base_ts + i * m5,
                ts_close=base_ts + (i + 1) * m5 - 1,
                open=o,
                high=h,
                low=l,
                close=c,
                volume=Decimal("100"),
            )
        )
        price = c
    return bars


def test_backtest_runner_end_to_end_and_is_oos(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "bt.db")
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")
    runner = BacktestRunner(
        instrument=inst,
        scenarios=[BreakoutAILScenario(), TrendPullbackScenario(), RangeSweepScenario()],
        store=store,
    )
    bars = _synthetic_5m_series(120)
    report = runner.run(bars)

    assert report.total_bars == 120
    assert report.total_signals >= 1
    assert report.approved_signals >= 1
    assert store.count_rows("bars_snapshot") >= 120
    assert store.count_rows("signals") == report.total_signals

    is_rep, oos_rep = runner.run_is_oos_split(bars, in_sample_ratio=0.7)
    assert is_rep.total_bars == 84
    assert oos_rep.total_bars == 36
    store.close()


def test_paper_executor_conservative_same_bar_forbids_limit_allows_stop() -> None:
    """When allow_limit=False (conservative same-bar pass), LIMIT TP must NOT fill while STOP_MARKET SL can."""
    from quant_engine.adapters.paper_executor import FeeSlippageModel, PaperExecutor
    from quant_engine.domain.enums import OrderPurpose, OrderType, Side
    from quant_engine.domain.models import OrderSpec

    exec_sim = PaperExecutor(FeeSlippageModel())
    tp_order = OrderSpec(
        client_order_id="tp_1",
        position_id="pos_1",
        symbol="BTCUSDT",
        side=Side.SHORT,
        order_type=OrderType.LIMIT,
        purpose=OrderPurpose.LIMIT_TP,
        quantity=Decimal("0.1"),
        price=Decimal("51000"),
        ts_event=1700000000000,
    )
    sl_order = OrderSpec(
        client_order_id="sl_1",
        position_id="pos_1",
        symbol="BTCUSDT",
        side=Side.SHORT,
        order_type=OrderType.STOP_MARKET,
        purpose=OrderPurpose.INITIAL_SL,
        quantity=Decimal("0.1"),
        stop_price=Decimal("49500"),
        ts_event=1700000000000,
    )
    exec_sim.submit_order(tp_order, Decimal("50000"))
    exec_sim.submit_order(sl_order, Decimal("50000"))

    # Wide bar hitting both TP (51000) and SL (49500)
    wide_bar = Bar(
        symbol="BTCUSDT",
        timeframe=Timeframe.M5,
        ts_open=1700000000000,
        ts_close=1700000299999,
        open=Decimal("50000"),
        high=Decimal("51500"),
        low=Decimal("49000"),
        close=Decimal("50500"),
        volume=Decimal("100"),
    )
    fills = exec_sim.on_bar(wide_bar, allow_limit=False)
    assert len(fills) == 1
    assert fills[0].client_order_id == "sl_1"
    # TP must still be resting and fill only when allow_limit=True on a subsequent bar
    next_fills = exec_sim.on_bar(wide_bar, allow_limit=True)
    assert len(next_fills) == 1
    assert next_fills[0].client_order_id == "tp_1"


def test_backtest_runner_conservative_same_bar_and_funding_cost() -> None:
    """BacktestRunner with conservative_same_bar=True and funding_rate_8h > 0 runs cleanly and tracks funding."""
    from quant_engine.adapters.paper_executor import FeeSlippageModel

    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")
    fee_model = FeeSlippageModel(funding_rate_8h=Decimal("0.0001"))
    runner = BacktestRunner(
        instrument=inst,
        scenarios=[BreakoutAILScenario(), TrendPullbackScenario(), RangeSweepScenario()],
        fee_model=fee_model,
        fast_eval=True,
        check_same_bar_sl=True,
        conservative_same_bar=True,
    )
    bars = _synthetic_5m_series(240)
    rep = runner.run(bars)
    assert rep.total_bars == 240
    assert rep.total_funding_cost >= Decimal("0")

