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


def test_v3_slow_ema_warmup_trend_stack_alignment_and_tf_risk_multipliers(tmp_path) -> None:
    """Verify V3 causal trend-stack guards, slow_ema cold-start warmup gate, tf_risk_multipliers, and warmup gap backfill."""
    from pathlib import Path
    import sys

    from quant_engine.config import AppConfig, RiskConfig
    from quant_engine.domain.enums import RiskDecision
    from quant_engine.domain.models import AccountState
    from quant_engine.risk.portfolio_gate import PortfolioRiskGate
    from quant_engine.storage.parquet_store import ParquetBarStore
    from quant_engine.strategy.pa_v2_1.setups.base import passes_trend_stack_filter

    # 1. require_slow_ema_warmup blocks signals before slow_ema_period bars are seeded
    cfg_warm = PaV21Config(
        slow_ema_period=40,
        slow_ema_filter_mode="trend_only",
        require_slow_ema_warmup=True,
        enable_bo_follow_through=True,
    )
    eng = PaV21Engine("BTCUSDT", Timeframe.H1, params=cfg_warm.to_dict())
    for i in range(30):
        b = _mk_bar(i, 100.0 + i, 103.0 + i, 99.5 + i, 102.8 + i, tf=Timeframe.H1)
        assert eng.on_exec_bar(b, _inst(), f"w_{i}") == []
    assert eng.ctx.slow_ema_value is None

    # 2. slow_ema_align_ema20 & min_ema_slope_atr enforce aligned stack & directional slope
    cfg_stack = PaV21Config(
        slow_ema_period=25,
        slow_ema_filter_mode="trend_only",
        slow_ema_align_ema20=True,
        min_ema_slope_atr=Decimal("0.05"),
    )
    # Falling sequence -> EMA20 < SlowEMA and negative slope, then 1 single spike above SlowEMA
    bars_down = [_mk_bar(i, 200.0 - i * 1.2, 201.0 - i * 1.2, 198.0 - i * 1.2, 198.5 - i * 1.2, tf=Timeframe.H1) for i in range(28)]
    bars_down.append(_mk_bar(28, 166.0, 196.0, 165.5, 195.0, tf=Timeframe.H1))
    ctx, feat = _seed_ctx(bars_down, cfg_stack)
    assert ctx.slow_ema_value is not None and ctx.ema_value is not None
    assert feat.bar.close > ctx.slow_ema_value
    assert ctx.ema_value < ctx.slow_ema_value  # Stack still bearish!
    ev = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "spike", 1, 0),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 0, 0),
        cfg=cfg_stack,
    )
    assert passes_trend_stack_filter(ev, Side.LONG) is False

    # 3. PortfolioRiskGate scales effective position size by tf_risk_multipliers (1h=0.45x vs 4h=1.10x)
    rcfg = RiskConfig(
        sizing_mode="fractional_kelly",
        kelly_fraction=Decimal("0.12"),
        kelly_min_risk_pct=Decimal("0.010"),
        kelly_max_risk_pct=Decimal("0.010"),
        tf_risk_multipliers={"1h": Decimal("0.45"), "4h": Decimal("1.10")},
        max_leverage=Decimal("10"),
    )
    gate = PortfolioRiskGate(rcfg, {"BTCUSDT": _inst()})
    acct = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))

    def _plan_for_tf(tf_lbl: str) -> TradePlan:
        return TradePlan(
            signal_id=f"sig_{tf_lbl}",
            symbol="BTCUSDT",
            side=Side.LONG,
            scenario_tag="H2_L2_EMA",
            source=SignalSource.PYTHON_PA,
            ts_event=1700000000000,
            entry_spec=EntrySpec(order_type=OrderType.LIMIT, entry_price=Decimal("50000")),
            initial_stop_loss=Decimal("49000"),
            exit_policy=ExitPolicySpec(exit_mode=ExitMode.FIXED_LIMIT_TP, take_profit_price=Decimal("53200")),
            regime=MarketRegime.TREND_PULLBACK,
            timeframe_pair=tf_lbl,
        )

    ev_1h = gate.evaluate(_plan_for_tf("1h"), acct, {}, current_price=Decimal("50000"), now_ts_ms=1700000000000)
    ev_4h = gate.evaluate(_plan_for_tf("4h"), acct, {}, current_price=Decimal("50000"), now_ts_ms=1700000000000)
    assert ev_1h.decision is RiskDecision.APPROVED and ev_4h.decision is RiskDecision.APPROVED
    # 1h risk = $10,000 * 1.0% * 0.45 = $45 -> qty 0.045; 4h risk = $10,000 * 1.0% * 1.10 = $110 -> qty 0.110
    assert ev_1h.approved_quantity == Decimal("0.045")
    assert ev_4h.approved_quantity == Decimal("0.110")

    # 4. Live warmup auto-backfill fills stale Parquet tail gaps cleanly
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import run_live_demo

    pq_store = ParquetBarStore(tmp_path / "pq")
    stale_bars = [_mk_bar(i, 100.0, 101.0, 99.0, 100.5, tf=Timeframe.M5) for i in range(10)]
    pq_store.write_bars("BTCUSDT", Timeframe.M5, stale_bars)
    gap_bars = [_mk_bar(i, 101.0, 102.0, 100.0, 101.5, tf=Timeframe.M5) for i in range(10, 16)]

    class _StubHistoryFetcher:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int, int]] = []

        def fetch_klines(self, symbol: str, start_ts_ms: int, end_ts_ms: int, timeframe: Timeframe = Timeframe.M5):
            self.calls.append((symbol, start_ts_ms, end_ts_ms))
            return [b for b in gap_bars if start_ts_ms <= b.ts_open <= end_ts_ms]

    stub = _StubHistoryFetcher()
    now_ms = gap_bars[-1].ts_close + 1000
    synced = run_live_demo.sync_warmup_bars_for_symbol(pq_store, stub, "BTCUSDT", target_warmup=16, now_ms=now_ms)
    assert len(stub.calls) == 1
    assert len(synced) == 16
    assert synced[-1].ts_open == gap_bars[-1].ts_open
    assert len(pq_store.read_bars("BTCUSDT", Timeframe.M5)) == 16

    app_cfg = AppConfig.from_yaml(Path(__file__).resolve().parents[1] / "config" / "settings.example.yaml")
    req_btc = run_live_demo.compute_required_warmup_5m_bars(
        app_cfg,
        strategy_id="pa_v2.1",
        symbol="BTCUSDT",
        inst=app_cfg.instrument_map()["BTCUSDT"],
        explicit_tfs=None,
        strat_level=None,
        requested_warmup=0,
    )
    assert req_btc == int(100 * (240 // 5) * 1.15)  # 4h EMA100 * 1.15 = 5520 > 1h EMA200 * 1.15 = 2760

    # 5. LiveTradingEngine.on_5m_bar heals mid-session WS gap in chronological order before processing newer bar
    import asyncio
    from quant_engine.live.engine import LiveTradingEngine

    class _DummyExec:
        def get_account_equity(self):
            return Decimal("10000")

        def get_positions(self):
            return []

        def get_open_orders(self, symbol=None):
            return []

    live_eng = LiveTradingEngine(config=app_cfg, executor=_DummyExec(), dry_run=True, strategy_id="pa_v2.1")  # type: ignore[arg-type]
    b0 = _mk_bar(0, 100.0, 101.0, 99.0, 100.5, tf=Timeframe.M5)
    b1 = _mk_bar(1, 100.5, 101.5, 100.0, 101.0, tf=Timeframe.M5)
    b2 = _mk_bar(2, 101.0, 102.0, 100.5, 101.5, tf=Timeframe.M5)
    b3 = _mk_bar(3, 101.5, 102.5, 101.0, 102.0, tf=Timeframe.M5)
    live_eng.warmup("BTCUSDT", [b0])

    seen_opens: list[int] = []
    orig_on_bar = live_eng._resamplers["BTCUSDT"].on_bar

    def _spy_on_bar(bar_in: Bar):
        seen_opens.append(bar_in.ts_open)
        return orig_on_bar(bar_in)

    live_eng._resamplers["BTCUSDT"].on_bar = _spy_on_bar  # type: ignore[method-assign]

    class _InlineGapFetcher:
        def fetch_klines(self, symbol: str, start_ts_ms: int, end_ts_ms: int, timeframe: Timeframe = Timeframe.M5):
            return [b for b in (b1, b2) if start_ts_ms <= b.ts_open <= end_ts_ms]

    live_eng._gap_fetcher = _InlineGapFetcher()  # type: ignore[assignment]
    # Push b3 (skipping b1, b2) as if WS reconnected ahead of REST fallback
    asyncio.run(live_eng.on_5m_bar(b3, source="WS"))
    assert seen_opens == [b1.ts_open, b2.ts_open, b3.ts_open]


def test_v4_small_tf_pa_filters_and_champion_config() -> None:
    """Verify V4 causal small-TF PA quality gates and YAML champion resolution."""
    from pathlib import Path

    from quant_engine.config import AppConfig
    from quant_engine.strategy.pa_v2_1.levels import SingleTfOpposingLevelProvider
    from quant_engine.strategy.pa_v2_1.setups.base import (
        BrooksSetupCandidate,
        BrooksSetupType,
        TradeStyle,
        is_valid_signal_bar,
        passes_trend_stack_filter,
    )
    from quant_engine.strategy.pa_v2_1.traders_equation import TradersEquationPlanner

    # 1. min_signal_body_ratio rejects weak pin bar and enforces body conviction
    cfg_body = PaV21Config(signal_bar_clv_min=Decimal("0.60"), min_signal_body_ratio=Decimal("0.45"))
    pin_bar = _mk_bar(0, 100.5, 101.0, 99.0, 100.9, tf=Timeframe.M30)  # body=0.4 / rng=2.0 = 0.20, lower wick=0.75
    strong_bar = _mk_bar(1, 100.0, 102.0, 99.8, 101.8, tf=Timeframe.M30)  # body=1.8 / rng=2.2 = 0.82
    ctx_b = ChartContext("BTCUSDT", cfg_body)
    f_pin = ctx_b.on_bar(pin_bar)
    f_strong = ctx_b.on_bar(strong_bar)
    assert is_valid_signal_bar(f_pin, Side.LONG, PaV21Config()) is True  # Default allows pin bar
    assert is_valid_signal_bar(f_pin, Side.LONG, cfg_body) is False
    assert is_valid_signal_bar(f_strong, Side.LONG, cfg_body) is True

    # 2. min_atr_pct, max_recent_overlap, and causal min_volume_ratio gates
    cfg_q = PaV21Config(
        min_atr_pct=Decimal("0.01"),
        max_recent_overlap=Decimal("0.70"),
        min_volume_ratio=Decimal("1.50"),
    )
    ctx_q = ChartContext("BTCUSDT", cfg_q)
    # Feed 20 quiet, high-overlap bars with volume=10
    for i in range(20):
        b = Bar(
            symbol="BTCUSDT",
            timeframe=Timeframe.M30,
            ts_open=1700000000000 + i * 1800000,
            ts_close=1700000000000 + (i + 1) * 1800000 - 1,
            open=Decimal("100.0"),
            high=Decimal("100.4"),
            low=Decimal("99.8"),
            close=Decimal("100.2"),
            volume=Decimal("10"),
            is_closed=True,
        )
        feat_q = ctx_q.on_bar(b)
    ev_q = BrooksEvalContext(
        feat=feat_q,
        ctx=ctx_q,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.TIGHT_CHANNEL, "ok", 2, 0),
        bar_count=BarCountState(1, 0, True, False, 0, 0, 0, 0),
        cfg=cfg_q,
    )
    assert passes_trend_stack_filter(ev_q, Side.LONG) is False  # Fails atr_pct, overlap, and volume_ratio

    # Causal volume ratio uses strictly prior bars: pushing a volume=25 bar gives ratio = 25 / 10 = 2.5
    vol_bar = Bar(
        symbol="BTCUSDT",
        timeframe=Timeframe.M30,
        ts_open=1700000000000 + 20 * 1800000,
        ts_close=1700000000000 + 21 * 1800000 - 1,
        open=Decimal("100.0"),
        high=Decimal("102.0"),
        low=Decimal("99.9"),
        close=Decimal("101.8"),
        volume=Decimal("25"),
        is_closed=True,
    )
    ctx_q.on_bar(vol_bar)
    assert ctx_q.recent_volume_ratio == Decimal("2.5")

    # 3. min_prior_win_rate & max_fee_r in TradersEquationPlanner
    cfg_l5 = PaV21Config(min_prior_win_rate=Decimal("0.55"), max_fee_r=Decimal("0.10"), min_ev_r=Decimal("0.0"))
    planner = TradersEquationPlanner(cfg_l5)
    opp = SingleTfOpposingLevelProvider(ctx_q, cfg=cfg_l5)
    # BROAD_CHANNEL H2_L2_EMA has prior wr_broad_pullback=0.52 < 0.55 -> rejected
    cand_broad = BrooksSetupCandidate(
        setup_type=BrooksSetupType.H2_L2_EMA,
        side=Side.LONG,
        signal_feat=ctx_q.features[-1],
        entry_order_type=OrderType.STOP_MARKET,
        sl_anchor=Decimal("99.5"),
        trade_style=TradeStyle.SWING,
        priority=Decimal("0.9"),
        rationale_code="TEST",
        rationale_summary="test",
    )
    plan_broad = planner.build_plan(
        cand_broad,
        ctx_q,
        CycleState(AlwaysInDirection.AIL, BrooksCycle.BROAD_CHANNEL, "broad", 0, 0),
        opp,
        _inst(),
        "snap_1",
        "30m",
    )
    assert plan_broad is None
    assert planner.rejected_reasons["LOW_WIN_RATE_H2_L2_EMA"] == 1

    # Tight SL triggering HIGH_FEE_R on TIGHT_CHANNEL (p_win=0.58 >= 0.55)
    cfg_fee = PaV21Config(min_prior_win_rate=Decimal("0.55"), max_fee_r=Decimal("0.001"), min_ev_r=Decimal("0.0"))
    planner_fee = TradersEquationPlanner(cfg_fee)
    plan_fee = planner_fee.build_plan(
        cand_broad,
        ctx_q,
        CycleState(AlwaysInDirection.AIL, BrooksCycle.TIGHT_CHANNEL, "tight", 2, 0),
        opp,
        _inst(),
        "snap_2",
        "30m",
    )
    assert plan_fee is None
    assert planner_fee.rejected_reasons["HIGH_FEE_R_H2_L2_EMA"] == 1

    # 4. Verify V4 champion YAML resolution (BTCUSDT has 30m/1h/4h and 30m risk multiplier 0.75)
    app_cfg = AppConfig.from_yaml(Path(__file__).resolve().parents[1] / "config" / "settings.example.yaml")
    btc_tfs = app_cfg.strategy.resolve_exec_tfs("pa_v2.1", "BTCUSDT")
    assert btc_tfs == [Timeframe.M30, Timeframe.H1, Timeframe.H4]
    btc_30m = app_cfg.strategy.resolve_params(
        "pa_v2.1",
        "BTCUSDT",
        app_cfg.instrument_map()["BTCUSDT"].asset_class,
        exec_tf=Timeframe.M30,
    )
    assert btc_30m["slow_ema_period"] == 400
    assert Decimal(str(btc_30m["min_signal_body_ratio"])) == Decimal("0.45")
    assert Decimal(str(btc_30m["max_recent_overlap"])) == Decimal("0.74")
    pa_risk = app_cfg.resolve_risk_config(None, strategy_id="pa_v2.1")
    assert pa_risk.tf_risk_multipliers["30m"] == Decimal("0.75")

