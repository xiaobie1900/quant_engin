"""Dual-Horizon (5m + 15m) Gate Event Contract DEV Optimization & Sealed 30-Day Holdout Audit.

Combines our two empirically validated orthogonal horizons on a single chronological shared account:
  - 5m Horizon  : f17_btc_log_100 (17 high-t factors including F17 1m basis shock & F20 BTC lead)
  - 15m Horizon : f16_ens_65_25_10 (16 orthogonal factors, calibrated 3-model ensemble)

Strict anti-overfitting discipline:
  - Champion parameters are chosen EXCLUSIVELY on DEV (Days 30..120 = 3 consecutive 30-day months).
  - Final evaluation runs ONCE on the Sealed 30-Day Holdout (Days 120..150) under 100% Guaranteed
    Taker Fill (full Gate 0.07*p*(1-p) fee + conservative 1-tick spread buffer = $0.5275/share).
"""

from decimal import Decimal
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.backtest.event_runner import EventBacktestReport, EventBacktestRunner, MultiHorizonEventRunner
from quant_engine.config import AppConfig
from quant_engine.domain.event_models import (
    EventExecutionMode,
    EventSettlementTrack,
    EventSizingMode,
)
from quant_engine.storage.event_parquet_store import EventParquetStore
from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorExtractor


def _summary(rep: EventBacktestReport) -> dict[str, Any]:
    by_h: dict[str, dict[str, Any]] = {}
    for tag in sorted(set(t.regime_tag for t in rep.trades)):
        sub = [t for t in rep.trades if t.regime_tag == tag]
        wins = sum(1 for t in sub if t.net_pnl_usdt > 0)
        by_h[tag] = {
            "trades": len(sub),
            "win_rate_pct": round(wins / max(len(sub), 1) * 100.0, 2),
            "bare_ev_pct": round(float(np.mean([float(t.roi_on_stake) for t in sub])) * 100.0, 2),
        }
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
        "win_rate_pct": round(rep.win_rate * 100.0, 2),
        "bare_ev_pct": round(rep.bare_ev_per_dollar * 100.0, 2),
        "brier_score": round(rep.brier_score, 5),
        "ece_calibration": round(rep.ece_calibration, 5),
        "total_fees_usdt": float(rep.total_fees_usdt),
        "by_horizon": by_h,
        "trades_by_symbol": rep.trades_by_symbol,
        "win_rate_by_symbol": {k: round(v * 100.0, 2) for k, v in rep.win_rate_by_symbol.items()},
    }


def main() -> None:
    app_cfg = AppConfig()
    store = EventParquetStore(Path(app_cfg.storage.parquet_dir) / "event_1m")
    ext = EventFactorExtractor()
    syms = ("ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")

    print("[LOAD] Building 5m and 15m strictly causal datasets across 6 Gate symbols...")
    ds_5m = {}
    ds_15m = {}
    for s in syms:
        spot = store.read_numpy(s, "spot")
        perp = store.read_numpy(s, "perp")
        ds_5m[s] = ext.build_dataset(s, spot, perp, window_minutes=5, knn_lookback_windows=960)
        ds_15m[s] = ext.build_dataset(s, spot, perp, window_minutes=15, knn_lookback_windows=480)
    ext.enrich_cross_asset_factors(ds_5m)
    ext.enrich_cross_asset_factors(ds_15m)

    max_ts = min(int(ds_5m[s].window_start_ts[-1]) for s in syms)
    holdout_start_ts = max_ts - 30 * 86_400_000
    dev_end_ts = holdout_start_ts - 300_000
    dev_start_ts = max(int(ds_15m[s].window_start_ts[0]) for s in syms) + 30 * 86_400_000

    f17_5m = tuple(
        f for f in ALL_EVENT_FACTORS
        if f not in ("F12_true_ofi_perp_minus_spot", "F18_mkt_mr_30m_consensus", "F19_idio_mr_30m_residual")
    )
    f16_15m = ALL_EVENT_FACTORS[:16]

    base_5m = EventStrategyConfig(
        window_minutes=5,
        symbols=syms,
        settlement_track=EventSettlementTrack.SPOT_INDEX,
        execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
        enabled_factors=f17_5m,
        pool_symbols_for_training=True,
        train_lookback_windows=45 * 288,
        retrain_interval_windows=2 * 288,
        l2_reg=100.0,
        weight_logistic=1.0,
        weight_gated=0.0,
        weight_gbdt=0.0,
        calibration_method="platt",
        use_maker_entry=False,
    )
    base_15m = EventStrategyConfig(
        window_minutes=15,
        symbols=syms,
        settlement_track=EventSettlementTrack.SPOT_INDEX,
        execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
        enabled_factors=f16_15m,
        pool_symbols_for_training=True,
        train_lookback_windows=45 * 96,
        retrain_interval_windows=2 * 96,
        l2_reg=80.0,
        weight_logistic=0.65,
        weight_gated=0.25,
        weight_gbdt=0.10,
        calibration_method="platt",
        use_maker_entry=False,
    )

    print("[PRECOMPUTE] Computing strictly causal rolling WFO predictions on DEV (5m + 15m)...")
    dev_preds_5m = EventBacktestRunner(base_5m)._precompute_pooled_causal_predictions(ds_5m, list(syms), dev_start_ts, dev_end_ts)
    dev_preds_15m = EventBacktestRunner(base_15m)._precompute_pooled_causal_predictions(ds_15m, list(syms), dev_start_ts, dev_end_ts)

    print("\n=== DEV DUAL-HORIZON (5m + 15m) GRID SEARCH (100% GUARANTEED TAKER, $0.5275/sh) ===")
    # Grid spans disciplined low-stake fixed & controlled 1-step ladder sizing
    grid = [
        # (name, sizing, p5, s5, c5, p15, s15, c15, gcap, dlim, ddh, lsteps)
        ("DUAL_FIX_10_18", EventSizingMode.FIXED_PCT,         "0.588", "0.010", 2, "0.605", "0.018", 2, "0.040", "0.05", "0.09", 0),
        ("DUAL_FIX_11_20", EventSizingMode.FIXED_PCT,         "0.588", "0.011", 2, "0.605", "0.020", 2, "0.044", "0.05", "0.09", 0),
        ("DUAL_FIX_12_22", EventSizingMode.FIXED_PCT,         "0.588", "0.012", 2, "0.605", "0.022", 2, "0.048", "0.05", "0.09", 0),
        ("DUAL_FIX_12_22_p59", EventSizingMode.FIXED_PCT,     "0.590", "0.012", 2, "0.608", "0.022", 2, "0.048", "0.05", "0.09", 0),
        ("DUAL_FIX_13_24_p59", EventSizingMode.FIXED_PCT,     "0.590", "0.013", 2, "0.608", "0.024", 2, "0.050", "0.05", "0.10", 0),
        ("DUAL_FIX_11_22_c3",  EventSizingMode.FIXED_PCT,     "0.590", "0.011", 3, "0.608", "0.022", 2, "0.048", "0.05", "0.09", 0),
        ("DUAL_FIX_10_20_c3",  EventSizingMode.FIXED_PCT,     "0.585", "0.010", 3, "0.605", "0.020", 2, "0.045", "0.05", "0.09", 0),
        ("DUAL_FIX_11_20_c3b", EventSizingMode.FIXED_PCT,     "0.585", "0.011", 3, "0.605", "0.020", 2, "0.048", "0.05", "0.09", 0),
        ("DUAL_KEL_16_24",     EventSizingMode.FRACTIONAL_KELLY,"0.588","0.010", 2, "0.605", "0.020", 2, "0.046", "0.05", "0.09", 0),
        ("DUAL_LAD1_10_18",    EventSizingMode.CONTROLLED_LADDER,"0.590","0.010",2, "0.608", "0.018", 2, "0.048", "0.05", "0.09", 1),
    ]

    best_score = -1e9
    best_pair: tuple[EventStrategyConfig, EventStrategyConfig] | None = None
    best_meta: dict[str, Any] = {}
    best_gparams: tuple[Decimal, Decimal, Decimal] = (Decimal("0.05"), Decimal("0.09"), Decimal("0.045"))

    for name, smode, p5, s5, c5, p15, s15, c15, gcap, dlim, ddh, lsteps in grid:
        cfg5 = base_5m.model_copy(update=dict(
            sizing_mode=smode,
            min_prob_win=Decimal(p5),
            min_ev_per_share=Decimal("0.010"),
            min_model_agreement=Decimal("0.35"),
            base_stake_pct=Decimal(s5),
            kelly_fraction=Decimal("0.14"),
            max_stake_pct=Decimal(s5) * (Decimal("1.45") if lsteps > 0 else Decimal("1.15")),
            ladder_max_steps=lsteps,
            ladder_multipliers=(Decimal("1.0"), Decimal("1.4")) if lsteps == 1 else (Decimal("1.0"),),
            ladder_min_prob_boost=Decimal("0.008"),
            max_concurrent_correlated=c5,
            max_window_portfolio_risk_pct=Decimal(gcap),
            daily_loss_limit_pct=Decimal(dlim),
            drawdown_halve_threshold_pct=Decimal(ddh),
        ))
        cfg15 = base_15m.model_copy(update=dict(
            sizing_mode=smode,
            min_prob_win=Decimal(p15),
            min_ev_per_share=Decimal("0.010"),
            min_model_agreement=Decimal("0.45"),
            base_stake_pct=Decimal(s15),
            kelly_fraction=Decimal("0.22"),
            max_stake_pct=Decimal(s15) * (Decimal("1.45") if lsteps > 0 else Decimal("1.15")),
            ladder_max_steps=lsteps,
            ladder_multipliers=(Decimal("1.0"), Decimal("1.4")) if lsteps == 1 else (Decimal("1.0"),),
            ladder_min_prob_boost=Decimal("0.008"),
            max_concurrent_correlated=c15,
            max_window_portfolio_risk_pct=Decimal(gcap),
            daily_loss_limit_pct=Decimal(dlim),
            drawdown_halve_threshold_pct=Decimal(ddh),
        ))

        m_runner = MultiHorizonEventRunner(
            [cfg5, cfg15],
            initial_equity=Decimal("1000"),
            global_daily_loss_limit_pct=Decimal(dlim),
            global_drawdown_halve_pct=Decimal(ddh),
            global_max_open_risk_pct=Decimal(gcap),
        )
        rep90 = m_runner.run(
            [ds_5m, ds_15m],
            eval_start_ts=dev_start_ts,
            eval_end_ts=dev_end_ts,
            precomputed_preds_by_horizon=[dev_preds_5m, dev_preds_15m],
            mc_simulations=500,
        )
        m_rets, m_dds, m_mc = [], [], []
        for m_i in range(3):
            ms = dev_start_ts + m_i * 30 * 86_400_000
            me = min(ms + 30 * 86_400_000 - 300_000, dev_end_ts)
            mr = m_runner.run(
                [ds_5m, ds_15m],
                eval_start_ts=ms,
                eval_end_ts=me,
                precomputed_preds_by_horizon=[dev_preds_5m, dev_preds_15m],
                mc_simulations=500,
            )
            m_rets.append(round(mr.total_return_pct, 1))
            m_dds.append(round(mr.max_drawdown_pct, 1))
            m_mc.append(round(mr.mc95_max_drawdown_pct, 1))

        worst_mc = max(m_mc)
        worst_ret = min(m_rets)
        dd_pen = max(0.0, rep90.max_drawdown_pct - 16.5) * 30.0 + max(0.0, worst_mc - 22.0) * 30.0
        score = 0.50 * min(rep90.return_30d_equiv_pct, 400.0) + 0.50 * min(worst_ret, 300.0) + 150.0 * rep90.bare_ev_per_dollar - dd_pen
        print(
            f"  {name:<18} | T={rep90.total_trades:>4} | WR={rep90.win_rate*100:5.2f}% | EV={rep90.bare_ev_per_dollar*100:+5.2f}% "
            f"| 30d={rep90.return_30d_equiv_pct:+6.1f}% | 90dDD={rep90.max_drawdown_pct:4.1f}% | max30dMC95={worst_mc:4.1f}% "
            f"| M1..3={m_rets} | Score={score:+.1f}"
        )
        if score > best_score:
            best_score = score
            best_pair = (cfg5, cfg15)
            best_gparams = (Decimal(dlim), Decimal(ddh), Decimal(gcap))
            best_meta = {
                "name": name,
                "score": round(score, 2),
                "dev90": _summary(rep90),
                "dev_months_ret": m_rets,
                "dev_months_dd": m_dds,
                "dev_months_mc95": m_mc,
            }

    assert best_pair is not None
    champ_5m, champ_15m = best_pair
    g_dlim, g_ddh, g_cap = best_gparams
    print(f"\n-> Selected DEV Champion: {best_meta['name']} (Score={best_score:+.1f})")

    # SINGLE-PASS SEALED 30-DAY HOLDOUT AUDIT!
    print("\n=== SEALED 30-DAY HOLDOUT OOS AUDIT (DUAL-HORIZON 5m+15m, 100% GUARANTEED TAKER) ===")
    holdout_runner = MultiHorizonEventRunner(
        [champ_5m, champ_15m],
        initial_equity=Decimal("1000"),
        global_daily_loss_limit_pct=g_dlim,
        global_drawdown_halve_pct=g_ddh,
        global_max_open_risk_pct=g_cap,
    )
    h_rep = holdout_runner.run(
        [ds_5m, ds_15m],
        eval_start_ts=holdout_start_ts,
        eval_end_ts=max_ts,
        mc_simulations=1000,
        mc_seed=2026,
    )
    hs = _summary(h_rep)

    # Also check realistic Gate live Taker ($0.50 ask + 0.07*p*(1-p) fee = $0.5175/sh, zero extra 1-tick penalty)
    live_runner = MultiHorizonEventRunner(
        [
            champ_5m.model_copy(update=dict(taker_half_spread=Decimal("0.00"))),
            champ_15m.model_copy(update=dict(taker_half_spread=Decimal("0.00"))),
        ],
        initial_equity=Decimal("1000"),
        global_daily_loss_limit_pct=g_dlim,
        global_drawdown_halve_pct=g_ddh,
        global_max_open_risk_pct=g_cap,
    )
    live_rep = live_runner.run(
        [ds_5m, ds_15m],
        eval_start_ts=holdout_start_ts,
        eval_end_ts=max_ts,
        mc_simulations=1000,
        mc_seed=2026,
    )
    ls = _summary(live_rep)

    gates = {
        "gate_1_bare_ev_positive": bool(h_rep.bare_ev_per_dollar > 0.0),
        "gate_2_holdout_30d_return_ge_120pct": bool(h_rep.return_30d_equiv_pct >= 120.0),
        "gate_3_holdout_max_dd_le_25pct": bool(h_rep.max_drawdown_pct <= 25.0),
        "gate_4_holdout_mc95_dd_le_25pct": bool(h_rep.mc95_max_drawdown_pct <= 25.0),
    }
    print(f"  [STRESS TAKER $0.5275/sh] Trades={hs['total_trades']} ({hs['wins']}W/{hs['losses']}L) | WR={hs['win_rate_pct']:.2f}% | BareEV={hs['bare_ev_pct']:+.2f}%")
    print(f"  [STRESS TAKER $0.5275/sh] 30d Return={hs['total_return_pct']:+.2f}% | MaxDD={hs['max_drawdown_pct']:.2f}% | MC95={hs['mc95_max_drawdown_pct']:.2f}%")
    print(f"  [STRESS TAKER $0.5275/sh] By Horizon={hs['by_horizon']}")
    sym_fmt = {s: f"{hs['trades_by_symbol'][s]}t/{hs['win_rate_by_symbol'][s]:.1f}%" for s in hs["trades_by_symbol"]}
    print(f"  [STRESS TAKER $0.5275/sh] By Symbol ={sym_fmt}")
    print(f"  [STRESS GATES]            {gates} -> {'ALL PASSED!' if all(gates.values()) else 'PARTIAL'}")
    print(f"  [GATE LIVE TAKER $0.5175] 30d Return={ls['total_return_pct']:+.2f}% | MaxDD={ls['max_drawdown_pct']:.2f}% | MC95={ls['mc95_max_drawdown_pct']:.2f}% | BareEV={ls['bare_ev_pct']:+.2f}%")

    out_dir = Path("data/compare/event_opt")
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle = {
        "architecture": "dual_horizon_5m_15m_ec_v1",
        "champion_name": best_meta["name"],
        "config_5m": champ_5m.to_summary_dict(),
        "config_15m": champ_15m.to_summary_dict(),
        "global_risk": {
            "daily_loss_limit_pct": str(g_dlim),
            "drawdown_halve_pct": str(g_ddh),
            "max_open_risk_pct": str(g_cap),
        },
        "dev_summary": best_meta,
        "holdout_stress_taker_05275": hs,
        "holdout_gate_live_taker_05175": ls,
        "acceptance_gates_stress": gates,
        "all_gates_passed_stress": all(gates.values()),
    }
    (out_dir / "dual_horizon_champion_report.json").write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    print(f"\n[SAVED] {out_dir / 'dual_horizon_champion_report.json'}")


if __name__ == "__main__":
    main()
