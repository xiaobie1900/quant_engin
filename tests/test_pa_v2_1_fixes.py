"""Unit tests verifying Phase 1's 5 source-level fixes and per-symbol scoped config isolation."""

from decimal import Decimal

from quant_engine.config import StrategyProfileConfig
from quant_engine.domain.enums import (
    AssetClass,
    ExitMode,
    MarketRegime,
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
    InstrumentSpec,
    PositionContext,
    TradePlan,
)
from quant_engine.strategy.pa_v2_1 import (
    AlwaysInDirection,
    BarCounter,
    BrooksCycle,
    ChartContext,
    CycleState,
    MarketCycleEngine,
    PaV21Config,
    PaV21Engine,
    SwingPoint,
    TradingRangeState,
)
from quant_engine.strategy.pa_v2_1.setups import (
    BreakoutPullbackDetector,
    BrooksEvalContext,
    H2L2EmaDetector,
)
from quant_engine.strategy.ports import AdvisorActionKind


def _inst() -> InstrumentSpec:
    return InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")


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


def test_fix1_advisor_no_premature_tighten_and_post_entry_swing_trail() -> None:
    cfg = PaV21Config()
    assert cfg.enable_weak_ft_tighten is False
    assert cfg.enable_tr_fade is False

    engine = PaV21Engine("BTCUSDT", exec_tf=Timeframe.M15)
    for i in range(22):
        engine.on_exec_bar(_mk_bar(i, 100, 102, 98, 100.5), _inst(), f"s_{i}")

    plan = TradePlan(
        signal_id="fix1",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1700000000000 + 22 * Timeframe.M15.interval_ms,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("104.0"), cancel_if_price_breaks=Decimal("100.0")),
        initial_stop_loss=Decimal("99.0"),
        exit_policy=ExitPolicySpec(ExitMode.PARTIAL_THEN_TRAIL, enable_premise_invalidation=False),
        regime=MarketRegime.TREND_PULLBACK,
    )
    pos = PositionContext(
        position_id="p1",
        plan=plan,
        quantity=Decimal("0.1"),
        state=PositionState.OPEN_INITIAL,
        filled_qty=Decimal("0.1"),
        avg_entry_price=Decimal("104.0"),
        current_stop_loss=Decimal("99.0"),
        bars_held=1,
        open_ts=plan.ts_event,
        mfe_r=Decimal("0.1"),
    )
    # Small bear/doji follow-through bar on bar 1 MUST NOT tighten stop
    adv1 = engine.position_advisor.advise(pos, _mk_bar(23, 104.0, 104.2, 103.5, 103.8), _inst())
    assert adv1 is None

    # Pre-entry minor swing MUST NOT trigger trail even if breakeven_moved is True
    pos.breakeven_moved = True
    pos.state = PositionState.OPEN_TRAILING
    engine.ctx.new_minor_low = SwingPoint(10, plan.ts_event - 60000, Decimal("101.0"), False, False)
    adv_pre = engine.position_advisor.advise(pos, _mk_bar(23, 104.0, 104.2, 103.5, 103.8), _inst())
    assert adv_pre is None


def test_fix2_structure_first_protects_ail_from_tr_wipe() -> None:
    cfg = PaV21Config()
    ctx = ChartContext("BTCUSDT", cfg)
    cyc = MarketCycleEngine(cfg)
    for i in range(25):
        f = ctx.on_bar(_mk_bar(i, 100 + i * 0.2, 102 + i * 0.2, 99 + i * 0.2, 101 + i * 0.2))
        cyc.update(f, ctx)

    # Simulate AIL with ascending major lows (HL intact) while ctx.tr.active becomes True
    cyc.always_in = AlwaysInDirection.AIL
    ctx.major_lows.append(SwingPoint(5, 1000, Decimal("95.0"), False, True))
    ctx.major_lows.append(SwingPoint(15, 2000, Decimal("100.0"), False, True))
    ctx.tr = TradingRangeState(active=True, high=Decimal("108"), low=Decimal("101"), mid=Decimal("104.5"), upper_third=Decimal("105.6"), lower_third=Decimal("103.3"), height_atr=Decimal("3"), bars_in_range=6)

    f_pb = ctx.on_bar(_mk_bar(26, 104.0, 104.5, 102.0, 103.5))
    ctx.tr = TradingRangeState(active=True, high=Decimal("108"), low=Decimal("101"), mid=Decimal("104.5"), upper_third=Decimal("105.6"), lower_third=Decimal("103.3"), height_atr=Decimal("3"), bars_in_range=7)
    st = cyc.update(f_pb, ctx)
    assert st.always_in is AlwaysInDirection.AIL
    assert st.cycle is BrooksCycle.BROAD_CHANNEL


def test_fix3_h2_setup_armed_triggers_on_signal_bar_not_late_bar() -> None:
    cfg = PaV21Config()
    ctx = ChartContext("BTCUSDT", cfg)
    bc = BarCounter()

    # Warmup around 100, impulse to 112, leg 1 down, H1, leg 2 down (bull signal bar near EMA)
    seq = [
        (0, 100, 101, 99, 100.5),
    ] * 18
    for i in range(18):
        f = ctx.on_bar(_mk_bar(i, 100, 101, 99, 100.5))
        bc.update(f, ctx)

    pb_seq = [
        (18, 100.5, 108, 100, 107.5),
        (19, 107.5, 112, 107, 111.5),  # impulse high 112
        (20, 111.5, 111.5, 106, 107),  # leg 1 down
        (21, 107, 111.8, 106.5, 110),  # breaks prev high -> H1 (h_count=1)
        (22, 110, 110, 101, 102),      # leg 2 down into EMA
        (23, 101.2, 104.0, 100.8, 103.8),  # bull reversal signal bar near EMA (still below prev high 110!) -> h2_setup_armed!
    ]
    last_feat = None
    last_bc = None
    for idx, o, h, l, c in pb_seq:
        last_feat = ctx.on_bar(_mk_bar(idx, o, h, l, c))
        last_bc = bc.update(last_feat, ctx)

    assert last_feat is not None and last_bc is not None
    assert last_bc.h_count == 1
    assert last_bc.h2_setup_armed is True

    ctx.tr = TradingRangeState(active=False)
    ev = BrooksEvalContext(
        feat=last_feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "ok", 0, 0),
        bar_count=last_bc,
        cfg=cfg,
    )
    cand = H2L2EmaDetector().detect(ev)
    assert cand is not None and cand.side is Side.LONG


def test_fix4_breakout_pullback_dedup_consumes_major_swing_once() -> None:
    cfg = PaV21Config()
    ctx = ChartContext("BTCUSDT", cfg)
    for i in range(20):
        ctx.on_bar(_mk_bar(i, 100, 102, 98, 100.5))
    ctx.on_bar(_mk_bar(20, 101, 109, 100.5, 108.5))  # strong bull breakout bar > 104 + 0.2 ATR
    ctx.on_bar(_mk_bar(21, 108.5, 109.0, 106.0, 106.5))
    feat1 = ctx.on_bar(_mk_bar(22, 104.2, 107.8, 103.8, 107.5))
    ctx.tr = TradingRangeState(active=False)
    ctx.major_highs.append(SwingPoint(10, ctx.bars[10].ts_close, Decimal("104.0"), True, True))

    det = BreakoutPullbackDetector()
    ev1 = BrooksEvalContext(
        feat=feat1,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "bo", 1, 0),
        bar_count=BarCounter().update(feat1, ctx),
        cfg=cfg,
    )
    c1 = det.detect(ev1)
    assert c1 is not None and c1.side is Side.LONG
    # Second attempt on the exact same major swing must be deduplicated
    c2 = det.detect(ev1)
    assert c2 is None


def test_fix5_per_symbol_scoped_config_never_pollutes_pa_v2() -> None:
    cfg = StrategyProfileConfig(
        strategy_exec_tfs={
            "pa_v2.1:BTCUSDT": Timeframe.H1,
            "pa_v2.1:ETHUSDT": Timeframe.M30,
        },
        active_snapshots={
            "pa_v2.1:BTCUSDT": {"swing_target_r": "2.60", "enable_tr_fade": False},
            "pa_v2.1:ETHUSDT": {"swing_target_r": "2.20", "enable_mtr": True},
        },
    )
    # pa_v2.1 gets symbol-specific exec_tf and params
    assert cfg.resolve_exec_tf("pa_v2.1", "BTCUSDT") is Timeframe.H1
    assert cfg.resolve_exec_tf("pa_v2.1", "ETHUSDT") is Timeframe.M30
    btc_v21 = cfg.resolve_params("pa_v2.1", "BTCUSDT", AssetClass.CRYPTO_PERP)
    eth_v21 = cfg.resolve_params("pa_v2.1", "ETHUSDT", AssetClass.CRYPTO_PERP)
    assert btc_v21["swing_target_r"] == "2.60"
    assert eth_v21["swing_target_r"] == "2.20"

    # pa_v2 is 100% isolated from pa_v2.1 scoped overrides
    assert cfg.resolve_exec_tf("pa_v2", "BTCUSDT") is cfg.exec_tf
    btc_v2 = cfg.resolve_params("pa_v2", "BTCUSDT", AssetClass.CRYPTO_PERP)
    assert "swing_target_r" not in btc_v2
    assert "enable_tr_fade" not in btc_v2
