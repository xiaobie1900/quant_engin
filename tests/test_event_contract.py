"""Unit and anti-leakage regression tests for the ec_v1 Gate 15m Event Contract subsystem."""

from decimal import Decimal
import numpy as np
import pytest

from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.backtest.event_runner import EventBacktestRunner, MultiHorizonEventRunner
from quant_engine.domain.enums import AssetClass, Timeframe
from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventOrderBookQuote,
    EventOutcome,
    EventSettlementTrack,
    EventSignalPlan,
    EventSizingMode,
    GateEventFeeModel,
)
from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorExtractor
from quant_engine.strategy.event_contract.policies import create_execution_policy
from quant_engine.strategy.event_contract.probability import EventProbabilityEnsemble
from quant_engine.strategy.registry import default_strategy_registry


def _make_synthetic_1m(n: int = 2400, seed: int = 7, start_ts: int = 1_700_000_100_000) -> dict[str, np.ndarray]:
    """Generate deterministic aligned 1m synthetic OHLCV + taker-flow arrays."""
    # Align start_ts to a 15m boundary
    start_ts = (start_ts // 900_000) * 900_000
    rng = np.random.default_rng(seed)
    ts_open = start_ts + np.arange(n, dtype=np.int64) * 60_000
    ts_close = ts_open + 59_999
    rets = rng.normal(0.0, 0.0012, size=n)
    close = 2000.0 * np.exp(np.cumsum(rets))
    open_ = np.roll(close, 1)
    open_[0] = 2000.0
    spread = np.abs(rng.normal(0.0006, 0.0003, size=n)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    vol = rng.uniform(50.0, 400.0, size=n)
    qvol = vol * close
    tcount = rng.integers(50, 800, size=n, dtype=np.int64)
    tbuy = vol * rng.uniform(0.30, 0.70, size=n)
    tbq = tbuy * close
    return {
        "ts_open": ts_open,
        "ts_close": ts_close,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": vol,
        "quote_volume": qvol,
        "trade_count": tcount,
        "taker_buy_base_vol": tbuy,
        "taker_buy_quote_vol": tbq,
    }


def test_gate_event_fee_model_matches_live_previews() -> None:
    """Fee model must match live Gate trade-events formula: 0% Maker, 0.07*p*(1-p) Taker."""
    fee = GateEventFeeModel()
    assert fee.order_fee(Decimal("0.50"), Decimal("100"), is_maker=True) == Decimal("0.00")
    assert fee.order_fee(Decimal("0.50"), Decimal("100"), is_maker=False) == Decimal("1.75")
    assert fee.order_fee(Decimal("0.80"), Decimal("100"), is_maker=False) == Decimal("1.12")
    assert fee.order_fee(Decimal("0.20"), Decimal("100"), is_maker=False) == Decimal("1.12")
    assert fee.effective_cost_per_share(Decimal("0.50"), is_maker=True) == Decimal("0.50")
    assert fee.effective_cost_per_share(Decimal("0.50"), is_maker=False) == Decimal("0.5175")


def test_factor_extractor_zero_lookahead_invariance() -> None:
    """Perturbing bars strictly after index `cut` must NOT alter any factor at `<= cut`."""
    spot_a = _make_synthetic_1m(n=1800, seed=11)
    perp_a = _make_synthetic_1m(n=1800, seed=12)

    spot_b = {k: v.copy() for k, v in spot_a.items()}
    perp_b = {k: v.copy() for k, v in perp_a.items()}
    cut = 1200
    # Violently perturb all future bars > cut
    spot_b["close"][cut + 1 :] *= 1.5
    spot_b["high"][cut + 1 :] *= 1.6
    spot_b["low"][cut + 1 :] *= 0.7
    spot_b["volume"][cut + 1 :] *= 5.0
    perp_b["close"][cut + 1 :] *= 1.8

    ext = EventFactorExtractor()
    ds_a = ext.build_dataset("ETHUSDT", spot_a, perp_a, knn_lookback_windows=40, knn_k=10)
    ds_b = ext.build_dataset("ETHUSDT", spot_b, perp_b, knn_lookback_windows=40, knn_k=10)

    assert ds_a.bar_factors.shape[1] == len(ALL_EVENT_FACTORS)
    np.testing.assert_allclose(ds_a.bar_factors[: cut + 1], ds_b.bar_factors[: cut + 1], rtol=0.0, atol=1e-12)


def test_no_intra_window_settlement_leak() -> None:
    """Flipping outcomes of window W must NEVER alter which symbols enter during window W."""
    ext = EventFactorExtractor()
    ds_eth = ext.build_dataset("ETHUSDT", _make_synthetic_1m(2400, seed=21), _make_synthetic_1m(2400, seed=22), knn_lookback_windows=30, knn_k=8)
    ds_btc = ext.build_dataset("BTCUSDT", _make_synthetic_1m(2400, seed=23), _make_synthetic_1m(2400, seed=24), knn_lookback_windows=30, knn_k=8)

    # Supply deterministic strong predictions so both symbols qualify on the target window
    target_wi = len(ds_eth.window_start_ts) - 5
    target_ts = int(ds_eth.window_start_ts[target_wi])
    preds = {
        "ETHUSDT": ({target_wi: 0.68}, {target_wi: 0.90}),
        "BTCUSDT": ({target_wi: 0.66}, {target_wi: 0.90}),
    }
    cfg = EventStrategyConfig(
        symbols=("ETHUSDT", "BTCUSDT"),
        settlement_track=EventSettlementTrack.SPOT_INDEX,
        execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
        sizing_mode=EventSizingMode.CONTROLLED_LADDER,
        use_maker_entry=False,
        min_prob_win=Decimal("0.60"),
        min_ev_per_share=Decimal("0.01"),
        ladder_max_steps=1,
        ladder_min_prob_boost=Decimal("0.10"),  # Huge boost so any intra-window leak would reject BTC!
        max_concurrent_correlated=2,
        max_window_portfolio_risk_pct=Decimal("0.10"),
    )

    # Case 1: ETH wins
    ds_eth.y_up_spot[target_wi] = 1.0
    rep1 = EventBacktestRunner(cfg, initial_equity=Decimal("1000")).run(
        {"ETHUSDT": ds_eth, "BTCUSDT": ds_btc},
        eval_start_ts=target_ts,
        eval_end_ts=target_ts,
        precomputed_preds=preds,
        mc_simulations=0,
    )
    # Case 2: ETH loses
    ds_eth.y_up_spot[target_wi] = 0.0
    rep2 = EventBacktestRunner(cfg, initial_equity=Decimal("1000")).run(
        {"ETHUSDT": ds_eth, "BTCUSDT": ds_btc},
        eval_start_ts=target_ts,
        eval_end_ts=target_ts,
        precomputed_preds=preds,
        mc_simulations=0,
    )

    assert [t.symbol for t in rep1.trades] == ["ETHUSDT", "BTCUSDT"]
    assert [t.symbol for t in rep2.trades] == ["ETHUSDT", "BTCUSDT"]
    assert [t.ladder_step for t in rep1.trades] == [0, 0]
    assert [t.ladder_step for t in rep2.trades] == [0, 0]


def test_four_redundant_execution_policies_instantiate_and_evaluate() -> None:
    """All 4 hot-swappable execution policies must emit valid EventSignalPlans on high edge."""
    fee = GateEventFeeModel()
    quote = EventOrderBookQuote(
        window_start_ts=1_700_000_400_000,
        window_end_ts=1_700_001_300_000,
        ts_event=1_700_000_400_000,
        up_bid=Decimal("0.50"),
        up_ask=Decimal("0.51"),
        down_bid=Decimal("0.50"),
        down_ask=Decimal("0.51"),
        mid_prob_up=Decimal("0.50"),
    )
    for mode in EventExecutionMode:
        cfg = EventStrategyConfig(
            execution_mode=mode,
            use_maker_entry=False,
            min_prob_win=Decimal("0.58"),
            min_ev_per_share=Decimal("0.03"),
            allowed_entry_minutes=(0, 3),
        )
        policy = create_execution_policy(mode)
        plan = policy.evaluate_entry(
            symbol="ETHUSDT",
            minute_in_window=0,
            quote=quote,
            prob_up=0.64,
            agreement=0.85,
            config=cfg,
            fee_model=fee,
        )
        assert plan is not None
        assert plan.outcome is EventOutcome.UP
        assert plan.execution_mode is mode


def test_event_risk_gate_controlled_ladder_hard_cap_and_daily_halt() -> None:
    """Controlled ladder must cap at max 2 steps, enforce cooldown, and respect daily loss halt."""
    cfg = EventStrategyConfig(
        sizing_mode=EventSizingMode.CONTROLLED_LADDER,
        base_stake_pct=Decimal("0.02"),
        max_stake_pct=Decimal("0.06"),
        ladder_max_steps=5,  # Attempt >2: RiskGate must enforce institutional hard cap of 2!
        ladder_multipliers=(Decimal("1.0"), Decimal("1.5"), Decimal("2.0")),
        ladder_min_prob_boost=Decimal("0.01"),
        min_prob_win=Decimal("0.60"),
        cooldown_windows_after_max_ladder_loss=2,
        daily_loss_limit_pct=Decimal("0.08"),
    )
    gate = EventRiskGate(cfg)
    acc = EventRiskAccountState(equity=Decimal("1000"), peak_equity=Decimal("1000"))
    base_ts = 1_700_000_400_000

    def _plan(ts: int, prob: str = "0.65") -> EventSignalPlan:
        return EventSignalPlan(
            signal_id=f"s_{ts}",
            symbol="ETHUSDT",
            window_start_ts=ts,
            window_end_ts=ts + 900_000,
            ts_event=ts,
            minute_in_window=0,
            outcome=EventOutcome.UP,
            execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
            settlement_track=EventSettlementTrack.SPOT_INDEX,
            is_maker_entry=False,
            limit_price=Decimal("0.51"),
            model_prob_win=Decimal(prob),
            market_implied_prob=Decimal("0.51"),
            net_ev_per_share=Decimal("0.10"),
            confidence_agreement=Decimal("0.90"),
        )

    # Step 0 -> Loss -> Step 1 -> Loss -> Step 2 -> Loss -> Reset to 0 + Cooldown!
    for expected_step in (0, 1, 2):
        ts = base_ts + expected_step * 900_000
        gate.on_new_window(acc, ts)
        ap = gate.evaluate(_plan(ts), acc)
        assert ap.approved and ap.ladder_step == expected_step
        gate.on_trade_settled(acc, Decimal("-20"), ap.ladder_step)

    assert acc.ladder_step == 0
    assert acc.cooldown_remaining_windows == 2
    # Next window must be blocked by cooldown
    gate.on_new_window(acc, base_ts + 3 * 900_000)
    ap_cd = gate.evaluate(_plan(base_ts + 3 * 900_000), acc)
    assert not ap_cd.approved and ap_cd.reject_reason == "LADDER_COOLDOWN_ACTIVE"

    # Trigger daily loss halt (-8% = -80 USDT total loss)
    gate.on_trade_settled(acc, Decimal("-30"), 0)
    assert acc.daily_halted
    gate.on_new_window(acc, base_ts + 6 * 900_000)
    ap_halt = gate.evaluate(_plan(base_ts + 6 * 900_000), acc)
    assert not ap_halt.approved and ap_halt.reject_reason == "DAILY_LOSS_LIMIT_HALT"


def test_multi_horizon_runner_isolates_ladder_step_per_horizon() -> None:
    """A 5m loss in MultiHorizonEventRunner must NOT escalate the 15m horizon's ladder_step."""
    import numpy as np
    from quant_engine.backtest.event_runner import MultiHorizonEventRunner
    from quant_engine.strategy.event_contract.factors import ALL_EVENT_FACTORS, EventFactorDataset

    def _make_ds(sym: str, win_min: int, ts_starts: list[int], y_spot: list[float]) -> EventFactorDataset:
        w_ms = win_min * 60_000
        n_bars = len(ts_starts) * win_min + 2
        ts_open = np.arange(ts_starts[0] - 60_000, ts_starts[0] - 60_000 + n_bars * 60_000, 60_000, dtype=np.int64)
        closes = np.full(n_bars, 100.0, dtype=np.float64)
        return EventFactorDataset(
            symbol=sym,
            window_minutes=win_min,
            ts_open=ts_open,
            spot_open=closes,
            spot_high=closes,
            spot_low=closes,
            spot_close=closes,
            spot_ohlc4=closes,
            spot_vol=np.full(n_bars, 10.0, dtype=np.float64),
            spot_taker_buy_vol=np.full(n_bars, 5.0, dtype=np.float64),
            perp_close=closes,
            perp_vol=np.full(n_bars, 10.0, dtype=np.float64),
            perp_taker_buy_vol=np.full(n_bars, 5.0, dtype=np.float64),
            sigma_1m=np.full(n_bars, 0.001, dtype=np.float64),
            factor_names=ALL_EVENT_FACTORS,
            bar_factors=np.zeros((n_bars, len(ALL_EVENT_FACTORS)), dtype=np.float64),
            window_start_indices=np.array([1 + i * win_min for i in range(len(ts_starts))], dtype=np.int64),
            window_start_ts=np.array(ts_starts, dtype=np.int64),
            window_end_ts=np.array([t + w_ms for t in ts_starts], dtype=np.int64),
            strike_spot=np.full(len(ts_starts), 100.0, dtype=np.float64),
            strike_twap=np.full(len(ts_starts), 100.0, dtype=np.float64),
            y_up_spot=np.array(y_spot, dtype=np.float64),
            y_up_twap=np.array(y_spot, dtype=np.float64),
        )

    t0 = 1_700_000_400_000
    ts_5m = [t0, t0 + 300_000, t0 + 600_000, t0 + 900_000]
    ts_15m = [t0, t0 + 900_000]
    ds5 = {"BTCUSDT": _make_ds("BTCUSDT", 5, ts_5m, [0.0, 0.0, 0.0, 1.0])}
    ds15 = {"BTCUSDT": _make_ds("BTCUSDT", 15, ts_15m, [1.0, 1.0])}

    cfg5 = EventStrategyConfig(
        symbols=("BTCUSDT",),
        window_minutes=5,
        sizing_mode=EventSizingMode.CONTROLLED_LADDER,
        base_stake_pct=Decimal("0.01"),
        max_stake_pct=Decimal("0.05"),
        ladder_max_steps=2,
        ladder_multipliers=(Decimal("1.0"), Decimal("1.5"), Decimal("2.0")),
        ladder_min_prob_boost=Decimal("0.0"),
        min_prob_win=Decimal("0.55"),
        min_ev_per_share=Decimal("0.01"),
        min_model_agreement=Decimal("0.1"),
        daily_loss_limit_pct=Decimal("0.20"),
    )
    cfg15 = cfg5.model_copy(update=dict(window_minutes=15))

    p5 = {"BTCUSDT": ({i: 0.65 for i in range(len(ts_5m))}, {i: 0.9 for i in range(len(ts_5m))})}
    p15 = {"BTCUSDT": ({i: 0.65 for i in range(len(ts_15m))}, {i: 0.9 for i in range(len(ts_15m))})}

    runner = MultiHorizonEventRunner(
        [cfg5, cfg15],
        initial_equity=Decimal("1000"),
        global_daily_loss_limit_pct=Decimal("0.20"),
        global_max_open_risk_pct=Decimal("0.20"),
    )
    rep = runner.run(
        [ds5, ds15],
        eval_start_ts=t0,
        eval_end_ts=t0 + 900_000,
        precomputed_preds_by_horizon=[p5, p15],
        mc_simulations=0,
    )
    trades_15m = [t for t in rep.trades if t.regime_tag == "15m"]
    trades_5m = [t for t in rep.trades if t.regime_tag == "5m"]
    assert len(trades_15m) == 2
    assert all(t.ladder_step == 0 for t in trades_15m)
    assert [t.ladder_step for t in trades_5m[:3]] == [0, 1, 2]


def test_registry_and_gate_v4_dry_run_adapter() -> None:
    """ec_v1 must be registered in default_strategy_registry and Gate adapter must sign & dry-run cleanly."""
    assert default_strategy_registry.has("ec_v1")
    assert AssetClass.CRYPTO_EVENT == "CRYPTO_EVENT"
    eng = default_strategy_registry.create("ec_v1", symbol="ETHUSDT", exec_tf=Timeframe.M1)
    assert eng.strategy_id == "ec_v1"

    adapter = GateEventExecutor(GateApiCredentials(api_key="test_key", api_secret="test_secret"))
    headers = adapter.build_v4_headers("POST", "/api/v4/crossex/prediction/orders", "", "{}", timestamp=1700000000)
    assert headers["KEY"] == "test_key"
    assert len(headers["SIGN"]) == 128  # SHA-512 hex digest

    plan = EventSignalPlan(
        signal_id="sig_dry_1",
        symbol="ETHUSDT",
        window_start_ts=1_700_000_400_000,
        window_end_ts=1_700_001_300_000,
        ts_event=1_700_000_400_000,
        minute_in_window=0,
        outcome=EventOutcome.UP,
        execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
        settlement_track=EventSettlementTrack.SPOT_INDEX,
        is_maker_entry=False,
        limit_price=Decimal("0.51"),
        model_prob_win=Decimal("0.63"),
        market_implied_prob=Decimal("0.51"),
        net_ev_per_share=Decimal("0.10"),
        confidence_agreement=Decimal("0.85"),
    )
    res = adapter.place_event_order(plan, Decimal("40"), dry_run=True)
    assert res["status"] == "DRY_RUN_SIMULATED"


def test_probability_ensemble_fit_and_calibration() -> None:
    """Pure-NumPy EventProbabilityEnsemble must learn a clean signal and output calibrated probabilities."""
    rng = np.random.default_rng(123)
    X = rng.normal(0.0, 1.0, size=(600, 6))
    logits = 1.2 * X[:, 0] - 0.9 * X[:, 1]
    probs_true = 1.0 / (1.0 + np.exp(-logits))
    y = (rng.uniform(0.0, 1.0, size=600) < probs_true).astype(np.float64)

    ens = EventProbabilityEnsemble(l2_reg=10.0, weight_logistic=0.7, weight_gated=0.3, weight_gbdt=0.0)
    ens.fit(X[:450], y[:450])
    p_oos, agg_oos = ens.predict_batch(X[450:])
    acc = float(np.mean((p_oos >= 0.5) == (y[450:] == 1.0)))
    assert acc > 0.72
    assert float(np.min(p_oos)) >= 0.02 and float(np.max(p_oos)) <= 0.98
    assert float(np.min(agg_oos)) >= 0.0 and float(np.max(agg_oos)) <= 1.0


def test_multi_horizon_runner_chronological_causality() -> None:
    """MultiHorizonEventRunner (5m + 15m) must settle strictly when window_end_ts <= current_ts."""
    ext = EventFactorExtractor()
    spot = _make_synthetic_1m(n=2400, seed=31)
    perp = _make_synthetic_1m(n=2400, seed=32)
    ds5 = ext.build_dataset("ETHUSDT", spot, perp, window_minutes=5, knn_lookback_windows=40, knn_k=8)
    ds15 = ext.build_dataset("ETHUSDT", spot, perp, window_minutes=15, knn_lookback_windows=30, knn_k=8)

    t15 = int(ds15.window_start_ts[-3])
    wi15 = len(ds15.window_start_ts) - 3
    wi5_matches = np.nonzero(ds5.window_start_ts == t15)[0]
    assert len(wi5_matches) == 1
    wi5 = int(wi5_matches[0])

    cfg5 = EventStrategyConfig(
        window_minutes=5,
        symbols=("ETHUSDT",),
        sizing_mode=EventSizingMode.FIXED_PCT,
        base_stake_pct=Decimal("0.015"),
        max_stake_pct=Decimal("0.020"),
        use_maker_entry=False,
        min_prob_win=Decimal("0.585"),
        min_ev_per_share=Decimal("0.01"),
    )
    cfg15 = cfg5.model_copy(update=dict(window_minutes=15, base_stake_pct=Decimal("0.020")))
    m_runner = MultiHorizonEventRunner([cfg5, cfg15], initial_equity=Decimal("1000"))

    preds5 = {"ETHUSDT": ({wi5: 0.65}, {wi5: 0.90})}
    preds15 = {"ETHUSDT": ({wi15: 0.66}, {wi15: 0.90})}
    rep = m_runner.run(
        [{"ETHUSDT": ds5}, {"ETHUSDT": ds15}],
        eval_start_ts=t15,
        eval_end_ts=t15 + 900_000,
        precomputed_preds_by_horizon=[preds5, preds15],
        mc_simulations=0,
    )
    assert len(rep.trades) == 2
    # 5m trade expires 10 minutes earlier than 15m trade and must settle first
    assert rep.trades[0].regime_tag == "5m"
    assert rep.trades[1].regime_tag == "15m"
    assert rep.trades[0].exit_ts < rep.trades[1].exit_ts


def test_probability_ensemble_center_prior_bias_and_sample_weight() -> None:
    """center_prior_bias must shrink logistic/Platt intercepts toward zero on skewed regimes."""
    rng = np.random.default_rng(7)
    X = rng.normal(0.0, 1.0, size=(500, 4))
    # Strongly skewed DOWN labels (simulating a prolonged bear training window)
    logits = -0.55 + 0.8 * X[:, 0]
    y = (rng.uniform(0.0, 1.0, size=500) < (1.0 / (1.0 + np.exp(-logits)))).astype(np.float64)

    ens_free = EventProbabilityEnsemble(l2_reg=20.0, weight_logistic=1.0, weight_gated=0.0, weight_gbdt=0.0)
    ens_free.fit(X, y, center_prior_bias=False)
    ens_centered = EventProbabilityEnsemble(l2_reg=20.0, weight_logistic=0.65, weight_gated=0.25, weight_gbdt=0.10)
    ens_centered.fit(X, y, center_prior_bias=True)

    assert abs(ens_free._m_log.bias) > 0.20
    assert abs(ens_centered._m_log.bias) < 0.01
    assert abs(ens_centered._m_gated.bias) < 0.01
    assert ens_centered._m_gbdt is not None and ens_centered._m_gbdt.base_logit == 0.0
    assert ens_centered._calibrator.b == 0.0

    # Time-decay sample weights must shift mean prediction toward recent half (all UP in second half)
    y_flip = np.concatenate([np.zeros(250), np.ones(250)])
    sw = np.power(0.5, np.linspace(4.0, 0.0, 500))
    ens_w = EventProbabilityEnsemble(
        l2_reg=20.0, weight_logistic=1.0, weight_gated=0.0, weight_gbdt=0.0, calibration_method="none"
    )
    ens_w.fit(X, y_flip, sample_weight=sw)
    assert ens_w._m_log.bias > 0.2


def test_event_runner_low_vol_tie_guard() -> None:
    """min_window_sigma_bps must reject ultra-low volatility windows to curb flat ties."""
    ext = EventFactorExtractor()
    spot = _make_synthetic_1m(n=1200, seed=41)
    perp = _make_synthetic_1m(n=1200, seed=42)
    ds5 = ext.build_dataset("BNBUSDT", spot, perp, window_minutes=5, knn_lookback_windows=40, knn_k=8)
    ds5.sigma_1m[:] = 0.0004  # ~8.9 bps over 5m

    wi = len(ds5.window_start_ts) - 3
    t_eval = int(ds5.window_start_ts[wi])
    cfg = EventStrategyConfig(
        window_minutes=5,
        symbols=("BNBUSDT",),
        sizing_mode=EventSizingMode.FIXED_PCT,
        use_maker_entry=False,
        min_prob_win=Decimal("0.585"),
        min_ev_per_share=Decimal("0.01"),
        min_window_sigma_bps=16.0,
    )
    runner = EventBacktestRunner(cfg, initial_equity=Decimal("1000"))
    rep = runner.run(
        {"BNBUSDT": ds5},
        eval_start_ts=t_eval,
        eval_end_ts=t_eval,
        precomputed_preds={"BNBUSDT": ({wi: 0.70}, {wi: 0.95})},
        mc_simulations=0,
    )
    assert rep.total_trades == 0
    assert rep.reject_reasons.get("LOW_VOL_TIE_GUARD", 0) == 1


def test_f16_live_trailing_boundary_matches_backtest_exactly() -> None:
    """F16 Lorentzian k-NN at live trailing boundary must match backtest bit-for-bit with zero lookahead."""
    ext = EventFactorExtractor()
    spot_full = _make_synthetic_1m(n=2400, seed=55)
    perp_full = _make_synthetic_1m(n=2400, seed=56)

    for win_min in (5, 15):
        bt_ds = ext.build_dataset("ETHUSDT", spot_full, perp_full, window_minutes=win_min, knn_lookback_windows=80, knn_k=12)
        # Pick a historical window boundary well inside the series and truncate right before it (live view)
        target_wi = len(bt_ds.window_start_indices) - 10
        target_m0 = int(bt_ds.window_start_indices[target_wi])
        spot_live = {k: v[:target_m0].copy() for k, v in spot_full.items()}
        perp_live = {k: v[:target_m0].copy() for k, v in perp_full.items()}

        live_ds = ext.build_dataset("ETHUSDT", spot_live, perp_live, window_minutes=win_min, knn_lookback_windows=80, knn_k=12)
        live_last = len(live_ds.spot_close) - 1
        assert live_last == target_m0 - 1
        # Entire 20-factor vector including F16 (col 15) must match backtest identically
        np.testing.assert_allclose(live_ds.bar_factors[live_last], bt_ds.bar_factors[target_m0 - 1], rtol=0.0, atol=1e-12)
        assert float(live_ds.bar_factors[live_last, 15]) != 0.0
