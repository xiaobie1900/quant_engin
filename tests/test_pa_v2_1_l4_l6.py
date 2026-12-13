"""M3 unit tests: positive & negative tests for all 9 Brooks setups, L5 Trader's Equation, L6 Advisor, and E2E SQLite backtest."""

from decimal import Decimal
from pathlib import Path

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import (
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
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.pa_v2_1 import (
    AlwaysInDirection,
    BarCountState,
    BarFeatures,
    BrooksCycle,
    ChartContext,
    CycleState,
    PaV21Config,
    PaV21Engine,
    SingleTfOpposingLevelProvider,
    SwingPoint,
    TradingRangeState,
    TradersEquationPlanner,
)
from quant_engine.strategy.pa_v2_1.setups import (
    BreakoutPullbackDetector,
    BrooksEvalContext,
    DoubleTopBottomDetector,
    FailedBreakoutDetector,
    FirstEmaGapDetector,
    H1L1TightDetector,
    H2L2EmaDetector,
    MtrDetector,
    TrFadeDetector,
    WedgeReversalDetector,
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


def _seed_ctx(bars: list[Bar], cfg: PaV21Config | None = None) -> tuple[ChartContext, BarFeatures]:
    ctx = ChartContext("BTCUSDT", cfg or PaV21Config())
    feat = None
    for b in bars:
        feat = ctx.on_bar(b)
    assert feat is not None
    return ctx, feat


def _bull_signal_bar(idx: int, base: float = 100.0) -> Bar:
    return _mk_bar(idx, base, base + 4.0, base - 0.5, base + 3.6)


def _bear_signal_bar(idx: int, base: float = 100.0) -> Bar:
    return _mk_bar(idx, base, base + 0.5, base - 4.0, base - 3.6)


def test_setup_1_h2_l2_ema_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(22)]
    bars.append(_bull_signal_bar(22, 100.2))
    ctx, feat = _seed_ctx(bars, cfg)
    det = H2L2EmaDetector()

    # Positive: AIL + BROAD_CHANNEL + h_count=2 triggered near EMA
    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "ok", 0, 0),
        bar_count=BarCountState(2, 0, True, False, 2, 0, 1, 0),
        cfg=cfg,
    )
    ctx.tr = TradingRangeState(active=False)
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.LONG

    # Negative: h_count == 1 (not H2)
    ev_neg = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "ok", 0, 0),
        bar_count=BarCountState(1, 0, True, False, 1, 0, 1, 0),
        cfg=cfg,
    )
    assert det.detect(ev_neg) is None


def test_setup_2_h1_l1_tight_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100 + i * 0.5, 102 + i * 0.5, 99 + i * 0.5, 101 + i * 0.5) for i in range(22)]
    bars.append(_bull_signal_bar(22, 118.0))  # strictly above EMA
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    det = H1L1TightDetector()

    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.TIGHT_CHANNEL, "ok", 1, 0, bars_since_breakout=3),
        bar_count=BarCountState(1, 0, True, False, 1, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.LONG

    # Negative: wrong cycle (TRADING_RANGE)
    ev_neg = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.TRADING_RANGE, "tr", 0, 0),
        bar_count=BarCountState(1, 0, True, False, 1, 0, 1, 0),
        cfg=cfg,
    )
    assert det.detect(ev_neg) is None


def test_setup_3_first_ema_gap_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(22)]
    bars.append(_mk_bar(22, 100.2, 104.0, 99.5, 103.5))  # touches EMA (~100.5) and closes above
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    det = FirstEmaGapDetector()

    # Positive: prev_bull_gap_streak >= 20 and just touched EMA
    ctx.prev_bull_gap_streak = 22
    ctx.bars_since_bull_gap_streak = 0
    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.TIGHT_CHANNEL, "ok", 1, 0, bars_since_breakout=3),
        bar_count=BarCountState(1, 0, True, False, 1, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.LONG

    # Negative: streak < 20
    ctx.prev_bull_gap_streak = 10
    assert det.detect(ev_pos) is None


def test_setup_4_breakout_pullback_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(20)]
    bars.append(_mk_bar(20, 101, 108, 100.5, 107.5))  # broke above 104
    bars.append(_mk_bar(21, 107.5, 108.5, 106.0, 106.5))
    bars.append(_mk_bar(22, 104.2, 107.8, 103.8, 107.4))  # retested 104 and closed above
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    ctx.major_highs.append(SwingPoint(10, bars[10].ts_close, Decimal("104.0"), True, True))
    det = BreakoutPullbackDetector()

    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "bo", 1, 0),
        bar_count=BarCountState(1, 0, True, False, 1, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.LONG

    # Negative: no major high broken
    ctx.major_highs.clear()
    assert det.detect(ev_pos) is None


def test_setup_5_failed_breakout_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 105, 95, 101 if i % 2 == 0 else 99) for i in range(22)]
    bars.append(_mk_bar(22, 104.5, 108.0, 104.0, 106.5))  # poked above ref_high=105
    bars.append(_mk_bar(23, 106.5, 107.0, 102.0, 102.5))  # snapped back below 105 in upper third
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(
        active=True,
        high=Decimal("108"),
        low=Decimal("95"),
        mid=Decimal("101.5"),
        upper_third=Decimal("102.0"),
        lower_third=Decimal("99.0"),
        height_atr=Decimal("3.0"),
        bars_in_range=8,
    )
    det = FailedBreakoutDetector()
    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.NEUTRAL, BrooksCycle.TRADING_RANGE, "tr", 0, 0),
        bar_count=BarCountState(0, 1, False, True, 0, 1, 0, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.SHORT

    # Negative: cycle is BREAKOUT instead of TRADING_RANGE
    ev_neg = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "bo", 2, 0),
        bar_count=BarCountState(0, 1, False, True, 0, 1, 0, 0),
        cfg=cfg,
    )
    assert det.detect(ev_neg) is None


def test_setup_6_tr_fade_positive_and_middle_third_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 106, 94, 100) for i in range(22)]
    # Bar in lower third (94..98) with bull signal bar
    bars.append(_mk_bar(22, 95.0, 97.6, 94.5, 97.4))
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(
        active=True,
        high=Decimal("106"),
        low=Decimal("94"),
        mid=Decimal("100"),
        upper_third=Decimal("102"),
        lower_third=Decimal("98"),
        height_atr=Decimal("3.0"),
        bars_in_range=8,
    )
    det = TrFadeDetector()
    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.NEUTRAL, BrooksCycle.TRADING_RANGE, "tr", 0, 0),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 0, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.LONG and cand.entry_order_type is OrderType.LIMIT

    # Negative: bar in middle third (close=100) must be rejected by Brooks discipline
    feat_mid = ctx.on_bar(_mk_bar(23, 99.0, 101.2, 98.8, 101.0))
    ctx.tr = TradingRangeState(
        active=True,
        high=Decimal("106"),
        low=Decimal("94"),
        mid=Decimal("100"),
        upper_third=Decimal("102"),
        lower_third=Decimal("98"),
        height_atr=Decimal("3.0"),
        bars_in_range=9,
    )
    ev_mid = BrooksEvalContext(
        feat=feat_mid,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.NEUTRAL, BrooksCycle.TRADING_RANGE, "tr", 0, 0),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 0, 0),
        cfg=cfg,
    )
    assert det.detect(ev_mid) is None


def test_setup_7_wedge_reversal_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(22)]
    bars.append(_bear_signal_bar(22, 110.0))
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    ctx.bull_channel_overshoot = True
    det = WedgeReversalDetector()

    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "bc", 0, 0),
        bar_count=BarCountState(0, 1, False, True, 0, 1, 3, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.SHORT

    # Negative: only 2 pushes (not 3-push wedge)
    ev_neg = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "bc", 0, 0),
        bar_count=BarCountState(0, 1, False, True, 0, 1, 2, 0),
        cfg=cfg,
    )
    assert det.detect(ev_neg) is None


def test_setup_8_double_top_bottom_positive_and_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(22)]
    bars.append(_mk_bar(22, 99.0, 102.5, 98.2, 102.2))  # tests prior low 98.0
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    ctx.minor_lows.append(SwingPoint(10, bars[10].ts_close, Decimal("98.0"), False, False))
    det = DoubleTopBottomDetector()

    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "bc", 0, 0),
        bar_count=BarCountState(2, 0, True, False, 2, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.LONG

    # Negative: prior low too far away (no double bottom)
    ctx.minor_lows.clear()
    ctx.minor_lows.append(SwingPoint(10, bars[10].ts_close, Decimal("80.0"), False, False))
    assert det.detect(ev_pos) is None


def test_setup_9_mtr_positive_and_first_entry_negative() -> None:
    cfg = PaV21Config()
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(22)]
    bars.append(_bear_signal_bar(22, 108.0))
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    ctx.bull_trendline_broken = True
    ctx.major_highs.append(SwingPoint(12, bars[12].ts_close, Decimal("112.0"), True, True))
    det = MtrDetector()

    # Positive: trendline broken + LH + 2nd entry (l_count=2)
    ev_pos = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "bc", 0, 0),
        bar_count=BarCountState(0, 2, False, True, 0, 2, 2, 0),
        cfg=cfg,
    )
    cand = det.detect(ev_pos)
    assert cand is not None and cand.side is Side.SHORT

    # Negative: first entry only (l_count == 1) -> MUST reject!
    ev_first = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "bc", 0, 0),
        bar_count=BarCountState(0, 1, False, True, 0, 1, 2, 0),
        cfg=cfg,
    )
    assert det.detect(ev_first) is None


def test_l5_traders_equation_and_l6_advisor_and_e2e_sqlite(tmp_path: Path) -> None:
    # 1. L5 Trader's Equation rejects negative EV and approves positive EV with zero HTF text
    cfg = PaV21Config(wr_broad_pullback=Decimal("0.20"))  # Artificially low P -> negative EV
    bars = [_mk_bar(i, 100, 102, 98, 100.5) for i in range(22)]
    bars.append(_bull_signal_bar(22, 100.2))
    ctx, feat = _seed_ctx(bars, cfg)
    ctx.tr = TradingRangeState(active=False)
    det = H2L2EmaDetector()
    ev = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "bc", 0, 0),
        bar_count=BarCountState(2, 0, True, False, 2, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev)
    assert cand is not None
    planner_low = TradersEquationPlanner(cfg)
    plan_rej = planner_low.build_plan(
        cand, ctx, ev.cycle_state, SingleTfOpposingLevelProvider(ctx), _inst(), "snap1", "15m"
    )
    assert plan_rej is None
    assert sum(planner_low.rejected_reasons.values()) == 1

    # Positive EV with normal config
    planner_ok = TradersEquationPlanner(PaV21Config())
    plan_ok = planner_ok.build_plan(
        cand, ctx, ev.cycle_state, SingleTfOpposingLevelProvider(ctx), _inst(), "snap1", "15m"
    )
    assert plan_ok is not None
    assert plan_ok.rationale is not None
    summary = plan_ok.rationale.signal.summary
    assert "交易者方程" in summary
    assert "1H" not in summary and "大周期" not in summary

    # 2. L6 Advisor time stop & BE move
    engine = PaV21Engine("BTCUSDT", exec_tf=Timeframe.M15)
    for b in bars:
        engine.on_exec_bar(b, _inst(), f"s_{b.ts_close}")
    pos_ctx = PositionContext(
        position_id="p1",
        plan=plan_ok,
        quantity=Decimal("0.1"),
        state=PositionState.OPEN_INITIAL,
        filled_qty=Decimal("0.1"),
        avg_entry_price=Decimal("104.0"),
        current_stop_loss=Decimal("99.0"),
        bars_held=25,
        mfe_r=Decimal("0.2"),
    )
    adv_ts = engine.position_advisor.advise(pos_ctx, _mk_bar(23, 104, 105, 103.5, 104.2), _inst())
    assert adv_ts is not None and adv_ts.action is AdvisorActionKind.EXIT_NOW and "TIME_STOP" in adv_ts.reason_code

    pos_ctx.bars_held = 4
    pos_ctx.mfe_r = Decimal("1.4")
    adv_be = engine.position_advisor.advise(pos_ctx, _mk_bar(24, 104.5, 108, 104.2, 107.8), _inst())
    assert adv_be is not None and adv_be.action is AdvisorActionKind.MOVE_TO_BE

    # 3. E2E BacktestRunner + SQLiteStore persistence with per-bar cycle snapshots
    db_path = tmp_path / "pa21_test.db"
    store = SQLiteStore(db_path)
    try:
        # Generate 180 5m bars (60 15m bars) with an uptrend + pullback
        synth_5m: list[Bar] = []
        px = 50000.0
        for i in range(180):
            step = 30.0 if (i % 24) < 16 else -25.0
            o = px
            c = px + step
            h = max(o, c) + 20.0
            l = min(o, c) - 20.0
            synth_5m.append(_mk_bar(i, o, h, l, c, Timeframe.M5))
            px = c
        runner = BacktestRunner(
            instrument=_inst(),
            risk_config=RiskConfig(),
            strategy_id="pa_v2.1",
            exec_tf=Timeframe.M15,
            ctx_tf=None,
            store=store,
            check_same_bar_sl=True,
        )
        rep = runner.run(synth_5m, run_id="test_pa21_run")
        assert rep.strategy_id == "pa_v2.1"
        assert rep.timeframe_label == "15m"
        snaps = store.list_context_snapshots("test_pa21_run", "BTCUSDT")
        assert len(snaps) >= 50
        assert "always_in" in snaps[-1].indicators
        assert "brooks_cycle" in snaps[-1].indicators
    finally:
        store.close()
