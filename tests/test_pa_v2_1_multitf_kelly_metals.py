"""Unit tests for XAU/XAG precious metals support, multi-TF per-symbol execution, Kelly sizing, and PA_V2.1 upgrades."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import AppConfig, RiskConfig
from quant_engine.domain.enums import (
    AssetClass,
    ExitMode,
    MarketRegime,
    OrderType,
    PositionState,
    RiskDecision,
    SessionCalendar,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import (
    AccountState,
    Bar,
    EntrySpec,
    ExitPolicySpec,
    FeeProfile,
    InstrumentSpec,
    PositionContext,
    TradePlan,
)
from quant_engine.oms.position_sm import PositionManager
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.strategy.pa_v2_1.bar_count import BarCountState
from quant_engine.strategy.pa_v2_1.config import PaV21Config
from quant_engine.strategy.pa_v2_1.context import ChartContext, KeyLevel, TradingRangeState
from quant_engine.strategy.pa_v2_1.cycle import AlwaysInDirection, BrooksCycle, CycleState, MarketCycleEngine
from quant_engine.strategy.pa_v2_1.engine import PaV21Engine
from quant_engine.strategy.pa_v2_1.levels import SingleTfOpposingLevelProvider
from quant_engine.strategy.pa_v2_1.setups import (
    BrooksEvalContext,
    BrooksSetupType,
    CompressionBreakoutDetector,
    H2L2EmaDetector,
    is_overextended_from_ema,
)
from quant_engine.strategy.ports import AdvisorActionKind


def _mk_bar(
    idx: int,
    o: float,
    h: float,
    l: float,
    c: float,
    symbol: str = "XAUUSDT",
    tf: Timeframe = Timeframe.H1,
) -> Bar:
    ts0 = 1_700_000_000_000 + idx * tf.interval_ms
    return Bar(
        symbol=symbol,
        timeframe=tf,
        ts_open=ts0,
        ts_close=ts0 + tf.interval_ms - 1,
        open=Decimal(f"{o:.2f}"),
        high=Decimal(f"{h:.2f}"),
        low=Decimal(f"{l:.2f}"),
        close=Decimal(f"{c:.2f}"),
        volume=Decimal("100"),
    )


def _mk_plan(
    symbol: str = "BTCUSDT",
    tf_pair: str = "1h",
    side: Side = Side.LONG,
    entry: str = "100.00",
    sl: str = "98.00",
    tp: str = "105.00",
    signal_id: str = "sig_1",
    prior_p: str = "0.52",
) -> TradePlan:
    return TradePlan(
        signal_id=signal_id,
        symbol=symbol,
        side=side,
        scenario_tag="H2_L2_EMA",
        source=SignalSource.PYTHON_PA,
        ts_event=1_700_000_000_000,
        entry_spec=EntrySpec(
            order_type=OrderType.STOP_MARKET,
            entry_price=Decimal(entry),
            ttl_bars=3,
        ),
        initial_stop_loss=Decimal(sl),
        exit_policy=ExitPolicySpec(
            exit_mode=ExitMode.FIXED_LIMIT_TP,
            take_profit_price=Decimal(tp),
        ),
        regime=MarketRegime.TREND_PULLBACK,
        strategy_id="pa_v2.1",
        strategy_version="2.1",
        timeframe_pair=tf_pair,
    )


def test_metals_instruments_and_correlation_isolation() -> None:
    """XAUUSDT and XAGUSDT load as PRECIOUS_METAL with independent correlation group from CRYPTO_MAJOR."""
    cfg = AppConfig()
    imap = cfg.instrument_map()
    assert "XAUUSDT" in imap
    assert "XAGUSDT" in imap
    for sym in ("XAUUSDT", "XAGUSDT"):
        spec = imap[sym]
        assert spec.asset_class is AssetClass.PRECIOUS_METAL
        assert spec.correlation_group == "PRECIOUS_METAL"
        assert spec.session_calendar is SessionCalendar.CRYPTO_24X7
        assert spec.tick_size == Decimal("0.01")
        assert spec.step_size == Decimal("0.001")

    # Verify BTCUSDT (CRYPTO_MAJOR) open risk does not block XAUUSDT (PRECIOUS_METAL) under correlated cap
    risk_cfg = RiskConfig(
        risk_per_trade_pct=Decimal("0.01"),
        max_portfolio_risk_pct=Decimal("0.03"),
        max_correlated_risk_pct=Decimal("0.015"),
        max_positions_per_symbol=1,
    )
    gate = PortfolioRiskGate(risk_cfg, imap)
    account = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))

    btc_plan = _mk_plan(symbol="BTCUSDT", entry="50000", sl="49000", tp="52500", signal_id="btc_1")
    btc_pos = PositionContext(
        position_id="pos_btc",
        plan=btc_plan,
        state=PositionState.OPEN_INITIAL,
        quantity=Decimal("0.1"),
        filled_qty=Decimal("0.1"),
        avg_entry_price=Decimal("50000"),
        current_stop_loss=Decimal("49000"),  # $100 = 1.0% risk in CRYPTO_MAJOR
    )

    # ETHUSDT in same CRYPTO_MAJOR group should be blocked by max_correlated_risk_pct (1.0% + 1.0% > 1.5%)
    eth_plan = _mk_plan(symbol="ETHUSDT", entry="3000", sl="2940", tp="3150", signal_id="eth_1")
    res_eth = gate.evaluate(eth_plan, account, {"pos_btc": btc_pos})
    assert res_eth.decision is RiskDecision.REJECTED
    assert res_eth.reject_reason == "CORRELATED_RISK_CAP"

    # XAUUSDT in PRECIOUS_METAL group should be APPROVED (portfolio 2.0% <= 3.0%, metal corr 1.0% <= 1.5%)
    xau_plan = _mk_plan(symbol="XAUUSDT", entry="2600", sl="2550", tp="2725", signal_id="xau_1")
    res_xau = gate.evaluate(xau_plan, account, {"pos_btc": btc_pos})
    assert res_xau.decision is RiskDecision.APPROVED


def test_multitf_config_resolution_and_tf_param_overrides(tmp_path: Path) -> None:
    """Verify per-symbol exec_tfs list and per-TF tf_params resolution via StrategyProfileConfig."""
    yaml_file = tmp_path / "multitf.yaml"
    yaml_file.write_text(
        """
strategy:
  default_strategy_id: "pa_v2.1"
  strategies:
    pa_v2.1:
      params:
        swing_target_r: "2.20"
        min_sl_atr: "1.50"
      symbols:
        BTCUSDT:
          exec_tfs: ["1h", "4h"]
          params:
            swing_target_r: "2.60"
          tf_params:
            "4h":
              swing_target_r: "3.20"
              min_sl_atr: "2.40"
        XAGUSDT:
          exec_tfs: ["30m", "1h", "4h"]
          params:
            min_sl_atr: "1.80"
""",
        encoding="utf-8",
    )
    cfg = AppConfig.from_yaml(yaml_file)
    assert cfg.strategy.resolve_exec_tfs("pa_v2.1", "BTCUSDT") == [Timeframe.H1, Timeframe.H4]
    assert cfg.strategy.resolve_exec_tfs("pa_v2.1", "XAGUSDT") == [Timeframe.M30, Timeframe.H1, Timeframe.H4]

    p_1h = cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", exec_tf=Timeframe.H1)
    p_4h = cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", exec_tf=Timeframe.H4)
    assert p_1h["swing_target_r"] == "2.60"
    assert p_1h["min_sl_atr"] == "1.50"
    assert p_4h["swing_target_r"] == "3.20"
    assert p_4h["min_sl_atr"] == "2.40"


def test_portfolio_gate_kelly_sizing_and_drawdown_throttling() -> None:
    """Verify Fractional Kelly, Adaptive Empirical-Bayes Kelly, bounds, and drawdown scaling."""
    inst = InstrumentSpec("XAUUSDT", Decimal("0.01"), Decimal("0.001"), Decimal("5"), "PRECIOUS_METAL")
    # Calibrated prior: WR=0.50, Payoff=2.50 -> raw Kelly f* = 0.50 - 0.50/2.50 = 0.30
    # Wait: fee_r ~ 0.0014 / 0.02 = 0.07 -> effective payoff b = 2.43 -> f* = 0.50 - 0.50/2.43 = 0.294
    # With kelly_fraction=0.10 -> ~2.94%, clamped to kelly_max_risk_pct=0.020 (2.0%)
    cfg_frac = RiskConfig(
        sizing_mode="fractional_kelly",
        kelly_fraction=Decimal("0.05"),  # 0.05 * ~0.294 = ~0.0147 (inside [0.006, 0.020])
        kelly_min_risk_pct=Decimal("0.006"),
        kelly_max_risk_pct=Decimal("0.020"),
        kelly_default_win_rate=Decimal("0.50"),
        kelly_default_payoff_r=Decimal("2.50"),
        drawdown_reduce_threshold_pct=Decimal("0.10"),
        max_portfolio_risk_pct=Decimal("0.05"),
        max_correlated_risk_pct=Decimal("0.05"),
    )
    gate = PortfolioRiskGate(cfg_frac, {"XAUUSDT": inst})
    account = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))
    plan = _mk_plan(symbol="XAUUSDT", entry="2000", sl="1960", tp="2100", signal_id="k1")
    ev_normal = gate.evaluate(plan, account, {})
    assert ev_normal.decision is RiskDecision.APPROVED
    r_normal = ev_normal.risk_amount / account.equity
    assert Decimal("0.012") <= r_normal <= Decimal("0.017")
    assert Decimal(ev_normal.details["dd_scale"]) == Decimal("1")

    # Simulate 12% drawdown (>= threshold 10% -> 0.65x scale)
    account.equity = Decimal("8800")
    plan2 = _mk_plan(symbol="XAUUSDT", entry="2000", sl="1960", tp="2100", signal_id="k2")
    ev_dd1 = gate.evaluate(plan2, account, {})
    assert ev_dd1.decision is RiskDecision.APPROVED
    assert Decimal(ev_dd1.details["dd_scale"]) == Decimal("0.65")
    r_dd1 = ev_dd1.risk_amount / account.equity
    assert r_dd1 < r_normal

    # Simulate 22% drawdown (>= 2*threshold 20% -> 0.40x scale, clamped to floor or scaled)
    account.equity = Decimal("7800")
    plan3 = _mk_plan(symbol="XAUUSDT", entry="2000", sl="1960", tp="2100", signal_id="k3")
    ev_dd2 = gate.evaluate(plan3, account, {})
    assert ev_dd2.decision is RiskDecision.APPROVED
    assert Decimal(ev_dd2.details["dd_scale"]) == Decimal("0.40")
    r_dd2 = ev_dd2.risk_amount / account.equity
    assert r_dd2 <= r_dd1

    # Adaptive Kelly shrinks sizing after a losing streak in recent_r_history
    cfg_adapt = cfg_frac.model_copy(update={"sizing_mode": "adaptive_kelly", "kelly_prior_weight": 10})
    gate_adapt = PortfolioRiskGate(cfg_adapt, {"XAUUSDT": inst})
    acct_hot = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))
    for _ in range(15):
        acct_hot.record_trade_result(Decimal("200"), Decimal("2.0"))
    acct_cold = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))
    for _ in range(15):
        acct_cold.record_trade_result(Decimal("-100"), Decimal("-1.0"))
    # Simulate a new UTC day so daily circuit breaker is clear while recent_r_history persists
    acct_cold.daily_realized_pnl = Decimal("0")
    acct_cold.consecutive_losses = 0
    acct_cold.daily_halted = False
    acct_cold.equity = Decimal("10000")
    acct_cold.peak_equity = Decimal("10000")

    ev_hot = gate_adapt.evaluate(_mk_plan(symbol="XAUUSDT", entry="2000", sl="1960", tp="2100", signal_id="kh"), acct_hot, {})
    ev_cold = gate_adapt.evaluate(_mk_plan(symbol="XAUUSDT", entry="2000", sl="1960", tp="2100", signal_id="kc"), acct_cold, {})
    assert ev_hot.decision is RiskDecision.APPROVED and ev_cold.decision is RiskDecision.APPROVED
    assert (ev_hot.risk_amount / acct_hot.equity) > (ev_cold.risk_amount / acct_cold.equity)
    assert (ev_cold.risk_amount / acct_cold.equity) >= cfg_adapt.kelly_min_risk_pct * Decimal("0.9")


def test_max_positions_per_tf_and_oms_timeframe_filter() -> None:
    """Multi-TF allows independent 1h & 4h positions on same symbol, blocks duplicate on same TF, and isolates OMS on_bar."""
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("10"), "CRYPTO_MAJOR")
    risk_cfg = RiskConfig(
        max_positions_per_symbol=2,
        max_positions_per_tf=1,
        allow_hedge=True,
        max_portfolio_risk_pct=Decimal("0.05"),
        max_correlated_risk_pct=Decimal("0.05"),
    )
    gate = PortfolioRiskGate(risk_cfg, {"BTCUSDT": inst})
    account = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))

    p_1h = _mk_plan(symbol="BTCUSDT", tf_pair="1h", side=Side.LONG, entry="50000", sl="49000", tp="52500", signal_id="s1h")
    pos_1h = PositionContext(
        position_id="pos_1h",
        plan=p_1h,
        state=PositionState.OPEN_INITIAL,
        quantity=Decimal("0.1"),
        filled_qty=Decimal("0.1"),
        avg_entry_price=Decimal("50000"),
        current_stop_loss=Decimal("49000"),
    )
    # Same TF (1h) rejected with MAX_POSITIONS_PER_TF
    p_1h_dup = _mk_plan(symbol="BTCUSDT", tf_pair="1h", side=Side.SHORT, entry="50000", sl="51000", tp="47500", signal_id="s1h_2")
    res_dup = gate.evaluate(p_1h_dup, account, {"pos_1h": pos_1h})
    assert res_dup.decision is RiskDecision.REJECTED
    assert res_dup.reject_reason == "MAX_POSITIONS_PER_TF"

    # Different TF (4h) opposite side APPROVED (independent sleeve with allow_hedge=True)
    p_4h = _mk_plan(symbol="BTCUSDT", tf_pair="4h", side=Side.SHORT, entry="50000", sl="51000", tp="47500", signal_id="s4h")
    res_4h = gate.evaluate(p_4h, account, {"pos_1h": pos_1h})
    assert res_4h.decision is RiskDecision.APPROVED

    # OMS timeframe_filter only increments bars_held for matching TF positions
    pm = PositionManager({"BTCUSDT": inst})
    pm.positions["pos_1h"] = pos_1h
    pos_4h = PositionContext(
        position_id="pos_4h",
        plan=p_4h,
        state=PositionState.OPEN_INITIAL,
        quantity=Decimal("0.1"),
        filled_qty=Decimal("0.1"),
        avg_entry_price=Decimal("50000"),
        current_stop_loss=Decimal("51000"),
    )
    pm.positions["pos_4h"] = pos_4h
    bar_1h = _mk_bar(1, 50000, 50200, 49900, 50100, symbol="BTCUSDT", tf=Timeframe.H1)
    pm.on_bar(bar_1h, [bar_1h], timeframe_filter="1h")
    assert pos_1h.bars_held == 1
    assert pos_4h.bars_held == 0


def test_pa_v2_1_setup12_compression_breakout_and_upgrades() -> None:
    """Verify Setup #12 CompressionBreakout (zero lookahead), single_bar_bo_atr, tr_only cap, max_ema_dist, and profit_lock."""
    cfg = PaV21Config(
        enable_compression_breakout=True,
        comp_lookback=5,
        comp_max_height_atr=Decimal("2.50"),
        comp_min_break_atr=Decimal("0.15"),
        single_bar_bo_atr=Decimal("1.00"),
        opposing_cap_mode="tr_only",
        max_ema_dist_atr=Decimal("3.00"),
        profit_lock_trigger_r=Decimal("1.50"),
        profit_lock_sl_r=Decimal("0.50"),
        use_measured_move_target=True,
    )
    ctx = ChartContext("XAUUSDT", cfg)
    # Seed 16 normal bars then 5 tight compression bars around 100.0 ~ 101.0
    bars = [_mk_bar(i, 99.0, 102.0, 98.0, 100.0) for i in range(16)]
    for i in range(16, 21):
        bars.append(_mk_bar(i, 100.2, 100.9, 99.8, 100.5))
    for b in bars:
        ctx.on_bar(b)

    # Decisive upside breakout bar closing well above prior 5-bar compression box (100.9)
    bo_bar = _mk_bar(21, 100.6, 104.0, 100.5, 103.8)
    feat = ctx.on_bar(bo_bar)

    det = CompressionBreakoutDetector()
    ev = BrooksEvalContext(
        feat=feat,
        ctx=ctx,
        cycle_state=CycleState(AlwaysInDirection.AIL, BrooksCycle.BREAKOUT, "bo", 1, 0, bars_since_breakout=0),
        bar_count=BarCountState(0, 0, False, False, 0, 0, 1, 0),
        cfg=cfg,
    )
    cand = det.detect(ev)
    assert cand is not None
    assert cand.setup_type is BrooksSetupType.COMPRESSION_BREAKOUT
    assert cand.side is Side.LONG
    assert cand.target_hint is not None and cand.target_hint > bo_bar.close

    # Single-bar breakout Always-In flip (single_bar_bo_atr=1.00)
    cyc = MarketCycleEngine(cfg)
    cyc_state = cyc.update(feat, ctx)
    assert cyc_state.always_in is AlwaysInDirection.AIL

    # opposing_cap_mode="tr_only" returns None when TR is inactive even if minor swings exist
    ctx.tr = TradingRangeState(active=False)
    ctx.minor_highs.append(
        KeyLevel(
            level_id="mh1",
            price=Decimal("104.5"),
            low=Decimal("104.4"),
            high=Decimal("104.6"),
            is_resistance=True,
            touch_count=1,
            source="MINOR_SWING",
        )
    )
    prov = SingleTfOpposingLevelProvider(ctx, cfg)
    assert prov.nearest_opposing_level(Side.LONG, Decimal("103.8")) is None

    # max_ema_dist_atr rejects over-extended entry far above EMA
    far_bar = _mk_bar(22, 118.0, 122.0, 117.5, 121.5)
    far_feat = ctx.on_bar(far_bar)
    ev_far = BrooksEvalContext(
        feat=far_feat,
        ctx=ctx,
        cycle_state=cyc_state,
        bar_count=BarCountState(0, 0, False, False, 0, 0, 1, 0),
        cfg=cfg,
    )
    assert is_overextended_from_ema(ev_far, Side.LONG) is True

    # L6 Profit-Lock Ratchet moves SL to +0.50R once MFE >= 1.50R
    engine = PaV21Engine("XAUUSDT", exec_tf=Timeframe.H1, params=cfg.to_dict())
    assert engine.position_advisor is not None
    inst = InstrumentSpec("XAUUSDT", Decimal("0.01"), Decimal("0.001"), Decimal("5"), "PRECIOUS_METAL")
    for b in bars:
        engine.on_exec_bar(b, inst, "snap1")
    p = _mk_plan(symbol="XAUUSDT", tf_pair="1h", side=Side.LONG, entry="100.00", sl="98.00", tp="106.00", signal_id="pl1")
    pos = PositionContext(
        position_id="pos_pl",
        plan=p,
        state=PositionState.OPEN_INITIAL,
        quantity=Decimal("1"),
        filled_qty=Decimal("1"),
        avg_entry_price=Decimal("100.00"),
        current_stop_loss=Decimal("98.00"),
        mfe_r=Decimal("1.60"),
        bars_held=3,
    )
    advice = engine.position_advisor.advise(pos, _mk_bar(23, 102.5, 103.5, 102.2, 103.2), inst)
    assert advice is not None
    assert advice.action is AdvisorActionKind.TRAIL_TO
    assert advice.reason_code == "ADVISOR_PROFIT_LOCK"
    assert advice.target_price == Decimal("101.00")


def test_multitf_backtest_runner_smoke() -> None:
    """BacktestRunner executes multiple timeframes on a single symbol cleanly and exposes profit_factor & payoff_ratio."""
    inst = InstrumentSpec(
        symbol="XAUUSDT",
        tick_size=Decimal("0.01"),
        step_size=Decimal("0.001"),
        min_notional=Decimal("5"),
        correlation_group="PRECIOUS_METAL",
        asset_class=AssetClass.PRECIOUS_METAL,
        session_calendar=SessionCalendar.CRYPTO_24X7,
        fee_profile=FeeProfile(),
    )
    # Build 600 synthetic 5m bars (~50 hours -> 50 1h bars, 12 4h bars)
    bars_5m: list[Bar] = []
    px = 2500.0
    for i in range(600):
        delta = 1.2 if (i % 40) < 25 else -0.8
        o = px
        c = px + delta
        h = max(o, c) + 0.6
        l = min(o, c) - 0.6
        bars_5m.append(_mk_bar(i, o, h, l, c, symbol="XAUUSDT", tf=Timeframe.M5))
        px = c

    risk_cfg = RiskConfig(
        sizing_mode="fractional_kelly",
        max_positions_per_symbol=2,
        max_positions_per_tf=1,
        allow_hedge=True,
    )
    report = BacktestRunner(
        instrument=inst,
        risk_config=risk_cfg,
        initial_equity=Decimal("10000"),
        strategy_id="pa_v2.1",
        exec_tf=Timeframe.H1,
        exec_tfs=[Timeframe.H1, Timeframe.H4],
        ctx_tf=None,
        strategy_params={"enable_compression_breakout": True, "opposing_cap_mode": "off"},
        tf_strategy_params={
            "1h": {"swing_target_r": "2.40"},
            "4h": {"swing_target_r": "3.00"},
        },
        fast_eval=True,
    ).run(bars_5m)
    assert report.timeframe_pair == "1h,4h"
    assert report.profit_factor >= Decimal("0")
    assert report.payoff_ratio >= Decimal("0")


def test_unlimited_multi_order_per_symbol_cross_tf_and_same_tf() -> None:
    """Default RiskConfig (max_positions_per_symbol=0, max_positions_per_tf=0, allow_hedge=True) allows 15m + 5m + same-TF concurrent orders bounded by portfolio/corr risk caps."""
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("10"), "CRYPTO_MAJOR")
    risk_cfg = RiskConfig(
        risk_per_trade_pct=Decimal("0.01"),
        max_portfolio_risk_pct=Decimal("0.05"),
        max_correlated_risk_pct=Decimal("0.035"),
        # Explicitly rely on default unlimited multi-order settings
    )
    assert risk_cfg.max_positions_per_symbol == 0
    assert risk_cfg.max_positions_per_tf == 0
    assert risk_cfg.allow_hedge is True

    gate = PortfolioRiskGate(risk_cfg, {"BTCUSDT": inst})
    account = AccountState(equity=Decimal("10000"), peak_equity=Decimal("10000"))

    # 1. Open 15m LONG position (1.0% risk)
    p_15m = _mk_plan(symbol="BTCUSDT", tf_pair="15m", side=Side.LONG, entry="50000", sl="49000", tp="52500", signal_id="m15_1")
    ev1 = gate.evaluate(p_15m, account, {})
    assert ev1.decision is RiskDecision.APPROVED
    pos_15m = PositionContext(
        position_id="pos_15m",
        plan=p_15m,
        state=PositionState.OPEN_INITIAL,
        quantity=ev1.approved_quantity,
        filled_qty=ev1.approved_quantity,
        avg_entry_price=Decimal("50000"),
        current_stop_loss=Decimal("49000"),
    )

    # 2. 5m LONG signal fires while 15m LONG is open -> APPROVED (same symbol, cross-TF, 2.0% total risk)
    p_5m_long = _mk_plan(symbol="BTCUSDT", tf_pair="5m", side=Side.LONG, entry="50100", sl="49100", tp="52600", signal_id="m5_1")
    ev2 = gate.evaluate(p_5m_long, account, {"pos_15m": pos_15m})
    assert ev2.decision is RiskDecision.APPROVED
    pos_5m_long = PositionContext(
        position_id="pos_5m_long",
        plan=p_5m_long,
        state=PositionState.OPEN_INITIAL,
        quantity=ev2.approved_quantity,
        filled_qty=ev2.approved_quantity,
        avg_entry_price=Decimal("50100"),
        current_stop_loss=Decimal("49100"),
    )

    # 3. 5m SHORT signal fires while 15m LONG & 5m LONG are open -> APPROVED (hedge allowed, 3.0% total risk, 1.0% SHORT corr risk)
    p_5m_short = _mk_plan(symbol="BTCUSDT", tf_pair="5m", side=Side.SHORT, entry="50200", sl="51200", tp="47700", signal_id="m5_2")
    ev3 = gate.evaluate(p_5m_short, account, {"pos_15m": pos_15m, "pos_5m_long": pos_5m_long})
    assert ev3.decision is RiskDecision.APPROVED
    pos_5m_short = PositionContext(
        position_id="pos_5m_short",
        plan=p_5m_short,
        state=PositionState.OPEN_INITIAL,
        quantity=ev3.approved_quantity,
        filled_qty=ev3.approved_quantity,
        avg_entry_price=Decimal("50200"),
        current_stop_loss=Decimal("51200"),
    )

    # 4. Another 15m LONG fires (same TF as pos_15m) -> APPROVED (3.0% LONG corr <= 3.5%, 4.0% total <= 5.0%)
    p_15m_2 = _mk_plan(symbol="BTCUSDT", tf_pair="15m", side=Side.LONG, entry="50300", sl="49300", tp="52800", signal_id="m15_2")
    ev4 = gate.evaluate(p_15m_2, account, {"pos_15m": pos_15m, "pos_5m_long": pos_5m_long, "pos_5m_short": pos_5m_short})
    assert ev4.decision is RiskDecision.APPROVED
    pos_15m_2 = PositionContext(
        position_id="pos_15m_2",
        plan=p_15m_2,
        state=PositionState.OPEN_INITIAL,
        quantity=ev4.approved_quantity,
        filled_qty=ev4.approved_quantity,
        avg_entry_price=Decimal("50300"),
        current_stop_loss=Decimal("49300"),
    )

    # 5. A 4th LONG would push LONG correlated risk to 4.0% > 3.5% -> safely blocked by CORRELATED_RISK_CAP
    p_5m_3 = _mk_plan(symbol="BTCUSDT", tf_pair="5m", side=Side.LONG, entry="50400", sl="49400", tp="52900", signal_id="m5_3")
    ev5 = gate.evaluate(
        p_5m_3,
        account,
        {"pos_15m": pos_15m, "pos_5m_long": pos_5m_long, "pos_5m_short": pos_5m_short, "pos_15m_2": pos_15m_2},
    )
    assert ev5.decision is RiskDecision.REJECTED
    assert ev5.reject_reason == "CORRELATED_RISK_CAP"


def test_reconciliation_multi_position_per_symbol_sl_check() -> None:
    """When two local positions exist on the same symbol, Case C restores SL for any sub-position whose SL order is absent."""
    from quant_engine.adapters.execution_base import ExchangeOrder, ExchangePosition
    from quant_engine.oms.reconciliation import ReconciliationEngine

    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("10"), "CRYPTO_MAJOR")

    class _StubExec:
        def __init__(self) -> None:
            self.placed: list[object] = []

        def get_positions(self) -> list[ExchangePosition]:
            return [ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.200"), Decimal("50000"), Decimal("0"))]

        def get_open_orders(self) -> list[ExchangeOrder]:
            # Only pos_1's SL is alive on exchange; pos_2's SL ("sl_2") is missing!
            return [
                ExchangeOrder(
                    client_order_id="sl_1",
                    exchange_order_id="ex_sl_1",
                    symbol="BTCUSDT",
                    side=Side.SHORT,
                    order_type=OrderType.STOP_MARKET,
                    quantity=Decimal("0.100"),
                    price=None,
                    stop_price=Decimal("49000"),
                    reduce_only=True,
                    status="NEW",
                    update_time_ms=1000,
                )
            ]

        def place_order(self, order: object) -> None:
            self.placed.append(order)

        def cancel_order(self, symbol: str, client_order_id: str) -> None:
            pass

    pm = PositionManager({"BTCUSDT": inst})
    p1 = _mk_plan(symbol="BTCUSDT", tf_pair="15m", side=Side.LONG, entry="50000", sl="49000", tp="52500", signal_id="r1")
    p2 = _mk_plan(symbol="BTCUSDT", tf_pair="5m", side=Side.LONG, entry="50100", sl="49200", tp="52600", signal_id="r2")
    pm.positions["pos_1"] = PositionContext(
        position_id="pos_1",
        plan=p1,
        state=PositionState.OPEN_INITIAL,
        quantity=Decimal("0.100"),
        filled_qty=Decimal("0.100"),
        avg_entry_price=Decimal("50000"),
        current_stop_loss=Decimal("49000"),
        active_sl_order_id="sl_1",
    )
    pm.positions["pos_2"] = PositionContext(
        position_id="pos_2",
        plan=p2,
        state=PositionState.OPEN_INITIAL,
        quantity=Decimal("0.100"),
        filled_qty=Decimal("0.100"),
        avg_entry_price=Decimal("50100"),
        current_stop_loss=Decimal("49200"),
        active_sl_order_id="sl_2",
    )

    ex = _StubExec()
    rec = ReconciliationEngine(ex, pm, {"BTCUSDT": inst})
    rep = rec.reconcile("TEST_MULTI_POS", 2000)
    assert len(rep.restored_sl_orders) == 1
    assert pm.positions["pos_1"].active_sl_order_id == "sl_1"
    assert pm.positions["pos_2"].active_sl_order_id == rep.restored_sl_orders[0]


def test_champion_version_archive_promote_and_history_roundtrip(tmp_path: Path) -> None:
    """Promoting a new champion automatically archives the old champion with timestamp and survives JSON export/import."""
    import json
    from quant_engine.domain.models import ParamVersionRecord
    from quant_engine.storage.sqlite_store import SQLiteStore

    db_path = tmp_path / "bt.db"
    store = SQLiteStore(db_path)
    try:
        old_pv = ParamVersionRecord(
            version_id="pa_v2_1_BTCUSDT_v1",
            strategy_id="pa_v2.1",
            symbol="BTCUSDT",
            timeframe_pair="4h",
            created_at=1_700_000_000_000,
            params_json=json.dumps({"exec_tfs": ["4h"], "params": {"swing_target_r": "3.00"}}),
            source_experiment_id="v1_champ",
            status="ACTIVE",
            notes="[2026-12-25 22:00:00 CST 保存] 旧冠军版本",
        )
        store.promote_param_version(old_pv)

        new_pv = ParamVersionRecord(
            version_id="pa_v2_1_BTCUSDT_v2",
            strategy_id="pa_v2.1",
            symbol="BTCUSDT",
            timeframe_pair="4h,1d",
            created_at=1_700_000_060_000,
            params_json=json.dumps({"exec_tfs": ["4h", "1d"], "params": {"swing_target_r": "3.20"}}),
            source_experiment_id="v2_champ",
            status="ACTIVE",
            notes="[2026-12-25 23:00:00 CST 保存] 新冠军版本",
        )
        archived = store.promote_param_version(new_pv, archive_reason="多单并发寻优胜出")
        assert archived == ["pa_v2_1_BTCUSDT_v1"]

        all_v = store.list_param_versions(strategy_id="pa_v2.1", symbol="BTCUSDT")
        assert len(all_v) == 2
        by_id = {v.version_id: v for v in all_v}
        assert by_id["pa_v2_1_BTCUSDT_v2"].status == "ACTIVE"
        assert by_id["pa_v2_1_BTCUSDT_v1"].status == "ARCHIVED"
        assert "多单并发寻优胜出" in by_id["pa_v2_1_BTCUSDT_v1"].notes
    finally:
        store.close()

