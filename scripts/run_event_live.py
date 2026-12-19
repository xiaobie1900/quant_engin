"""Live Shadow Dry-Run / Gate Testnet / Gate Mainnet execution loop for ec_v1 Event Contracts.

Supports:
  - `dual_5m_15m` (default champion DUAL_FIX_11_20_c3b): runs 5m + 15m horizons jointly on
    one shared account clock, loading champion parameters from `config/settings.example.yaml`
    (`strategy.strategies.ec_v1.params`) with cross-asset factor enrichment (`F17`~`F20`).
  - Single horizon `5m` or `15m` using the same YAML champion parameters.
  - Physical continuous SQLite persistence: Shadow & Gate Testnet -> `event_demo.db`;
    Gate Mainnet -> `event_mainnet.db` (no session fragmentation).
"""

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys
import time
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.adapters.notifier import build_notifier
from quant_engine.adapters.rich_kline_fetcher import RichKlineFetcher
from quant_engine.config import AppConfig
from quant_engine.dashboard.event_tasks import CHAMPION_5M_FACTORS, CHAMPION_15M_FACTORS
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import EventSettlementTrack
from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
from quant_engine.storage.event_sqlite_store import (
    EventRunRecord,
    EventSignalAuditRecord,
    EventSQLiteStore,
)
from quant_engine.strategy.event_contract.config import EventStrategyConfig
from quant_engine.strategy.event_contract.engine import EventContractEngine
from quant_engine.strategy.event_contract.factors import EventFactorExtractor


def _to_np(rows: list[Any]) -> dict[str, np.ndarray]:
    return {
        "ts_open": np.array([int(r[0]) for r in rows], dtype=np.int64),
        "ts_close": np.array([int(r[6]) for r in rows], dtype=np.int64),
        "open": np.array([float(r[1]) for r in rows], dtype=np.float64),
        "high": np.array([float(r[2]) for r in rows], dtype=np.float64),
        "low": np.array([float(r[3]) for r in rows], dtype=np.float64),
        "close": np.array([float(r[4]) for r in rows], dtype=np.float64),
        "volume": np.array([float(r[5]) for r in rows], dtype=np.float64),
        "quote_volume": np.array([float(r[7]) for r in rows], dtype=np.float64),
        "trade_count": np.array([int(r[8]) for r in rows], dtype=np.int64),
        "taker_buy_base_vol": np.array([float(r[9]) for r in rows], dtype=np.float64),
        "taker_buy_quote_vol": np.array([float(r[10]) for r in rows], dtype=np.float64),
    }


def _load_champion_horizon_configs(
    app_cfg: AppConfig,
    horizon_mode: str,
    params_json: str | None = None,
) -> list[tuple[str, EventStrategyConfig]]:
    """Build 5m / 15m / dual_5m_15m EventStrategyConfig list from YAML ec_v1 champion block."""
    if params_json and Path(params_json).exists():
        raw = json.loads(Path(params_json).read_text(encoding="utf-8"))
        single_cfg = EventStrategyConfig.model_validate(raw)
        return [(f"{single_cfg.window_minutes}m", single_cfg)]

    ec_entry = app_cfg.strategy.strategies.get("ec_v1")
    yaml_params: dict[str, Any] = dict(ec_entry.params) if (ec_entry and ec_entry.params) else {}
    sub_15m: dict[str, Any] = dict(yaml_params.pop("dual_horizon_15m", {}) or {})

    # Keep only valid EventStrategyConfig fields from YAML
    valid_fields = set(EventStrategyConfig.model_fields.keys())
    base_5m = {k: v for k, v in yaml_params.items() if k in valid_fields}
    base_5m.setdefault("window_minutes", 5)
    base_5m.setdefault("enabled_factors", CHAMPION_5M_FACTORS)
    cfg_5m = EventStrategyConfig.model_validate(base_5m)

    merged_15m = {**base_5m, **{k: v for k, v in sub_15m.items() if k in valid_fields}}
    merged_15m["window_minutes"] = 15
    merged_15m["enabled_factors"] = CHAMPION_15M_FACTORS
    cfg_15m = EventStrategyConfig.model_validate(merged_15m)

    if horizon_mode == "5m":
        return [("5m", cfg_5m)]
    if horizon_mode == "15m":
        return [("15m", cfg_15m)]
    return [("5m", cfg_5m), ("15m", cfg_15m)]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Run ec_v1 live Shadow / Gate Testnet / Gate Mainnet Event Contract engine.")
    parser.add_argument("--config", type=str, default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument("--params-json", type=str, default=None, help="Optional override EventStrategyConfig JSON snapshot")
    parser.add_argument(
        "--horizon",
        type=str,
        default=None,
        choices=["dual_5m_15m", "5m", "15m"],
        help="Horizon mode: dual_5m_15m (default champion) | 5m | 15m",
    )
    parser.add_argument("--window-minutes", type=int, default=None, choices=[5, 15], help="Legacy single-horizon flag (5 or 15)")
    parser.add_argument("--equity", type=str, default="1000", help="Shadow / live reference equity in USDT")
    parser.add_argument("--live", action="store_true", default=False, help="Enable Gate API v4 order submission (Testnet or Mainnet)")
    parser.add_argument("--testnet", action="store_true", default=False, help="Force Gate Testnet (api-testnet.gateapi.io)")
    parser.add_argument("--mainnet", action="store_true", default=False, help="Force Gate Mainnet (api.gateio.ws)")
    parser.add_argument("--once", action="store_true", default=False, help="Evaluate the latest completed boundary once and exit")
    args = parser.parse_args()

    app_cfg = AppConfig.from_yaml(args.config) if args.config else AppConfig()
    horizon_mode = args.horizon or (f"{args.window_minutes}m" if args.window_minutes else "dual_5m_15m")
    horizon_list = _load_champion_horizon_configs(app_cfg, horizon_mode, args.params_json)
    primary_cfg = horizon_list[0][1]

    use_testnet_override: bool | None = None
    if args.testnet:
        use_testnet_override = True
    elif args.mainnet:
        use_testnet_override = False
    creds = GateApiCredentials.from_gate_config(app_cfg.gate, use_testnet_override=use_testnet_override)
    dry_run = (not args.live) or not (creds.api_key and creds.api_secret)
    env_mode = EnvMode.DEMO if (dry_run or creds.use_testnet) else EnvMode.MAINNET
    mode_label = "DRY_RUN_SHADOW" if dry_run else ("GATE_TESTNET_V4" if creds.use_testnet else "GATE_MAINNET_V4")
    session_id = f"ec_{env_mode.value.lower()}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"

    event_store = EventSQLiteStore(app_cfg.storage.event_db_path_for(env_mode), env_mode=env_mode)
    event_store.save_run(
        EventRunRecord(
            run_id=session_id,
            env_mode=env_mode,
            name=f"ec_v1 {horizon_mode} {mode_label}",
            horizon_mode=horizon_mode,
            symbols=primary_cfg.symbols,
            settlement_track=primary_cfg.settlement_track.value,
            execution_mode=primary_cfg.execution_mode.value,
            sizing_mode=primary_cfg.sizing_mode.value,
            started_at=int(time.time() * 1000),
            params_json=json.dumps({h: c.model_dump(mode="json") for h, c in horizon_list}, ensure_ascii=False),
        )
    )

    executor = GateEventExecutor(credentials=creds, proxy_config=app_cfg.proxy)
    fetcher = RichKlineFetcher(proxy_config=app_cfg.proxy, concurrency=4)
    extractor = EventFactorExtractor()
    risk_gates = {h: EventRiskGate(c) for h, c in horizon_list}
    notifier = build_notifier(app_cfg.notifier, app_cfg.proxy)
    account = EventRiskAccountState(equity=Decimal(args.equity), peak_equity=Decimal(args.equity))

    print(
        f"[run_event_live] Started ec_v1 | run_id={session_id} | Mode={mode_label} | Endpoint={creds.effective_base_url} "
        f"| Horizon={horizon_mode} | Track={primary_cfg.settlement_track.value} | Policy={primary_cfg.execution_mode.value}",
        flush=True,
    )
    for h_tag, h_cfg in horizon_list:
        print(
            f"  [PARAM {h_tag}] sizing={h_cfg.sizing_mode.value} | stake={h_cfg.base_stake_pct} | min_prob={h_cfg.min_prob_win} "
            f"| max_conc={h_cfg.max_concurrent_correlated} | factors={len(h_cfg.enabled_factors)} "
            f"| weights=({h_cfg.weight_logistic},{h_cfg.weight_gated},{h_cfg.weight_gbdt}) | l2={h_cfg.l2_reg} "
            f"| daily_stop=-{h_cfg.daily_loss_limit_pct} | dd_halve={h_cfg.drawdown_halve_threshold_pct}",
            flush=True,
        )

    # Base scheduler tick: 5m when dual or 5m-only, 15m when 15m-only
    base_step_min = 5 if any(h == "5m" for h, _ in horizon_list) else 15
    base_ms = base_step_min * 60_000
    last_processed_boundary = 0
    all_symbols = tuple(dict.fromkeys(s for _, c in horizon_list for s in c.symbols))

    try:
        while True:
            now_ms = int(time.time() * 1000)
            cur_boundary = (now_ms // base_ms) * base_ms
            if cur_boundary <= last_processed_boundary and not args.once:
                sleep_sec = max(1.0, (cur_boundary + base_ms - now_ms) / 1000.0 + 1.5)
                time.sleep(min(sleep_sec, 15.0))
                continue

            last_processed_boundary = cur_boundary
            ts_label = datetime.fromtimestamp(cur_boundary / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            due_horizons = [
                (h_tag, h_cfg)
                for h_tag, h_cfg in horizon_list
                if args.once or ((cur_boundary // 60_000) % h_cfg.window_minutes == 0)
            ]
            print(
                f"\n[run_event_live] Evaluating {[h for h, _ in due_horizons]} at {ts_label}...",
                flush=True,
            )

            # Fetch 1m spot+perp once for all symbols (covers max lookback needed across active horizons)
            max_lookback_min = max(
                max(h_cfg.train_lookback_windows + 200, 1200) * h_cfg.window_minutes
                for _, h_cfg in due_horizons
            )
            # Cap live HTTP pull to 10 days (14,400 1m bars) for fast boundary evaluation when no local cache merge
            lookback_ms = min(max_lookback_min * 60_000, 10 * 86_400_000)
            start_ms = cur_boundary - lookback_ms
            end_ms = cur_boundary - 60_000

            raw_cache: dict[str, tuple[dict[str, np.ndarray], dict[str, np.ndarray]]] = {}
            for sym in all_symbols:
                try:
                    spot_rows = fetcher.fetch_1m_range(sym, "spot", start_ms, end_ms)
                    perp_rows = fetcher.fetch_1m_range(sym, "perp", start_ms, end_ms)
                    if len(spot_rows) >= 500 and len(perp_rows) >= 500:
                        raw_cache[sym] = (_to_np(spot_rows), _to_np(perp_rows))
                except Exception as exc:
                    print(f"  [ERR] Fetch 1m {sym}: {exc}", flush=True)

            for h_tag, h_cfg in due_horizons:
                w_ms = h_cfg.window_minutes * 60_000
                risk_gate = risk_gates[h_tag]
                risk_gate.on_new_window(account, cur_boundary)

                datasets = {}
                for sym in h_cfg.symbols:
                    if sym not in raw_cache:
                        continue
                    spot_np, perp_np = raw_cache[sym]
                    ds = extractor.build_dataset(
                        sym,
                        spot_np,
                        perp_np,
                        window_minutes=h_cfg.window_minutes,
                        knn_lookback_windows=h_cfg.knn_lookback_windows,
                        knn_k=h_cfg.knn_k,
                    )
                    if len(ds.window_start_indices) >= 120:
                        datasets[sym] = ds
                if not datasets:
                    print(f"  [{h_tag}] No sufficient 1m datasets ready, skipping.", flush=True)
                    continue
                # Enrich cross-asset factors (F18/F19/F20 BTC lead & market consensus)
                extractor.enrich_cross_asset_factors(datasets)

                for sym, ds in datasets.items():
                    try:
                        eng = EventContractEngine(symbol=sym, params=h_cfg.model_dump())
                        eng.fit_from_dataset(ds, end_window_idx=len(ds.window_start_indices))

                        last_idx = len(ds.spot_close) - 1
                        fair_up = Decimal("0.50")
                        if h_cfg.settlement_track is EventSettlementTrack.TWAP_60S:
                            p_bsm = extractor.bsm_fair_prob_up(
                                float(ds.spot_close[last_idx]),
                                float(ds.spot_ohlc4[last_idx]),
                                float(ds.sigma_1m[last_idx]),
                                float(h_cfg.window_minutes),
                            )
                            fair_up = Decimal(f"{p_bsm:.4f}")

                        quote = executor.build_shadow_quote_from_spot(
                            window_start_ts=cur_boundary,
                            window_end_ts=cur_boundary + w_ms,
                            ts_event=cur_boundary,
                            fair_prob_up=fair_up,
                            half_spread_taker=h_cfg.taker_half_spread,
                        )
                        pred = eng._ensemble.predict_one(ds.bar_factors[last_idx])  # type: ignore[union-attr]
                        plan = eng.policy.evaluate_entry(
                            symbol=sym,
                            minute_in_window=0,
                            quote=quote,
                            prob_up=pred.prob_up,
                            agreement=pred.agreement,
                            config=h_cfg,
                            fee_model=eng.fee_model,
                        )
                        print(
                            f"  [{h_tag}] {sym:<8} | P_up={pred.prob_up:.3f} | Agg={pred.agreement:.2f} | "
                            f"Signal={plan.outcome.value if plan else 'PASS'}",
                            flush=True,
                        )
                        if plan is not None:
                            approval = risk_gate.evaluate(plan, account)
                            event_store.save_signal(
                                session_id,
                                EventSignalAuditRecord(
                                    signal_id=plan.signal_id,
                                    symbol=sym,
                                    horizon_tag=h_tag,
                                    window_start_ts=plan.window_start_ts,
                                    ts_event=plan.ts_event,
                                    outcome=plan.outcome.value,
                                    model_prob_win=plan.model_prob_win,
                                    market_implied_prob=plan.market_implied_prob,
                                    net_ev_per_share=plan.net_ev_per_share,
                                    decision="APPROVED" if approval.approved else "REJECTED",
                                    reject_reason=approval.reject_reason,
                                    top_factors=plan.top_factors,
                                    rationale_summary=plan.rationale_summary,
                                    session_id=session_id,
                                ),
                            )
                            if approval.approved:
                                res = executor.place_event_order(plan, approval.shares, dry_run=dry_run)
                                msg = (
                                    f"{sym} {h_tag} {plan.outcome.value} "
                                    f"@ {plan.limit_price} x {approval.shares}张 ({approval.stake_usdt}U) | {plan.rationale_summary}"
                                )
                                notifier.send(f"ec_v1 {mode_label}", msg)
                                print(f"    -> Order result: {res.get('status')}", flush=True)
                    except Exception as exc:
                        print(f"  [ERR] [{h_tag}] {sym}: {exc}", flush=True)

            if args.once:
                break
    finally:
        event_store.close()


if __name__ == "__main__":
    main()
