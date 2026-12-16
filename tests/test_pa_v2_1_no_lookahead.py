"""Automated anti-lookahead guard tests for PA_V2.1 (prefix, future-perturbation, runner, and advisor invariance)."""

from __future__ import annotations

import random
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import pytest

from quant_engine.adapters.paper_executor import PaperExecutor
from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import AppConfig, RiskConfig
from quant_engine.domain.enums import AssetClass, Side, Timeframe
from quant_engine.domain.models import Bar, FeeProfile, InstrumentSpec
from quant_engine.oms.position_sm import PositionManager
from quant_engine.risk.portfolio_gate import AccountState, PortfolioRiskGate
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.strategy.multi_resampler import MultiTimeframeResampler
from quant_engine.strategy.pa_v2_1.engine import PaV21Engine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PARQUET_DIR = PROJECT_ROOT / "data" / "parquet"

BTC_INST = InstrumentSpec(
    symbol="BTCUSDT",
    tick_size=Decimal("0.1"),
    step_size=Decimal("0.001"),
    min_notional=Decimal("100"),
    correlation_group="CRYPTO_MAJOR",
    asset_class=AssetClass.CRYPTO_PERP,
    fee_profile=FeeProfile(),
)


def _all_features_params() -> dict[str, Any]:
    """Enable all 11 PA_V2.1 setups and all new optional features to guard every code path against lookahead."""
    return {
        "enable_h2_l2_ema": True,
        "enable_h1_l1_tight": True,
        "enable_first_ema_gap": True,
        "enable_breakout_pullback": True,
        "enable_failed_breakout": True,
        "enable_tr_fade": True,
        "enable_wedge_reversal": True,
        "enable_double_top_bottom": True,
        "enable_mtr": True,
        "enable_bo_follow_through": True,
        "enable_tr_breakout": True,
        "tr_bo_min_bars_in_range": 4,
        "min_sl_atr": "0.80",
        "max_sl_atr": "4.50",
        "opposing_cap_mode": "skip_with_trend",
        "opposing_min_touches": 2,
        "use_measured_move_target": True,
        "tr_discipline_mode": "relaxed",
        "slow_ema_period": 50,
        "slow_ema_filter_mode": "trend_only",
        "trail_mode": "atr",
        "trail_atr_mult": "2.00",
        "enable_strong_reversal_exit": True,
        "enable_ai_flip_exit": True,
        "enable_weak_ft_tighten": True,
        "min_bars_between_signals": 0,
        "min_ev_r": "-0.10",
    }


def _make_synthetic_5m_bars(n: int = 1800, seed: int = 7) -> list[Bar]:
    """Deterministic multi-regime 5m bars (uptrend -> TR -> breakout -> downtrend -> wedge)."""
    rng = random.Random(seed)
    bars: list[Bar] = []
    px = Decimal("50000.0")
    base_ts = int(datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    step_ms = 5 * 60 * 1000
    for i in range(n):
        phase = (i // 300) % 5
        drift = {0: 18.0, 1: 0.0, 2: -22.0, 3: 12.0, 4: -4.0}[phase]
        shock = rng.gauss(drift, 65.0)
        o = px
        c = max(Decimal("1000.0"), (o + Decimal(f"{shock:.1f}")).quantize(Decimal("0.1")))
        wick_up = Decimal(f"{abs(rng.gauss(30.0, 25.0)):.1f}")
        wick_dn = Decimal(f"{abs(rng.gauss(30.0, 25.0)):.1f}")
        h = max(o, c) + wick_up
        lo = min(o, c) - wick_dn
        ts_open = base_ts + i * step_ms
        bars.append(
            Bar(
                symbol="BTCUSDT",
                timeframe=Timeframe.M5,
                ts_open=ts_open,
                ts_close=ts_open + step_ms - 1,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=Decimal("100"),
            )
        )
        px = c
    return bars


def _perturb_after(bars: list[Bar], cut_idx: int, seed: int = 99) -> list[Bar]:
    """Keep bars[:cut_idx] bit-for-bit identical while aggressively perturbing bars[cut_idx:]."""
    rng = random.Random(seed + cut_idx)
    head = list(bars[:cut_idx])
    tail = list(bars[cut_idx:])
    if not tail:
        return head

    # Shuffle relative returns & inject large shocks after cut_idx while preserving monotonic timestamps
    perturbed_tail: list[Bar] = []
    prev_close = head[-1].close
    for b in tail:
        mult = Decimal(f"{rng.uniform(0.95, 1.05):.4f}")
        o = (prev_close * mult).quantize(Decimal("0.1"))
        c = (o * Decimal(f"{rng.uniform(0.96, 1.04):.4f}")).quantize(Decimal("0.1"))
        spread = (max(o, c) * Decimal(f"{rng.uniform(0.002, 0.02):.4f}")).quantize(Decimal("0.1"))
        h = max(o, c) + spread
        lo = max(Decimal("1.0"), min(o, c) - spread)
        perturbed_tail.append(
            Bar(
                symbol=b.symbol,
                timeframe=b.timeframe,
                ts_open=b.ts_open,
                ts_close=b.ts_close,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=b.volume,
            )
        )
        prev_close = c
    return head + perturbed_tail


def _collect_plans_until(
    engine_factory: Callable[[], PaV21Engine],
    bars_5m: list[Bar],
    cut_ts: int,
) -> list[tuple[Any, ...]]:
    """Run PaV21Engine on bars_5m and record all TradePlans emitted with ts_event <= cut_ts."""
    eng = engine_factory()
    resampler = MultiTimeframeResampler("BTCUSDT", Timeframe.M5, eng.required_timeframes())
    out: list[tuple[Any, ...]] = []
    for b in bars_5m:
        closed = resampler.on_bar(b)
        exec_bar = closed.get(eng.exec_tf)
        if exec_bar is None:
            continue
        plans = eng.on_exec_bar(exec_bar, BTC_INST, f"snap_{exec_bar.ts_close}")
        for p in plans:
            if p.ts_event <= cut_ts:
                out.append(
                    (
                        p.signal_id,
                        p.scenario_tag,
                        p.side,
                        p.entry_spec.order_type,
                        p.entry_spec.entry_price,
                        p.entry_spec.ttl_bars,
                        p.initial_stop_loss,
                        p.exit_policy.take_profit_price,
                        p.exit_policy.partial_tp_price,
                    )
                )
    return out


def _collect_advice_until(
    engine_factory: Callable[[], PaV21Engine],
    bars_5m: list[Bar],
    cut_ts: int,
) -> list[tuple[Any, ...]]:
    """Run full Resampler -> OMS -> Advisor loop and record all PositionAdvice emitted with bar.ts_close <= cut_ts."""
    eng = engine_factory()
    resampler = MultiTimeframeResampler("BTCUSDT", Timeframe.M5, eng.required_timeframes())
    instruments = {"BTCUSDT": BTC_INST}
    risk_cfg = RiskConfig(
        min_stop_loss_pct=Decimal("0.0005"),
        max_fee_to_risk_ratio=Decimal("0.90"),
        min_rr_ratio=Decimal("0.5"),
    )
    gate = PortfolioRiskGate(risk_cfg, instruments)
    oms = PositionManager(instruments, advisor=eng.position_advisor)
    executor = PaperExecutor()
    account = AccountState(equity=Decimal("10000"))

    recorded_advice: list[tuple[Any, ...]] = []
    orig_advise = eng.position_advisor.advise

    def _wrapped_advise(pos_ctx, bar, inst):
        adv = orig_advise(pos_ctx, bar, inst)
        if adv is not None and bar.ts_close <= cut_ts:
            recorded_advice.append(
                (bar.ts_close, pos_ctx.position_id, adv.action, adv.target_price, adv.reason_code)
            )
        return adv

    eng.position_advisor.advise = _wrapped_advise  # type: ignore[method-assign]

    def _dispatch(order, ref_px):
        fill = executor.submit_order(order, ref_px)
        if fill is not None:
            _on_fill(fill, ref_px)

    def _on_fill(fill, ref_px):
        new_orders, cancels, trade = oms.on_fill(fill)
        for cid in cancels:
            executor.cancel_order(cid)
        for no in new_orders:
            _dispatch(no, ref_px)
        if trade is not None:
            account.equity += trade.net_pnl

    for b in bars_5m:
        for fill in executor.on_bar(b):
            _on_fill(fill, b.close)
        exec_bar = resampler.on_bar(b).get(eng.exec_tf)
        if exec_bar is None:
            continue
        oms_orders, oms_cancels = oms.on_bar(exec_bar, eng.exec_bars, advisor=eng.position_advisor)
        for cid in oms_cancels:
            executor.cancel_order(cid)
        for no in oms_orders:
            _dispatch(no, exec_bar.close)
        plans = eng.on_exec_bar(exec_bar, BTC_INST, f"snap_{exec_bar.ts_close}")
        for p in plans:
            ev = gate.evaluate(
                plan=p,
                account=account,
                active_positions=oms.active_positions(),
                current_price=exec_bar.close,
                now_ts_ms=exec_bar.ts_close,
                opposing_level_provider=eng.opposing_level_provider,
            )
            if ev.decision.value == "APPROVED":
                _, entry_order = oms.submit_plan(p, ev.approved_quantity, exec_bar.ts_close)
                _dispatch(entry_order, exec_bar.close)

    return recorded_advice


def _closed_trades_until(
    bars_5m: list[Bar],
    cut_ts: int,
    exec_tf: Timeframe,
    params: dict[str, Any],
) -> list[tuple[Any, ...]]:
    risk_cfg = RiskConfig(
        min_stop_loss_pct=Decimal("0.0005"),
        max_fee_to_risk_ratio=Decimal("0.90"),
        min_rr_ratio=Decimal("0.5"),
    )
    runner = BacktestRunner(
        instrument=BTC_INST,
        risk_config=risk_cfg,
        strategy_id="pa_v2.1",
        exec_tf=exec_tf,
        ctx_tf=None,
        strategy_params=params,
        fast_eval=True,
        check_same_bar_sl=True,
    )
    rep = runner.run(bars_5m)
    return [
        (t.open_ts, t.close_ts, t.side, t.open_scenario, t.close_reason, t.realized_r, t.net_pnl)
        for t in rep.trades
        if t.close_ts <= cut_ts
    ]


@pytest.mark.parametrize("exec_tf", [Timeframe.M5, Timeframe.M15])
def test_synthetic_prefix_perturbation_runner_and_advisor_no_lookahead(exec_tf: Timeframe) -> None:
    """Strict zero-lookahead check on synthetic multi-regime data across plans, advisor, and closed trades."""
    bars = _make_synthetic_5m_bars(n=1500, seed=11)
    params = _all_features_params()
    factory = lambda: PaV21Engine(symbol="BTCUSDT", exec_tf=exec_tf, ctx_tf=None, params=params)

    cut_indices = [450, 750, 1050]
    full_plans_max = _collect_plans_until(factory, bars, bars[-1].ts_close)
    assert len(full_plans_max) > 0, "Expected synthetic bars to generate at least one TradePlan"

    for k in cut_indices:
        cut_ts = bars[k - 1].ts_close
        perturbed = _perturb_after(bars, k, seed=101)

        plans_prefix = _collect_plans_until(factory, bars[:k], cut_ts)
        plans_full = _collect_plans_until(factory, bars, cut_ts)
        plans_perturbed = _collect_plans_until(factory, perturbed, cut_ts)
        assert plans_prefix == plans_full, f"Prefix vs full mismatch at k={k}"
        assert plans_prefix == plans_perturbed, f"Prefix vs future-perturbed mismatch at k={k}"

        adv_prefix = _collect_advice_until(factory, bars[:k], cut_ts)
        adv_perturbed = _collect_advice_until(factory, perturbed, cut_ts)
        assert adv_prefix == adv_perturbed, f"Advisor mismatch under future perturbation at k={k}"

        tr_prefix = _closed_trades_until(bars[:k], cut_ts, exec_tf, params)
        tr_full = _closed_trades_until(bars, cut_ts, exec_tf, params)
        tr_perturbed = _closed_trades_until(perturbed, cut_ts, exec_tf, params)
        assert tr_prefix == tr_full, f"Runner closed trades prefix vs full mismatch at k={k}"
        assert tr_prefix == tr_perturbed, f"Runner closed trades prefix vs perturbed mismatch at k={k}"


def test_real_btc_20k_bars_five_cutpoints_no_lookahead() -> None:
    """Real BTCUSDT 5m data (~20,000 bars, 5 cutpoints): prefix, future perturbation, runner & advisor invariance."""
    parquet_file = PARQUET_DIR / "BTCUSDT_5m.parquet"
    if not parquet_file.exists():
        pytest.skip("BTCUSDT_5m.parquet not available locally")

    pq = ParquetBarStore(PARQUET_DIR)
    start_ts = int(datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    all_bars = [b for b in pq.read_bars("BTCUSDT", Timeframe.M5) if b.ts_open >= start_ts][:20000]
    if len(all_bars) < 10000:
        pytest.skip("Not enough BTCUSDT 5m bars after 2026-01-01")

    params = _all_features_params()
    factory = lambda: PaV21Engine(symbol="BTCUSDT", exec_tf=Timeframe.M15, ctx_tf=None, params=params)

    # 5 aligned 15m-boundary cutpoints across the 20k slice
    n = len(all_bars)
    cut_indices = [((n * frac) // 10 // 3) * 3 for frac in (2, 4, 5, 7, 9)]

    full_plans_all = _collect_plans_until(factory, all_bars, all_bars[-1].ts_close)
    assert len(full_plans_all) >= 20, f"Expected substantial plans on 20k real BTC bars, got {len(full_plans_all)}"

    for k in cut_indices:
        cut_ts = all_bars[k - 1].ts_close
        perturbed = _perturb_after(all_bars, k, seed=2026)

        plans_prefix = _collect_plans_until(factory, all_bars[:k], cut_ts)
        plans_full = _collect_plans_until(factory, all_bars, cut_ts)
        plans_perturbed = _collect_plans_until(factory, perturbed, cut_ts)

        assert plans_prefix == plans_full, f"Real BTC prefix vs full mismatch at k={k}"
        assert plans_prefix == plans_perturbed, f"Real BTC prefix vs future-perturbed mismatch at k={k}"

    # Verify Runner & Advisor invariance on the mid cutpoint as well
    mid_k = cut_indices[2]
    mid_cut_ts = all_bars[mid_k - 1].ts_close
    mid_perturbed = _perturb_after(all_bars, mid_k, seed=303)
    assert _closed_trades_until(all_bars[:mid_k], mid_cut_ts, Timeframe.M15, params) == _closed_trades_until(
        mid_perturbed, mid_cut_ts, Timeframe.M15, params
    )
    assert _collect_advice_until(factory, all_bars[:mid_k], mid_cut_ts) == _collect_advice_until(
        factory, mid_perturbed, mid_cut_ts
    )
