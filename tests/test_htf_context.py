from decimal import Decimal

from quant_engine.domain.enums import MarketRegime, Side, Timeframe, ZoneKind, ZoneRole
from quant_engine.domain.models import Bar, PriceZone
from quant_engine.strategy.htf_context import HTFContextEngine, KeyZoneRegistry


def _bar(ts_open: int, tf: Timeframe, o: str, h: str, l: str, c: str) -> Bar:
    return Bar(
        symbol="BTCUSDT",
        timeframe=tf,
        ts_open=ts_open,
        ts_close=ts_open + tf.interval_ms - 1,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(l),
        close=Decimal(c),
        volume=Decimal("100"),
    )


def test_keyzone_confluence_and_sr_flip() -> None:
    reg = KeyZoneRegistry()
    z1 = PriceZone(
        zone_id="z1",
        symbol="BTCUSDT",
        low=Decimal("49900"),
        high=Decimal("50000"),
        kind=ZoneKind.SWING,
        role=ZoneRole.SUPPORT,
        strength=Decimal("1.0"),
        created_ts=1000,
        sources=["SWING_LOW_1H"],
    )
    z2 = PriceZone(
        zone_id="z2",
        symbol="BTCUSDT",
        low=Decimal("49950"),
        high=Decimal("50050"),
        kind=ZoneKind.SESSION,
        role=ZoneRole.SUPPORT,
        strength=Decimal("1.5"),
        created_ts=2000,
        sources=["PDL"],
    )
    reg.add_or_merge(z1)
    reg.add_or_merge(z2)
    assert len(reg.zones) == 1
    assert reg.zones[0].strength == Decimal("2.5")
    assert set(reg.zones[0].sources) == {"SWING_LOW_1H", "PDL"}

    # Decisive 1H close below support flips it to resistance
    reg.on_1h_bar(_bar(1700006400000, Timeframe.H1, "49950", "49980", "49700", "49750"))
    assert reg.zones[0].role is ZoneRole.FLIPPED_RESISTANCE
    assert reg.zones[0].flipped is True


def test_htf_context_barbwire_and_breakout_regimes() -> None:
    ctx = HTFContextEngine("BTCUSDT")
    base = 1700006400000
    m5 = Timeframe.M5.interval_ms

    # Seed 15 normal bars for ATR
    for i in range(15):
        ctx.on_5m_bar(_bar(base + i * m5, Timeframe.M5, "50000", "50100", "49900", "50050"))

    # Feed 5 overlapping doji bars -> BARBWIRE_NO_TRADE
    for i in range(15, 20):
        regime = ctx.on_5m_bar(_bar(base + i * m5, Timeframe.M5, "50000", "50040", "49960", "50005"))
    assert regime is MarketRegime.BARBWIRE_NO_TRADE

    # Feed 2 strong bullish breakout bars -> BREAKOUT_AIL
    ctx.on_5m_bar(_bar(base + 20 * m5, Timeframe.M5, "50000", "50250", "49990", "50240"))
    regime = ctx.on_5m_bar(_bar(base + 21 * m5, Timeframe.M5, "50240", "50600", "50230", "50580"))
    assert regime is MarketRegime.BREAKOUT_AIL
