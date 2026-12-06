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
