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
from datetime import datetime, timedelta, timezone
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

from quant_engine.adapters.connectivity import format_preflight_failure_text, run_preflight_check
from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.adapters.notifier import build_notifier
from quant_engine.adapters.rich_kline_fetcher import BinanceIpBannedError, RichKlineFetcher
from quant_engine.config import AppConfig
from quant_engine.dashboard.event_tasks import CHAMPION_5M_FACTORS, CHAMPION_15M_FACTORS
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import (
    CENT,
    EventCloseReason,
    EventOutcome,
    EventSettlementTrack,
    EventTradeRecord,
    ONE,
    ZERO,
)
from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
from quant_engine.storage.event_parquet_store import RollingEvent1mCache, rows_to_1m_numpy
from quant_engine.storage.event_sqlite_store import (
    EventRunRecord,
    EventSignalAuditRecord,
    EventSQLiteStore,
)
from quant_engine.storage.file_logger import install_process_file_logger
from quant_engine.strategy.event_contract.config import EventStrategyConfig
from quant_engine.strategy.event_contract.engine import EventContractEngine
from quant_engine.strategy.event_contract.factors import EventFactorExtractor


def _to_np(rows: list[Any]) -> dict[str, np.ndarray]:
    return rows_to_1m_numpy(rows)


def _lookup_spot_price_at(spot_np: dict[str, np.ndarray], target_ts_ms: int, track: EventSettlementTrack) -> float | None:
    """Resolve exact 1m spot settlement/start price for a window boundary timestamp (UTC ms)."""
    ts_close = spot_np.get("ts_close")
    if ts_close is None or len(ts_close) == 0:
        return None
    # Match the last 1m bar whose close <= target_ts_ms (within 2 minutes tolerance)
    idxs = np.nonzero(ts_close <= target_ts_ms)[0]
    if len(idxs) == 0:
        return None
    idx = int(idxs[-1])
    if target_ts_ms - int(ts_close[idx]) > 180_000:
        return None
    if track is EventSettlementTrack.TWAP_60S:
        return float(
            (spot_np["open"][idx] + spot_np["high"][idx] + spot_np["low"][idx] + spot_np["close"][idx]) * 0.25
        )
    return float(spot_np["close"][idx])


def settle_shadow_position(
    pos: dict[str, Any],
    *,
    end_spot_price: float,
    account: EventRiskAccountState,
    risk_gate: EventRiskGate,
) -> EventTradeRecord:
    """Settle a due Shadow Dry-Run position using exact Gate binary payout rules and update account."""
    plan = pos["plan"]
    shares: Decimal = pos["shares"]
    entry_price: Decimal = pos["entry_price"]
    stake_usdt: Decimal = pos["stake_usdt"]
    entry_fee: Decimal = pos["entry_fee_usdt"]
    start_spot: float = pos["start_spot_price"]
    ladder_step: int = pos["ladder_step"]
    h_tag: str = pos["horizon_tag"]

    if plan.settlement_track is EventSettlementTrack.SPOT_INDEX and end_spot_price == start_spot:
        exit_price = Decimal("0.50")
        close_reason = EventCloseReason.EXPIRY_TIE_HALF
    else:
        settled_up = (
            (end_spot_price >= start_spot)
            if plan.settlement_track is EventSettlementTrack.TWAP_60S
            else (end_spot_price > start_spot)
        )
        won = (plan.outcome is EventOutcome.UP and settled_up) or (
            plan.outcome is EventOutcome.DOWN and not settled_up
        )
        exit_price = ONE if won else ZERO
        close_reason = EventCloseReason.EXPIRY_WIN if won else EventCloseReason.EXPIRY_LOSS

    gross_pnl = ((exit_price - entry_price) * shares).quantize(CENT)
    net_pnl = (gross_pnl - entry_fee).quantize(CENT)
    roi = (net_pnl / stake_usdt) if stake_usdt > ZERO else ZERO
    risk_gate.on_trade_settled(account, net_pnl, ladder_step)

    return EventTradeRecord(
        trade_id=plan.signal_id,
        symbol=plan.symbol,
        window_start_ts=plan.window_start_ts,
        window_end_ts=plan.window_end_ts,
        entry_ts=plan.ts_event,
        exit_ts=plan.window_end_ts,
        minute_in_window=plan.minute_in_window,
        outcome=plan.outcome,
        execution_mode=plan.execution_mode,
        settlement_track=plan.settlement_track,
        is_maker_entry=plan.is_maker_entry,
        entry_price=entry_price,
        exit_price=exit_price,
        shares=shares,
        stake_usdt=stake_usdt,
        entry_fee_usdt=entry_fee,
        exit_fee_usdt=ZERO,
        gross_pnl_usdt=gross_pnl,
        net_pnl_usdt=net_pnl,
        roi_on_stake=roi,
        model_prob_win=plan.model_prob_win,
        net_ev_predicted=plan.net_ev_per_share,
        ladder_step=ladder_step,
        close_reason=close_reason,
        equity_after=account.equity,
        regime_tag=h_tag,
        metadata={
            "shadow_settled": True,
            "start_spot_price": round(start_spot, 6),
            "end_spot_price": round(end_spot_price, 6),
        },
    )


def _restore_continuous_account(
    event_store: EventSQLiteStore,
    fallback_equity: Decimal,
) -> EventRiskAccountState:
    """Restore latest continuous equity & peak watermark from event_demo.db / event_mainnet.db."""
    past = event_store.list_trades()
    if not past:
        return EventRiskAccountState(equity=fallback_equity, peak_equity=fallback_equity)
    latest_eq = past[-1].equity_after
    peak_eq = max([fallback_equity] + [t.equity_after for t in past])
    return EventRiskAccountState(equity=latest_eq, peak_equity=peak_eq)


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
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        default=False,
        help="Skip startup network & market-data connectivity preflight check",
    )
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
    if not args.skip_preflight:
        preflight_target = (
            "ec_shadow" if dry_run else ("ec_testnet" if creds.use_testnet else "ec_mainnet")
        )
        ok, report, blockers = run_preflight_check(app_cfg, preflight_target)  # type: ignore[arg-type]
        if not ok:
            print(format_preflight_failure_text(preflight_target, report, blockers), flush=True)
            sys.exit(2)
        print(
            f"[PREFLIGHT] 网络与行情体检通过 ({preflight_target}"
            + (f" | 出口IP={report.exit_ip}" if report.exit_ip else "")
            + ")",
            flush=True,
        )
    session_id = f"ec_{env_mode.value.lower()}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    log_handle = install_process_file_logger(
        "event_contract",
        env_mode,
        log_dir=app_cfg.storage.log_dir,
        max_bytes=app_cfg.storage.log_max_bytes,
        backup_count=app_cfg.storage.log_backup_count,
    )
    print(
        f"[LOG] 事件合约本地轮转日志: {log_handle.log_path} "
        f"(单文件上限 {app_cfg.storage.log_max_bytes / (1024 * 1024):.1f}MB, 最多保留 {app_cfg.storage.log_backup_count} 个备份)",
        flush=True,
    )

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
    fetcher = RichKlineFetcher(proxy_config=app_cfg.proxy, concurrency=2)
    rolling_cache = RollingEvent1mCache(Path(app_cfg.storage.parquet_dir) / "event_1m")
    extractor = EventFactorExtractor()
    risk_gates = {h: EventRiskGate(c) for h, c in horizon_list}
    notifier = build_notifier(app_cfg.notifier, app_cfg.proxy)
    account = _restore_continuous_account(event_store, Decimal(args.equity))
    open_shadow_positions: list[dict[str, Any]] = []

    print(
        f"[run_event_live] Started ec_v1 | run_id={session_id} | Mode={mode_label} | Endpoint={creds.effective_base_url} "
        f"| Horizon={horizon_mode} | Track={primary_cfg.settlement_track.value} | Policy={primary_cfg.execution_mode.value} "
        f"| Equity={account.equity:.2f}U (Peak={account.peak_equity:.2f}U)",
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
            cst_tz = timezone(timedelta(hours=8))
            dt_utc = datetime.fromtimestamp(cur_boundary / 1000.0, tz=timezone.utc)
            ts_label = f"{dt_utc.astimezone(cst_tz).strftime('%Y-%m-%d %H:%M CST')} ({dt_utc.strftime('%H:%M UTC')})"
            due_horizons = [
                (h_tag, h_cfg)
                for h_tag, h_cfg in horizon_list
                if args.once or ((cur_boundary // 60_000) % h_cfg.window_minutes == 0)
            ]
            print(
                f"\n[run_event_live] Evaluating {[h for h, _ in due_horizons]} at {ts_label}...",
                flush=True,
            )

            # Incremental 1m spot+perp update: seeds from local parquet & fetches only missing delta bars.
            # Reduces 5m round volume from ~150 HTTP calls (10d full pull) down to ~12 tiny calls (~5 bars each).
            max_lookback_min = max(
                max(h_cfg.train_lookback_windows + 200, 1200) * h_cfg.window_minutes
                for _, h_cfg in due_horizons
            )
            lookback_ms = min(max_lookback_min * 60_000, 10 * 86_400_000)
            start_ms = cur_boundary - lookback_ms
            end_ms = cur_boundary - 60_000

            t_fetch = time.perf_counter()
            total_calls = 0
            total_fetched = 0
            total_cached = 0
            banned_abort = False
            raw_cache: dict[str, tuple[dict[str, np.ndarray], dict[str, np.ndarray]]] = {}
            for sym in all_symbols:
                if banned_abort:
                    # Keep any already-cached history for settlement without hitting the banned IP again
                    s_mem = rolling_cache.get_cached(sym, "spot")
                    p_mem = rolling_cache.get_cached(sym, "perp")
                    if s_mem and p_mem and len(s_mem.get("ts_open", ())) >= 500 and len(p_mem.get("ts_open", ())) >= 500:
                        raw_cache[sym] = (s_mem, p_mem)
                    continue
                try:
                    spot_np, st_s = rolling_cache.refresh_series(sym, "spot", start_ms, end_ms, fetcher.fetch_1m_range)
                    perp_np, st_p = rolling_cache.refresh_series(sym, "perp", start_ms, end_ms, fetcher.fetch_1m_range)
                    total_calls += st_s["http_calls"] + st_p["http_calls"]
                    total_fetched += st_s["fetched_bars"] + st_p["fetched_bars"]
                    total_cached += st_s["cached_bars"] + st_p["cached_bars"]
                    if spot_np and perp_np and len(spot_np["ts_open"]) >= 500 and len(perp_np["ts_open"]) >= 500:
                        raw_cache[sym] = (spot_np, perp_np)
                    if st_s["http_calls"] or st_p["http_calls"]:
                        time.sleep(0.05)
                except BinanceIpBannedError as exc:
                    print(f"  [BAN] {sym} 命中币安 HTTP 418 封禁，立即中止本轮剩余 HTTP 拉取: {exc}", flush=True)
                    banned_abort = True
                    s_mem = rolling_cache.get_cached(sym, "spot")
                    p_mem = rolling_cache.get_cached(sym, "perp")
                    if s_mem and p_mem and len(s_mem.get("ts_open", ())) >= 500 and len(p_mem.get("ts_open", ())) >= 500:
                        raw_cache[sym] = (s_mem, p_mem)
                except Exception as exc:
                    print(f"  [ERR] Fetch 1m {sym}: {exc}", flush=True)
                    s_mem = rolling_cache.get_cached(sym, "spot")
                    p_mem = rolling_cache.get_cached(sym, "perp")
                    if s_mem and p_mem and len(s_mem.get("ts_open", ())) >= 500 and len(p_mem.get("ts_open", ())) >= 500:
                        raw_cache[sym] = (s_mem, p_mem)
            print(
                f"  [CACHE] 1m 增量更新完成: 范围调用 {total_calls} 次 (新增 {total_fetched} 根) | "
                f"命中缓存 {total_cached:,} 根 | 耗时 {time.perf_counter() - t_fetch:.2f}s",
                flush=True,
            )

            # Phase 1: Settle all due Shadow Dry-Run positions BEFORE opening new trades (zero leakage)
            if dry_run and open_shadow_positions:
                still_open: list[dict[str, Any]] = []
                for pos in open_shadow_positions:
                    if pos["window_end_ts"] > cur_boundary:
                        still_open.append(pos)
                        continue
                    sym_p = pos["plan"].symbol
                    spot_pair = raw_cache.get(sym_p)
                    end_px = (
                        _lookup_spot_price_at(spot_pair[0], pos["window_end_ts"], pos["plan"].settlement_track)
                        if spot_pair
                        else None
                    )
                    if end_px is None:
                        # Keep open one extra tick if latest 1m candle hasn't arrived yet
                        if cur_boundary - pos["window_end_ts"] <= 300_000:
                            still_open.append(pos)
                        else:
                            print(f"  [WARN] Missing settlement 1m bar for {sym_p} ({pos['horizon_tag']}), dropped.", flush=True)
                        continue
                    settled_rec = settle_shadow_position(
                        pos,
                        end_spot_price=end_px,
                        account=account,
                        risk_gate=risk_gates[pos["horizon_tag"]],
                    )
                    event_store.save_trades(session_id, [settled_rec], session_id=session_id)
                    settle_msg = (
                        f"[SETTLE {pos['horizon_tag']}] {sym_p} {settled_rec.outcome.value} | "
                        f"spot {pos['start_spot_price']:.4f} -> {end_px:.4f} | {settled_rec.close_reason.value} | "
                        f"net={settled_rec.net_pnl_usdt:+.2f}U | eq={settled_rec.equity_after:.2f}U"
                    )
                    print(f"  {settle_msg}", flush=True)
                    notifier.send(f"ec_v1 {mode_label} 结算", settle_msg)
                open_shadow_positions = still_open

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
                                if dry_run:
                                    start_spot_px = (
                                        float(ds.spot_ohlc4[last_idx])
                                        if h_cfg.settlement_track is EventSettlementTrack.TWAP_60S
                                        else float(ds.spot_close[last_idx])
                                    )
                                    est_fee = eng.fee_model.order_fee(
                                        plan.limit_price,
                                        approval.shares,
                                        is_maker=plan.is_maker_entry,
                                    )
                                    open_shadow_positions.append(
                                        {
                                            "plan": plan,
                                            "horizon_tag": h_tag,
                                            "window_end_ts": plan.window_end_ts,
                                            "entry_price": plan.limit_price,
                                            "shares": approval.shares,
                                            "stake_usdt": approval.stake_usdt,
                                            "entry_fee_usdt": est_fee,
                                            "ladder_step": approval.ladder_step,
                                            "start_spot_price": start_spot_px,
                                        }
                                    )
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
        log_handle.close()


if __name__ == "__main__":
    main()
