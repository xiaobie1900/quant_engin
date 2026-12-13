"""M4 unit tests: PA_V2.1 single-TF ablation pool, Optuna WFO parameter space, and PromotionGate."""

from decimal import Decimal

from quant_engine.config import RiskConfig
from quant_engine.domain.enums import DataSliceMode, Timeframe
from quant_engine.domain.models import Bar, InstrumentSpec
from quant_engine.evolution.gates import PromotionGateConfig
from quant_engine.evolution.optimizer import EvolutionEngine


def _synth_bars(count: int = 360) -> list[Bar]:
    bars: list[Bar] = []
    ts0 = 1700000000000
    px = 50000.0
    for i in range(count):
        phase = i % 36
        step = 35.0 if phase < 22 else -28.0
        o = px
        c = px + step
        h = max(o, c) + 25.0
        l = min(o, c) - 25.0
        bars.append(
            Bar(
                symbol="BTCUSDT",
                timeframe=Timeframe.M5,
                ts_open=ts0 + i * Timeframe.M5.interval_ms,
                ts_close=ts0 + (i + 1) * Timeframe.M5.interval_ms - 1,
                open=Decimal(f"{o:.2f}"),
                high=Decimal(f"{h:.2f}"),
                low=Decimal(f"{l:.2f}"),
                close=Decimal(f"{c:.2f}"),
                volume=Decimal("100"),
            )
        )
        px = c
    return bars


def test_pa_v2_1_evolution_single_tf_pool_and_gate_report() -> None:
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")
    engine = EvolutionEngine(
        instrument=inst,
        risk_config=RiskConfig(),
        strategy_id="pa_v2.1",
        gate_config=PromotionGateConfig(min_oos_trades=1, mc_iterations=50),
        store=None,
    )
    bars = _synth_bars(360)
    summary = engine.run_evolution(
        bars=bars,
        slice_mode=DataSliceMode.RECENT_ADAPTIVE,
        recent_days=30,
        tf_pairs=((Timeframe.M15, None), (Timeframe.M30, None)),
        n_trials=3,
        n_folds=2,
        top_k=1,
        workers=1,
    )
    assert summary.strategy_id == "pa_v2.1"
    assert len(summary.ablation_results) == 12  # 2 single TFs x 6 presets
    assert all(r.ctx_tf is None for r in summary.ablation_results)
    assert all("+" not in r.timeframe_pair for r in summary.ablation_results)
    assert len(summary.top_candidates) == 1
    cand = summary.top_candidates[0]
    assert cand.ctx_tf is None
    assert "signal_bar_clv_min" in cand.params
    assert "swing_target_r" in cand.params
    assert len(cand.gate_report.checks) == 4
