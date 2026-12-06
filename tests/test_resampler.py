from decimal import Decimal

from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar
from quant_engine.strategy.resampler import SingleSourceResampler


def _make_5m_bar(idx: int, base_hour_ms: int, open_p: str, high_p: str, low_p: str, close_p: str, vol: str) -> Bar:
    m5_ms = Timeframe.M5.interval_ms
    ts_open = base_hour_ms + idx * m5_ms
    return Bar(
        symbol="BTCUSDT",
        timeframe=Timeframe.M5,
        ts_open=ts_open,
        ts_close=ts_open + m5_ms - 1,
        open=Decimal(open_p),
        high=Decimal(high_p),
        low=Decimal(low_p),
        close=Decimal(close_p),
        volume=Decimal(vol),
        is_closed=True,
    )


def test_resampler_emits_only_on_hour_close() -> None:
    resampler = SingleSourceResampler("BTCUSDT")
    base_hour = 1700006400000  # divisible by 3_600_000

    emitted: list[Bar] = []
    for idx in range(11):
        bar = _make_5m_bar(
            idx,
            base_hour,
            "100",
            str(101 + idx),
            str(99 - idx),
            "100.5",
            "10",
        )
        res = resampler.on_5m_bar(bar)
        assert res is None

    # 12th bar (idx=11, xx:55) closes the hour
    last_bar = _make_5m_bar(11, base_hour, "100.5", "120", "80", "115", "15")
    h1_bar = resampler.on_5m_bar(last_bar)
    assert h1_bar is not None
    emitted.append(h1_bar)

    assert len(emitted) == 1
    assert h1_bar.timeframe is Timeframe.H1
    assert h1_bar.ts_open == base_hour
    assert h1_bar.ts_close == base_hour + Timeframe.H1.interval_ms - 1
    assert h1_bar.open == Decimal("100")
    assert h1_bar.high == Decimal("120")
    assert h1_bar.low == Decimal("80")
    assert h1_bar.close == Decimal("115")
    assert h1_bar.volume == Decimal("125")


def test_resampler_emits_previous_hour_on_gap() -> None:
    resampler = SingleSourceResampler("BTCUSDT")
    h1 = 1700006400000
    h2 = h1 + Timeframe.H1.interval_ms

    assert resampler.on_5m_bar(_make_5m_bar(0, h1, "100", "105", "95", "102", "5")) is None
    # Next bar jumps directly to next hour
    completed = resampler.on_5m_bar(_make_5m_bar(0, h2, "103", "106", "101", "104", "7"))
    assert completed is not None
    assert completed.ts_open == h1
    assert completed.close == Decimal("102")
