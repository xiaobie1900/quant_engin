"""Autonomous closed-loop PA_V2.1 optimization & sealed holdout verification script.

Strict anti-overfitting protocol (docs/phase2/pa_v2_1_autonomous_optimization.md):
  --phase dev      : Uses ONLY the first 70% Dev slice (4-fold Dev-WFO). Never reads the last 30% holdout.
                     Runs Step 1 (atomic 9-setup ablation x 15m/30m/1h) -> Step 2 (positive subset selection)
                     -> Step 3 (per-symbol Optuna TPE 4-fold Dev-WFO) -> Step 4 (PromotionGate plateau + MC).
  --phase holdout  : Unlocks the last 30% Sealed Holdout + full-year 4-fold WFO after solidification,
                     writes data/compare/branch.db & data/compare/m5_experiment_meta.json.
"""

from __future__ import annotations

import argparse
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

import optuna

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.domain.models import Bar, InstrumentSpec, TradeRecord
from quant_engine.evolution.gates import PromotionGate, PromotionGateConfig
from quant_engine.evolution.optimizer import RollingWFOFold, build_rolling_wfo_folds
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore

ZERO = Decimal("0")

ALL_SETUP_FLAGS = (
    "enable_h2_l2_ema",
    "enable_h1_l1_tight",
    "enable_first_ema_gap",
    "enable_breakout_pullback",
    "enable_failed_breakout",
    "enable_tr_fade",
    "enable_wedge_reversal",
    "enable_double_top_bottom",
    "enable_mtr",
)

PLATEAU_NUMERIC_KEYS = [
    "signal_bar_clv_min",
    "sl_buffer_atr",
    "scalp_target_r",
    "swing_target_r",
    "be_trigger_r",
    "trail_buffer_atr",
    "time_stop_bars",
]


def _all_off_flags() -> dict[str, bool]:
    return {k: False for k in ALL_SETUP_FLAGS}


def _compute_trade_stats(trades: list[TradeRecord]) -> dict[str, float]:
    n = len(trades)
    if n == 0:
        return {"trades": 0, "win_rate": 0.0, "exp_r": 0.0, "pf": 0.0, "max_dd_r": 0.0, "net_pnl": 0.0, "std_r": 0.0}
    r_vals = [float(t.realized_r) for t in trades]
    wins = sum(1 for t in trades if t.net_pnl > ZERO)
    exp_r = sum(r_vals) / n
    var = sum((r - exp_r) ** 2 for r in r_vals) / max(1, n - 1)
    std_r = math.sqrt(var)
    gross_win = sum(float(t.net_pnl) for t in trades if t.net_pnl > ZERO)
    gross_loss = abs(sum(float(t.net_pnl) for t in trades if t.net_pnl < ZERO))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (3.0 if gross_win > 0 else 0.0)
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in r_vals:
        cum += r
        if cum > peak:
            peak = cum
        max_dd = max(max_dd, peak - cum)
    net_pnl = sum(float(t.net_pnl) for t in trades)
    return {
        "trades": n,
        "win_rate": wins / n,
        "exp_r": exp_r,
        "pf": pf,
        "max_dd_r": max_dd,
        "net_pnl": net_pnl,
        "std_r": std_r,
    }


def _eval_wfo_folds(
    folds: list[RollingWFOFold],
    instrument: InstrumentSpec,
    risk_cfg: Any,
    exec_tf: Timeframe,
    params: dict[str, Any],
    eval_is: bool = False,
) -> dict[str, Any]:
    """Evaluate params across chronological Dev-WFO OOS folds (fast_eval, zero DB IO)."""
    all_oos_trades: list[TradeRecord] = []
    is_exps: list[float] = []
    fold_details: list[dict[str, Any]] = []

    for fold in folds:
        runner = BacktestRunner(
            instrument=instrument,
            risk_config=risk_cfg,
            strategy_id="pa_v2.1",
            exec_tf=exec_tf,
            ctx_tf=None,
            strategy_params=params,
            fast_eval=True,
            check_same_bar_sl=True,
        )
        if eval_is:
            is_rep = runner.run(fold.is_bars)
            is_exps.append(float(is_rep.expectancy_r))
        oos_rep = runner.run(fold.oos_bars)
        all_oos_trades.extend(oos_rep.trades)
        fold_details.append(
            {
                "fold": fold.fold_index,
                "trades": oos_rep.total_trades,
                "exp_r": float(oos_rep.expectancy_r),
            }
        )

    st = _compute_trade_stats(all_oos_trades)
    pos_folds = sum(1 for f in fold_details if f["trades"] > 0 and f["exp_r"] > 0.0)
    neg_folds = sum(1 for f in fold_details if f["trades"] == 0 or f["exp_r"] <= 0.0)

    # Risk-adjusted t-stat-like objective per Section 3.1
    n_oos = st["trades"]
    if n_oos < 25:
        obj = -2.0 + (n_oos / 25.0) * 0.5 + min(0.0, st["exp_r"])
    else:
        neg_penalty = 0.08 * neg_folds
        obj = (
            st["exp_r"] * min(1.0, math.sqrt(n_oos / 40.0))
            + 0.15 * min(st["pf"] - 1.0, 1.5)
            - 0.04 * max(0.0, st["max_dd_r"] - 5.0)
            - neg_penalty
        )

    return {
        "stats": st,
        "pos_folds": pos_folds,
        "total_folds": len(folds),
        "fold_details": fold_details,
        "is_exp_r": (sum(is_exps) / len(is_exps)) if is_exps else 0.0,
        "objective": obj,
        "oos_trades": all_oos_trades,
    }


def _run_dev_phase(
    cfg: AppConfig,
    symbols: list[str],
    n_trials: int,
    output_path: Path,
) -> None:
    """Strictly uses ONLY the first 70% Dev slice (never reads the last 30% holdout)."""
    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    instruments = cfg.instrument_map()
    tfs = (Timeframe.M15, Timeframe.M30, Timeframe.H1)
    gate = PromotionGate(
        PromotionGateConfig(
            min_oos_trades=25,
            min_oos_expectancy_r=Decimal("0.05"),
            min_oos_is_ratio=Decimal("0.50"),
            plateau_perturb_pct=Decimal("0.10"),
            max_plateau_drop_pct=Decimal("0.35"),
            mc_iterations=1000,
            max_mc_dd_95_r=Decimal("12.0"),
        )
    )

    full_report: dict[str, Any] = {"symbols": {}}

    for sym in symbols:
        all_bars = pq_store.read_bars(sym, Timeframe.M5)
        split_idx = int(len(all_bars) * 0.70)
        # HARD ISOLATION: strictly discard last 30% holdout bars in dev phase
        dev_bars = all_bars[:split_idx]
        del all_bars
        inst = instruments[sym]
        folds = build_rolling_wfo_folds(dev_bars, n_folds=4, is_ratio=0.65, time_decay=1.0)
        print(f"\n================ DEV-WFO (70% ONLY): {sym} ({len(dev_bars)} bars, {len(folds)} folds) ================", flush=True)

        # Step 1: Atomic 9-setup ablation x 3 timeframes
        atomic_table: dict[str, dict[str, Any]] = {}
        tf_positive_sets: list[tuple[Timeframe, str, dict[str, bool], dict[str, Any]]] = []

        for tf in tfs:
            print(f"\n--- [{sym} {tf.value}] Step 1: Atomic Setup Ablation (4-fold Dev-WFO) ---", flush=True)
            atomic_table[tf.value] = {}
            pos_flags: list[str] = []
            for flag in ALL_SETUP_FLAGS:
                p = _all_off_flags()
                p[flag] = True
                res = _eval_wfo_folds(folds, inst, cfg.risk, tf, p)
                st = res["stats"]
                atomic_table[tf.value][flag] = {
                    "trades": st["trades"],
                    "win_rate": round(st["win_rate"] * 100, 1),
                    "exp_r": round(st["exp_r"], 4),
                    "pf": round(st["pf"], 2),
                    "pos_folds": res["pos_folds"],
                }
                print(
                    f"  {flag:<26} Tr={st['trades']:>3} WR={st['win_rate']*100:>5.1f}% "
                    f"Exp={st['exp_r']:>+7.3f}R PF={st['pf']:>4.2f} PosFolds={res['pos_folds']}/4",
                    flush=True,
                )
                if st["trades"] >= 4 and st["exp_r"] > -0.02:
                    pos_flags.append(flag)

            # Build candidate subsets for this TF
            subsets: list[tuple[str, dict[str, bool]]] = []
            # Subset A: Positive atomic setups
            if pos_flags:
                sub_a = _all_off_flags()
                for fl in pos_flags:
                    sub_a[fl] = True
                subsets.append(("POS_ATOMIC", sub_a))
            # Subset B: Core Brooks (H2/L2 + MTR + BO_PB + FirstEMA + Wedge + DTDB)
            sub_b = _all_off_flags()
            for fl in ("enable_h2_l2_ema", "enable_mtr", "enable_breakout_pullback", "enable_first_ema_gap", "enable_wedge_reversal", "enable_double_top_bottom"):
                sub_b[fl] = True
            subsets.append(("CORE_6", sub_b))
            # Subset C: Reversal + H2 (MTR + H2/L2 + DTDB + Wedge + FBO)
            sub_c = _all_off_flags()
            for fl in ("enable_mtr", "enable_h2_l2_ema", "enable_double_top_bottom", "enable_wedge_reversal", "enable_failed_breakout"):
                sub_c[fl] = True
            subsets.append(("MTR_H2_REV", sub_c))
            # Subset D: All except TR_FADE
            sub_d = {k: (k != "enable_tr_fade") for k in ALL_SETUP_FLAGS}
            subsets.append(("ALL_NO_TRFADE", sub_d))

            for sname, sflags in subsets:
                sres = _eval_wfo_folds(folds, inst, cfg.risk, tf, sflags)
                sst = sres["stats"]
                print(
                    f"  [SUBSET {sname:<14}] Tr={sst['trades']:>3} WR={sst['win_rate']*100:>5.1f}% "
                    f"Exp={sst['exp_r']:>+7.3f}R PF={sst['pf']:>4.2f} DD={sst['max_dd_r']:>5.2f}R "
                    f"PosFolds={sres['pos_folds']}/4 Obj={sres['objective']:+.3f}",
                    flush=True,
                )
                tf_positive_sets.append((tf, sname, sflags, sres))

        # Step 2: Pick best (TF, subset) seeds for Step 3 Optuna TPE
        tf_positive_sets.sort(key=lambda x: (x[3]["objective"], x[3]["stats"]["exp_r"]), reverse=True)
        top_seeds = tf_positive_sets[:2]
        print(
            f"\n--- [{sym}] Step 2 Winners -> "
            + ", ".join(f"{t.value}:{sn}(Obj={r['objective']:+.3f}, Tr={r['stats']['trades']}, Exp={r['stats']['exp_r']:+.3f}R)" for t, sn, _, r in top_seeds),
            flush=True,
        )

        # Step 3: Per-Symbol Optuna TPE 4-fold Dev-WFO across top seeds
        optuna.logging.set_verbosity(optuna.logging.WARNING)
        best_overall: dict[str, Any] | None = None
        all_candidates: list[dict[str, Any]] = []

        trials_per_seed = max(15, n_trials // len(top_seeds))
        for seed_idx, (seed_tf, seed_name, seed_flags, _) in enumerate(top_seeds):
            study = optuna.create_study(
                direction="maximize",
                sampler=optuna.samplers.TPESampler(seed=42 + seed_idx),
            )
            seed_records: list[dict[str, Any]] = []

            def _objective(trial: optuna.Trial) -> float:
                cand_p: dict[str, Any] = dict(seed_flags)
                cand_p.update(
                    {
                        "signal_bar_clv_min": f"{trial.suggest_float('signal_bar_clv_min', 0.55, 0.75, step=0.05):.2f}",
                        "sl_buffer_atr": f"{trial.suggest_float('sl_buffer_atr', 0.10, 0.30, step=0.05):.2f}",
                        "scalp_target_r": f"{trial.suggest_float('scalp_target_r', 1.20, 2.00, step=0.20):.2f}",
                        "swing_target_r": f"{trial.suggest_float('swing_target_r', 2.00, 3.20, step=0.20):.2f}",
                        "partial_close_pct": f"{trial.suggest_float('partial_close_pct', 0.0, 0.5, step=0.25):.2f}",
                        "be_trigger_r": f"{trial.suggest_float('be_trigger_r', 1.00, 1.80, step=0.20):.2f}",
                        "trail_buffer_atr": f"{trial.suggest_float('trail_buffer_atr', 0.10, 0.25, step=0.05):.2f}",
                        "time_stop_bars": trial.suggest_int("time_stop_bars", 16, 36, step=4),
                        "enable_strong_reversal_exit": trial.suggest_categorical("enable_strong_reversal_exit", [True, False]),
                        "enable_weak_ft_tighten": False,
                    }
                )
                res = _eval_wfo_folds(folds, inst, cfg.risk, seed_tf, cand_p)
                seed_records.append(
                    {
                        "tf": seed_tf.value,
                        "seed": seed_name,
                        "params": cand_p,
                        "objective": res["objective"],
                        "stats": res["stats"],
                        "pos_folds": res["pos_folds"],
                        "fold_details": res["fold_details"],
                    }
                )
                return res["objective"]

            study.optimize(_objective, n_trials=trials_per_seed, show_progress_bar=False)
            seed_records.sort(key=lambda x: x["objective"], reverse=True)
            all_candidates.extend(seed_records[:5])

        # Step 4: PromotionGate (±10% plateau + 1000x MC DD) on top deduplicated candidates
        all_candidates.sort(key=lambda x: x["objective"], reverse=True)
        seen: set[str] = set()
        evaluated_top: list[dict[str, Any]] = []
        for cand in all_candidates:
            key = cand["tf"] + json.dumps(cand["params"], sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            tf_enum = Timeframe(cand["tf"])
            full_res = _eval_wfo_folds(folds, inst, cfg.risk, tf_enum, cand["params"], eval_is=True)
            is_exp_dec = Decimal(f"{full_res['is_exp_r']:.4f}")
            oos_exp_dec = Decimal(f"{full_res['stats']['exp_r']:.4f}")

            def _plateau_fn(p_mod: dict[str, Any]) -> Decimal:
                pr = _eval_wfo_folds(folds, inst, cfg.risk, tf_enum, p_mod)
                return Decimal(f"{pr['stats']['exp_r']:.4f}")

            gate_rep = gate.evaluate(
                is_expectancy_r=is_exp_dec,
                oos_expectancy_r=oos_exp_dec,
                oos_trades=full_res["oos_trades"],
                params=cand["params"],
                numeric_keys=PLATEAU_NUMERIC_KEYS,
                eval_expectancy_fn=_plateau_fn,
            )
            inner_pass = (
                gate_rep.passed
                and full_res["stats"]["trades"] >= 25
                and full_res["stats"]["exp_r"] > 0.10
                and full_res["pos_folds"] >= 3
            )
            rec = {
                "tf": cand["tf"],
                "seed": cand["seed"],
                "params": cand["params"],
                "objective": round(full_res["objective"], 4),
                "is_exp_r": round(full_res["is_exp_r"], 4),
                "oos_stats": {k: round(v, 4) for k, v in full_res["stats"].items()},
                "pos_folds": full_res["pos_folds"],
                "fold_details": full_res["fold_details"],
                "gate_passed": gate_rep.passed,
                "inner_pass": inner_pass,
                "gate_report": gate_rep.to_dict(),
            }
            evaluated_top.append(rec)
            print(
                f"  [GATE {sym} {cand['tf']}] Tr={full_res['stats']['trades']} "
                f"IS={full_res['is_exp_r']:+.3f}R OOS={full_res['stats']['exp_r']:+.3f}R "
                f"PF={full_res['stats']['pf']:.2f} PosFolds={full_res['pos_folds']}/4 "
                f"Gate={'PASS' if gate_rep.passed else 'FAIL'} Inner={'PASS' if inner_pass else 'FAIL'}",
                flush=True,
            )
            for chk in gate_rep.checks:
                print(f"      [{'OK' if chk.passed else 'FAIL'}] {chk.name}: {chk.detail}", flush=True)
            if len(evaluated_top) >= 5:
                break

        # Prefer inner_pass -> gate_passed -> highest objective
        evaluated_top.sort(
            key=lambda x: (1 if x["inner_pass"] else 0, 1 if x["gate_passed"] else 0, x["objective"]),
            reverse=True,
        )
        best_overall = evaluated_top[0] if evaluated_top else None
        full_report["symbols"][sym] = {
            "atomic_ablation": atomic_table,
            "top_candidates": evaluated_top,
            "winner": best_overall,
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(full_report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDev-WFO optimization saved to {output_path}", flush=True)


def _run_holdout_phase(cfg: AppConfig, symbols: list[str]) -> None:
    """Unlock the last 30% Sealed Holdout + full-year 4-fold WFO using solidified config."""
    instruments = cfg.instrument_map()
    pq_store = ParquetBarStore(cfg.storage.parquet_dir)
    db_path = cfg.storage.db_path_for(EnvMode.BACKTEST)
    if db_path.exists():
        db_path.unlink()
    store = SQLiteStore(db_path)

    bars_map = {s: pq_store.read_bars(s, Timeframe.M5) for s in symbols}
    meta_out: dict[str, Any] = {"final_solidified": {}, "wfo_4fold": {}, "ambiguity": {}}

    try:
        # 1. Regression parity control: pa_v2 15m+1h (must match master trade-by-trade!)
        for sym in symbols:
            inst = instruments[sym]
            params = cfg.strategy.resolve_params("pa_v2", sym, inst.asset_class)
            r = BacktestRunner(
                instrument=inst,
                risk_config=cfg.risk,
                strategy_id="pa_v2",
                exec_tf=Timeframe.M15,
                ctx_tf=Timeframe.H1,
                strategy_params=params,
                store=store,
            )
            is_r, oos_r = r.run_is_oos_split(bars_map[sym], in_sample_ratio=0.7, run_tag="ctrl_v2_15m1h")
            print(
                f"[CTRL] pa_v2 15m+1h {sym}: IS={is_r.total_trades}/{is_r.expectancy_r:+.3f} "
                f"OOS={oos_r.total_trades}/{oos_r.expectancy_r:+.3f}",
                flush=True,
            )

        # 2. General default pa_v2.1 across 15m / 30m / 1h (C_DEFAULT reference matrix)
        for tf in (Timeframe.M15, Timeframe.M30, Timeframe.H1):
            for sym in symbols:
                inst = instruments[sym]
                r = BacktestRunner(
                    instrument=inst,
                    risk_config=cfg.risk,
                    strategy_id="pa_v2.1",
                    exec_tf=tf,
                    ctx_tf=None,
                    strategy_params={},  # pure PaV21Config defaults
                    store=store,
                    check_same_bar_sl=True,
                )
                is_r, oos_r = r.run_is_oos_split(bars_map[sym], in_sample_ratio=0.7, run_tag=f"c_{tf.value}")
                meta_out["ambiguity"][f"C_{tf.value}:{sym}"] = {
                    "is": is_r.same_bar_ambiguity_count,
                    "oos": oos_r.same_bar_ambiguity_count,
                }
                print(
                    f"[C_DEFAULT] pa_v2.1 {tf.value} {sym}: IS={is_r.total_trades}/{is_r.expectancy_r:+.3f} "
                    f"OOS={oos_r.total_trades}/{oos_r.expectancy_r:+.3f}",
                    flush=True,
                )

        # 3. Solidified final per-symbol pa_v2.1 (loaded directly from AppConfig!)
        for sym in symbols:
            inst = instruments[sym]
            eff_tf = cfg.strategy.resolve_exec_tf("pa_v2.1", sym)
            eff_params = cfg.strategy.resolve_params("pa_v2.1", sym, inst.asset_class)
            r = BacktestRunner(
                instrument=inst,
                risk_config=cfg.risk,
                strategy_id="pa_v2.1",
                exec_tf=eff_tf,
                ctx_tf=None,
                strategy_params=eff_params,
                store=store,
                check_same_bar_sl=True,
            )
            is_r, oos_r = r.run_is_oos_split(bars_map[sym], in_sample_ratio=0.7, run_tag=f"d_evo_{eff_tf.value}")
            print(
                f"[FINAL_SOLIDIFIED] pa_v2.1 {eff_tf.value} {sym}: IS={is_r.total_trades}/{is_r.expectancy_r:+.3f} "
                f"OOS={oos_r.total_trades}/{oos_r.expectancy_r:+.3f} amb={oos_r.same_bar_ambiguity_count}",
                flush=True,
            )

            # Full-year 4-fold WFO for solidified per-symbol config
            folds = build_rolling_wfo_folds(bars_map[sym], n_folds=4, is_ratio=0.70, time_decay=1.0)
            fold_exps = []
            for f in folds:
                fr = BacktestRunner(
                    instrument=inst,
                    risk_config=cfg.risk,
                    strategy_id="pa_v2.1",
                    exec_tf=eff_tf,
                    ctx_tf=None,
                    strategy_params=eff_params,
                    fast_eval=True,
                    check_same_bar_sl=True,
                )
                frep = fr.run(f.oos_bars)
                fold_exps.append({"fold": f.fold_index, "trades": frep.total_trades, "exp_r": float(frep.expectancy_r)})

            meta_out["wfo_4fold"][f"FINAL_{eff_tf.value}_{sym}"] = fold_exps
            meta_out["final_solidified"][sym] = {
                "exec_tf": eff_tf.value,
                "params": eff_params,
                "is_run_id": is_r.run_id,
                "oos_run_id": oos_r.run_id,
                "same_bar_ambiguity_oos": oos_r.same_bar_ambiguity_count,
            }

        # Combined BTC+ETH 4-fold WFO (weighted per fold across both symbols)
        combined_folds = []
        for idx in range(4):
            f_trades = 0
            f_r_sum = 0.0
            for sym in symbols:
                eff_tf = cfg.strategy.resolve_exec_tf("pa_v2.1", sym)
                fd = meta_out["wfo_4fold"][f"FINAL_{eff_tf.value}_{sym}"][idx]
                f_trades += fd["trades"]
                f_r_sum += fd["exp_r"] * fd["trades"]
            combined_folds.append(
                {"fold": idx, "trades": f_trades, "exp_r": (f_r_sum / f_trades) if f_trades > 0 else 0.0}
            )
        meta_out["wfo_4fold"]["FINAL_COMBINED_BTC_ETH"] = combined_folds

        Path("data/compare/m5_experiment_meta.json").write_text(
            json.dumps(meta_out, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print("HOLDOUT VERIFICATION DONE!", flush=True)
    finally:
        store.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Autonomous PA_V2.1 Dev-WFO optimizer & holdout verifier.")
    parser.add_argument("--phase", choices=["dev", "holdout"], required=True, help="dev (70% only) or holdout (sealed 30%)")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"], help="Target symbols")
    parser.add_argument("--n-trials", type=int, default=60, help="Optuna TPE trials per symbol in dev phase")
    parser.add_argument("--config", default="data/compare/branch_config.yaml", help="Config YAML path")
    parser.add_argument("--output", default="data/compare/dev_optimization_result.json", help="Dev output JSON path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    if args.phase == "dev":
        _run_dev_phase(cfg, args.symbols, args.n_trials, Path(args.output))
    else:
        _run_holdout_phase(cfg, args.symbols)


if __name__ == "__main__":
    main()
