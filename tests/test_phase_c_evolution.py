"""Phase C unit tests: DatasetCurator, WFO zero-leakage, PromotionGate plateau/MC, EvolutionEngine."""

from decimal import Decimal
from pathlib import Path

from quant_engine.domain.enums import CloseReason, DataSliceMode, RegimeLabel, Side, Timeframe
from quant_engine.domain.models import Bar, InstrumentSpec, TradeRecord
from quant_engine.evolution import (
    DatasetCurator,
    EvolutionEngine,
    PromotionGate,
    PromotionGateConfig,
    build_rolling_wfo_folds,
)
from quant_engine.storage.sqlite_store import SQLiteStore


def _make_synthetic_bars(n_bars: int, start_ts: int = 1700000000000) -> list[Bar]:
    bars: list[Bar] = []
    price = Decimal("50000")
    for i in range(n_bars):
        # First third: trend up, second third: high-vol range, last third: trend down
        if i < n_bars // 3:
            delta = Decimal("25") if (i % 5) != 0 else Decimal("-10")
        elif i < (2 * n_bars) // 3:
            delta = Decimal("80") if (i % 2) == 0 else Decimal("-78")
        else:
            delta = Decimal("-25") if (i % 5) != 0 else Decimal("10")
        o = price
        c = max(Decimal("1000"), price + delta)
        h = max(o, c) + Decimal("30")
        l = min(o, c) - Decimal("30")
        ts_open = start_ts + i * Timeframe.M5.interval_ms
        bars.append(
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
    return bars


def _trade(idx: int, r: str) -> TradeRecord:
    r_dec = Decimal(r)
    return TradeRecord(
        position_id=f"p_{idx}",
        symbol="BTCUSDT",
        side=Side.LONG,
        open_scenario="H2_L2_PULLBACK",
        open_ts=1000 + idx * 1000,
        close_ts=1500 + idx * 1000,
        close_reason=CloseReason.LIMIT_TP if r_dec > 0 else CloseReason.INITIAL_SL,
        gross_pnl=r_dec * Decimal("100"),
        total_fee=Decimal("5"),
        net_pnl=r_dec * Decimal("100") - Decimal("5"),
        realized_r=r_dec,
        mfe_r=max(Decimal("0.1"), r_dec + Decimal("0.3")),
        mae_r=Decimal("-0.4"),
    )


def test_dataset_curator_tagging_and_slicing() -> None:
    # 21 days of 5m bars = 6048 bars -> 3 windows of 7 days each
    bars = _make_synthetic_bars(6048)
    curator = DatasetCurator(window_days=7)
    windows = curator.tag_windows(bars)
    assert len(windows) >= 3
    labels = {w.label for w in windows}
    assert RegimeLabel.TREND_UP in labels or RegimeLabel.TREND_DOWN in labels

    recent = curator.curate(bars, mode=DataSliceMode.RECENT_ADAPTIVE, recent_days=10)
    assert 0 < len(recent.bars) < len(bars)

    balanced = curator.curate(bars, mode=DataSliceMode.REGIME_BALANCED, recent_days=14)
    assert len(balanced.bars) > 0
    # Bars must remain strictly chronological
    assert all(balanced.bars[i].ts_open < balanced.bars[i + 1].ts_open for i in range(len(balanced.bars) - 1))

    custom = curator.curate(
        bars,
        mode=DataSliceMode.CUSTOM_SLICE,
        start_ts_ms=bars[100].ts_open,
        end_ts_ms=bars[500].ts_close,
    )
    assert len(custom.bars) == 401


def test_rolling_wfo_folds_zero_leakage() -> None:
    bars = _make_synthetic_bars(900)
    folds = build_rolling_wfo_folds(bars, n_folds=3, is_ratio=0.70, time_decay=0.75)
    assert len(folds) == 3

    for i, f in enumerate(folds):
        # Strict anti-leakage: IS ends strictly before OOS starts
        assert f.is_bars[-1].ts_close < f.oos_bars[0].ts_open
        if i > 0:
            # Non-overlapping chronological OOS slices and increasing recency weight
            assert folds[i - 1].oos_bars[-1].ts_close < f.oos_bars[0].ts_open
            assert f.weight > folds[i - 1].weight


def test_promotion_gate_plateau_and_monte_carlo() -> None:
    gate = PromotionGate(
        PromotionGateConfig(
            min_oos_trades=10,
            min_oos_is_ratio=Decimal("0.60"),
            max_plateau_drop_pct=Decimal("0.30"),
            mc_iterations=200,
            max_mc_dd_95_r=Decimal("8.0"),
        )
    )
    good_trades = [_trade(i, "1.5" if i % 2 == 0 else "-0.8") for i in range(16)]
    params = {"min_clv": "0.65", "sl_buffer_atr": "0.15"}

    # Stable plateau evaluator -> PASS
    rep_pass = gate.evaluate(
        is_expectancy_r=Decimal("0.40"),
        oos_expectancy_r=Decimal("0.35"),
        oos_trades=good_trades,
        params=params,
        numeric_keys=["min_clv", "sl_buffer_atr"],
        eval_expectancy_fn=lambda p: Decimal("0.30"),
    )
    assert rep_pass.passed is True

    # Spiky overfit evaluator (perturbation drops from 0.35 -> 0.10, > 30% drop) -> FAIL
    rep_spike = gate.evaluate(
        is_expectancy_r=Decimal("0.40"),
        oos_expectancy_r=Decimal("0.35"),
        oos_trades=good_trades,
        params=params,
        numeric_keys=["min_clv"],
        eval_expectancy_fn=lambda p: Decimal("0.10"),
    )
    assert rep_spike.passed is False
    plateau_chk = next(c for c in rep_spike.checks if c.name == "PLATEAU_STABILITY")
    assert plateau_chk.passed is False


def test_evolution_engine_end_to_end_persists_experiment(tmp_path: Path) -> None:
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))
    bars = _make_synthetic_bars(500)
    store = SQLiteStore(tmp_path / "evo.db")

    engine = EvolutionEngine(
        instrument=inst,
        strategy_id="pa_v2",
        gate_config=PromotionGateConfig(min_oos_trades=5, mc_iterations=50),
        store=store,
    )
    summary = engine.run_evolution(
        bars=bars,
        slice_mode=DataSliceMode.RECENT_ADAPTIVE,
        recent_days=30,
        tf_pairs=((Timeframe.M15, Timeframe.H1),),
        n_trials=3,
        n_folds=2,
        top_k=1,
        workers=1,
    )
    assert len(summary.ablation_results) == 5
    assert len(summary.top_candidates) == 1
    assert len(summary.persisted_run_ids) == 1
    assert len(store.list_experiments("pa_v2", "BTCUSDT")) == 1
    store.close()


def test_evolution_summary_reports_curated_vs_cached_bar_counts() -> None:
    # 10 days of 5m bars (2880 bars), sliced to recent 3 days (864 bars)
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"))
    bars = _make_synthetic_bars(10 * 288)
    engine = EvolutionEngine(
        instrument=inst,
        strategy_id="pa_v2",
        gate_config=PromotionGateConfig(min_oos_trades=1, mc_iterations=20),
        store=None,
    )
    summary = engine.run_evolution(
        bars=bars,
        slice_mode=DataSliceMode.RECENT_ADAPTIVE,
        recent_days=3,
        tf_pairs=((Timeframe.M15, Timeframe.H1),),
        n_trials=1,
        n_folds=2,
        top_k=1,
        workers=1,
    )
    assert summary.total_cached_bars == 10 * 288
    assert summary.curated_bars_count == 3 * 288

