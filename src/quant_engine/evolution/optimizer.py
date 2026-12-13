"""Two-stage automated evolution engine: Stage 1 Ablation + Stage 2 Optuna TPE Rolling WFO."""

import json
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import uuid4

import optuna

from quant_engine.backtest.runner import BacktestReport, BacktestRunner
from quant_engine.config import RiskConfig
from quant_engine.domain.enums import DataSliceMode, Timeframe
from quant_engine.domain.models import Bar, ExperimentRecord, InstrumentSpec, ParamVersionRecord, TradeRecord
from quant_engine.evolution.curator import CuratedDataset, DatasetCurator
from quant_engine.evolution.gates import (
    PromotionGate,
    PromotionGateConfig,
    PromotionGateReport,
    build_param_version_snapshot,
)
from quant_engine.storage.sqlite_store import SQLiteStore

ZERO = Decimal("0")

DEFAULT_TF_PAIRS: tuple[tuple[Timeframe, Timeframe | None], ...] = (
    (Timeframe.M5, Timeframe.H1),
    (Timeframe.M15, Timeframe.H1),
    (Timeframe.M15, Timeframe.H4),
)

DEFAULT_SINGLE_TFS: tuple[tuple[Timeframe, Timeframe | None], ...] = (
    (Timeframe.M5, None),
    (Timeframe.M15, None),
    (Timeframe.M30, None),
    (Timeframe.H1, None),
)

SETUP_ABLATION_PRESETS: list[tuple[str, dict[str, Any]]] = [
    ("ALL_CORE", {"enable_h2_l2": True, "enable_bo_retest": True, "enable_failed_bo_sweep": True, "enable_mtr_reversal": False}),
    ("TREND_ONLY", {"enable_h2_l2": True, "enable_bo_retest": True, "enable_failed_bo_sweep": False, "enable_mtr_reversal": False}),
    ("H2_L2_ONLY", {"enable_h2_l2": True, "enable_bo_retest": False, "enable_failed_bo_sweep": False, "enable_mtr_reversal": False}),
    ("SWEEP_ONLY", {"enable_h2_l2": False, "enable_bo_retest": False, "enable_failed_bo_sweep": True, "enable_mtr_reversal": False}),
    ("ALL_WITH_MTR", {"enable_h2_l2": True, "enable_bo_retest": True, "enable_failed_bo_sweep": True, "enable_mtr_reversal": True}),
]

PA_V2_1_ABLATION_PRESETS: list[tuple[str, dict[str, Any]]] = [
    (
        "ALL_9",
        {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": True,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": True,
            "enable_failed_breakout": True,
            "enable_tr_fade": True,
            "enable_wedge_reversal": True,
            "enable_double_top_bottom": True,
            "enable_mtr": True,
        },
    ),
    (
        "TREND_PB",
        {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": True,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": True,
            "enable_failed_breakout": False,
            "enable_tr_fade": False,
            "enable_wedge_reversal": False,
            "enable_double_top_bottom": False,
            "enable_mtr": False,
        },
    ),
    (
        "TREND_MTR",
        {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": False,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": True,
            "enable_failed_breakout": False,
            "enable_tr_fade": False,
            "enable_wedge_reversal": False,
            "enable_double_top_bottom": True,
            "enable_mtr": True,
        },
    ),
    (
        "RANGE_FBO",
        {
            "enable_h2_l2_ema": False,
            "enable_h1_l1_tight": False,
            "enable_first_ema_gap": False,
            "enable_breakout_pullback": False,
            "enable_failed_breakout": True,
            "enable_tr_fade": True,
            "enable_wedge_reversal": False,
            "enable_double_top_bottom": True,
            "enable_mtr": False,
        },
    ),
    (
        "REVERSAL_CORE",
        {
            "enable_h2_l2_ema": False,
            "enable_h1_l1_tight": False,
            "enable_first_ema_gap": False,
            "enable_breakout_pullback": False,
            "enable_failed_breakout": True,
            "enable_tr_fade": False,
            "enable_wedge_reversal": True,
            "enable_double_top_bottom": True,
            "enable_mtr": True,
        },
    ),
    (
        "SWING_SELECT",
        {
            "enable_h2_l2_ema": True,
            "enable_h1_l1_tight": False,
            "enable_first_ema_gap": True,
            "enable_breakout_pullback": True,
            "enable_failed_breakout": True,
            "enable_tr_fade": False,
            "enable_wedge_reversal": True,
            "enable_double_top_bottom": True,
            "enable_mtr": True,
        },
    ),
]


def _tf_label(exec_tf: Timeframe, ctx_tf: Timeframe | None) -> str:
    return exec_tf.value if ctx_tf is None else f"{exec_tf.value}+{ctx_tf.value}"


@dataclass(frozen=True, slots=True)
class RollingWFOFold:
    """Strictly chronological walk-forward fold (IS strictly precedes OOS)."""

    fold_index: int
    is_bars: list[Bar]
    oos_bars: list[Bar]
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class AblationResult:
    timeframe_pair: str
    exec_tf: Timeframe
    ctx_tf: Timeframe | None
    preset_name: str
    params: dict[str, Any]
    trades: int
    win_rate: Decimal
    expectancy_r: Decimal
    max_drawdown_r: Decimal
    net_pnl: Decimal


@dataclass(frozen=True, slots=True)
class EvolutionCandidate:
    experiment_id: str
    timeframe_pair: str
    exec_tf: Timeframe
    ctx_tf: Timeframe | None
    params: dict[str, Any]
    is_expectancy_r: Decimal
    oos_expectancy_r: Decimal
    oos_trades_count: int
    oos_win_rate: Decimal
    oos_max_dd_r: Decimal
    objective_score: float
    gate_report: PromotionGateReport
    param_version: ParamVersionRecord | None = None


@dataclass(frozen=True, slots=True)
class EvolutionSummary:
    symbol: str
    strategy_id: str
    slice_mode: DataSliceMode
    regime_distribution: dict[str, float]
    ablation_results: list[AblationResult]
    top_candidates: list[EvolutionCandidate]
    persisted_run_ids: list[str] = field(default_factory=list)
    total_cached_bars: int = 0
    curated_bars_count: int = 0


def build_rolling_wfo_folds(
    bars: list[Bar],
    n_folds: int = 3,
    is_ratio: float = 0.70,
    time_decay: float = 0.75,
) -> list[RollingWFOFold]:
    """Split bars into chronological rolling IS/OOS folds with zero lookahead leakage."""
    n = len(bars)
    if n < 100:
        return []
    n_folds = max(1, n_folds)
    # Partition into overlapping rolling windows covering the full slice
    # Window size W, step S such that W + (n_folds - 1) * S == n
    if n_folds == 1:
        split = int(n * is_ratio)
        if split < 20 or (n - split) < 20:
            return []
        return [RollingWFOFold(fold_index=0, is_bars=bars[:split], oos_bars=bars[split:], weight=1.0)]

    # Each OOS chunk is ~(1 - is_ratio) of a fold; step forward by OOS length so OOS windows never overlap
    oos_len = max(20, int(n / (n_folds + (is_ratio / max(0.05, 1.0 - is_ratio)))))
    is_len = max(40, int(oos_len * (is_ratio / max(0.05, 1.0 - is_ratio))))
    if is_len + oos_len > n:
        split = int(n * is_ratio)
        return [RollingWFOFold(fold_index=0, is_bars=bars[:split], oos_bars=bars[split:], weight=1.0)]

    folds: list[RollingWFOFold] = []
    # Anchor the last fold at the end of the dataset so most recent bars are always evaluated OOS
    for k in range(n_folds):
        oos_end = n - (n_folds - 1 - k) * oos_len
        oos_start = oos_end - oos_len
        is_start = max(0, oos_start - is_len)
        if oos_start <= is_start + 20 or oos_end <= oos_start + 10:
            continue
        is_slice = bars[is_start:oos_start]
        oos_slice = bars[oos_start:oos_end]
        # Guarantee strict chronological separation
        assert is_slice[-1].ts_close < oos_slice[0].ts_open
        # Recent folds get higher weight (k == n_folds - 1 has weight 1.0)
        weight = time_decay ** (n_folds - 1 - k)
        folds.append(RollingWFOFold(fold_index=k, is_bars=is_slice, oos_bars=oos_slice, weight=weight))

    return folds


def _eval_ablation_worker(payload: tuple[Any, ...]) -> AblationResult:
    """Top-level picklable worker for Windows/Linux multiprocessing Stage 1 ablation."""
    instrument, risk_cfg, strategy_id, exec_tf, ctx_tf, preset_name, params, bars = payload
    runner = BacktestRunner(
        instrument=instrument,
        risk_config=risk_cfg,
        strategy_id=strategy_id,
        exec_tf=exec_tf,
        ctx_tf=ctx_tf,
        strategy_params=params,
        fast_eval=True,
        check_same_bar_sl=(strategy_id == "pa_v2.1"),
    )
    rep = runner.run(bars)
    return AblationResult(
        timeframe_pair=_tf_label(exec_tf, ctx_tf),
        exec_tf=exec_tf,
        ctx_tf=ctx_tf,
        preset_name=preset_name,
        params=params,
        trades=rep.total_trades,
        win_rate=rep.win_rate,
        expectancy_r=rep.expectancy_r,
        max_drawdown_r=rep.max_drawdown_r,
        net_pnl=rep.ending_equity - Decimal("10000"),
    )


class EvolutionEngine:
    """Orchestrates DatasetCurator -> Stage 1 Ablation -> Stage 2 Optuna WFO -> PromotionGate."""

    CORE_NUMERIC_KEYS = [
        "min_clv",
        "sl_buffer_atr",
        "be_trigger_r",
        "partial_target_r",
        "partial_close_pct",
        "time_stop_bars",
    ]
    PA_V2_1_NUMERIC_KEYS = [
        "signal_bar_clv_min",
        "sl_buffer_atr",
        "scalp_target_r",
        "swing_target_r",
        "be_trigger_r",
        "time_stop_bars",
        "wr_broad_pullback",
    ]

    def __init__(
        self,
        instrument: InstrumentSpec,
        risk_config: RiskConfig | None = None,
        strategy_id: str = "pa_v2",
        gate_config: PromotionGateConfig | None = None,
        store: SQLiteStore | None = None,
    ) -> None:
        self.instrument = instrument
        self.risk_cfg = risk_config or RiskConfig()
        self.strategy_id = strategy_id
        self.gate = PromotionGate(gate_config)
        self.store = store
        self.curator = DatasetCurator(window_days=7)

    def run_stage1_ablation(
        self,
        bars: list[Bar],
        tf_pairs: tuple[tuple[Timeframe, Timeframe | None], ...] | None = None,
        base_params: dict[str, Any] | None = None,
        workers: int = 1,
    ) -> list[AblationResult]:
        """Stage 1: evaluate timeframe pool × setup toggle presets in fast_eval memory mode."""
        is_v21 = self.strategy_id == "pa_v2.1"
        effective_tfs = tf_pairs if tf_pairs is not None else (DEFAULT_SINGLE_TFS if is_v21 else DEFAULT_TF_PAIRS)
        presets = PA_V2_1_ABLATION_PRESETS if is_v21 else SETUP_ABLATION_PRESETS

        tasks: list[tuple[Any, ...]] = []
        for exec_tf, ctx_tf in effective_tfs:
            eff_ctx = None if is_v21 else ctx_tf
            for preset_name, preset_flags in presets:
                merged = dict(base_params or {})
                merged.update(preset_flags)
                tasks.append(
                    (
                        self.instrument,
                        self.risk_cfg,
                        self.strategy_id,
                        exec_tf,
                        eff_ctx,
                        preset_name,
                        merged,
                        bars,
                    )
                )

        if workers > 1 and len(tasks) > 1:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(_eval_ablation_worker, tasks))
        else:
            results = [_eval_ablation_worker(t) for t in tasks]

        # Sort by expectancy_r descending (prefer combinations with >= 5 trades)
        results.sort(
            key=lambda r: (1 if r.trades >= 5 else 0, float(r.expectancy_r), r.trades),
            reverse=True,
        )
        return results

    def _eval_wfo(
        self,
        folds: list[RollingWFOFold],
        exec_tf: Timeframe,
        ctx_tf: Timeframe | None,
        params: dict[str, Any],
    ) -> tuple[Decimal, Decimal, list[TradeRecord], float]:
        """Run fast_eval across all WFO folds; return (is_exp_r, oos_exp_r, all_oos_trades, weighted_obj)."""
        is_exps: list[float] = []
        oos_exps: list[float] = []
        weights: list[float] = []
        all_oos_trades: list[TradeRecord] = []

        for fold in folds:
            runner = BacktestRunner(
                instrument=self.instrument,
                risk_config=self.risk_cfg,
                strategy_id=self.strategy_id,
                exec_tf=exec_tf,
                ctx_tf=ctx_tf,
                strategy_params=params,
                fast_eval=True,
                check_same_bar_sl=(self.strategy_id == "pa_v2.1"),
            )
            is_rep = runner.run(fold.is_bars)
            oos_rep = runner.run(fold.oos_bars)
            is_exps.append(float(is_rep.expectancy_r))
            oos_exps.append(float(oos_rep.expectancy_r))
            weights.append(fold.weight)
            all_oos_trades.extend(oos_rep.trades)

        total_w = sum(weights) or 1.0
        weighted_is = sum(e * w for e, w in zip(is_exps, weights)) / total_w
        weighted_oos = sum(e * w for e, w in zip(oos_exps, weights)) / total_w

        # Penalize too few OOS trades to avoid degenerate 1-trade lucky spikes
        trade_penalty = 0.0 if len(all_oos_trades) >= 10 else -0.5 * (10 - len(all_oos_trades)) / 10.0
        objective = weighted_oos + trade_penalty
        return (
            Decimal(f"{weighted_is:.6f}"),
            Decimal(f"{weighted_oos:.6f}"),
            all_oos_trades,
            objective,
        )

    def run_evolution(
        self,
        bars: list[Bar],
        slice_mode: DataSliceMode = DataSliceMode.RECENT_ADAPTIVE,
        recent_days: int = 90,
        tf_pairs: tuple[tuple[Timeframe, Timeframe | None], ...] | None = None,
        n_trials: int = 20,
        n_folds: int = 3,
        top_k: int = 2,
        workers: int = 1,
        base_params: dict[str, Any] | None = None,
    ) -> EvolutionSummary:
        """Execute full evolution pipeline: Curate -> Stage 1 Ablation -> Stage 2 Optuna WFO -> PromotionGate."""
        curated: CuratedDataset = self.curator.curate(
            bars=bars,
            mode=slice_mode,
            recent_days=recent_days,
        )
        work_bars = curated.bars
        if len(work_bars) < 100:
            return EvolutionSummary(
                symbol=self.instrument.symbol,
                strategy_id=self.strategy_id,
                slice_mode=slice_mode,
                regime_distribution=curated.regime_distribution,
                ablation_results=[],
                top_candidates=[],
                total_cached_bars=len(bars),
                curated_bars_count=len(work_bars),
            )

        # Stage 1: Structural & Timeframe Ablation
        ablation_results = self.run_stage1_ablation(
            bars=work_bars,
            tf_pairs=tf_pairs,
            base_params=base_params,
            workers=workers,
        )
        best_ablation = ablation_results[0]
        exec_tf = best_ablation.exec_tf
        ctx_tf = best_ablation.ctx_tf
        tf_pair = _tf_label(exec_tf, ctx_tf)

        folds = build_rolling_wfo_folds(
            work_bars,
            n_folds=n_folds,
            is_ratio=0.70,
            time_decay=0.75 if slice_mode is DataSliceMode.RECENT_ADAPTIVE else 1.0,
        )
        if not folds:
            return EvolutionSummary(
                symbol=self.instrument.symbol,
                strategy_id=self.strategy_id,
                slice_mode=slice_mode,
                regime_distribution=curated.regime_distribution,
                ablation_results=ablation_results,
                top_candidates=[],
                total_cached_bars=len(bars),
                curated_bars_count=len(work_bars),
            )

        # Stage 2: Optuna TPE over 8 high-leverage parameters
        optuna.logging.set_verbosity(optuna.logging.WARNING)
        study = optuna.create_study(
            direction="maximize",
            sampler=optuna.samplers.TPESampler(seed=42),
            pruner=optuna.pruners.MedianPruner(n_startup_trials=5),
        )

        seed_params = dict(best_ablation.params)
        trial_records: list[tuple[float, dict[str, Any], Decimal, Decimal, list[TradeRecord]]] = []

        def _objective(trial: optuna.Trial) -> float:
            candidate_params = dict(seed_params)
            if self.strategy_id == "pa_v2.1":
                # Disciplined 10-parameter search space with bounded prior win rates
                candidate_params.update(
                    {
                        "signal_bar_clv_min": f"{trial.suggest_float('signal_bar_clv_min', 0.55, 0.75, step=0.05):.2f}",
                        "sl_buffer_atr": f"{trial.suggest_float('sl_buffer_atr', 0.10, 0.30, step=0.05):.2f}",
                        "scalp_target_r": f"{trial.suggest_float('scalp_target_r', 1.10, 1.80, step=0.10):.2f}",
                        "swing_target_r": f"{trial.suggest_float('swing_target_r', 1.80, 3.00, step=0.20):.2f}",
                        "partial_close_pct": f"{trial.suggest_float('partial_close_pct', 0.0, 0.6, step=0.2):.2f}",
                        "be_trigger_r": f"{trial.suggest_float('be_trigger_r', 0.90, 1.70, step=0.20):.2f}",
                        "time_stop_bars": trial.suggest_int("time_stop_bars", 12, 32, step=4),
                        "wr_broad_pullback": f"{trial.suggest_float('wr_broad_pullback', 0.45, 0.60, step=0.05):.2f}",
                        "wr_reversal_2nd": f"{trial.suggest_float('wr_reversal_2nd', 0.36, 0.48, step=0.04):.2f}",
                        "enable_weak_ft_tighten": trial.suggest_categorical("enable_weak_ft_tighten", [True, False]),
                    }
                )
            else:
                candidate_params.update(
                    {
                        "min_clv": f"{trial.suggest_float('min_clv', 0.55, 0.75, step=0.05):.2f}",
                        "sl_buffer_atr": f"{trial.suggest_float('sl_buffer_atr', 0.10, 0.30, step=0.05):.2f}",
                        "be_trigger_r": f"{trial.suggest_float('be_trigger_r', 1.0, 1.8, step=0.2):.2f}",
                        "partial_target_r": f"{trial.suggest_float('partial_target_r', 1.2, 2.2, step=0.2):.2f}",
                        "partial_close_pct": f"{trial.suggest_float('partial_close_pct', 0.3, 0.6, step=0.1):.2f}",
                        "time_stop_bars": trial.suggest_int("time_stop_bars", 16, 36, step=4),
                        "entry_mode": trial.suggest_categorical("entry_mode", ["STOP_CONFIRM", "LIMIT_RETRACE"]),
                        "allow_h1_in_strong_trend": trial.suggest_categorical("allow_h1_in_strong_trend", [True, False]),
                    }
                )
            is_exp, oos_exp, oos_trades, obj = self._eval_wfo(folds, exec_tf, ctx_tf, candidate_params)
            trial_records.append((obj, candidate_params, is_exp, oos_exp, oos_trades))
            return obj

        study.optimize(_objective, n_trials=max(1, n_trials), show_progress_bar=False)

        # Deduplicate & select Top-K candidates for PromotionGate + full persistence
        trial_records.sort(key=lambda x: x[0], reverse=True)
        seen_json: set[str] = set()
        top_raw: list[tuple[float, dict[str, Any], Decimal, Decimal, list[TradeRecord]]] = []
        for item in trial_records:
            key = json.dumps(item[1], sort_keys=True)
            if key not in seen_json:
                seen_json.add(key)
                top_raw.append(item)
            if len(top_raw) >= top_k:
                break

        now_ms = int(time.time() * 1000)
        top_candidates: list[EvolutionCandidate] = []
        persisted_run_ids: list[str] = []

        def _plateau_eval(p: dict[str, Any]) -> Decimal:
            _, oos_e, _, _ = self._eval_wfo(folds, exec_tf, ctx_tf, p)
            return oos_e

        for rank, (obj, params, is_exp, oos_exp, oos_trades) in enumerate(top_raw, start=1):
            exp_id = f"exp_{self.strategy_id}_{self.instrument.symbol}_{uuid4().hex[:8]}"
            numeric_keys = (
                self.PA_V2_1_NUMERIC_KEYS if self.strategy_id == "pa_v2.1" else self.CORE_NUMERIC_KEYS
            )
            gate_report = self.gate.evaluate(
                is_expectancy_r=is_exp,
                oos_expectancy_r=oos_exp,
                oos_trades=oos_trades,
                params=params,
                numeric_keys=numeric_keys,
                eval_expectancy_fn=_plateau_eval,
            )

            n_oos = len(oos_trades)
            oos_wr = (
                Decimal(sum(1 for t in oos_trades if t.net_pnl > ZERO)) / Decimal(n_oos)
                if n_oos > 0
                else ZERO
            )
            cum = ZERO
            peak = ZERO
            oos_dd = ZERO
            for t in oos_trades:
                cum += t.realized_r
                peak = max(peak, cum)
                oos_dd = max(oos_dd, peak - cum)

            param_version: ParamVersionRecord | None = None
            status = "PROMOTED_SHADOW" if gate_report.passed else "REJECTED_BY_GATE"
            if gate_report.passed:
                param_version = build_param_version_snapshot(
                    version_id=f"pv_{self.strategy_id}_{self.instrument.symbol}_{uuid4().hex[:6]}",
                    strategy_id=self.strategy_id,
                    symbol=self.instrument.symbol,
                    timeframe_pair=tf_pair,
                    created_at=now_ms,
                    params=params,
                    source_experiment_id=exp_id,
                )

            if self.store is not None:
                self.store.save_experiment(
                    ExperimentRecord(
                        experiment_id=exp_id,
                        strategy_id=self.strategy_id,
                        symbol=self.instrument.symbol,
                        timeframe_pair=tf_pair,
                        slice_mode=slice_mode.value,
                        created_at=now_ms,
                        params_json=json.dumps(params, ensure_ascii=False, default=str),
                        is_metrics_json=json.dumps({"expectancy_r": str(is_exp)}, ensure_ascii=False),
                        oos_metrics_json=json.dumps(
                            {
                                "trades": n_oos,
                                "win_rate": f"{oos_wr:.4f}",
                                "expectancy_r": str(oos_exp),
                                "max_dd_r": str(oos_dd),
                            },
                            ensure_ascii=False,
                        ),
                        gate_passed=gate_report.passed,
                        gate_report_json=json.dumps(gate_report.to_dict(), ensure_ascii=False),
                        status=status,
                    )
                )
                if param_version is not None:
                    self.store.save_param_version(param_version)

                # Persist full Top-K backtest run into backtest.db for visual review in Dashboard
                full_runner = BacktestRunner(
                    instrument=self.instrument,
                    risk_config=self.risk_cfg,
                    strategy_id=self.strategy_id,
                    exec_tf=exec_tf,
                    ctx_tf=ctx_tf,
                    strategy_params=params,
                    store=self.store,
                    fast_eval=False,
                    check_same_bar_sl=(self.strategy_id == "pa_v2.1"),
                )
                run_id = f"evo_{exp_id}_top{rank}"
                full_runner.run(
                    work_bars,
                    run_id=run_id,
                    run_name=f"演进Top{rank} {self.strategy_id} {self.instrument.symbol} [{tf_pair}] ({status})",
                )
                persisted_run_ids.append(run_id)

            top_candidates.append(
                EvolutionCandidate(
                    experiment_id=exp_id,
                    timeframe_pair=tf_pair,
                    exec_tf=exec_tf,
                    ctx_tf=ctx_tf,
                    params=params,
                    is_expectancy_r=is_exp,
                    oos_expectancy_r=oos_exp,
                    oos_trades_count=n_oos,
                    oos_win_rate=oos_wr,
                    oos_max_dd_r=oos_dd,
                    objective_score=obj,
                    gate_report=gate_report,
                    param_version=param_version,
                )
            )

        return EvolutionSummary(
            symbol=self.instrument.symbol,
            strategy_id=self.strategy_id,
            slice_mode=slice_mode,
            regime_distribution=curated.regime_distribution,
            ablation_results=ablation_results,
            top_candidates=top_candidates,
            persisted_run_ids=persisted_run_ids,
            total_cached_bars=len(bars),
            curated_bars_count=len(work_bars),
        )
