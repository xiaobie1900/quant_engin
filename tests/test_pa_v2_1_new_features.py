"""Unit tests for PA_V2.1 P2 enhancements: SL geometry, opposing cap, execution modes, trailing, and 2 new setups."""

from decimal import Decimal

from quant_engine.domain.enums import (
    ExitMode,
    MarketRegime,
    OrderType,
    PositionState,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import Bar, EntrySpec, ExitPolicySpec, InstrumentSpec, PositionContext, TradePlan
from quant_engine.strategy.pa_v2_1.bar_count import BarCountState
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext, KeyLevel, TradingRangeState
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle, CycleState
from quant_engine.strategy.pa_v2_1.engine import PaV21Engine
from quant_engine.strategy.pa_v2_1.levels import SingleTfOpposingLevelProvider
from quant_engine.strategy.pa_v2_1.setups import (
    BoFollowThroughDetector,
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupType,
    TrBreakoutDetector,
    TradeStyle,
)
from quant_engine.strategy.pa_v2_1.traders_equation import TradersEquationPlanner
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


def _seed_ctx(bars: list[Bar], cfg: PaV21Config) -> tuple[ChartContext, object]:
    ctx = ChartContext("BTCUSDT", cfg)
    feat = None
    for b in bars:
        feat = ctx.on_bar(b)
    assert feat is not None
    return ctx, feat


def test_bo_follow_through_detector_positive_and_negative() -> None:
    cfg = PaV21Config(enable_bo_follow_through=True, use_measured_move_target=True)
    bars = [_mk_bar(i, 100.0, 101.0, 99.0, 100.2) for i in range(20)]
    # Strong bull breakout bar clearing prior high (101.0)
    bars.append(_mk_bar(20, 100.5, 103.2, 100.4, 103.0))
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)

    det = BoFollowThroughDetector()
    ev_ok = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "bo", 2, 0, bars_since_breakout=0),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_ok)
    assert cand is not None
    assert cand.setup_type is BrooksSetupType.BO_FOLLOW_THROUGH
    assert cand.side is Side.LONG
    assert cand.target_hint is not None and cand.target_hint > feat.bar.close

    # Negative: bars_since_breakout > 1
    ev_late = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "bo", 2, 0, bars_since_breakout=2),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 1, 0),
        cfg=cfg,
    )
    assert det.detect(ev_late) is None


def test_tr_breakout_detector_uses_prev_tr_strictly() -> None:
    cfg = PaV21Config(
        enable_tr_breakout=True,
        tr_bo_min_bars_in_range=6,
        tr_bo_min_close_beyond_atr=Decimal("0.15"),
        use_measured_move_target=True,
    )
    bars = [_mk_bar(i, 100.0, 102.0, 98.0, 100.1 if i % 2 == 0 else 99.9) for i in range(25)]
    ctx, _ = _seed_ctx(bars, cfg)
    # Manually simulate mature TR active on previous bar, then feed a decisive breakout bar
    ctx.tr = TradingRangeState(
        active=True,
        high=Decimal("102.0"),
        low=Decimal("98.0"),
        mid=Decimal("100.0"),
        upper_third=Decimal("100.67"),
        lower_third=Decimal("99.33"),
        height_atr=Decimal("2.0"),
        bars_in_range=10,
    )
    bo_bar = _mk_bar(25, 101.8, 105.0, 101.5, 104.8)
    feat = ctx.on_bar(bo_bar)
    # prev_tr must retain the pre-breakout box
    assert ctx.prev_tr.active and ctx.prev_tr.bars_in_range == 10

    det = TrBreakoutDetector()
    ev = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "tr_bo", 1, 0, bars_since_breakout=0),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev)
    assert cand is not None
    assert cand.setup_type is BrooksSetupType.TR_BREAKOUT
    assert cand.side is Side.LONG
    assert cand.target_hint == Decimal("106.0")  # prev_tr.high (102) + height (4)


def test_sl_geometry_entry_modes_swing_fixed_tp_and_opposing_cap() -> None:
    cfg = PaV21Config(
        min_sl_atr=Decimal("1.50"),
        max_sl_atr=Decimal("4.00"),
        opposing_cap_mode="skip_with_trend",
        opposing_min_touches=3,
        entry_order_mode="limit_pullback",
        limit_entry_retrace=Decimal("0.40"),
        swing_exit_mode="fixed_tp",
        swing_target_r=Decimal("2.50"),
        min_ev_r=Decimal("-0.50"),
    )
    bars = [_mk_bar(i, 100.0, 102.0, 98.0, 100.5) for i in range(20)]
    bars.append(_mk_bar(20, 100.5, 103.0, 100.0, 102.8))
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    # Add a single-touch resistance right above entry (should be skipped in skip_with_trend mode!)
    ctx.key_levels.append(
        KeyLevel("SW1", Decimal("104.0"), Decimal("103.5"), Decimal("104.5"), is_resistance=True, touch_count=1)
    )
    cs = CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "trend", 0, 0)
    provider = SingleTfOpposingLevelProvider(ctx, cfg=cfg, cycle_getter=lambda: cs)
    assert provider.nearest_opposing_level(Side.LONG, Decimal("102.0")) is None

    planner = TradersEquationPlanner(cfg)
    cand = BrooksSetupCandidate(
        setup_type=BrooksSetupType.H2_L2_EMA,
        side=Side.LONG,
        signal_feat=feat,
        entry_order_type=OrderType.STOP_MARKET,
        sl_anchor=Decimal("100.0"),
        trade_style=TradeStyle.SWING,
        priority=Decimal("0.93"),
        rationale_code="TEST",
        rationale_summary="test",
    )
    plan = planner.build_plan(cand, ctx, cs, provider, _inst(), "s1", "15m")
    assert plan is not None
    assert plan.entry_spec.order_type is OrderType.LIMIT
    assert plan.entry_spec.entry_price < feat.bar.close
    assert plan.exit_policy.exit_mode is ExitMode.FIXED_LIMIT_TP
    # SL floor enforced at >= 1.50 * ATR
    assert plan.stop_distance >= (ctx.atr_value * Decimal("1.50") - Decimal("0.2"))

    # max_sl_atr rejection check
    cfg_tight_max = PaV21Config(max_sl_atr=Decimal("0.30"), min_ev_r=Decimal("-0.50"))
    planner2 = TradersEquationPlanner(cfg_tight_max)
    assert planner2.build_plan(cand, ctx, cs, provider, _inst(), "s2", "15m") is None
    assert planner2.rejected_reasons["SL_TOO_WIDE"] == 1


def test_advisor_atr_and_ema_trailing_and_ai_flip_split() -> None:
    cfg = PaV21Config(
        trail_mode="atr",
        trail_atr_mult=Decimal("1.20"),
        enable_strong_reversal_exit=True,
        enable_ai_flip_exit=False,
        be_trigger_r=Decimal("1.00"),
    )
    eng = PaV21Engine("BTCUSDT", Timeframe.M15, params=cfg.to_dict())
    bars = [_mk_bar(i, 100.0 + i * 0.5, 102.0 + i * 0.5, 99.0 + i * 0.5, 101.0 + i * 0.5) for i in range(25)]
    for b in bars:
        eng._ensure_bar_analyzed(b)

    plan = TradePlan(
        signal_id="sig_1",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=bars[18].ts_close,
        entry_spec=EntrySpec(order_type=OrderType.STOP_MARKET, entry_price=Decimal("105.0")),
        initial_stop_loss=Decimal("100.0"),
        exit_policy=ExitPolicySpec(exit_mode=ExitMode.PARTIAL_THEN_TRAIL),
        regime=MarketRegime.TREND_PULLBACK,
    )
    pos_ctx = PositionContext(
        position_id="pos_1",
        plan=plan,
        state=PositionState.OPEN_TRAILING,
        quantity=Decimal("1"),
        filled_qty=Decimal("1"),
        avg_entry_price=Decimal("105.0"),
        current_stop_loss=Decimal("105.5"),
        open_ts=bars[18].ts_close,
        bars_held=5,
        mfe_r=Decimal("2.0"),
        breakeven_moved=True,
    )
    # Even if Always-In were AIS, enable_ai_flip_exit=False prevents premature AI flip exit; ATR trail fires
    advice = eng.position_advisor.advise(pos_ctx, bars[-1], _inst())
    assert advice is not None
    assert advice.action is AdvisorActionKind.TRAIL_TO
    assert advice.reason_code == "ADVISOR_ATR_TRAIL"
    assert advice.target_price is not None and advice.target_price > pos_ctx.current_stop_loss
