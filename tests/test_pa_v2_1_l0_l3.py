"""M2 textbook unit tests for PA_V2.1 L0~L3 (BarAnatomy, ChartContext, Cycle, BarCounter)."""

from decimal import Decimal

from quant_engine.domain.enums import Side, Timeframe
from quant_engine.domain.models import Bar
from quant_engine.strategy.pa_v2_1 import (
    AlwaysInDirection,
    BarAnatomy,
    BarCounter,
    BrooksCycle,
    ChartContext,
    MarketCycleEngine,
    PaV21Config,
    SingleTfOpposingLevelProvider,
)


def _mk_bar(idx: int, o: float, h: float, l: float, c: float, tf: Timeframe = Timeframe.M15) -> Bar:
    ts0 = 1700000000000 + idx * tf.interval_ms
    return Bar(
        symbol="BTCUSDT",
        timeframe=tf,
        ts_open=ts0,
        ts_close=ts0 + tf.interval_ms - 1,
        open=Decimal(f"{o:.2f}"),
        high=Decimal(f"{h:.2f}"),
        low=Decimal(f"{l:.2f}"),
        close=Decimal(f"{c:.2f}"),
        volume=Decimal("100"),
    )


def test_l0_anatomy_trend_doji_ii_ioi_gap_and_climax() -> None:
    cfg = PaV21Config()
    anat = BarAnatomy(cfg)
    atr = Decimal("10")
    ema = Decimal("100")

    # 1. Bull trend bar strictly above EMA (gap bar)
    f0 = anat.analyze(_mk_bar(0, 102, 112, 101, 111), atr=atr, ema=ema)
    assert f0.is_bull_trend_bar is True
    assert f0.is_bull_gap_bar is True
    assert f0.is_doji is False

    # 2. Inside bar (i)
    f1 = anat.analyze(_mk_bar(1, 105, 110, 103, 106), atr=atr, ema=ema)
    assert f1.is_inside is True
    assert f1.is_ii is False

    # 3. Second consecutive inside bar (ii) + doji
    f2 = anat.analyze(_mk_bar(2, 106, 109, 104, 106.5), atr=atr, ema=ema)
    assert f2.is_inside is True
    assert f2.is_ii is True
    assert f2.is_doji is True

    # 4. Outside bar (o) + climax (range 30 = 3.0 * ATR) + bear trend bar
    f3 = anat.analyze(_mk_bar(3, 120, 125, 95, 97), atr=atr, ema=ema)
    assert f3.is_outside is True
    assert f3.is_climax is True
    assert f3.is_bear_trend_bar is True

    # 5. Inside bar after outside bar after inside bar -> ioi!
    f4 = anat.analyze(_mk_bar(4, 100, 108, 98, 104), atr=atr, ema=ema)
    assert f4.is_inside is True
    assert f4.is_ioi is True


def test_l1_20_ema_gap_bars_and_dual_tier_swings() -> None:
    cfg = PaV21Config()
    ctx = ChartContext("BTCUSDT", cfg)

    # Warm up 20 bars around 100
    for i in range(20):
        ctx.on_bar(_mk_bar(i, 100, 101, 99, 100.2))

    # Strong bull trend: 22 consecutive bars strictly above EMA20
    price = 103.0
    for i in range(20, 44):
        ctx.on_bar(_mk_bar(i, price, price + 3.0, price - 0.2, price + 2.5))
        price += 2.5

    assert ctx.bull_ema_gap_count >= 20

    # First touch back to EMA20
    ema_now = float(ctx.ema_value or Decimal("150"))
    ctx.on_bar(_mk_bar(44, price, price + 1.0, ema_now - 0.5, ema_now + 2.0))
    assert ctx.bull_ema_gap_count == 0
    assert ctx.prev_bull_gap_streak >= 20
    assert ctx.bars_since_bull_gap_streak == 0


def test_l2_breakout_tight_channel_barbwire_and_trading_range() -> None:
    cfg = PaV21Config()
    ctx = ChartContext("BTCUSDT", cfg)
    cyc = MarketCycleEngine(cfg)

    # Seed 25 sideways bars (trading range)
    for i in range(25):
        if i % 2 == 0:
            f = ctx.on_bar(_mk_bar(i, 100, 104, 98, 103))
        else:
            f = ctx.on_bar(_mk_bar(i, 103, 104, 98, 100))
        state = cyc.update(f, ctx)
    assert state.cycle is BrooksCycle.TRADING_RANGE
    assert state.always_in is AlwaysInDirection.NEUTRAL

    # 3 consecutive strong bull trend bars breaking above 104 -> BREAKOUT & AIL
    bo_bars = [
        (25, 103, 109, 102.8, 108.5),
        (26, 108.5, 115, 108.2, 114.5),
        (27, 114.5, 121, 114.2, 120.5),
    ]
    for idx, o, h, l, c in bo_bars:
        f = ctx.on_bar(_mk_bar(idx, o, h, l, c))
        state = cyc.update(f, ctx)
    assert state.always_in is AlwaysInDirection.AIL
    assert state.cycle is BrooksCycle.BREAKOUT

    # Shallow bull tight channel (continued EMA gap bars + small pullbacks)
    px = 120.5
    for idx in range(28, 36):
        if idx % 3 == 0:
            # Tiny shallow pullback bar
            f = ctx.on_bar(_mk_bar(idx, px, px + 0.5, px - 1.2, px - 0.5))
            px -= 0.5
        else:
            f = ctx.on_bar(_mk_bar(idx, px, px + 3.0, px - 0.2, px + 2.4))
            px += 2.4
        state = cyc.update(f, ctx)
    assert state.always_in is AlwaysInDirection.AIL
    assert state.cycle in (BrooksCycle.TIGHT_CHANNEL, BrooksCycle.BREAKOUT)

    # 5 tight overlapping doji bars -> BARBWIRE forced no-trade
    for idx in range(36, 42):
        f = ctx.on_bar(_mk_bar(idx, px, px + 1.5, px - 1.5, px + (0.1 if idx % 2 == 0 else -0.1)))
        state = cyc.update(f, ctx)
    assert state.cycle is BrooksCycle.BARBWIRE


def test_l3_textbook_h2_pullback_l2_pullback_and_3_push_wedge() -> None:
    cfg = PaV21Config()
    ctx = ChartContext("BTCUSDT", cfg)
    bc = BarCounter()

    # Impulse up to 120, then 2-legged ABC pullback -> H1 then H2
    seq = [
        (0, 100, 110, 99, 109),
        (1, 109, 120, 108, 119),   # impulse high = 120
        (2, 119, 119, 115, 116),   # leg 1 down
        (3, 116, 119.5, 115.5, 118),  # breaks prev high (119) -> H1
        (4, 118, 118, 113, 114),   # leg 2 down
        (5, 114, 118.5, 113.5, 118),  # breaks prev high (118) -> H2!
    ]
    states = []
    for idx, o, h, l, c in seq:
        f = ctx.on_bar(_mk_bar(idx, o, h, l, c))
        states.append(bc.update(f, ctx))

    assert states[3].h_count == 1 and states[3].h_triggered_now is True
    assert states[5].h_count == 2 and states[5].h_triggered_now is True

    # 3-push rising wedge (3 confirmed minor swing highs: 130 -> 135 -> 140)
    wedge_seq = [
        (6, 118, 125, 117, 124),
        (7, 124, 130, 123, 129),   # push 1 high
        (8, 129, 129, 125, 126),
        (9, 126, 127, 124, 125),
        (10, 125, 131, 125, 130),
        (11, 130, 135, 129, 134),  # push 2 high
        (12, 134, 134, 130, 131),
        (13, 131, 132, 129, 130),
        (14, 130, 136, 130, 135),
        (15, 135, 140, 134, 139),  # push 3 high
        (16, 139, 139, 135, 136),
        (17, 136, 137, 133, 134),  # confirms push 3 minor high (lr=2)
    ]
    last_state = None
    for idx, o, h, l, c in wedge_seq:
        f = ctx.on_bar(_mk_bar(idx, o, h, l, c))
        last_state = bc.update(f, ctx)
    assert last_state is not None
    assert last_state.bull_push_count >= 3

    # Verify SingleTfOpposingLevelProvider returns only single-TF levels ahead of entry
    provider = SingleTfOpposingLevelProvider(ctx)
    assert provider.nearest_opposing_level(Side.LONG, Decimal("500")) is None
