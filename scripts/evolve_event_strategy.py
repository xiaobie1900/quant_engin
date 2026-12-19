"""Multi-stage scientific discovery, Optuna WFO evolution, and Sealed 30-Day Holdout audit for ec_v1.

Strict anti-overfitting protocol:
  - Total 150-day 1m dataset across 6 symbols (ETH/BTC/SOL/BNB/XRP/DOGE) is chronologically split:
      * Warmup span                 : Days 0..30 (causal training warmup only)
      * DEV / WFO optimization span : Days 30..120 (3 consecutive 30-day rolling DEV months M1/M2/M3)
      * SEALED HOLDOUT OOS span     : Days 120..150 (final 30 days; NEVER touched during Optuna!)
  - All evaluations enforce 100% GUARANTEED TAKER FILL (0.01 spread + full Gate 0.07*p*(1-p) fee)
    by default so profitability never relies on optimistic Maker fill assumptions.
"""

import argparse
from decimal import Decimal
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import optuna

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.backtest.event_runner import EventBacktestReport, EventBacktestRunner
from quant_engine.config import AppConfig
from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventSettlementTrack,
    EventSizingMode,
)
from quant_engine.storage.event_parquet_store import EventParquetStore
from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorDataset, EventFactorExtractor

optuna.logging.set_verbosity(optuna.logging.WARNING)


def diagnose_factors_dev(
    datasets: dict[str, EventFactorDataset],
    dev_end_ts: int,
    track: EventSettlementTrack,
) -> dict[str, dict[str, float]]:
    """Compute univariate IC and 5% tail win rate across all 20 factors strictly on DEV."""
    X_list = []
    y_list = []
    for ds in datasets.values():
        mask = ds.window_start_ts <= dev_end_ts
        w_idx = ds.window_start_indices[mask]
        y = (ds.y_up_twap if track is EventSettlementTrack.TWAP_60S else ds.y_up_spot)[mask]
        valid = (y == 0.0) | (y == 1.0)
        X_list.append(ds.bar_factors[w_idx[valid] - 1])
        y_list.append(y[valid])

    X = np.vstack(X_list)
    y = np.concatenate(y_list)
    y_signed = 2.0 * y - 1.0

    stats: dict[str, dict[str, float]] = {}
    print(f"\n=== STAGE 1: DEV-ONLY 20-FACTOR DIAGNOSTICS ({track.value}, N={len(y):,}) ===")
    print(f"{'Factor':<32} | {'IC':>8} | {'t-stat':>7} | {'5%TailWR':>8}")
    print("-" * 66)
    for i, name in enumerate(ALL_EVENT_FACTORS):
        col = X[:, i]
        if float(np.std(col)) < 1e-9:
            ic, wr = 0.0, 0.5
        else:
            ic = float(np.corrcoef(col, y_signed)[0, 1])
            q95, q05 = float(np.quantile(col, 0.95)), float(np.quantile(col, 0.05))
            if ic >= 0:
                wr = 0.5 * (float(np.mean(y[col >= q95])) + float(np.mean(1.0 - y[col <= q05])))
            else:
                wr = 0.5 * (float(np.mean(1.0 - y[col >= q95])) + float(np.mean(y[col <= q05])))
        t_stat = ic * float(np.sqrt(len(y)))
        stats[name] = {"ic": round(ic, 5), "t_stat": round(t_stat, 2), "tail5_wr": round(wr, 4)}
        print(f"{name:<32} | {ic:+8.4f} | {t_stat:+7.2f} | {wr*100:7.2f}%")
    return stats


def _report_summary(rep: EventBacktestReport) -> dict[str, Any]:
    return {
        "span_days": round(rep.span_days, 2),
        "initial_equity": float(rep.initial_equity),
        "ending_equity": float(rep.ending_equity),
        "total_return_pct": round(rep.total_return_pct, 2),
        "return_30d_equiv_pct": round(rep.return_30d_equiv_pct, 2),
        "max_drawdown_pct": round(rep.max_drawdown_pct, 2),
        "mc95_max_drawdown_pct": round(rep.mc95_max_drawdown_pct, 2),
        "total_trades": rep.total_trades,
        "wins": rep.wins,
        "losses": rep.losses,
        "ties": rep.ties,
        "win_rate_pct": round(rep.win_rate * 100.0, 2),
        "bare_ev_pct": round(rep.bare_ev_per_dollar * 100.0, 2),
        "bare_total_roi_pct": round(rep.bare_total_roi_pct, 2),
        "avg_entry_price": round(rep.avg_entry_price, 4),
        "avg_predicted_prob": round(rep.avg_predicted_prob, 4),
        "brier_score": round(rep.brier_score, 5),
        "ece_calibration": round(rep.ece_calibration, 5),
        "total_fees_usdt": float(rep.total_fees_usdt),
        "trades_by_symbol": rep.trades_by_symbol,
        "win_rate_by_symbol": {k: round(v * 100.0, 2) for k, v in rep.win_rate_by_symbol.items()},
        "reject_reasons": rep.reject_reasons,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evolve ec_v1 via DEV Purged WFO & verify on Sealed 30d Holdout.")
    parser.add_argument("--symbols", type=str, default="ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT")
    parser.add_argument("--window-minutes", type=int, default=5, choices=[5, 15])
    parser.add_argument("--track", type=str, default="SPOT_INDEX", choices=["SPOT_INDEX", "TWAP_60S"])
    parser.add_argument("--holdout-days", type=int, default=30)
    parser.add_argument("--trials", type=int, default=80, help="Optuna DEV trials per model candidate")
    parser.add_argument("--out-dir", type=str, default="data/compare/event_opt")
    parser.add_argument("--diagnose-only", action="store_true", default=False)
    args = parser.parse_args()

    app_cfg = AppConfig()
    store = EventParquetStore(Path(app_cfg.storage.parquet_dir) / "event_1m")
    extractor = EventFactorExtractor()
    track = EventSettlementTrack(args.track)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    datasets: dict[str, EventFactorDataset] = {}
    for sym in symbols:
        spot = store.read_numpy(sym, "spot")
        perp = store.read_numpy(sym, "perp")
        if not spot or len(spot["ts_open"]) < 5000:
            print(f"[SKIP] {sym}: missing or insufficient 1m spot bars")
            continue
        datasets[sym] = extractor.build_dataset(
            sym,
            spot,
            perp,
            window_minutes=args.window_minutes,
            knn_lookback_windows=480 if args.window_minutes == 15 else 960,
        )
        print(
            f"[LOAD] {sym:<8} | 1m bars={len(datasets[sym].ts_open):>7,} | "
            f"{args.window_minutes}m windows={len(datasets[sym].window_start_ts):>6,}"
        )

    # Populate strictly causal cross-asset factors F18-F20 across all loaded symbols
    extractor.enrich_cross_asset_factors(datasets)

    active_syms = list(datasets.keys())
    w_ms = args.window_minutes * 60_000
    w_per_day = 1440 // args.window_minutes
    global_max_ts = min(int(ds.window_start_ts[-1]) for ds in datasets.values())
    holdout_start_ts = global_max_ts - args.holdout_days * 86_400_000
    dev_end_ts = holdout_start_ts - w_ms
    dev_start_ts = max(int(ds.window_start_ts[0]) for ds in datasets.values()) + 30 * 86_400_000

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{args.window_minutes}m_{track.value.lower()}"

    factor_stats = diagnose_factors_dev(datasets, dev_end_ts, track)
    (out_dir / f"factor_diag_{tag}.json").write_text(
        json.dumps(factor_stats, indent=2), encoding="utf-8"
    )
    if args.diagnose_only:
        return

    # Stage 2: Evaluate clean orthogonal factor/model variants strictly on DEV
    print(f"\n=== STAGE 2: DEV MODEL FAMILY SELECTION ({args.window_minutes}m {track.value}, GUARANTEED TAKER) ===")
    f16_factors = ALL_EVENT_FACTORS[:16]
    f17_5m_factors = tuple(
        f for f in ALL_EVENT_FACTORS
        if f not in ("F12_true_ofi_perp_minus_spot", "F18_mkt_mr_30m_consensus", "F19_idio_mr_30m_residual")
    )
    lb_45d = 45 * w_per_day
    retrain_2d = 2 * w_per_day
    model_specs = [
        ("f16_log_100", dict(enabled_factors=f16_factors, l2_reg=100.0, weight_logistic=1.0, weight_gated=0.0, weight_gbdt=0.0, train_lookback_windows=lb_45d)),
        ("f17_btc_log_100", dict(enabled_factors=f17_5m_factors, l2_reg=100.0, weight_logistic=1.0, weight_gated=0.0, weight_gbdt=0.0, train_lookback_windows=lb_45d)),
        ("f17_btc_log_200", dict(enabled_factors=f17_5m_factors, l2_reg=200.0, weight_logistic=1.0, weight_gated=0.0, weight_gbdt=0.0, train_lookback_windows=lb_45d)),
        ("f17_btc_gated_100", dict(enabled_factors=f17_5m_factors, l2_reg=100.0, weight_logistic=0.75, weight_gated=0.25, weight_gbdt=0.0, train_lookback_windows=lb_45d)),
    ]

    best_model_name = ""
    best_model_score = -1e9
    best_model_kwargs: dict[str, Any] = {}
    best_dev_preds: dict[str, tuple[dict[int, float], dict[int, float]]] = {}

    stage2_min_p = Decimal("0.585") if args.window_minutes == 5 else Decimal("0.605")
    for m_name, m_kw in model_specs:
        cfg_m = EventStrategyConfig(
            window_minutes=args.window_minutes,
            symbols=tuple(active_syms),
            settlement_track=track,
            pool_symbols_for_training=True,
            retrain_interval_windows=retrain_2d,
            calibration_method="platt",
            use_maker_entry=False,
            min_prob_win=stage2_min_p,
            min_ev_per_share=Decimal("0.015"),
            min_model_agreement=Decimal("0.40"),
            sizing_mode=EventSizingMode.FIXED_PCT,
            base_stake_pct=Decimal("0.018"),
            max_stake_pct=Decimal("0.025"),
            max_concurrent_correlated=2,
            max_window_portfolio_risk_pct=Decimal("0.045"),
            **m_kw,
        )
        runner_m = EventBacktestRunner(cfg_m, initial_equity=Decimal("1000"))
        preds_m = runner_m._precompute_pooled_causal_predictions(datasets, active_syms, dev_start_ts, dev_end_ts)
        rep_m = runner_m.run(
            datasets, eval_start_ts=dev_start_ts, eval_end_ts=dev_end_ts, precomputed_preds=preds_m, mc_simulations=300
        )
        # Score by bare EV * sqrt(trades) - drawdown penalty (measures pure alpha Information Ratio!)
        score = rep_m.bare_ev_per_dollar * float(np.sqrt(max(rep_m.total_trades, 1))) - 0.01 * rep_m.max_drawdown_pct
        print(
            f"  {m_name:<22} | T={rep_m.total_trades:>4} | WR={rep_m.win_rate*100:5.2f}% | "
            f"BareEV={rep_m.bare_ev_per_dollar*100:+6.2f}% | 30d={rep_m.return_30d_equiv_pct:+7.1f}% | "
            f"DD={rep_m.max_drawdown_pct:5.1f}% | Brier={rep_m.brier_score:.4f} | Score={score:+.3f}"
        )
        if score > best_model_score:
            best_model_score = score
            best_model_name = m_name
            best_model_kwargs = m_kw
            best_dev_preds = preds_m

    print(f"  -> Selected DEV Champion Model: {best_model_name} (Score={best_model_score:+.3f})")

    # Stage 3: Optuna TPE DEV Optimization over Execution Policy, Thresholds, & Controlled Risk/Sizing
    print(f"\n=== STAGE 3: OPTUNA TPE DEV OPTIMIZATION ({args.trials} trials, {args.window_minutes}m GUARANTEED TAKER) ===")
    base_dev_cfg = EventStrategyConfig(
        window_minutes=args.window_minutes,
        symbols=tuple(active_syms),
        settlement_track=track,
        pool_symbols_for_training=True,
        retrain_interval_windows=retrain_2d,
        calibration_method="platt",
        use_maker_entry=False,
        **best_model_kwargs,
    )

    p_lo, p_hi = (0.585, 0.605) if args.window_minutes == 5 else (0.595, 0.620)
    stake_lo, stake_hi = (0.008, 0.016) if args.window_minutes == 5 else (0.024, 0.042)
    maxs_lo, maxs_hi = (0.010, 0.018) if args.window_minutes == 5 else (0.036, 0.064)

    def build_cfg_from_trial(trial: optuna.Trial) -> EventStrategyConfig:
        sizing_str = trial.suggest_categorical("sizing_mode", ["fixed_pct", "fractional_kelly", "controlled_ladder"])
        sizing_mode = EventSizingMode(sizing_str)
        min_prob = trial.suggest_float("min_prob_win", p_lo, p_hi, step=0.005)
        min_ev = trial.suggest_float("min_ev_per_share", 0.010, 0.045, step=0.005)
        min_agg = trial.suggest_float("min_model_agreement", 0.35, 0.55, step=0.05)
        conc = trial.suggest_int("max_concurrent_correlated", 2, 4)
        max_stake = trial.suggest_float("max_stake_pct", maxs_lo, maxs_hi, step=0.002)
        win_cap = trial.suggest_float("max_window_portfolio_risk_pct", 0.024, 0.048, step=0.004)
        daily_lim = trial.suggest_float("daily_loss_limit_pct", 0.04, 0.07, step=0.01)
        dd_half = trial.suggest_float("drawdown_halve_threshold_pct", 0.06, 0.12, step=0.02)

        if sizing_mode is EventSizingMode.FRACTIONAL_KELLY:
            kfrac = trial.suggest_float("kelly_fraction", 0.08, 0.24, step=0.02)
            bstake = stake_lo
            lsteps = 0
            lmults = (Decimal("1.0"),)
            lboost = 0.010
        elif sizing_mode is EventSizingMode.CONTROLLED_LADDER:
            kfrac = 0.16
            bstake = trial.suggest_float("base_stake_pct", stake_lo, max(stake_lo, max_stake - 0.002), step=0.002)
            lsteps = trial.suggest_int("ladder_max_steps", 1, 2)
            m1 = trial.suggest_float("ladder_m1", 1.20, 1.50, step=0.10)
            m2 = trial.suggest_float("ladder_m2", 1.60, 1.90, step=0.10)
            lmults = (Decimal("1.0"), Decimal(f"{m1:.2f}")) if lsteps == 1 else (Decimal("1.0"), Decimal(f"{m1:.2f}"), Decimal(f"{m2:.2f}"))
            lboost = trial.suggest_float("ladder_min_prob_boost", 0.005, 0.015, step=0.005)
        else:
            kfrac = 0.16
            bstake = trial.suggest_float("fixed_stake_pct", stake_lo, max_stake, step=0.002)
            lsteps = 0
            lmults = (Decimal("1.0"),)
            lboost = 0.010

        return base_dev_cfg.model_copy(
            update=dict(
                execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
                sizing_mode=sizing_mode,
                use_maker_entry=False,
                min_prob_win=Decimal(f"{min_prob:.3f}"),
                min_ev_per_share=Decimal(f"{min_ev:.3f}"),
                min_model_agreement=Decimal(f"{min_agg:.2f}"),
                base_stake_pct=Decimal(f"{bstake:.3f}"),
                kelly_fraction=Decimal(f"{kfrac:.2f}"),
                max_stake_pct=Decimal(f"{max_stake:.3f}"),
                ladder_max_steps=lsteps,
                ladder_multipliers=lmults,
                ladder_min_prob_boost=Decimal(f"{lboost:.3f}"),
                cooldown_windows_after_max_ladder_loss=2,
                max_concurrent_correlated=conc,
                max_window_portfolio_risk_pct=Decimal(f"{max(win_cap, max_stake):.3f}"),
                daily_loss_limit_pct=Decimal(f"{daily_lim:.2f}"),
                drawdown_halve_threshold_pct=Decimal(f"{dd_half:.2f}"),
                allowed_entry_minutes=(0,),
            )
        )

    candidates: list[tuple[float, EventStrategyConfig, dict[str, Any]]] = []

    def objective(trial: optuna.Trial) -> float:
        cfg = build_cfg_from_trial(trial)
        runner = EventBacktestRunner(cfg, initial_equity=Decimal("1000"))
        rep90 = runner.run(
            datasets, eval_start_ts=dev_start_ts, eval_end_ts=dev_end_ts, precomputed_preds=best_dev_preds, mc_simulations=300
        )
        if rep90.total_trades < 180 or rep90.bare_ev_per_dollar < 0.08:
            return -1000.0

        # Evaluate each of the 3 consecutive 30-day DEV months to guarantee multi-month stability
        m_rets, m_dds, m_mc95 = [], [], []
        for m_i in range(3):
            ms = dev_start_ts + m_i * 30 * 86_400_000
            me = min(ms + 30 * 86_400_000 - 900_000, dev_end_ts)
            mr = EventBacktestRunner(cfg, initial_equity=Decimal("1000")).run(
                datasets, eval_start_ts=ms, eval_end_ts=me, precomputed_preds=best_dev_preds, mc_simulations=400
            )
            m_rets.append(mr.total_return_pct)
            m_dds.append(mr.max_drawdown_pct)
            m_mc95.append(mr.mc95_max_drawdown_pct)

        worst_month_ret = min(m_rets)
        avg_month_mc95 = float(np.mean(m_mc95))
        dd90 = rep90.max_drawdown_pct

        # Strict institutional risk-first objective:
        # HARD guardrail on DEV: 90d MaxDD <= 16.5% AND worst-month 30d MC95 <= 21.5%
        # while maximizing robust monthly growth & bare EV!
        worst_month_mc95 = max(m_mc95)
        dd_pen = (
            max(0.0, dd90 - 16.5) * 45.0
            + max(0.0, worst_month_mc95 - 21.5) * 45.0
            + max(0.0, 150.0 - rep90.return_30d_equiv_pct) * 3.0
        )
        obj = (
            0.45 * min(rep90.return_30d_equiv_pct, 450.0)
            + 0.55 * min(worst_month_ret, 300.0)
            + 250.0 * rep90.bare_ev_per_dollar
            - dd_pen
        )
        candidates.append(
            (
                obj,
                cfg,
                {
                    "obj": round(obj, 2),
                    "dev90": _report_summary(rep90),
                    "dev_months_ret": [round(x, 1) for x in m_rets],
                    "dev_months_dd": [round(x, 1) for x in m_dds],
                    "dev_months_mc95": [round(x, 1) for x in m_mc95],
                },
            )
        )
        return obj

    study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=42))
    study.optimize(objective, n_trials=args.trials)

    candidates.sort(key=lambda x: x[0], reverse=True)
    if not candidates:
        raise SystemExit("No valid DEV candidates found.")

    print("\nTop 5 DEV Candidates (100% Guaranteed Taker Fill):")
    for rank, (sc, cfg_c, meta) in enumerate(candidates[:5], start=1):
        d = meta["dev90"]
        print(
            f"  #{rank} [{cfg_c.sizing_mode.value:<17} p>={cfg_c.min_prob_win} maxS={cfg_c.max_stake_pct} c={cfg_c.max_concurrent_correlated}] "
            f"| T={d['total_trades']:>3} | WR={d['win_rate_pct']:5.2f}% | EV={d['bare_ev_pct']:+5.2f}% "
            f"| 30d={d['return_30d_equiv_pct']:+6.1f}% | 90dDD={d['max_drawdown_pct']:4.1f}% "
            f"| 30dMC95={max(meta['dev_months_mc95']):4.1f}% | M1..3={meta['dev_months_ret']}"
        )

    # Pick #1 DEV Champion STRICTLY by DEV score — NEVER cherry-pick on Holdout!
    champ_score, champ_cfg, champ_dev_meta = candidates[0]

    # Stage 4: SINGLE-PASS SEALED 30-DAY HOLDOUT AUDIT (days 120..150, strictly unseen!)
    print(f"\n=== STAGE 4: SEALED {args.holdout_days}-DAY HOLDOUT OOS AUDIT ({track.value}, GUARANTEED TAKER) ===")
    holdout_runner = EventBacktestRunner(champ_cfg, initial_equity=Decimal("1000"))
    holdout_rep = holdout_runner.run(
        datasets,
        eval_start_ts=holdout_start_ts,
        eval_end_ts=global_max_ts,
        mc_simulations=1000,
        mc_seed=2026,
    )
    h_sum = _report_summary(holdout_rep)

    # Also verify pure Fixed-Stake (no ladder) bare stability on Holdout
    bare_cfg = champ_cfg.model_copy(
        update=dict(
            sizing_mode=EventSizingMode.FIXED_PCT,
            base_stake_pct=Decimal("0.020"),
            max_stake_pct=Decimal("0.020"),
            ladder_max_steps=0,
        )
    )
    bare_rep = EventBacktestRunner(bare_cfg, initial_equity=Decimal("1000")).run(
        datasets,
        eval_start_ts=holdout_start_ts,
        eval_end_ts=global_max_ts,
        mc_simulations=1000,
        mc_seed=2026,
    )

    # Verify all 4 hard acceptance gates
    gates = {
        "gate_1_bare_ev_positive": bool(holdout_rep.bare_ev_per_dollar > 0.0 and bare_rep.bare_ev_per_dollar > 0.0),
        "gate_2_holdout_30d_return_ge_120pct": bool(holdout_rep.return_30d_equiv_pct >= 120.0),
        "gate_3_holdout_max_dd_le_25pct": bool(holdout_rep.max_drawdown_pct <= 25.0),
        "gate_4_holdout_mc95_dd_le_25pct": bool(holdout_rep.mc95_max_drawdown_pct <= 25.0),
    }
    all_passed = all(gates.values())

    print(f"  Holdout Trades / WR   : {h_sum['total_trades']} ({h_sum['wins']}W/{h_sum['losses']}L) | WR={h_sum['win_rate_pct']:.2f}%")
    print(f"  Holdout Bare EV       : {h_sum['bare_ev_pct']:+.2f}%/trade | Fixed-2% Holdout Ret={bare_rep.total_return_pct:+.2f}% (DD={bare_rep.max_drawdown_pct:.2f}%)")
    print(f"  Holdout 30d Return    : {h_sum['total_return_pct']:+.2f}% (30d equiv: {h_sum['return_30d_equiv_pct']:+.2f}%)")
    print(f"  Holdout MaxDD / MC95  : {h_sum['max_drawdown_pct']:.2f}% / {h_sum['mc95_max_drawdown_pct']:.2f}%")
    print(f"  Holdout Brier / ECE   : {h_sum['brier_score']:.4f} / {h_sum['ece_calibration']:.4f}")
    by_sym_str = {
        s: f"{h_sum['trades_by_symbol'][s]}t/{h_sum['win_rate_by_symbol'][s]:.1f}%"
        for s in h_sum["trades_by_symbol"]
    }
    print(f"  Holdout By Symbol     : {by_sym_str}")
    print(f"  ACCEPTANCE GATES      : {gates} -> {'ALL PASSED!' if all_passed else 'FAILED'}")

    final_bundle = {
        "track": track.value,
        "selected_model": best_model_name,
        "champion_config": champ_cfg.to_summary_dict(),
        "dev_summary": champ_dev_meta,
        "holdout_summary": h_sum,
        "holdout_bare_fixed2pct": _report_summary(bare_rep),
        "acceptance_gates": gates,
        "all_gates_passed": all_passed,
    }
    (out_dir / f"evolution_report_{tag}.json").write_text(
        json.dumps(final_bundle, indent=2), encoding="utf-8"
    )
    (out_dir / f"champion_config_{tag}.json").write_text(
        json.dumps(champ_cfg.to_summary_dict(), indent=2), encoding="utf-8"
    )
    print(f"\n[SAVED] {out_dir / f'evolution_report_{tag}.json'}")


if __name__ == "__main__":
    main()
