"""Multi-stage anti-overfitting optimization & sealed holdout verifier for PA_V2.1 on BTCUSDT.

Strict Data Isolation Protocol:
  - Total 5m dataset is chronologically split 75% Dev / 25% Sealed Holdout.
  - All Dev phases (`ablation`, `opt`, `robust`, `risk`, `dev`) physically discard the last 25%
    Holdout bars immediately upon loading.
  - `--phase holdout` enforces a hard maximum of 2 evaluations recorded in `holdout_audit.jsonl`.
  - Every backtest runs with realistic VIP0 fees (Taker 0.05% / Maker 0.02%), 2 bps slippage,
    0.01%/8h funding cost, and `conservative_same_bar=True` (no optimistic same-bar LIMIT TP fills).

Usage:
  .venv/Scripts/python.exe scripts/optimize_pa_v2_1_btc.py --phase ablation --jobs 10
  .venv/Scripts/python.exe scripts/optimize_pa_v2_1_btc.py --phase opt --tfs 15m 30m --n-trials 350 --jobs 10
  .venv/Scripts/python.exe scripts/optimize_pa_v2_1_btc.py --phase robust --jobs 10
  .venv/Scripts/python.exe scripts/optimize_pa_v2_1_btc.py --phase risk --jobs 10
  .venv/Scripts/python.exe scripts/optimize_pa_v2_1_btc.py --phase holdout
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import optuna

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from quant_engine.adapters.paper_executor import FeeSlippageModel
from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import AppConfig, RiskConfig
from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar, FeeProfile, InstrumentSpec, TradeRecord
from quant_engine.evolution.optimizer import RollingWFOFold, build_rolling_wfo_folds
from quant_engine.storage.parquet_store import ParquetBarStore

ZERO = Decimal("0")
DEV_RATIO = 0.75
N_DEV_FOLDS = 5
DEV_IS_RATIO = 0.55
MS_PER_YEAR = 365.25 * 24 * 3600 * 1000.0
DEFAULT_OUT_DIR = PROJECT_ROOT / "data" / "compare" / "btc_opt"

ALL_11_SETUP_FLAGS = (
    "enable_h2_l2_ema",
    "enable_h1_l1_tight",
    "enable_first_ema_gap",
    "enable_breakout_pullback",
    "enable_failed_breakout",
    "enable_tr_fade",
    "enable_wedge_reversal",
    "enable_double_top_bottom",
    "enable_mtr",
    "enable_bo_follow_through",
    "enable_tr_breakout",
)

# Worker-local state (initialized once per process on Windows spawn to avoid re-pickling 235k bars)
_W_DEV_BARS: list[Bar] = []
_W_FOLDS: list[RollingWFOFold] = []
_W_OOS_YEARS: float = 1.0
_W_DEV_YEARS: float = 1.0
_W_INST: InstrumentSpec | None = None
_W_BASE_RISK: RiskConfig | None = None


def _make_instrument_with_fees(
    base_inst: InstrumentSpec,
    *,
    maker_fee: str = "0.0002",
    taker_fee: str = "0.0005",
    slippage_bps: str = "2",
    funding_rate_8h: str = "0.0001",
) -> InstrumentSpec:
    fp = FeeProfile(
        maker_fee_rate=Decimal(maker_fee),
        taker_fee_rate=Decimal(taker_fee),
        slippage_bps=Decimal(slippage_bps),
        funding_rate_8h=Decimal(funding_rate_8h),
    )
    return InstrumentSpec(
        symbol=base_inst.symbol,
        tick_size=base_inst.tick_size,
        step_size=base_inst.step_size,
        min_notional=base_inst.min_notional,
        correlation_group=base_inst.correlation_group,
        asset_class=base_inst.asset_class,
        session_calendar=base_inst.session_calendar,
        fee_profile=fp,
    )


def _init_dev_worker(parquet_dir: str, config_path: str) -> None:
    """Load ONLY the first 75% Dev slice into worker memory (Holdout is physically discarded)."""
    global _W_DEV_BARS, _W_FOLDS, _W_OOS_YEARS, _W_DEV_YEARS, _W_INST, _W_BASE_RISK
    cfg = AppConfig.from_yaml(config_path)
    base_inst = cfg.instrument_map()["BTCUSDT"]
    _W_INST = _make_instrument_with_fees(base_inst)
    _W_BASE_RISK = cfg.resolve_risk_config(None, strategy_id="pa_v2.1", symbol="BTCUSDT")

    pq = ParquetBarStore(parquet_dir)
    all_bars = pq.read_bars("BTCUSDT", Timeframe.M5)
    split_idx = int(len(all_bars) * DEV_RATIO)
    _W_DEV_BARS = all_bars[:split_idx]
    del all_bars  # Hard isolation: holdout bars cannot be accessed in Dev workers

    _W_FOLDS = build_rolling_wfo_folds(_W_DEV_BARS, n_folds=N_DEV_FOLDS, is_ratio=DEV_IS_RATIO, time_decay=1.0)
    _W_OOS_YEARS = max(
        0.1,
        sum((f.oos_bars[-1].ts_close - f.oos_bars[0].ts_open) for f in _W_FOLDS) / MS_PER_YEAR,
    )
    _W_DEV_YEARS = max(
        0.1,
        (_W_DEV_BARS[-1].ts_close - _W_DEV_BARS[0].ts_open) / MS_PER_YEAR,
    )


def _compute_trade_stats(trades: list[TradeRecord], span_years: float) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0,
            "trades_per_year": 0.0,
            "win_rate": 0.0,
            "exp_r": 0.0,
            "sum_r": 0.0,
            "ann_r": 0.0,
            "pf": 0.0,
            "max_dd_r": 0.0,
            "avg_mfe_r": 0.0,
            "avg_mae_r": 0.0,
            "net_pnl": 0.0,
        }
    r_vals = [float(t.realized_r) for t in trades]
    wins = sum(1 for t in trades if t.net_pnl > ZERO)
    sum_r = sum(r_vals)
    exp_r = sum_r / n
    gw = sum(float(t.net_pnl) for t in trades if t.net_pnl > ZERO)
    gl = abs(sum(float(t.net_pnl) for t in trades if t.net_pnl < ZERO))
    pf = (gw / gl) if gl > 0 else (5.0 if gw > 0 else 0.0)
    cum = peak = max_dd = 0.0
    for r in r_vals:
        cum += r
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    return {
        "trades": n,
        "trades_per_year": round(n / max(0.05, span_years), 1),
        "win_rate": round(wins / n * 100.0, 2),
        "exp_r": round(exp_r, 4),
        "sum_r": round(sum_r, 2),
        "ann_r": round(sum_r / max(0.05, span_years), 2),
        "pf": round(pf, 3),
        "max_dd_r": round(max_dd, 2),
        "avg_mfe_r": round(sum(float(t.mfe_r) for t in trades) / n, 2),
        "avg_mae_r": round(sum(float(t.mae_r) for t in trades) / n, 2),
        "net_pnl": round(sum(float(t.net_pnl) for t in trades), 2),
    }


def _compute_objective(st: dict[str, Any], pos_folds: int, total_folds: int) -> float:
    """Calmar-style annualized R objective rewarding frequency >= 100/yr, expectancy, PF, and fold consistency."""
    n_yr = st["trades_per_year"]
    exp_r = st["exp_r"]
    pf = st["pf"]
    ann_r = st["ann_r"]
    dd_r = st["max_dd_r"]
    neg_folds = max(0, total_folds - pos_folds)

    if n_yr < 85.0 or pf < 1.10 or exp_r <= 0.0:
        return round(
            -5.0
            + min(n_yr, 85.0) / 85.0
            + min(0.0, exp_r) * 3.0
            + min(0.0, pf - 1.10) * 2.0
            + 0.25 * pos_folds,
            4,
        )

    # Smooth bonus ramp up to 105 trades/yr, strong annualized R / MaxDD ratio, fold consistency
    freq_factor = min(1.0, n_yr / 105.0)
    calmar_term = (ann_r / max(5.0, dd_r)) * 4.0 * freq_factor
    consistency_pen = 0.65 * neg_folds
    exp_floor_pen = 2.5 * max(0.0, 0.12 - exp_r)
    dd_pen = 0.15 * max(0.0, dd_r - 14.0)
    return round(calmar_term - consistency_pen - exp_floor_pen - dd_pen, 4)


def _eval_wfo_worker(payload: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one (exec_tf, params, risk_overrides) across the 5 Dev-WFO OOS folds inside worker."""
    assert _W_INST is not None and _W_BASE_RISK is not None
    exec_tf = Timeframe(payload["exec_tf"])
    params = payload["params"]
    risk_overrides = payload.get("risk_overrides") or {}
    fee_stress = payload.get("fee_stress", False)
    eval_continuous_dev = payload.get("eval_continuous_dev", False)

    inst = (
        _make_instrument_with_fees(
            _W_INST,
            maker_fee="0.00025",
            taker_fee="0.0006",
            slippage_bps="4",
            funding_rate_8h="0.00015",
        )
        if fee_stress
        else _W_INST
    )
    risk_cfg = _W_BASE_RISK.model_copy(update={k: Decimal(str(v)) if not isinstance(v, (bool, int)) else v for k, v in risk_overrides.items()})
    fee_model = FeeSlippageModel.from_instrument(inst)

    if eval_continuous_dev:
        runner = BacktestRunner(
            instrument=inst,
            risk_config=risk_cfg,
            fee_model=fee_model,
            strategy_id="pa_v2.1",
            exec_tf=exec_tf,
            ctx_tf=None,
            strategy_params=params,
            fast_eval=True,
            check_same_bar_sl=True,
            conservative_same_bar=True,
        )
        rep = runner.run(_W_DEV_BARS)
        st = _compute_trade_stats(rep.trades, _W_DEV_YEARS)
        # Quarterly breakdown on continuous Dev
        q_r: dict[str, float] = {}
        q_n: dict[str, int] = {}
        for t in rep.trades:
            dt = datetime.fromtimestamp(t.close_ts / 1000, tz=timezone.utc)
            qk = f"{dt.year}Q{(dt.month - 1) // 3 + 1}"
            q_r[qk] = q_r.get(qk, 0.0) + float(t.realized_r)
            q_n[qk] = q_n.get(qk, 0) + 1
        # Equity curve stats
        eq = 10000.0
        peak_eq = 10000.0
        max_eq_dd_pct = 0.0
        trade_pct_rets: list[float] = []
        for t in rep.trades:
            prev_eq = eq
            eq += float(t.net_pnl)
            if prev_eq > 0:
                trade_pct_rets.append(float(t.net_pnl) / prev_eq)
            peak_eq = max(peak_eq, eq)
            if peak_eq > 0:
                max_eq_dd_pct = max(max_eq_dd_pct, (peak_eq - eq) / peak_eq * 100.0)
        return {
            "label": payload.get("label", ""),
            "exec_tf": exec_tf.value,
            "stats": st,
            "ending_equity": round(float(rep.ending_equity), 2),
            "total_return_pct": round((float(rep.ending_equity) - 10000.0) / 100.0, 2),
            "ann_return_pct": round(((max(1.0, float(rep.ending_equity)) / 10000.0) ** (1.0 / _W_DEV_YEARS) - 1.0) * 100.0, 2),
            "max_eq_dd_pct": round(max_eq_dd_pct, 2),
            "same_bar_ambiguity": rep.same_bar_ambiguity_count,
            "total_funding_cost": round(float(rep.total_funding_cost), 2),
            "reject_reasons": rep.reject_reasons,
            "by_close_reason": {k: {"trades": v.trades, "exp_r": round(float(v.expectancy_r), 3)} for k, v in rep.by_close_reason.items()},
            "by_scenario": {k: {"trades": v.trades, "wr": round(float(v.win_rate) * 100, 1), "exp_r": round(float(v.expectancy_r), 3)} for k, v in rep.by_scenario.items()},
            "quarterly_r": {k: round(v, 2) for k, v in sorted(q_r.items())},
            "quarterly_trades": {k: q_n[k] for k in sorted(q_n)},
            "r_values": [float(t.realized_r) for t in rep.trades],
            "trade_pct_rets": trade_pct_rets,
            "risk_overrides": risk_overrides,
        }

    all_oos_trades: list[TradeRecord] = []
    fold_details: list[dict[str, Any]] = []
    amb_total = 0

    for f in _W_FOLDS:
        runner = BacktestRunner(
            instrument=inst,
            risk_config=risk_cfg,
            fee_model=fee_model,
            strategy_id="pa_v2.1",
            exec_tf=exec_tf,
            ctx_tf=None,
            strategy_params=params,
            fast_eval=True,
            check_same_bar_sl=True,
            conservative_same_bar=True,
        )
        oos_rep = runner.run(f.oos_bars)
        all_oos_trades.extend(oos_rep.trades)
        amb_total += oos_rep.same_bar_ambiguity_count
        f_r = sum(float(t.realized_r) for t in oos_rep.trades)
        fold_details.append(
            {
                "fold": f.fold_index,
                "trades": oos_rep.total_trades,
                "exp_r": round(float(oos_rep.expectancy_r), 4),
                "sum_r": round(f_r, 2),
            }
        )

    st = _compute_trade_stats(all_oos_trades, _W_OOS_YEARS)
    pos_folds = sum(1 for fd in fold_details if fd["trades"] >= 3 and fd["exp_r"] > 0.0)
    obj = _compute_objective(st, pos_folds, len(_W_FOLDS))
    return {
        "label": payload.get("label", ""),
        "exec_tf": exec_tf.value,
        "params": params,
        "risk_overrides": risk_overrides,
        "stats": st,
        "pos_folds": pos_folds,
        "total_folds": len(_W_FOLDS),
        "fold_details": fold_details,
        "objective": obj,
        "same_bar_ambiguity": amb_total,
        "r_values": [float(t.realized_r) for t in all_oos_trades],
    }


def _mc_drawdown_r(r_values: list[float], iterations: int = 2000, seed: int = 42, bootstrap: bool = False) -> float:
    if not r_values:
        return 0.0
    rng = random.Random(seed)
    n = len(r_values)
    dds: list[float] = []
    for _ in range(iterations):
        seq = [r_values[rng.randrange(n)] for _ in range(n)] if bootstrap else rng.sample(r_values, n)
        cum = peak = dd = 0.0
        for r in seq:
            cum += r
            if cum > peak:
                peak = cum
            d = peak - cum
            if d > dd:
                dd = d
        dds.append(dd)
    dds.sort()
    return round(dds[min(len(dds) - 1, int(len(dds) * 0.95))], 2)


def _mc_equity_dd_pct(pct_rets: list[float], iterations: int = 2000, seed: int = 42, bootstrap: bool = False) -> float:
    if not pct_rets:
        return 0.0
    rng = random.Random(seed)
    n = len(pct_rets)
    dds: list[float] = []
    for _ in range(iterations):
        seq = [pct_rets[rng.randrange(n)] for _ in range(n)] if bootstrap else rng.sample(pct_rets, n)
        eq = 1.0
        peak = 1.0
        dd = 0.0
        for r in seq:
            eq = max(0.01, eq * (1.0 + r))
            if eq > peak:
                peak = eq
            d = (peak - eq) / peak * 100.0
            if d > dd:
                dd = d
        dds.append(dd)
    dds.sort()
    return round(dds[min(len(dds) - 1, int(len(dds) * 0.95))], 2)


# ---------------------------------------------------------------------------
# P3-A: Timeframe x Setup x Feature Ablation (Dev-WFO 5-fold)
# ---------------------------------------------------------------------------
def run_ablation(config_path: str, parquet_dir: str, out_dir: Path, jobs: int) -> dict[str, Any]:
    t0 = time.time()
    tfs = ["5m", "15m", "30m", "1h"]
    # Relaxed risk gate so ablation measures true setup signal quality instead of fee-gate starvation
    ablation_risk = {
        "max_fee_to_risk_ratio": "0.35",
        "min_stop_loss_pct": "0.0020",
        "min_rr_ratio": "1.0",
        "daily_loss_limit_pct": "0.05",
        "max_consecutive_losses": 8,
        "max_leverage": "8",
    }
    base_clean = {
        "enable_strong_reversal_exit": False,
        "enable_weak_ft_tighten": False,
        "opposing_cap_mode": "skip_with_trend",
        "opposing_min_touches": 2,
        "tr_discipline_mode": "relaxed",
        "min_sl_atr": "1.00",
        "swing_exit_mode": "fixed_tp",
        "swing_target_r": "2.20",
        "scalp_target_r": "1.80",
        "be_trigger_r": "1.40",
        "min_ev_r": "-0.05",
    }

    payloads: list[dict[str, Any]] = []
    # 1. Atomic 11 setups x 4 TFs (both stop and limit_pullback entry modes)
    for tf in tfs:
        for entry_mode in ("stop", "limit_pullback"):
            for flag in ALL_11_SETUP_FLAGS:
                p = dict(base_clean)
                for f in ALL_11_SETUP_FLAGS:
                    p[f] = (f == flag)
                p["entry_order_mode"] = entry_mode
                payloads.append(
                    {
                        "label": f"ATOMIC|{tf}|{entry_mode}|{flag}",
                        "exec_tf": tf,
                        "params": p,
                        "risk_overrides": ablation_risk,
                    }
                )

        # 2. All-11 feature matrix per TF
        all_on = {f: True for f in ALL_11_SETUP_FLAGS}
        feature_variants = [
            ("FEAT_STOP_PARTIAL", {**base_clean, **all_on, "entry_order_mode": "stop", "swing_exit_mode": "partial_trail"}),
            ("FEAT_STOP_FIXEDTP", {**base_clean, **all_on, "entry_order_mode": "stop", "swing_exit_mode": "fixed_tp"}),
            ("FEAT_MKT_FIXEDTP", {**base_clean, **all_on, "entry_order_mode": "market_close", "swing_exit_mode": "fixed_tp"}),
            ("FEAT_LIMIT_FIXEDTP", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "fixed_tp"}),
            ("FEAT_LIMIT_ATR_TRAIL", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "partial_trail", "partial_close_pct": "0.0", "trail_mode": "atr", "trail_atr_mult": "2.20"}),
            ("FEAT_LIMIT_EMA_TRAIL", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "partial_trail", "partial_close_pct": "0.0", "trail_mode": "ema"}),
            ("FEAT_LIMIT_SLOWEMA100", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "fixed_tp", "slow_ema_period": 100, "slow_ema_filter_mode": "all"}),
            ("FEAT_LIMIT_SLOWEMA200", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "fixed_tp", "slow_ema_period": 200, "slow_ema_filter_mode": "all"}),
            ("FEAT_STOP_SLOWEMA100", {**base_clean, **all_on, "entry_order_mode": "stop", "swing_exit_mode": "fixed_tp", "slow_ema_period": 100, "slow_ema_filter_mode": "all"}),
            ("FEAT_OPPOSING_OFF", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "fixed_tp", "opposing_cap_mode": "off"}),
            ("FEAT_MINSL_1.8", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "fixed_tp", "min_sl_atr": "1.80"}),
            ("FEAT_MINSL_0.0", {**base_clean, **all_on, "entry_order_mode": "limit_pullback", "swing_exit_mode": "fixed_tp", "min_sl_atr": "0"}),
        ]
        for fname, fparams in feature_variants:
            payloads.append(
                {
                    "label": f"FEATURE|{tf}|{fname}",
                    "exec_tf": tf,
                    "params": fparams,
                    "risk_overrides": ablation_risk,
                }
            )

    print(f"[P3-A ABLATION] Launching {len(payloads)} 5-fold Dev-WFO jobs across {jobs} workers...", flush=True)
    with ProcessPoolExecutor(
        max_workers=jobs,
        initializer=_init_dev_worker,
        initargs=(parquet_dir, config_path),
    ) as pool:
        results = list(pool.map(_eval_wfo_worker, payloads))

    # Strip raw r_values before saving JSON
    for r in results:
        r.pop("r_values", None)

    print(f"\n[P3-A ABLATION COMPLETE in {time.time()-t0:.1f}s]")
    # Print top atomic setups per TF
    for tf in tfs:
        print(f"\n--- [{tf}] Atomic Setups (top by ExpR, trades>=15) ---")
        atomics = [r for r in results if r["label"].startswith(f"ATOMIC|{tf}|") and r["stats"]["trades"] >= 15]
        atomics.sort(key=lambda x: x["stats"]["exp_r"], reverse=True)
        for r in atomics[:10]:
            st = r["stats"]
            parts = r["label"].split("|")
            print(
                f"  {parts[2]:<14} {parts[3]:<26} Tr={st['trades']:>4} ({st['trades_per_year']:>5.1f}/yr) "
                f"WR={st['win_rate']:>5.1f}% Exp={st['exp_r']:>+7.3f}R SumR={st['sum_r']:>+6.1f} PF={st['pf']:>4.2f} Pos={r['pos_folds']}/5"
            )
        print(f"--- [{tf}] Feature Matrix ---")
        feats = [r for r in results if r["label"].startswith(f"FEATURE|{tf}|")]
        feats.sort(key=lambda x: x["stats"]["exp_r"], reverse=True)
        for r in feats:
            st = r["stats"]
            fname = r["label"].split("|")[2]
            print(
                f"  {fname:<24} Tr={st['trades']:>4} ({st['trades_per_year']:>5.1f}/yr) "
                f"WR={st['win_rate']:>5.1f}% Exp={st['exp_r']:>+7.3f}R AnnR={st['ann_r']:>+6.1f} "
                f"PF={st['pf']:>4.2f} DD={st['max_dd_r']:>5.1f}R Pos={r['pos_folds']}/5 Obj={r['objective']:>+6.2f}"
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "results": results}
    (out_dir / "ablation_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# P3-B: Staged Optuna TPE (B1 Entry/Selection -> B2 SL/Exit -> B3 Joint)
# ---------------------------------------------------------------------------
def _append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _run_optuna_parallel(
    *,
    study: optuna.Study,
    pool: ProcessPoolExecutor,
    build_payload_fn,
    n_trials: int,
    batch_size: int,
    trials_log: Path,
    stage_name: str,
    exec_tf: str,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    done = 0
    best_obj = -999.0
    t0 = time.time()

    while done < n_trials:
        k = min(batch_size, n_trials - done)
        trials = [study.ask() for _ in range(k)]
        payloads = [build_payload_fn(tr) for tr in trials]
        results = list(pool.map(_eval_wfo_worker, payloads))

        for tr, res in zip(trials, results):
            obj = float(res["objective"])
            study.tell(tr, obj)
            rec = {
                "stage": stage_name,
                "exec_tf": exec_tf,
                "trial": tr.number,
                "objective": obj,
                "stats": res["stats"],
                "pos_folds": res["pos_folds"],
                "fold_details": res["fold_details"],
                "params": res["params"],
                "risk_overrides": res["risk_overrides"],
                "trial_params": dict(tr.params),
            }
            records.append(rec)
            _append_jsonl(trials_log, rec)
            if obj > best_obj:
                best_obj = obj
                st = res["stats"]
                print(
                    f"  [{stage_name} {exec_tf} #{tr.number:03d} NEW BEST] Obj={obj:+.3f} "
                    f"Tr={st['trades']} ({st['trades_per_year']}/yr) WR={st['win_rate']}% "
                    f"Exp={st['exp_r']:+.3f}R AnnR={st['ann_r']:+.1f} PF={st['pf']} DD={st['max_dd_r']}R Pos={res['pos_folds']}/5",
                    flush=True,
                )

        done += k
        if done % max(batch_size * 4, 40) == 0 or done == n_trials:
            print(f"  [{stage_name} {exec_tf}] progress {done}/{n_trials} ({time.time()-t0:.1f}s) best={best_obj:+.3f}", flush=True)

    records.sort(key=lambda x: x["objective"], reverse=True)
    return records


def run_staged_opt(
    config_path: str,
    parquet_dir: str,
    out_dir: Path,
    tfs: list[str],
    n_trials_b1: int,
    n_trials_b2: int,
    n_trials_b3: int,
    jobs: int,
) -> dict[str, Any]:
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    trials_log = out_dir / "trials.jsonl"
    all_stage_winners: list[dict[str, Any]] = []

    with ProcessPoolExecutor(
        max_workers=jobs,
        initializer=_init_dev_worker,
        initargs=(parquet_dir, config_path),
    ) as pool:
        for tf_idx, tf in enumerate(tfs):
            print(f"\n================ [P3-B STAGED OPT: {tf}] ================", flush=True)

            # --- Stage B1: Entry / Setup Selection ---
            # Clean wide-SL fixed-TP baseline (informed by P3-A ablation) while searching entry edge
            b1_fixed_exit = {
                "sl_buffer_atr": "0.20",
                "min_sl_atr": "2.80",
                "max_sl_atr": "0.00",
                "swing_exit_mode": "fixed_tp",
                "scalp_target_r": "2.00",
                "swing_target_r": "2.20",
                "partial_close_pct": "0.50",
                "be_trigger_r": "9.90",
                "be_fee_buffer_r": "0.08",
                "trail_mode": "minor_swing",
                "trail_atr_mult": "2.40",
                "trail_buffer_atr": "0.15",
                "time_stop_bars": 72,
                "time_stop_min_mfe_r": "0.50",
                "enable_strong_reversal_exit": False,
                "enable_ai_flip_exit": False,
                "enable_weak_ft_tighten": False,
            }
            study_b1 = optuna.create_study(
                direction="maximize",
                sampler=optuna.samplers.TPESampler(seed=100 + tf_idx, n_startup_trials=50),
            )

            def _build_b1(trial: optuna.Trial) -> dict[str, Any]:
                p = dict(b1_fixed_exit)
                # Setup toggles
                for flag in ALL_11_SETUP_FLAGS:
                    p[flag] = trial.suggest_categorical(flag, [True, False])
                # Ensure at least 2 setups enabled
                if sum(1 for f in ALL_11_SETUP_FLAGS if p[f]) < 2:
                    p["enable_first_ema_gap"] = True
                    p["enable_breakout_pullback"] = True
                    p["enable_tr_breakout"] = True

                entry_mode = trial.suggest_categorical("entry_order_mode", ["stop", "market_close", "limit_pullback"])
                p["entry_order_mode"] = entry_mode
                p["limit_entry_retrace"] = f"{trial.suggest_float('limit_entry_retrace', 0.15, 0.65, step=0.05):.2f}"
                p["min_sl_atr"] = f"{trial.suggest_float('min_sl_atr', 1.80, 4.20, step=0.20):.2f}"
                p["signal_bar_clv_min"] = f"{trial.suggest_float('signal_bar_clv_min', 0.50, 0.72, step=0.02):.2f}"
                p["trend_bar_body_ratio"] = f"{trial.suggest_float('trend_bar_body_ratio', 0.38, 0.66, step=0.04):.2f}"
                p["min_bar_atr"] = f"{trial.suggest_float('min_bar_atr', 0.15, 0.45, step=0.05):.2f}"
                p["climax_bar_atr"] = f"{trial.suggest_float('climax_bar_atr', 2.00, 3.60, step=0.20):.2f}"
                p["h2_near_ema_atr"] = f"{trial.suggest_float('h2_near_ema_atr', 0.50, 1.30, step=0.10):.2f}"
                p["tr_discipline_mode"] = trial.suggest_categorical("tr_discipline_mode", ["strict", "relaxed"])
                opp_mode = trial.suggest_categorical("opposing_cap_mode", ["nearest", "skip_with_trend", "off"])
                p["opposing_cap_mode"] = opp_mode
                p["opposing_min_touches"] = trial.suggest_int("opposing_min_touches", 1, 4)
                slow_ema = trial.suggest_categorical("slow_ema_period", [0, 50, 100, 200])
                p["slow_ema_period"] = slow_ema
                p["slow_ema_filter_mode"] = (
                    trial.suggest_categorical("slow_ema_filter_mode", ["all", "trend_only"]) if slow_ema > 0 else "off"
                )
                p["min_ev_r"] = f"{trial.suggest_float('min_ev_r', -0.15, 0.15, step=0.05):.2f}"
                p["entry_ttl_bars"] = trial.suggest_int("entry_ttl_bars", 1, 6)
                p["min_bars_between_signals"] = trial.suggest_int("min_bars_between_signals", 0, 4)
                p["ai_consec_trend_bars"] = trial.suggest_int("ai_consec_trend_bars", 1, 3)
                p["tr_bo_min_bars_in_range"] = trial.suggest_int("tr_bo_min_bars_in_range", 6, 18, step=3)
                p["tr_bo_min_close_beyond_atr"] = f"{trial.suggest_float('tr_bo_min_close_beyond_atr', 0.10, 0.40, step=0.10):.2f}"

                risk_ov = {
                    "max_fee_to_risk_ratio": f"{trial.suggest_float('max_fee_to_risk_ratio', 0.15, 0.40, step=0.05):.2f}",
                    "min_stop_loss_pct": f"{trial.suggest_float('min_stop_loss_pct', 0.0015, 0.0040, step=0.0005):.4f}",
                    "min_rr_ratio": f"{trial.suggest_float('min_rr_ratio', 1.00, 2.00, step=0.20):.2f}",
                    "daily_loss_limit_pct": "0.05",
                    "max_consecutive_losses": 8,
                    "max_leverage": "8",
                }
                return {"exec_tf": tf, "params": p, "risk_overrides": risk_ov}

            b1_recs = _run_optuna_parallel(
                study=study_b1,
                pool=pool,
                build_payload_fn=_build_b1,
                n_trials=n_trials_b1,
                batch_size=jobs,
                trials_log=trials_log,
                stage_name="B1_ENTRY",
                exec_tf=tf,
            )

            # Pick top 2 distinct B1 seeds (different setup/entry combos) for Stage B2
            b1_seeds: list[dict[str, Any]] = []
            seen_sig: set[str] = set()
            for r in b1_recs:
                sig = r["params"]["entry_order_mode"] + "|" + ",".join(
                    f for f in ALL_11_SETUP_FLAGS if r["params"].get(f)
                )
                if sig not in seen_sig:
                    seen_sig.add(sig)
                    b1_seeds.append(r)
                if len(b1_seeds) >= 2:
                    break

            b2_all_recs: list[dict[str, Any]] = []
            b2_studies: list[tuple[optuna.Study, dict[str, Any]]] = []
            trials_per_seed = max(120, n_trials_b2 // max(1, len(b1_seeds)))

            for s_idx, seed_rec in enumerate(b1_seeds):
                base_p = dict(seed_rec["params"])
                base_r = dict(seed_rec["risk_overrides"])
                study_b2 = optuna.create_study(
                    direction="maximize",
                    sampler=optuna.samplers.TPESampler(seed=200 + tf_idx * 10 + s_idx, n_startup_trials=30),
                )

                def _build_b2(trial: optuna.Trial, _bp=base_p, _br=base_r) -> dict[str, Any]:
                    p = dict(_bp)
                    p["sl_buffer_atr"] = f"{trial.suggest_float('sl_buffer_atr', 0.05, 0.50, step=0.05):.2f}"
                    p["min_sl_atr"] = f"{trial.suggest_float('min_sl_atr', 1.60, 4.60, step=0.20):.2f}"
                    p["max_sl_atr"] = f"{trial.suggest_categorical('max_sl_atr', [0.0, 4.5, 6.0, 8.0]):.2f}"
                    p["swing_exit_mode"] = trial.suggest_categorical("swing_exit_mode", ["fixed_tp", "partial_trail"])
                    p["scalp_target_r"] = f"{trial.suggest_float('scalp_target_r', 1.00, 3.60, step=0.20):.2f}"
                    p["swing_target_r"] = f"{trial.suggest_float('swing_target_r', 1.20, 4.60, step=0.20):.2f}"
                    p["partial_close_pct"] = f"{trial.suggest_float('partial_close_pct', 0.0, 0.70, step=0.10):.2f}"
                    p["partial_r_min"] = f"{trial.suggest_float('partial_r_min', 0.80, 1.80, step=0.20):.2f}"
                    p["partial_r_frac"] = f"{trial.suggest_float('partial_r_frac', 0.40, 0.80, step=0.10):.2f}"
                    p["be_trigger_r"] = f"{trial.suggest_categorical('be_trigger_r', [1.20, 1.60, 2.00, 2.50, 9.90]):.2f}"
                    p["be_fee_buffer_r"] = f"{trial.suggest_float('be_fee_buffer_r', 0.04, 0.16, step=0.02):.2f}"
                    p["trail_mode"] = trial.suggest_categorical("trail_mode", ["minor_swing", "atr", "ema"])
                    p["trail_buffer_atr"] = f"{trial.suggest_float('trail_buffer_atr', 0.05, 0.50, step=0.05):.2f}"
                    p["trail_atr_mult"] = f"{trial.suggest_float('trail_atr_mult', 1.40, 4.40, step=0.20):.2f}"
                    p["time_stop_bars"] = trial.suggest_categorical("time_stop_bars", [24, 36, 48, 72, 96, 144, 999])
                    p["time_stop_min_mfe_r"] = f"{trial.suggest_float('time_stop_min_mfe_r', 0.20, 0.80, step=0.10):.2f}"
                    strong_rev = trial.suggest_categorical("enable_strong_reversal_exit", [True, False])
                    p["enable_strong_reversal_exit"] = strong_rev
                    p["enable_ai_flip_exit"] = (
                        trial.suggest_categorical("enable_ai_flip_exit", [True, False]) if strong_rev else False
                    )
                    p["reversal_exit_adverse_bars"] = trial.suggest_int("reversal_exit_adverse_bars", 2, 3)
                    p["use_measured_move_target"] = trial.suggest_categorical("use_measured_move_target", [True, False])
                    return {"exec_tf": tf, "params": p, "risk_overrides": dict(_br)}

                b2_recs = _run_optuna_parallel(
                    study=study_b2,
                    pool=pool,
                    build_payload_fn=_build_b2,
                    n_trials=trials_per_seed,
                    batch_size=jobs,
                    trials_log=trials_log,
                    stage_name=f"B2_EXIT_S{s_idx}",
                    exec_tf=tf,
                )
                b2_all_recs.extend(b2_recs)
                b2_studies.append((study_b2, b2_recs[0]))

            b2_all_recs.sort(key=lambda x: x["objective"], reverse=True)
            best_b2 = b2_all_recs[0]

            # --- Stage B3: Joint Fine-Tuning around B2 winner (top important numeric params ±25%) ---
            imp_scores: dict[str, float] = {}
            try:
                for st_obj in [study_b1] + [s for s, _ in b2_studies]:
                    for k, v in optuna.importance.get_param_importances(st_obj).items():
                        imp_scores[k] = max(imp_scores.get(k, 0.0), float(v))
            except Exception:
                pass

            numeric_bounds: dict[str, tuple[float, float, float, bool]] = {
                # key: (min, max, step, is_int)
                "signal_bar_clv_min": (0.48, 0.72, 0.02, False),
                "trend_bar_body_ratio": (0.38, 0.66, 0.02, False),
                "min_bar_atr": (0.10, 0.45, 0.05, False),
                "climax_bar_atr": (2.00, 3.80, 0.20, False),
                "limit_entry_retrace": (0.15, 0.70, 0.05, False),
                "h2_near_ema_atr": (0.40, 1.40, 0.10, False),
                "min_ev_r": (-0.10, 0.15, 0.02, False),
                "sl_buffer_atr": (0.05, 0.55, 0.05, False),
                "min_sl_atr": (1.40, 5.00, 0.10, False),
                "scalp_target_r": (1.00, 4.00, 0.10, False),
                "swing_target_r": (1.20, 5.00, 0.10, False),
                "partial_close_pct": (0.0, 0.75, 0.05, False),
                "partial_r_min": (0.80, 2.00, 0.10, False),
                "be_trigger_r": (0.80, 3.00, 0.10, False),
                "trail_buffer_atr": (0.05, 0.55, 0.05, False),
                "trail_atr_mult": (1.20, 4.60, 0.10, False),
                "time_stop_bars": (16, 168, 4, True),
                "time_stop_min_mfe_r": (0.15, 0.85, 0.05, False),
                "entry_ttl_bars": (1, 6, 1, True),
                "min_bars_between_signals": (0, 4, 1, True),
                "max_fee_to_risk_ratio": (0.15, 0.45, 0.03, False),
                "min_stop_loss_pct": (0.0015, 0.0045, 0.0005, False),
                "min_rr_ratio": (1.00, 2.20, 0.10, False),
            }
            ranked_keys = sorted(
                [
                    k
                    for k in numeric_bounds
                    if (k in best_b2["params"] or k in best_b2["risk_overrides"])
                    and not (k == "be_trigger_r" and float(best_b2["params"].get(k, 0)) >= 9.0)
                    and not (k == "time_stop_bars" and int(best_b2["params"].get(k, 0)) >= 500)
                ],
                key=lambda k: imp_scores.get(k, 0.0),
                reverse=True,
            )[:10]
            print(f"  [B3_JOINT {tf}] Top-10 tuned params: {ranked_keys}", flush=True)

            study_b3 = optuna.create_study(
                direction="maximize",
                sampler=optuna.samplers.TPESampler(seed=300 + tf_idx, n_startup_trials=25),
            )
            b3_base_p = dict(best_b2["params"])
            b3_base_r = dict(best_b2["risk_overrides"])

            def _build_b3(trial: optuna.Trial) -> dict[str, Any]:
                p = dict(b3_base_p)
                r = dict(b3_base_r)
                for key in ranked_keys:
                    lo_g, hi_g, step, is_int = numeric_bounds[key]
                    cur_raw = r[key] if key in r else p[key]
                    cur = float(cur_raw)
                    span = max(step * 2.0, abs(cur) * 0.25)
                    lo = max(lo_g, cur - span)
                    hi = min(hi_g, cur + span)
                    if is_int:
                        lo_i = int(round(lo))
                        hi_i = max(lo_i, int(round(hi)))
                        step_i = int(step)
                        if (hi_i - lo_i) < step_i:
                            val_i = lo_i
                        else:
                            hi_i = lo_i + ((hi_i - lo_i) // step_i) * step_i
                            val_i = trial.suggest_int(key, lo_i, hi_i, step=step_i)
                        if key in r:
                            r[key] = val_i
                        else:
                            p[key] = val_i
                    else:
                        # Snap bounds cleanly to step multiples
                        lo_f = round(math.floor(lo / step) * step, 6)
                        hi_f = round(math.ceil(hi / step) * step, 6)
                        lo_f = max(lo_g, lo_f)
                        hi_f = min(hi_g, max(lo_f, hi_f))
                        if (hi_f - lo_f) < step * 0.5:
                            val_f = lo_f
                        else:
                            n_steps = max(1, int(round((hi_f - lo_f) / step)))
                            hi_f = round(lo_f + n_steps * step, 6)
                            val_f = trial.suggest_float(key, lo_f, hi_f, step=step)
                        fmt = f"{val_f:.4f}" if key == "min_stop_loss_pct" else f"{val_f:.2f}"
                        if key in r:
                            r[key] = fmt
                        else:
                            p[key] = fmt
                return {"exec_tf": tf, "params": p, "risk_overrides": r}

            b3_recs = _run_optuna_parallel(
                study=study_b3,
                pool=pool,
                build_payload_fn=_build_b3,
                n_trials=n_trials_b3,
                batch_size=jobs,
                trials_log=trials_log,
                stage_name="B3_JOINT",
                exec_tf=tf,
            )

            # Collect top candidates from both B2 and B3 for P3-C robustness filtering
            merged_tf = sorted(b2_all_recs[:15] + b3_recs[:20], key=lambda x: x["objective"], reverse=True)
            all_stage_winners.extend(merged_tf[:10])

    # Deduplicate top candidates across TFs
    all_stage_winners.sort(key=lambda x: x["objective"], reverse=True)
    deduped: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for c in all_stage_winners:
        k = c["exec_tf"] + "|" + json.dumps(c["params"], sort_keys=True) + "|" + json.dumps(c["risk_overrides"], sort_keys=True)
        if k not in seen_keys:
            seen_keys.add(k)
            deduped.append(c)
        if len(deduped) >= 12:
            break

    out_dir.mkdir(parents=True, exist_ok=True)
    opt_summary = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tfs": tfs,
        "top_candidates": deduped,
    }
    (out_dir / "opt_candidates.json").write_text(json.dumps(opt_summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[P3-B COMPLETE] Saved {len(deduped)} top deduplicated candidates to {out_dir / 'opt_candidates.json'}", flush=True)
    return opt_summary


# ---------------------------------------------------------------------------
# P3-C: Robustness Filter (Plateau ±10%/±20%, Fee Stress, 2000x MC, Quarterly)
# ---------------------------------------------------------------------------
PLATEAU_PARAM_KEYS = [
    "signal_bar_clv_min",
    "trend_bar_body_ratio",
    "sl_buffer_atr",
    "min_sl_atr",
    "scalp_target_r",
    "swing_target_r",
    "be_trigger_r",
    "trail_buffer_atr",
    "trail_atr_mult",
    "time_stop_bars",
    "limit_entry_retrace",
]


def run_robustness(config_path: str, parquet_dir: str, out_dir: Path, jobs: int) -> dict[str, Any]:
    cand_path = out_dir / "opt_candidates.json"
    candidates = json.loads(cand_path.read_text(encoding="utf-8"))["top_candidates"][:10]
    print(f"\n================ [P3-C ROBUSTNESS FILTER: {len(candidates)} candidates] ================", flush=True)

    evaluated: list[dict[str, Any]] = []
    with ProcessPoolExecutor(
        max_workers=jobs,
        initializer=_init_dev_worker,
        initargs=(parquet_dir, config_path),
    ) as pool:
        for idx, cand in enumerate(candidates):
            tf = cand["exec_tf"]
            base_p = dict(cand["params"])
            base_r = dict(cand["risk_overrides"])

            # Build batch: [0]=base WFO, [1]=fee-stress WFO, [2]=continuous Dev, [3..]=±10% and ±20% perturbations
            batch: list[dict[str, Any]] = [
                {"label": "BASE", "exec_tf": tf, "params": base_p, "risk_overrides": base_r},
                {"label": "FEE_STRESS", "exec_tf": tf, "params": base_p, "risk_overrides": base_r, "fee_stress": True},
                {"label": "CONT_DEV", "exec_tf": tf, "params": base_p, "risk_overrides": base_r, "eval_continuous_dev": True},
            ]
            for key in PLATEAU_PARAM_KEYS:
                if key not in base_p:
                    continue
                if key == "limit_entry_retrace" and base_p.get("entry_order_mode") != "limit_pullback":
                    continue
                if key == "trail_atr_mult" and base_p.get("trail_mode") != "atr":
                    continue
                if key == "be_trigger_r" and float(base_p[key]) >= 9.0:
                    continue
                if key == "time_stop_bars" and int(base_p[key]) >= 500:
                    continue
                val = base_p[key]
                fval = float(val)
                if fval == 0.0:
                    continue
                for pct in (-0.10, 0.10, -0.20, 0.20):
                    p_mod = dict(base_p)
                    nv = fval * (1.0 + pct)
                    if isinstance(val, int):
                        p_mod[key] = max(1, int(round(nv)))
                    else:
                        if key in ("signal_bar_clv_min", "trend_bar_body_ratio"):
                            nv = max(0.30, min(0.85, nv))
                        elif key == "limit_entry_retrace":
                            nv = max(0.05, min(0.85, nv))
                        else:
                            nv = max(0.01, nv)
                        p_mod[key] = f"{nv:.3f}"
                    batch.append(
                        {
                            "label": f"PERT|{key}|{pct:+.0%}",
                            "exec_tf": tf,
                            "params": p_mod,
                            "risk_overrides": base_r,
                        }
                    )

            res_list = list(pool.map(_eval_wfo_worker, batch))
            base_res = res_list[0]
            stress_res = res_list[1]
            cont_res = res_list[2]
            pert_res = res_list[3:]

            base_exp = base_res["stats"]["exp_r"]
            pert_exps = [r["stats"]["exp_r"] for r in pert_res]
            pert_objs = [r["objective"] for r in pert_res]
            med_exp = statistics.median(pert_exps) if pert_exps else base_exp
            med_obj = statistics.median(pert_objs) if pert_objs else base_res["objective"]
            min_exp = min(pert_exps) if pert_exps else base_exp
            drop_pct = ((base_exp - med_exp) / base_exp * 100.0) if base_exp > 0 else 100.0

            mc_dd_shuffle = _mc_drawdown_r(base_res["r_values"], iterations=2000, seed=42, bootstrap=False)
            mc_dd_boot = _mc_drawdown_r(base_res["r_values"], iterations=2000, seed=42, bootstrap=True)

            q_r = cont_res["quarterly_r"]
            pos_q = sum(1 for v in q_r.values() if v > 0.0)
            tot_q = max(1, len(q_r))
            q_pos_pct = round(pos_q / tot_q * 100.0, 1)

            checks = {
                "freq_ge_100": base_res["stats"]["trades_per_year"] >= 100.0,
                "exp_ge_012": base_exp >= 0.12,
                "pf_ge_125": base_res["stats"]["pf"] >= 1.25,
                "folds_ge_4": base_res["pos_folds"] >= 4,
                "plateau_drop_le_30": drop_pct <= 30.0 and med_exp > 0.0,
                "fee_stress_pos": stress_res["stats"]["exp_r"] > 0.0,
                "quarterly_ge_75": q_pos_pct >= 75.0,
            }
            all_pass = all(checks.values())

            rec = {
                "rank_input": idx,
                "exec_tf": tf,
                "params": base_p,
                "risk_overrides": base_r,
                "base_wfo": {k: v for k, v in base_res.items() if k != "r_values"},
                "fee_stress": {"stats": stress_res["stats"], "pos_folds": stress_res["pos_folds"]},
                "continuous_dev": {k: v for k, v in cont_res.items() if k not in ("r_values", "trade_pct_rets")},
                "plateau": {
                    "n_perturbations": len(pert_res),
                    "base_exp_r": base_exp,
                    "median_exp_r": round(med_exp, 4),
                    "min_exp_r": round(min_exp, 4),
                    "median_drop_pct": round(drop_pct, 1),
                    "neighborhood_median_obj": round(med_obj, 4),
                },
                "mc_2000": {
                    "dd95_shuffle_r": mc_dd_shuffle,
                    "dd95_bootstrap_r": mc_dd_boot,
                },
                "quarterly_pos_pct": q_pos_pct,
                "checks": checks,
                "all_pass": all_pass,
            }
            evaluated.append(rec)
            print(
                f"  [CAND #{idx} {tf}] BaseExp={base_exp:+.3f}R MedExp={med_exp:+.3f}R (drop={drop_pct:.1f}%) "
                f"Stress={stress_res['stats']['exp_r']:+.3f}R MedObj={med_obj:+.2f} "
                f"Tr/yr={base_res['stats']['trades_per_year']} Folds={base_res['pos_folds']}/5 "
                f"Q+={pos_q}/{tot_q} ({q_pos_pct}%) MC95={mc_dd_shuffle}/{mc_dd_boot}R PASS={all_pass}",
                flush=True,
            )

    # Select winner by highest neighborhood_median_obj (preferring all_pass, then most checks passed)
    evaluated.sort(
        key=lambda x: (
            1 if x["all_pass"] else 0,
            sum(1 for v in x["checks"].values() if v),
            x["plateau"]["neighborhood_median_obj"],
        ),
        reverse=True,
    )
    winner = evaluated[0]
    rob_report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "winner": winner,
        "evaluated": evaluated,
    }
    (out_dir / "robustness_report.json").write_text(json.dumps(rob_report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"\n[P3-C WINNER] #{winner['rank_input']} ({winner['exec_tf']}) "
        f"MedObj={winner['plateau']['neighborhood_median_obj']:+.3f} ALL_PASS={winner['all_pass']}",
        flush=True,
    )
    return rob_report


# ---------------------------------------------------------------------------
# P3-D: Risk Sizing Calibration (MC95 Equity DD <= 25%)
# ---------------------------------------------------------------------------
def run_risk_calibration(config_path: str, parquet_dir: str, out_dir: Path, jobs: int) -> dict[str, Any]:
    rob = json.loads((out_dir / "robustness_report.json").read_text(encoding="utf-8"))
    winner = rob["winner"]
    tf = winner["exec_tf"]
    base_p = dict(winner["params"])
    base_r = dict(winner["risk_overrides"])

    grid: list[dict[str, Any]] = []
    for rpt in ("0.01", "0.015", "0.02"):
        rpt_f = float(rpt)
        for dll in ("0.03", "0.04", "0.05"):
            if float(dll) < rpt_f * 2.0:
                continue
            for mcl in (4, 6, 8):
                for lev in ("8", "10"):
                    rov = dict(base_r)
                    rov.update(
                        {
                            "risk_per_trade_pct": rpt,
                            "max_portfolio_risk_pct": f"{max(0.03, rpt_f * 2.5):.3f}",
                            "max_correlated_risk_pct": f"{max(0.02, rpt_f * 1.8):.3f}",
                            "daily_loss_limit_pct": dll,
                            "max_consecutive_losses": mcl,
                            "max_leverage": lev,
                        }
                    )
                    grid.append(
                        {
                            "label": f"R={rpt}|DL={dll}|CL={mcl}|L={lev}",
                            "exec_tf": tf,
                            "params": base_p,
                            "risk_overrides": rov,
                            "eval_continuous_dev": True,
                        }
                    )

    print(f"\n================ [P3-D RISK CALIBRATION: {len(grid)} combos on continuous Dev] ================", flush=True)
    with ProcessPoolExecutor(
        max_workers=jobs,
        initializer=_init_dev_worker,
        initargs=(parquet_dir, config_path),
    ) as pool:
        results = list(pool.map(_eval_wfo_worker, grid))

    scored: list[dict[str, Any]] = []
    for res in results:
        pct_rets = res["trade_pct_rets"]
        mc95_shuf = _mc_equity_dd_pct(pct_rets, iterations=2000, seed=42, bootstrap=False)
        mc95_boot = _mc_equity_dd_pct(pct_rets, iterations=2000, seed=42, bootstrap=True)
        mc95_worst = max(mc95_shuf, mc95_boot)
        dd_ok = mc95_worst <= 25.0
        scored.append(
            {
                "label": res["label"],
                "risk_overrides": res["risk_overrides"],
                "trades": res["stats"]["trades"],
                "exp_r": res["stats"]["exp_r"],
                "ending_equity": res["ending_equity"],
                "total_return_pct": res["total_return_pct"],
                "ann_return_pct": res["ann_return_pct"],
                "hist_max_eq_dd_pct": res["max_eq_dd_pct"],
                "mc95_shuffle_dd_pct": mc95_shuf,
                "mc95_bootstrap_dd_pct": mc95_boot,
                "mc95_worst_dd_pct": mc95_worst,
                "dd_ok": dd_ok,
            }
        )

    scored.sort(key=lambda x: (1 if x["dd_ok"] else 0, x["ann_return_pct"], -x["mc95_worst_dd_pct"]), reverse=True)
    for row in scored[:8]:
        print(
            f"  {row['label']:<28} AnnRet={row['ann_return_pct']:>+6.1f}% TotRet={row['total_return_pct']:>+7.1f}% "
            f"HistDD={row['hist_max_eq_dd_pct']:>5.1f}% MC95(shuf/boot)={row['mc95_shuffle_dd_pct']:>5.1f}/{row['mc95_bootstrap_dd_pct']:>5.1f}% OK={row['dd_ok']}",
            flush=True,
        )

    chosen_risk = scored[0]
    final_cand = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "symbol": "BTCUSDT",
        "strategy_id": "pa_v2.1",
        "exec_tf": tf,
        "params": base_p,
        "risk": chosen_risk["risk_overrides"],
        "dev_summary": {
            "wfo": winner["base_wfo"],
            "plateau": winner["plateau"],
            "fee_stress": winner["fee_stress"],
            "continuous_dev": winner["continuous_dev"],
            "risk_calibration": chosen_risk,
            "robustness_checks": winner["checks"],
        },
    }
    (out_dir / "final_candidate.json").write_text(json.dumps(final_cand, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[P3-D COMPLETE] Solidified final_candidate.json -> {out_dir / 'final_candidate.json'}", flush=True)
    return final_cand


# ---------------------------------------------------------------------------
# P4: Sealed Holdout One-Shot Verification (Hard Max 2 Evaluations!)
# ---------------------------------------------------------------------------
def run_holdout(config_path: str, parquet_dir: str, out_dir: Path) -> dict[str, Any]:
    audit_path = out_dir / "holdout_audit.jsonl"
    prior_evals = []
    if audit_path.exists():
        prior_evals = [json.loads(ln) for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(prior_evals) >= 2:
        raise RuntimeError(
            f"SEALED HOLDOUT LOCKED: Already executed {len(prior_evals)}/2 allowed holdout evaluations! "
            "Refusing further holdout evaluation per anti-overfitting protocol."
        )

    eval_num = len(prior_evals) + 1
    cand = json.loads((out_dir / "final_candidate.json").read_text(encoding="utf-8"))
    cfg = AppConfig.from_yaml(config_path)
    base_inst = cfg.instrument_map()["BTCUSDT"]
    inst = _make_instrument_with_fees(base_inst)
    stress_inst = _make_instrument_with_fees(base_inst, maker_fee="0.00025", taker_fee="0.0006", slippage_bps="4", funding_rate_8h="0.00015")

    base_risk = cfg.resolve_risk_config(None, strategy_id="pa_v2.1", symbol="BTCUSDT")
    risk_cfg = base_risk.model_copy(
        update={k: Decimal(str(v)) if not isinstance(v, (bool, int)) else v for k, v in cand["risk"].items()}
    )
    exec_tf = Timeframe(cand["exec_tf"])
    params = cand["params"]

    pq = ParquetBarStore(parquet_dir)
    all_bars = pq.read_bars("BTCUSDT", Timeframe.M5)
    split_idx = int(len(all_bars) * DEV_RATIO)
    dev_bars = all_bars[:split_idx]
    holdout_bars = all_bars[split_idx:]
    holdout_years = (holdout_bars[-1].ts_close - holdout_bars[0].ts_open) / MS_PER_YEAR
    full_years = (all_bars[-1].ts_close - all_bars[0].ts_open) / MS_PER_YEAR

    print(
        f"\n================ [P4 SEALED HOLDOUT EVALUATION #{eval_num}/2] ================\n"
        f"Holdout span: {datetime.fromtimestamp(holdout_bars[0].ts_open/1000, tz=timezone.utc)} -> "
        f"{datetime.fromtimestamp(holdout_bars[-1].ts_close/1000, tz=timezone.utc)} ({len(holdout_bars)} bars, {holdout_years:.2f}y)",
        flush=True,
    )

    def _run_one(bars: list[Bar], cur_inst: InstrumentSpec, span_yr: float) -> dict[str, Any]:
        runner = BacktestRunner(
            instrument=cur_inst,
            risk_config=risk_cfg,
            fee_model=FeeSlippageModel.from_instrument(cur_inst),
            strategy_id="pa_v2.1",
            exec_tf=exec_tf,
            ctx_tf=None,
            strategy_params=params,
            fast_eval=True,
            check_same_bar_sl=True,
            conservative_same_bar=True,
        )
        rep = runner.run(bars)
        st = _compute_trade_stats(rep.trades, span_yr)
        eq = 10000.0
        peak = 10000.0
        max_dd_pct = 0.0
        pct_rets: list[float] = []
        for t in rep.trades:
            prev = eq
            eq += float(t.net_pnl)
            if prev > 0:
                pct_rets.append(float(t.net_pnl) / prev)
            peak = max(peak, eq)
            if peak > 0:
                max_dd_pct = max(max_dd_pct, (peak - eq) / peak * 100.0)
        return {
            "stats": st,
            "ending_equity": round(float(rep.ending_equity), 2),
            "total_return_pct": round((float(rep.ending_equity) - 10000.0) / 100.0, 2),
            "ann_return_pct": round(((max(1.0, float(rep.ending_equity)) / 10000.0) ** (1.0 / max(0.05, span_yr)) - 1.0) * 100.0, 2),
            "max_eq_dd_pct": round(max_dd_pct, 2),
            "mc95_shuffle_dd_pct": _mc_equity_dd_pct(pct_rets, 2000, 42, False),
            "mc95_bootstrap_dd_pct": _mc_equity_dd_pct(pct_rets, 2000, 42, True),
            "same_bar_ambiguity": rep.same_bar_ambiguity_count,
            "total_funding_cost": round(float(rep.total_funding_cost), 2),
            "reject_reasons": rep.reject_reasons,
            "by_scenario": {k: {"trades": v.trades, "wr": round(float(v.win_rate) * 100, 1), "exp_r": round(float(v.expectancy_r), 3), "net_pnl": round(float(v.net_pnl), 2)} for k, v in rep.by_scenario.items()},
            "by_close_reason": {k: {"trades": v.trades, "wr": round(float(v.win_rate) * 100, 1), "exp_r": round(float(v.expectancy_r), 3)} for k, v in rep.by_close_reason.items()},
        }

    holdout_res = _run_one(holdout_bars, inst, holdout_years)
    holdout_stress = _run_one(holdout_bars, stress_inst, holdout_years)
    full_res = _run_one(all_bars, inst, full_years)

    # Full-period 5-fold WFO check
    full_folds = build_rolling_wfo_folds(all_bars, n_folds=5, is_ratio=0.55, time_decay=1.0)
    full_wfo_folds = []
    for f in full_folds:
        f_yr = (f.oos_bars[-1].ts_close - f.oos_bars[0].ts_open) / MS_PER_YEAR
        fr = _run_one(f.oos_bars, inst, f_yr)
        full_wfo_folds.append(
            {
                "fold": f.fold_index,
                "start": datetime.fromtimestamp(f.oos_bars[0].ts_open / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                "end": datetime.fromtimestamp(f.oos_bars[-1].ts_close / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
                "trades": fr["stats"]["trades"],
                "exp_r": fr["stats"]["exp_r"],
                "sum_r": fr["stats"]["sum_r"],
                "pf": fr["stats"]["pf"],
            }
        )

    dev_oos_exp = cand["dev_summary"]["wfo"]["stats"]["exp_r"]
    dev_oos_freq = cand["dev_summary"]["wfo"]["stats"]["trades_per_year"]
    dev_pos_folds = cand["dev_summary"]["wfo"]["pos_folds"]
    plateau_drop = cand["dev_summary"]["plateau"]["median_drop_pct"]
    dev_stress_exp = cand["dev_summary"]["fee_stress"]["stats"]["exp_r"]
    dev_mc95_eq = cand["dev_summary"]["risk_calibration"]["mc95_worst_dd_pct"]

    ho_st = holdout_res["stats"]
    gates = {
        "dev_freq_ge_100": dev_oos_freq >= 100.0,
        "holdout_freq_ge_100": ho_st["trades_per_year"] >= 100.0,
        "holdout_exp_ge_012": ho_st["exp_r"] >= 0.12,
        "holdout_pf_ge_125": ho_st["pf"] >= 1.25,
        "holdout_net_pos": ho_st["net_pnl"] > 0.0,
        "dev_folds_ge_4": dev_pos_folds >= 4,
        "holdout_vs_dev_ratio_ge_50pct": (ho_st["exp_r"] >= 0.50 * dev_oos_exp) if dev_oos_exp > 0 else False,
        "plateau_drop_le_30pct": plateau_drop <= 30.0,
        "fee_stress_pos": dev_stress_exp > 0.0 and holdout_stress["stats"]["exp_r"] > 0.0,
        "mc95_eq_dd_le_25pct": dev_mc95_eq <= 25.0 and max(holdout_res["mc95_shuffle_dd_pct"], holdout_res["mc95_bootstrap_dd_pct"]) <= 25.0,
    }
    all_gates_pass = all(gates.values())

    report = {
        "eval_number": eval_num,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "exec_tf": exec_tf.value,
        "params": params,
        "risk": cand["risk"],
        "holdout": holdout_res,
        "holdout_fee_stress": {"stats": holdout_stress["stats"]},
        "full_3y": full_res,
        "full_5fold_wfo": full_wfo_folds,
        "acceptance_gates": gates,
        "all_gates_passed": all_gates_pass,
    }
    _append_jsonl(audit_path, {"eval_number": eval_num, "timestamp": report["timestamp"], "all_gates_passed": all_gates_pass, "holdout_stats": ho_st, "gates": gates})
    (out_dir / "holdout_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"\n[HOLDOUT #{eval_num} RESULT] TF={exec_tf.value} Tr={ho_st['trades']} ({ho_st['trades_per_year']}/yr) "
        f"WR={ho_st['win_rate']}% Exp={ho_st['exp_r']:+.4f}R SumR={ho_st['sum_r']:+.2f} PF={ho_st['pf']} "
        f"Ret={holdout_res['total_return_pct']:+.2f}% (Ann {holdout_res['ann_return_pct']:+.1f}%) "
        f"HistDD={holdout_res['max_eq_dd_pct']:.1f}% MC95={holdout_res['mc95_shuffle_dd_pct']:.1f}/{holdout_res['mc95_bootstrap_dd_pct']:.1f}% "
        f"StressExp={holdout_stress['stats']['exp_r']:+.4f}R Amb={holdout_res['same_bar_ambiguity']}",
        flush=True,
    )
    print(
        f"[FULL 3Y RESULT] Tr={full_res['stats']['trades']} ({full_res['stats']['trades_per_year']}/yr) "
        f"WR={full_res['stats']['win_rate']}% Exp={full_res['stats']['exp_r']:+.4f}R PF={full_res['stats']['pf']} "
        f"Eq={full_res['ending_equity']} (Ret {full_res['total_return_pct']:+.1f}%, Ann {full_res['ann_return_pct']:+.1f}%, HistDD {full_res['max_eq_dd_pct']:.1f}%)",
        flush=True,
    )
    print("Full 5-fold WFO:", full_wfo_folds)
    print(f"\nACCEPTANCE GATES (ALL_PASS={all_gates_pass}):")
    for k, v in gates.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-stage anti-overfitting BTC PA_V2.1 optimizer.")
    parser.add_argument(
        "--phase",
        choices=["ablation", "opt", "robust", "risk", "dev", "holdout"],
        required=True,
        help="Execution phase",
    )
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument("--parquet-dir", default="data/parquet", help="Parquet directory")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Output artifact directory")
    parser.add_argument("--tfs", nargs="+", default=["15m", "30m"], help="Target TFs for staged Optuna")
    parser.add_argument("--n-trials", type=int, default=320, help="Trials for B1 (B2=n_trials, B3=n_trials//2)")
    parser.add_argument("--jobs", type=int, default=10, help="Parallel worker processes")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir)
    if args.phase == "ablation":
        run_ablation(args.config, args.parquet_dir, out_dir, args.jobs)
    elif args.phase == "opt":
        run_staged_opt(
            args.config, args.parquet_dir, out_dir, args.tfs,
            n_trials_b1=args.n_trials,
            n_trials_b2=args.n_trials,
            n_trials_b3=max(120, args.n_trials // 2),
            jobs=args.jobs,
        )
    elif args.phase == "robust":
        run_robustness(args.config, args.parquet_dir, out_dir, args.jobs)
    elif args.phase == "risk":
        run_risk_calibration(args.config, args.parquet_dir, out_dir, args.jobs)
    elif args.phase == "dev":
        run_ablation(args.config, args.parquet_dir, out_dir, args.jobs)
        run_staged_opt(
            args.config, args.parquet_dir, out_dir, args.tfs,
            n_trials_b1=args.n_trials,
            n_trials_b2=args.n_trials,
            n_trials_b3=max(120, args.n_trials // 2),
            jobs=args.jobs,
        )
        run_robustness(args.config, args.parquet_dir, out_dir, args.jobs)
        run_risk_calibration(args.config, args.parquet_dir, out_dir, args.jobs)
    elif args.phase == "holdout":
        run_holdout(args.config, args.parquet_dir, out_dir)


if __name__ == "__main__":
    main()
