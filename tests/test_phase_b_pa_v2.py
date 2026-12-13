"""Phase B unit tests: PA_V2 structure/scorer/setups, OMS partial LIMIT TP & swing trail, friction gate."""

from decimal import Decimal
from pathlib import Path

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import (
    CloseReason,
    ExitMode,
    MarketCycle,
    MarketRegime,
    OrderPurpose,
    OrderType,
    PositionState,
    RiskDecision,
    Side,
    SignalSource,
    StructureState,
    Timeframe,
    TrailMode,
)
from quant_engine.domain.models import (
    AccountState,
    Bar,
    DecisionRationale,
    EntrySpec,
    ExitPolicySpec,
    FillEvent,
    InstrumentSpec,
    PlanRationale,
    TradePlan,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.htf_context import KeyZoneRegistry
from quant_engine.strategy.pa_v2 import (
    EnhancedKeyZoneRegistry,
    PaV2Engine,
    SignalBarScorer,
    StructureTracker,
)
from quant_engine.strategy.pa_v2.setups import H2L2PullbackDetector, SetupContext


def _bar(
    idx: int,
    o: str,
    h: str,
    l: str,
    c: str,
    tf: Timeframe = Timeframe.M15,
) -> Bar:
    ts_open = 1700000000000 + idx * tf.interval_ms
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


def test_structure_tracker_bos_and_choch() -> None:
    tracker = StructureTracker(left_right=2)
    # Build a confirmed swing low at 95, swing high at 110, then break above 110 (BOS_UP), then break below 95 (CHOCH_DOWN)
    bars = [
        _bar(0, "100", "102", "99", "101", Timeframe.H1),
        _bar(1, "101", "102", "97", "98", Timeframe.H1),
        _bar(2, "98", "99", "95", "96", Timeframe.H1),    # pivot low 95
        _bar(3, "96", "101", "96", "100", Timeframe.H1),
        _bar(4, "100", "105", "99", "104", Timeframe.H1), # confirms swing low 95
        _bar(5, "104", "108", "103", "107", Timeframe.H1),
        _bar(6, "107", "110", "106", "109", Timeframe.H1), # pivot high 110
        _bar(7, "109", "109", "105", "106", Timeframe.H1),
        _bar(8, "106", "107", "102", "103", Timeframe.H1), # confirms swing high 110
        _bar(9, "103", "112", "103", "111", Timeframe.H1), # BOS_UP above 110
    ]
    for b in bars:
        tracker.on_bar(b)
    assert tracker.last_swing_low is not None and tracker.last_swing_low.price == Decimal("95")
    assert tracker.last_swing_high is not None and tracker.last_swing_high.price == Decimal("110")
    assert tracker.state is StructureState.BULL_STRUCTURE
    assert tracker.last_event == "BOS_UP"

    # Now close below swing low 95 -> CHOCH_DOWN
    tracker.on_bar(_bar(10, "111", "111", "93", "94", Timeframe.H1))
    assert tracker.state is StructureState.TRANSITION_CHOCH
    assert tracker.last_event == "CHOCH_DOWN"
    assert tracker.trend_bias is Side.SHORT


def test_signal_bar_scorer_quality_gates() -> None:
    scorer = SignalBarScorer()
    atr = Decimal("100")

    # Strong bullish trend bar
    good = scorer.score(_bar(0, "1000", "1110", "995", "1100"), Side.LONG, atr)
    assert good.passed is True
    assert good.is_trend_bar is True
    assert good.score > Decimal("0.7")

    # Pin bar with long lower rejection wick
    pin = scorer.score(_bar(1, "1060", "1100", "990", "1085"), Side.LONG, atr)
    assert pin.passed is True
    assert pin.is_pin_bar is True

    # Noise bar (too small vs ATR)
    noise = scorer.score(_bar(2, "1000", "1015", "995", "1012"), Side.LONG, atr)
    assert noise.passed is False
    assert noise.reject_reason == "BAR_TOO_SMALL_NOISE"

    # Climax bar (too large vs ATR)
    climax = scorer.score(_bar(3, "1000", "1300", "990", "1290"), Side.LONG, atr)
    assert climax.passed is False
    assert climax.reject_reason == "BAR_TOO_LARGE_CLIMAX"

    # Weak CLV (closes near low for a LONG setup)
    weak = scorer.score(_bar(4, "1000", "1100", "990", "1010"), Side.LONG, atr)
    assert weak.passed is False
    assert weak.reject_reason == "WEAK_CLV"


def test_h2_l2_pullback_detector_identifies_two_legs() -> None:
    detector = H2L2PullbackDetector(allow_h1_in_strong_trend=False)
    # Construct a 2-leg ABC pullback toward EMA20=1000
    bars = [
        _bar(0, "1020", "1040", "1018", "1038"),
        _bar(1, "1038", "1039", "1020", "1022"), # Leg 1 down
        _bar(2, "1022", "1032", "1021", "1030"), # Bounce (resume)
        _bar(3, "1030", "1031", "1010", "1012"), # Leg 2 down
        _bar(4, "1012", "1014", "998", "1002"),  # Touches EMA 1000
        _bar(5, "1002", "1022", "1000", "1020"), # Bullish signal bar
    ]
    ctx = SetupContext(
        symbol="BTCUSDT",
        exec_tf=Timeframe.M15,
        ctx_tf=Timeframe.H1,
        cycle=MarketCycle.BROAD_CHANNEL,
        structure_state=StructureState.BULL_STRUCTURE,
        trend_bias=Side.LONG,
        structure=StructureTracker(),
        registry=EnhancedKeyZoneRegistry(),
        ctx_bars=[],
        exec_bars=bars,
        ema_ctx=Decimal("980"),
        atr_ctx=Decimal("80"),
        ema_exec=Decimal("1005"),
        atr_exec=Decimal("20"),
    )
    cand = detector.detect(bars[-1], ctx)
    assert cand is not None
    assert cand.side is Side.LONG
    assert cand.rationale_code == "H2_PULLBACK_LONG"
    assert "H2_PULLBACK" in cand.tags

    # Selective HTF Scenario 2: block buying in top 25% of ContextTF trading range
    ctx_at_top = SetupContext(
        symbol="BTCUSDT",
        exec_tf=Timeframe.M15,
        ctx_tf=Timeframe.H1,
        cycle=MarketCycle.BROAD_CHANNEL,
        structure_state=StructureState.BULL_STRUCTURE,
        trend_bias=Side.LONG,
        structure=StructureTracker(),
        registry=EnhancedKeyZoneRegistry(),
        ctx_bars=[],
        exec_bars=bars,
        ema_ctx=Decimal("980"),
        atr_ctx=Decimal("80"),
        ema_exec=Decimal("1005"),
        atr_exec=Decimal("20"),
        ctx_structure_state=StructureState.RANGE_BOUND,
        htf_range_high=Decimal("1030"),
        htf_range_low=Decimal("930"),  # top 25% starts at 1005; bar.close=1020 is inside top 25%
    )
    assert detector.detect(bars[-1], ctx_at_top) is None

    # Selective HTF Scenario 4: HTF alignment adds soft score_bonus and HTF_ALIGNED tag
    ctx_aligned = SetupContext(
        symbol="BTCUSDT",
        exec_tf=Timeframe.M15,
        ctx_tf=Timeframe.H1,
        cycle=MarketCycle.BROAD_CHANNEL,
        structure_state=StructureState.BULL_STRUCTURE,
        trend_bias=Side.LONG,
        structure=StructureTracker(),
        registry=EnhancedKeyZoneRegistry(),
        ctx_bars=[],
        exec_bars=bars,
        ema_ctx=Decimal("980"),
        atr_ctx=Decimal("80"),
        ema_exec=Decimal("1005"),
        atr_exec=Decimal("20"),
        ctx_structure_state=StructureState.BULL_STRUCTURE,
        ctx_trend_bias=Side.LONG,
    )
    cand_aligned = detector.detect(bars[-1], ctx_aligned)
    assert cand_aligned is not None
    assert cand_aligned.score_bonus > Decimal("0")
    assert "HTF_ALIGNED" in cand_aligned.tags

    # Hard counter-HTF guard: block LONG H2/L2 against established BEAR ContextTF trend
    ctx_counter = SetupContext(
        symbol="BTCUSDT",
        exec_tf=Timeframe.M15,
        ctx_tf=Timeframe.H1,
        cycle=MarketCycle.BROAD_CHANNEL,
        structure_state=StructureState.BULL_STRUCTURE,
        trend_bias=Side.LONG,
        structure=StructureTracker(),
        registry=EnhancedKeyZoneRegistry(),
        ctx_bars=[],
        exec_bars=bars,
        ema_ctx=Decimal("980"),
        atr_ctx=Decimal("80"),
        ema_exec=Decimal("1005"),
        atr_exec=Decimal("20"),
        ctx_structure_state=StructureState.BEAR_STRUCTURE,
        ctx_trend_bias=Side.SHORT,
    )
    assert detector.detect(bars[-1], ctx_counter) is None


def test_oms_partial_limit_tp_and_structure_swing_trail() -> None:
    inst = {"BTCUSDT": InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))}
    oms = PositionManager(inst)
    rationale = PlanRationale(
        signal=DecisionRationale(code="H2_PULLBACK_LONG", summary="二次回调做多"),
        entry=DecisionRationale(code="STOP_CONFIRM_BREAK", summary="信号K突破挂单"),
        stop_loss=DecisionRationale(code="SL_STRUCTURAL_ATR_BUFFER", summary="结构止损"),
        take_profit=DecisionRationale(code="PARTIAL_LIMIT_AND_SWING_TRAIL", summary="分批限价+结构追踪"),
        signal_bar_score=Decimal("0.85"),
    )
    plan = TradePlan(
        signal_id="pa2_s1",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_PULLBACK",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49500"),
        exit_policy=ExitPolicySpec(
            exit_mode=ExitMode.PARTIAL_THEN_TRAIL,
            partial_close_pct=Decimal("0.5"),
            partial_tp_price=Decimal("50750"),
            use_limit_partial_tp=True,
            be_trigger_r=Decimal("1.2"),
            be_fee_buffer_r=Decimal("0.08"),
            trail_mode=TrailMode.STRUCTURE_SWING,
            premise_invalid_bars=2,
        ),
        regime=MarketRegime.TREND_PULLBACK,
        strategy_id="pa_v2",
        strategy_version="2.0",
        timeframe_pair="15m+1h",
        rationale=rationale,
    )
    ctx, entry_ord = oms.submit_plan(plan, Decimal("0.200"), 1000)
    assert entry_ord.reason_code == "STOP_CONFIRM_BREAK"

    # Entry fills -> should emit BOTH INITIAL_SL (0.200) and server-side partial LIMIT_TP (0.100 @ 50750)
    new_orders, _, _ = oms.on_fill(
        FillEvent(
            client_order_id=entry_ord.client_order_id,
            exchange_order_id="ex1",
            position_id=ctx.position_id,
            symbol="BTCUSDT",
            purpose=OrderPurpose.ENTRY,
            side=Side.LONG,
            order_type=OrderType.STOP_MARKET,
            fill_price=Decimal("50000"),
            quantity=Decimal("0.200"),
            fee=Decimal("5"),
            fee_asset="USDT",
            ts_event=1000,
        )
    )
    assert len(new_orders) == 2
    sl_ord = next(o for o in new_orders if o.purpose is OrderPurpose.INITIAL_SL)
    tp_ord = next(o for o in new_orders if o.purpose is OrderPurpose.LIMIT_TP)
    assert tp_ord.order_type is OrderType.LIMIT
    assert tp_ord.quantity == Decimal("0.100")
    assert tp_ord.price == Decimal("50750")
    assert tp_ord.reason_code == "PARTIAL_LIMIT_TP"

    # Single adverse bar should NOT trigger PA_V2 premise invalidation (needs 2 consecutive)
    adv1 = _bar(1, "50000", "50010", "49800", "49820")
    orders_adv1, _ = oms.on_bar(adv1, [adv1])
    assert orders_adv1 == []
    assert ctx.state is PositionState.OPEN_INITIAL

    # Partial LIMIT TP fills -> resizes remaining SL to 0.100 and moves SL to BE + fee buffer (50040)
    trail_orders, cancels, trade = oms.on_fill(
        FillEvent(
            client_order_id=tp_ord.client_order_id,
            exchange_order_id="ex2",
            position_id=ctx.position_id,
            symbol="BTCUSDT",
            purpose=OrderPurpose.LIMIT_TP,
            side=Side.SHORT,
            order_type=OrderType.LIMIT,
            fill_price=Decimal("50750"),
            quantity=Decimal("0.100"),
            fee=Decimal("1"),
            fee_asset="USDT",
            ts_event=2000,
        )
    )
    assert trade is None
    assert ctx.state is PositionState.OPEN_TRAILING
    assert ctx.filled_qty == Decimal("0.100")
    assert sl_ord.client_order_id in cancels
    assert len(trail_orders) == 1
    assert trail_orders[0].quantity == Decimal("0.100")
    assert trail_orders[0].stop_price == Decimal("50040.0")
    assert trail_orders[0].reason_code == "MOVE_SL_BE_AFTER_PARTIAL"

    # Confirmed 5-bar fractal swing low at 50300 -> moves trailing SL up to 50300
    swing_bars = [
        _bar(2, "50700", "50900", "50500", "50800"),
        _bar(3, "50800", "50850", "50400", "50450"),
        _bar(4, "50450", "50600", "50300", "50550"),  # confirmed pivot low = 50300
        _bar(5, "50550", "50800", "50420", "50780"),
        _bar(6, "50780", "51000", "50600", "50950"),
    ]
    sw_orders, sw_cancels = oms.on_bar(swing_bars[-1], swing_bars)
    assert len(sw_orders) == 1
    assert sw_orders[0].stop_price == Decimal("50300.0")
    assert sw_orders[0].reason_code == "TRAIL_SL_NEW_SWING"
    assert trail_orders[0].client_order_id in sw_cancels

    # Final exit on trailing SL -> TradeRecord carries strategy_id, rationale JSON, and fee_r_cost
    _, _, closed = oms.on_fill(
        FillEvent(
            client_order_id=sw_orders[0].client_order_id,
            exchange_order_id="ex3",
            position_id=ctx.position_id,
            symbol="BTCUSDT",
            purpose=OrderPurpose.TRAIL_SL,
            side=Side.SHORT,
            order_type=OrderType.STOP_MARKET,
            fill_price=Decimal("50300"),
            quantity=Decimal("0.100"),
            fee=Decimal("2.5"),
            fee_asset="USDT",
            ts_event=3000,
        )
    )
    assert closed is not None
    assert closed.close_reason is CloseReason.TRAILING_SL
    assert closed.strategy_id == "pa_v2"
    assert "H2_PULLBACK_LONG" in closed.entry_rationale_json
    assert "EXIT_TRAILING_SL" in closed.exit_rationale_json
    assert closed.fee_r_cost > Decimal("0")


def test_risk_gate_fee_to_risk_ratio_guard() -> None:
    inst = {"BTCUSDT": InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))}
    gate = PortfolioRiskGate(RiskConfig(max_fee_to_risk_ratio=Decimal("0.15")), inst)
    account = AccountState(equity=Decimal("10000"))
    reg = KeyZoneRegistry()

    # Tight 0.30% SL with Taker+Taker (0.14% round-trip) -> 46.7% of 1R -> REJECTED
    tight_plan = TradePlan(
        signal_id="fee_rej",
        symbol="BTCUSDT",
        side=Side.LONG,
        scenario_tag="H2_L2_PULLBACK",
        source=SignalSource.PYTHON_PA,
        ts_event=1000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal("50000")),
        initial_stop_loss=Decimal("49850"),  # 0.30% SL
        exit_policy=ExitPolicySpec(ExitMode.PARTIAL_THEN_TRAIL),
        regime=MarketRegime.TREND_PULLBACK,
    )
    ev = gate.evaluate(tight_plan, account, {}, reg, Decimal("50000"), 1000)
    assert ev.decision is RiskDecision.REJECTED
    assert ev.reject_reason == "FEE_TO_RISK_TOO_HIGH"
    assert ev.fee_to_risk_ratio > Decimal("0.15")


def test_backtest_runner_pa_v2_multitimeframe_and_fast_eval(tmp_path: Path) -> None:
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))
    # Generate 400 synthetic 5m bars (~33 hours) with trending + pullback waves
    bars_5m: list[Bar] = []
    price = Decimal("50000")
    for i in range(400):
        # Oscillating uptrend
        delta = Decimal("35") if (i % 12) < 8 else Decimal("-40")
        o = price
        c = price + delta
        h = max(o, c) + Decimal("20")
        l = min(o, c) - Decimal("20")
        ts_open = 1700000000000 + i * Timeframe.M5.interval_ms
        bars_5m.append(
            Bar(
                symbol="BTCUSDT",
                timeframe=Timeframe.M5,
                ts_open=ts_open,
                ts_close=ts_open + Timeframe.M5.interval_ms - 1,
                open=o,
                high=h,
                low=l,
                close=c,
                volume=Decimal("50"),
            )
        )
        price = c

    # Fast in-memory eval (no SQLite writes)
    fast_runner = BacktestRunner(
        instrument=inst,
        strategy_id="pa_v2",
        exec_tf=Timeframe.M15,
        ctx_tf=Timeframe.H1,
        fast_eval=True,
    )
    fast_rep = fast_runner.run(bars_5m)
    assert fast_rep.strategy_id == "pa_v2"
    assert fast_rep.timeframe_pair == "15m+1h"
    assert fast_rep.total_bars == 400

    # Full SQLite persistence mode
    store = SQLiteStore(tmp_path / "pa_v2_bt.db")
    full_runner = BacktestRunner(
        instrument=inst,
        strategy_id="pa_v2",
        exec_tf=Timeframe.M15,
        ctx_tf=Timeframe.H1,
        store=store,
    )
    full_rep = full_runner.run(bars_5m, run_id="bt_pa2_test")
    assert full_rep.total_trades == fast_rep.total_trades
    assert store.get_run("bt_pa2_test") is not None
    store.close()
