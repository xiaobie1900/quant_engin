"""Live Shadow Dry-Run / Gate Testnet / Gate Mainnet execution loop for ec_v1 Event Contracts.

Low-latency dual-source data pipeline:
  1. Primary: Concurrent Binance Spot + USDS-M Futures (`market/stream`) `kline_1m` WebSocket feed.
     Closed 1m bars (`k.x == True`) stream straight into `RollingEvent1mCache` with zero REST weight
     and zero fidelity loss (all 11 rich fields including `trade_count`, `taker_buy_base_vol`, etc.).
  2. Fallback / Backfill: Keep-Alive concurrent REST batch fetcher (`RichKlineFetcher`).
     If any (symbol, market) bar is missing at boundary close (WS drop, startup, or gap), only the
     missing range is fetched concurrently with short timeout (5s, 2 retries) and HTTP 418 fast-abort.
  3. Model caching: Trained `EventContractEngine` weights are cached in memory and only refit when
     `retrain_interval_windows` elapses (e.g. every 2 days for 5m), cutting per-round CPU time.

Supports:
  - `dual_5m_15m` (default champion DUAL_FIX_11_20_c3b): runs 5m + 15m horizons jointly on
    one shared account clock, loading champion parameters from `config/settings.example.yaml`.
  - Single horizon `5m` or `15m` using the same YAML champion parameters.
  - Physical continuous SQLite persistence: Shadow & Gate Testnet -> `event_demo.db`;
    Gate Mainnet -> `event_mainnet.db` (no session fragmentation).
"""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import pickle
import sys
import time
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.adapters.connectivity import format_preflight_failure_text, run_preflight_check
from quant_engine.adapters.event_ws import BinanceDual1mWSFeed
from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.adapters.notifier import (
    EventContractNotifier,
    build_notifier,
    format_event_error_alert,
    format_event_settle_alert,
    format_event_signal_alert,
)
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
from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskApproval, EventRiskGate
from quant_engine.storage.event_parquet_store import (
    EventParquetStore,
    RollingEvent1mCache,
    merge_1m_numpy,
    merge_live_cache_into_archive,
    read_event_1m_with_live_cache,
    rows_to_1m_numpy,
)
from quant_engine.storage.event_sqlite_store import (
    EventRunRecord,
    EventSignalAuditRecord,
    EventSQLiteStore,
)
from quant_engine.storage.file_logger import install_process_file_logger
from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.engine import EventContractEngine, fit_pooled_event_ensemble
from quant_engine.strategy.event_contract.factors import EventFactorExtractor
from quant_engine.strategy.event_contract.probability import EventProbabilityEnsemble


def _to_np(rows: list[Any]) -> dict[str, np.ndarray]:
    return rows_to_1m_numpy(rows)


def _lookup_spot_price_at(spot_np: dict[str, np.ndarray], target_ts_ms: int, track: EventSettlementTrack) -> float | None:
    """Resolve exact 1m spot settlement/start price for a window boundary timestamp (UTC ms)."""
    ts_close = spot_np.get("ts_close")
    if ts_close is None or len(ts_close) == 0:
        return None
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
    *,
    as_of_ts_ms: int | None = None,
    daily_loss_limit_pct: Decimal | None = None,
) -> EventRiskAccountState:
    """Restore equity, peak watermark, and current UTC-day circuit-breaker state from SQLite."""
    past = event_store.list_trades()
    if not past:
        state = EventRiskAccountState(equity=fallback_equity, peak_equity=fallback_equity)
        if as_of_ts_ms is not None:
            state.current_day_utc = EventRiskGate._utc_day(as_of_ts_ms)
            state.day_start_equity = fallback_equity
        return state

    latest_eq = past[-1].equity_after
    peak_eq = max([fallback_equity] + [t.equity_after for t in past])
    state = EventRiskAccountState(equity=latest_eq, peak_equity=peak_eq)

    if as_of_ts_ms is not None:
        today_utc = EventRiskGate._utc_day(as_of_ts_ms)
        state.current_day_utc = today_utc
        # Determine today's UTC opening equity from the last trade settled strictly before today_utc
        prev_day_equity: Decimal | None = None
        any_today = False
        for t in past:
            t_day = EventRiskGate._utc_day(t.exit_ts or t.window_start_ts)
            if t_day < today_utc:
                prev_day_equity = t.equity_after
            elif t_day == today_utc:
                any_today = True
        if prev_day_equity is not None:
            state.day_start_equity = prev_day_equity
        elif any_today:
            state.day_start_equity = fallback_equity
        else:
            state.day_start_equity = latest_eq

        if daily_loss_limit_pct is not None and state.day_start_equity > ZERO:
            daily_loss_pct = (state.day_start_equity - state.equity) / state.day_start_equity
            if daily_loss_pct >= daily_loss_limit_pct:
                state.daily_halted = True

    return state


def _fit_live_pooled_model(
    event_1m_dir: Path,
    extractor: EventFactorExtractor,
    h_cfg: EventStrategyConfig,
    cur_boundary_ms: int,
    fallback_datasets: dict[str, Any],
) -> tuple[EventProbabilityEnsemble | None, dict[str, Any]]:
    """Train a shared 6-symbol pooled ensemble matching backtest (`train_lookback_windows`).

    Reads merged `event_1m/` + `.live_cache/` strictly when retraining is due so normal
    5m inference loops stay lightweight in memory.
    """
    w_ms = h_cfg.window_minutes * 60_000
    purge_ms = max(1, h_cfg.purge_windows) * w_ms
    tr_end_ts = cur_boundary_ms - purge_ms
    tr_start_ts = tr_end_ts - h_cfg.train_lookback_windows * w_ms
    warmup_pad_ms = max(h_cfg.knn_lookback_windows * w_ms, 2 * 86_400_000)
    load_start_ts = tr_start_ts - warmup_pad_ms

    train_datasets: dict[str, Any] = {}
    for sym in h_cfg.symbols:
        sp = read_event_1m_with_live_cache(
            event_1m_dir,
            sym,
            "spot",
            start_ts=load_start_ts,
            end_ts=cur_boundary_ms - 60_000,
        )
        pp = read_event_1m_with_live_cache(
            event_1m_dir,
            sym,
            "perp",
            start_ts=load_start_ts,
            end_ts=cur_boundary_ms - 60_000,
        )
        if not sp or not pp or len(sp.get("ts_open", ())) < 500 or len(pp.get("ts_open", ())) < 500:
            continue
        ds = extractor.build_dataset(
            sym,
            sp,
            pp,
            window_minutes=h_cfg.window_minutes,
            knn_lookback_windows=h_cfg.knn_lookback_windows,
            knn_k=h_cfg.knn_k,
        )
        if len(ds.window_start_indices) >= 120:
            train_datasets[sym] = ds

    if train_datasets:
        extractor.enrich_cross_asset_factors(train_datasets)
        model, sample_count = fit_pooled_event_ensemble(
            train_datasets,
            h_cfg,
            train_start_ts=tr_start_ts,
            train_end_ts=tr_end_ts,
            active_symbols=list(train_datasets.keys()),
            min_samples=200,
        )
        if model is not None:
            min_ts = min(int(d.window_start_ts[0]) for d in train_datasets.values())
            eff_start = max(tr_start_ts, min_ts)
            span_days = max(0.0, (tr_end_ts - eff_start) / 86_400_000.0)
            return model, {
                "samples": sample_count,
                "symbols": len(train_datasets),
                "span_days": span_days,
                "calibration": model.calibration_summary(),
                "source": "pooled_archive",
            }

    # Fallback: pool the in-memory rolling datasets if the main 45d archive is unavailable
    model, sample_count = fit_pooled_event_ensemble(
        fallback_datasets,
        h_cfg,
        train_start_ts=tr_start_ts,
        train_end_ts=tr_end_ts,
        active_symbols=list(fallback_datasets.keys()),
        min_samples=200,
    )
    if model is not None:
        return model, {
            "samples": sample_count,
            "symbols": len(fallback_datasets),
            "span_days": 10.0,
            "calibration": model.calibration_summary(),
            "source": "rolling_fallback",
        }
    return None, {"samples": 0, "symbols": 0, "span_days": 0.0, "calibration": "none", "source": "none"}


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


def should_retrain_model(
    last_trained_ts_ms: int | None,
    cur_boundary_ms: int,
    h_cfg: EventStrategyConfig,
) -> bool:
    """Return True when cached model weights are missing or past `retrain_interval_windows`."""
    if last_trained_ts_ms is None:
        return True
    interval_ms = max(1, h_cfg.retrain_interval_windows) * h_cfg.window_minutes * 60_000
    return (cur_boundary_ms - last_trained_ts_ms) >= interval_ms


def retrain_schedule_slot(ts_ms: int, h_cfg: EventStrategyConfig) -> int:
    """Map a UTC ms timestamp to its fixed UTC retraining calendar slot (eliminates restart drift)."""
    interval_ms = max(1, h_cfg.retrain_interval_windows) * h_cfg.window_minutes * 60_000
    return int(ts_ms // interval_ms)


def should_retrain_on_utc_schedule(
    last_trained_slot: int | None,
    cur_boundary_ms: int,
    h_cfg: EventStrategyConfig,
) -> bool:
    """Return True when no model is loaded or the fixed UTC retraining slot has advanced."""
    if last_trained_slot is None:
        return True
    return retrain_schedule_slot(cur_boundary_ms, h_cfg) != last_trained_slot


def _model_config_fingerprint(h_cfg: EventStrategyConfig) -> str:
    """Stable short hash over all training-affecting config fields so parameter changes invalidate cache."""
    payload = {
        "window_minutes": h_cfg.window_minutes,
        "symbols": list(h_cfg.symbols),
        "enabled_factors": list(h_cfg.enabled_factors),
        "pool_symbols_for_training": h_cfg.pool_symbols_for_training,
        "train_lookback_windows": h_cfg.train_lookback_windows,
        "retrain_interval_windows": h_cfg.retrain_interval_windows,
        "purge_windows": h_cfg.purge_windows,
        "chronological_cal_split": h_cfg.chronological_cal_split,
        "train_half_life_days": h_cfg.train_half_life_days,
        "center_prior_bias": h_cfg.center_prior_bias,
        "l2_reg": h_cfg.l2_reg,
        "gbdt_n_estimators": h_cfg.gbdt_n_estimators,
        "gbdt_learning_rate": h_cfg.gbdt_learning_rate,
        "gbdt_max_depth": h_cfg.gbdt_max_depth,
        "gbdt_min_leaf": h_cfg.gbdt_min_leaf,
        "weight_logistic": h_cfg.weight_logistic,
        "weight_gated": h_cfg.weight_gated,
        "weight_gbdt": h_cfg.weight_gbdt,
        "calibration_method": h_cfg.calibration_method,
        "knn_lookback_windows": h_cfg.knn_lookback_windows,
        "knn_k": h_cfg.knn_k,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def save_pooled_model_cache(
    cache_dir: Path,
    horizon_tag: str,
    h_cfg: EventStrategyConfig,
    *,
    slot: int,
    trained_at_ms: int,
    model: EventProbabilityEnsemble,
    fit_meta: dict[str, Any],
) -> Path:
    """Atomically persist a trained pooled ensemble for the current fixed UTC schedule slot."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    fp = _model_config_fingerprint(h_cfg)
    target = cache_dir / f"ec_v1_{horizon_tag}_{fp}.pkl"
    tmp_target = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    blob = {
        "schema_version": 1,
        "horizon_tag": horizon_tag,
        "fingerprint": fp,
        "slot": int(slot),
        "trained_at_ms": int(trained_at_ms),
        "fit_meta": dict(fit_meta),
        "model": model,
    }
    with tmp_target.open("wb") as fh:
        pickle.dump(blob, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp_target, target)
    return target


def load_pooled_model_cache(
    cache_dir: Path,
    horizon_tag: str,
    h_cfg: EventStrategyConfig,
    *,
    cur_boundary_ms: int,
) -> tuple[int, EventProbabilityEnsemble, dict[str, Any]] | None:
    """Load persisted pooled model if config fingerprint and fixed UTC schedule slot both match."""
    fp = _model_config_fingerprint(h_cfg)
    target = cache_dir / f"ec_v1_{horizon_tag}_{fp}.pkl"
    if not target.exists():
        return None
    try:
        with target.open("rb") as fh:
            blob = pickle.load(fh)
        if not isinstance(blob, dict):
            return None
        if blob.get("fingerprint") != fp:
            return None
        expected_slot = retrain_schedule_slot(cur_boundary_ms, h_cfg)
        if int(blob.get("slot", -1)) != expected_slot:
            return None
        model = blob.get("model")
        if not isinstance(model, EventProbabilityEnsemble):
            return None
        meta = dict(blob.get("fit_meta") or {})
        meta["trained_at_ms"] = int(blob.get("trained_at_ms", cur_boundary_ms))
        return expected_slot, model, meta
    except Exception:
        return None


def is_stale_entry_window(
    cur_boundary_ms: int,
    now_ms: int,
    window_minutes: int,
    *,
    max_delay_s: float = 45.0,
) -> tuple[bool, float]:
    """Return `(is_stale, delay_s)` to guard against entering mid-window after a restart/lag.

    Caps acceptable entry lag at `min(max_delay_s, 25% of window duration)` when `max_delay_s > 0`.
    """
    delay_s = max(0.0, (now_ms - cur_boundary_ms) / 1000.0)
    if max_delay_s <= 0.0:
        return False, delay_s
    effective_cap = min(float(max_delay_s), max(10.0, float(window_minutes) * 60.0 * 0.25))
    return delay_s > effective_cap, delay_s


def rank_and_approve_horizon_candidates(
    candidates: list[dict[str, Any]],
    *,
    risk_gate: EventRiskGate,
    account: EventRiskAccountState,
    horizon_ladder_state: dict[str, int],
    current_open_risk: Decimal,
    max_open_risk: Decimal,
    cur_boundary: int,
) -> tuple[list[tuple[dict[str, Any], EventRiskApproval]], Decimal]:
    """Rank qualifying symbols by Top net-EV and apply isolated per-horizon + global risk rails.

    Mirrors `MultiHorizonEventRunner` in `event_runner.py`:
      1. Sorts candidates by descending `net_ev_per_share` (deterministic symbol tie-break).
      2. Resets only this horizon's per-window slot tracker without overwriting global open risk.
      3. Enforces per-horizon isolated ladder/cooldown state and global open risk ceiling.
    """
    ordered = sorted(
        candidates,
        key=lambda item: (-item["plan"].net_ev_per_share, item["symbol"]),
    )
    # Reset per-horizon slot tracker for this timestamp without clobbering UTC day or global risk
    account.window_active_risk_usdt = ZERO
    account.window_active_symbols.pop(cur_boundary, None)

    decisions: list[tuple[dict[str, Any], EventRiskApproval]] = []
    open_risk = current_open_risk
    for item in ordered:
        plan = item["plan"]
        if open_risk >= max_open_risk:
            decisions.append((item, EventRiskApproval(False, "GLOBAL_OPEN_RISK_CAP")))
            continue

        account.ladder_step = horizon_ladder_state["ladder_step"]
        account.cooldown_remaining_windows = horizon_ladder_state["cooldown_remaining_windows"]
        account.consecutive_losses = horizon_ladder_state["consecutive_losses"]

        approval = risk_gate.evaluate(plan, account)
        if not approval.approved:
            decisions.append((item, approval))
            continue

        if open_risk + approval.stake_usdt > max_open_risk:
            # Roll back per-horizon slot reservation since global cap rejected this order
            account.window_active_risk_usdt = max(ZERO, account.window_active_risk_usdt - approval.stake_usdt)
            active_syms = account.window_active_symbols.get(cur_boundary)
            if active_syms and plan.symbol in active_syms:
                active_syms.remove(plan.symbol)
            decisions.append((item, EventRiskApproval(False, "GLOBAL_OPEN_RISK_CAP")))
            continue

        open_risk += approval.stake_usdt
        decisions.append((item, approval))

    return decisions, open_risk


async def _wait_for_ws_boundary_bars(
    ws_feed: BinanceDual1mWSFeed | None,
    rolling_cache: RollingEvent1mCache,
    symbols: tuple[str, ...],
    expected_ts_open_ms: int,
    *,
    max_wait_s: float = 1.8,
) -> float:
    """Wait briefly for closed 1m WS bars of `expected_ts_open_ms` across all symbols & markets."""
    if ws_feed is None:
        return 0.0
    t0 = time.monotonic()
    deadline = t0 + max_wait_s
    while time.monotonic() < deadline:
        all_present = True
        for sym in symbols:
            if not rolling_cache.has_bar_at(sym, "spot", expected_ts_open_ms):
                all_present = False
                break
            if not rolling_cache.has_bar_at(sym, "perp", expected_ts_open_ms):
                all_present = False
                break
        if all_present:
            return time.monotonic() - t0
        # Do not burn wait time if both WS feeds are currently down
        if not ws_feed.is_market_healthy("spot") and not ws_feed.is_market_healthy("perp"):
            return time.monotonic() - t0
        await asyncio.sleep(0.05)
    return time.monotonic() - t0


async def _run_event_loop(args: argparse.Namespace) -> None:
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
    fetcher = RichKlineFetcher(proxy_config=app_cfg.proxy, concurrency=6, default_max_retries=2)
    event_1m_dir = Path(app_cfg.storage.parquet_dir) / "event_1m"
    model_cache_dir = event_1m_dir / ".model_cache"
    rolling_cache = RollingEvent1mCache(event_1m_dir)
    extractor = EventFactorExtractor()
    risk_gates = {h: EventRiskGate(c) for h, c in horizon_list}
    notifier_filter = app_cfg.notifier.event_contract.model_copy(deep=True)
    if args.notify_horizons:
        notifier_filter.horizons = [h.strip().lower() for h in args.notify_horizons.split(",") if h.strip()]
    if args.notify_symbols:
        notifier_filter.symbols = [s.strip().upper() for s in args.notify_symbols.split(",") if s.strip()]
    event_notifier = EventContractNotifier(
        build_notifier(app_cfg.notifier, app_cfg.proxy),
        notifier_filter,
    )
    feishu_state = (
        f"已配置({'已启用签名' if app_cfg.notifier.feishu_secret else '无签名'})"
        if app_cfg.notifier.feishu_webhook_url
        else "未配置"
    )
    print(
        f"[NOTIFIER] 飞书={feishu_state} | {event_notifier.describe_rules()}",
        flush=True,
    )
    startup_ms = int(time.time() * 1000)
    account = _restore_continuous_account(
        event_store,
        Decimal(args.equity),
        as_of_ts_ms=startup_ms,
        daily_loss_limit_pct=primary_cfg.daily_loss_limit_pct,
    )
    day_pnl_pct = (
        float((account.equity - account.day_start_equity) / account.day_start_equity * Decimal("100"))
        if account.day_start_equity > ZERO
        else 0.0
    )
    open_shadow_positions: list[dict[str, Any]] = []
    open_live_positions: list[dict[str, Any]] = []
    # Isolate recovery ladder & cooldown per horizon so e.g. a 5m loss never escalates 15m sizing
    horizon_ladder_states: dict[str, dict[str, int]] = {
        h: {"ladder_step": 0, "cooldown_remaining_windows": 0, "consecutive_losses": 0}
        for h, _ in horizon_list
    }
    # In-memory cache of shared cross-symbol pooled ensembles keyed by horizon_tag -> (last_train_ts_ms, ensemble)
    pooled_model_cache: dict[str, tuple[int, EventProbabilityEnsemble]] = {}

    all_symbols = tuple(dict.fromkeys(s for _, c in horizon_list for s in c.symbols))
    dirty_series: set[tuple[str, str]] = set()
    # Track rolling min_keep_ms so WS callback trims stale bars without starving 10d lookback
    current_min_keep_ms = int(time.time() * 1000) - 10 * 86_400_000 - 60_000

    use_ws = (not args.no_ws) and (not args.once)
    ws_feed: BinanceDual1mWSFeed | None = None
    ws_task: asyncio.Task[None] | None = None

    def _on_ws_closed_bar(symbol: str, market: str, row: list[Any]) -> None:
        rolling_cache.ingest_closed_bar(symbol, market, row, min_ts_ms=current_min_keep_ms, persist=False)
        dirty_series.add((symbol.upper(), market.lower()))

    if use_ws:
        ws_feed = BinanceDual1mWSFeed(all_symbols, proxy_config=app_cfg.proxy)
        ws_task = asyncio.create_task(ws_feed.run(on_closed_bar=_on_ws_closed_bar))

    feed_mode = "WS优先+并发REST兜底" if use_ws else "纯并发Keep-Alive REST"
    print(
        f"[run_event_live] Started ec_v1 | run_id={session_id} | Mode={mode_label} | Feed={feed_mode} "
        f"| Endpoint={creds.effective_base_url} | Horizon={horizon_mode} | Track={primary_cfg.settlement_track.value} "
        f"| Policy={primary_cfg.execution_mode.value} | Equity={account.equity:.2f}U (Peak={account.peak_equity:.2f}U) "
        f"| UTCDay={account.current_day_utc} DayStart={account.day_start_equity:.2f}U "
        f"DailyPnL={day_pnl_pct:+.2f}% Halted={account.daily_halted}",
        flush=True,
    )
    for h_tag, h_cfg in horizon_list:
        retrain_days = (h_cfg.retrain_interval_windows * h_cfg.window_minutes) / 1440.0
        print(
            f"  [PARAM {h_tag}] sizing={h_cfg.sizing_mode.value} | stake={h_cfg.base_stake_pct} | min_prob={h_cfg.min_prob_win} "
            f"| max_conc={h_cfg.max_concurrent_correlated} | factors={len(h_cfg.enabled_factors)} "
            f"| weights=({h_cfg.weight_logistic},{h_cfg.weight_gated},{h_cfg.weight_gbdt}) | l2={h_cfg.l2_reg} "
            f"| retrain={h_cfg.retrain_interval_windows}w({retrain_days:.1f}d,UTC) "
            f"| chron_cal={h_cfg.chronological_cal_split} | center_bias={h_cfg.center_prior_bias} "
            f"| daily_stop=-{h_cfg.daily_loss_limit_pct} | dd_halve={h_cfg.drawdown_halve_threshold_pct}",
            flush=True,
        )

    base_step_min = 5 if any(h == "5m" for h, _ in horizon_list) else 15
    base_ms = base_step_min * 60_000
    last_processed_boundary = 0

    try:
        while True:
            now_ms = int(time.time() * 1000)
            cur_boundary = (now_ms // base_ms) * base_ms
            if cur_boundary <= last_processed_boundary and not args.once:
                # Wake up right after boundary close (+0.3s) since WS pushes closed 1m bars within ~200ms
                sleep_sec = max(0.2, (cur_boundary + base_ms - now_ms) / 1000.0 + 0.3)
                await asyncio.sleep(min(sleep_sec, 10.0))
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

            max_lookback_min = max(
                max(h_cfg.train_lookback_windows + 200, 1200) * h_cfg.window_minutes
                for _, h_cfg in due_horizons
            )
            lookback_ms = min(max_lookback_min * 60_000, 10 * 86_400_000)
            start_ms = cur_boundary - lookback_ms
            end_ms = cur_boundary - 60_000
            current_min_keep_ms = start_ms - 60_000

            t_data = time.perf_counter()
            # Pre-load seeds once (noop after first round) BEFORE waiting on WS boundary bars
            missing_reqs, cached_counts = rolling_cache.plan_missing_ranges(all_symbols, start_ms, end_ms)
            ws_wait_s = 0.0
            if use_ws and missing_reqs:
                ws_wait_s = await _wait_for_ws_boundary_bars(
                    ws_feed, rolling_cache, all_symbols, end_ms, max_wait_s=1.8
                )
                missing_reqs, cached_counts = rolling_cache.plan_missing_ranges(all_symbols, start_ms, end_ms)

            total_calls = len(missing_reqs)
            total_fetched = 0
            total_cached = sum(cached_counts.values())
            ip_banned = False

            if missing_reqs:
                rows_by_key, errors_by_key, ip_banned = await fetcher.fetch_1m_ranges_batch_async(
                    missing_reqs,
                    reuse_connections=True,
                    max_retries=2,
                    timeout_s=5.0,
                )
                for key, rows in rows_by_key.items():
                    total_fetched += len(rows)
                    rolling_cache.apply_fetched_rows(key[0], key[1], rows, start_ms=start_ms, persist=False)
                    dirty_series.add(key)
                if ip_banned:
                    for key, err in errors_by_key.items():
                        if isinstance(err, BinanceIpBannedError):
                            ban_msg = f"{key[0]}:{key[1]} 命中币安 HTTP 418 封禁，已立即中止本轮剩余 HTTP 拉取: {err}"
                            print(f"  [BAN] {ban_msg}", flush=True)
                            err_title, err_body = format_event_error_alert(mode_label=mode_label, detail=ban_msg)
                            event_notifier.notify_error(err_title, err_body)
                            break
                for key, err in errors_by_key.items():
                    if not isinstance(err, BinanceIpBannedError):
                        print(f"  [ERR] Fetch 1m {key[0]}:{key[1]}: {err}", flush=True)

            # Persist updated series to `.live_cache/` once per boundary (off WS hot path)
            for sym_k, mkt_k in list(dirty_series):
                rolling_cache.persist_series(sym_k, mkt_k)
            dirty_series.clear()

            raw_cache: dict[str, tuple[dict[str, np.ndarray], dict[str, np.ndarray]]] = {}
            for sym in all_symbols:
                s_mem = rolling_cache.get_cached(sym, "spot")
                p_mem = rolling_cache.get_cached(sym, "perp")
                if s_mem and p_mem and len(s_mem.get("ts_open", ())) >= 500 and len(p_mem.get("ts_open", ())) >= 500:
                    raw_cache[sym] = (s_mem, p_mem)

            data_src = "WS" if (use_ws and total_calls == 0) else ("WS+REST" if use_ws else "REST")
            ws_info = f" | {ws_feed.status_summary()}" if ws_feed is not None else ""
            print(
                f"  [DATA:{data_src}] ws_wait={ws_wait_s:.2f}s | REST并发={total_calls} 次 (新增 {total_fetched} 根) | "
                f"命中缓存 {total_cached:,} 根 | 耗时 {time.perf_counter() - t_data:.2f}s{ws_info}",
                flush=True,
            )

            # Phase 1: Settle all due Shadow Dry-Run positions BEFORE opening new trades (zero leakage)
            if dry_run and open_shadow_positions:
                still_open: list[dict[str, Any]] = []
                due_shadow: list[dict[str, Any]] = []
                for pos in open_shadow_positions:
                    if pos["window_end_ts"] > cur_boundary:
                        still_open.append(pos)
                    else:
                        due_shadow.append(pos)
                due_shadow.sort(key=lambda p: (p["window_end_ts"], p["plan"].symbol))
                for pos in due_shadow:
                    sym_p = pos["plan"].symbol
                    spot_pair = raw_cache.get(sym_p)
                    end_px = (
                        _lookup_spot_price_at(spot_pair[0], pos["window_end_ts"], pos["plan"].settlement_track)
                        if spot_pair
                        else None
                    )
                    if end_px is None:
                        if cur_boundary - pos["window_end_ts"] <= 300_000:
                            still_open.append(pos)
                        else:
                            print(f"  [WARN] Missing settlement 1m bar for {sym_p} ({pos['horizon_tag']}), dropped.", flush=True)
                        continue
                    h_state = horizon_ladder_states[pos["horizon_tag"]]
                    account.ladder_step = h_state["ladder_step"]
                    account.cooldown_remaining_windows = h_state["cooldown_remaining_windows"]
                    account.consecutive_losses = h_state["consecutive_losses"]
                    settled_rec = settle_shadow_position(
                        pos,
                        end_spot_price=end_px,
                        account=account,
                        risk_gate=risk_gates[pos["horizon_tag"]],
                    )
                    h_state["ladder_step"] = account.ladder_step
                    h_state["cooldown_remaining_windows"] = account.cooldown_remaining_windows
                    h_state["consecutive_losses"] = account.consecutive_losses
                    # Enforce global daily circuit breaker across all horizons
                    if account.day_start_equity > ZERO:
                        dloss = (account.day_start_equity - account.equity) / account.day_start_equity
                        if dloss >= primary_cfg.daily_loss_limit_pct:
                            account.daily_halted = True
                    event_store.save_trades(session_id, [settled_rec], session_id=session_id)
                    settle_msg = (
                        f"[SETTLE {pos['horizon_tag']}] {sym_p} {settled_rec.outcome.value} | "
                        f"spot {pos['start_spot_price']:.4f} -> {end_px:.4f} | {settled_rec.close_reason.value} | "
                        f"net={settled_rec.net_pnl_usdt:+.2f}U | eq={settled_rec.equity_after:.2f}U"
                    )
                    print(f"  {settle_msg}", flush=True)
                    settle_title, settle_body = format_event_settle_alert(
                        mode_label=mode_label,
                        horizon_tag=pos["horizon_tag"],
                        symbol=sym_p,
                        outcome=settled_rec.outcome.value,
                        close_reason=settled_rec.close_reason.value,
                        start_spot=pos["start_spot_price"],
                        end_spot=end_px,
                        net_pnl_usdt=settled_rec.net_pnl_usdt,
                        roi_on_stake=settled_rec.roi_on_stake,
                        equity_after=settled_rec.equity_after,
                        window_end_ts=settled_rec.window_end_ts,
                    )
                    event_notifier.notify_settle(pos["horizon_tag"], sym_p, settle_title, settle_body)
                open_shadow_positions = still_open

            # Sync UTC day reset ONCE per boundary & decrement each due horizon's cooldown independently
            account.cooldown_remaining_windows = 0
            risk_gates[horizon_list[0][0]].on_new_window(account, cur_boundary)
            for h_tag_due, _ in due_horizons:
                if horizon_ladder_states[h_tag_due]["cooldown_remaining_windows"] > 0:
                    horizon_ladder_states[h_tag_due]["cooldown_remaining_windows"] -= 1

            # Track global in-flight open risk across all horizons (parity with MultiHorizonEventRunner)
            open_live_positions = [p for p in open_live_positions if p["window_end_ts"] > cur_boundary]
            active_open_positions = open_shadow_positions if dry_run else open_live_positions
            current_open_risk = sum((p["stake_usdt"] for p in active_open_positions), ZERO)
            max_open_risk = account.equity * primary_cfg.max_window_portfolio_risk_pct
            archive_synced_this_round = False

            for h_tag, h_cfg in due_horizons:
                t_calc = time.perf_counter()
                w_ms = h_cfg.window_minutes * 60_000
                risk_gate = risk_gates[h_tag]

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
                extractor.enrich_cross_asset_factors(datasets)

                # Train/reuse shared cross-symbol pooled ensemble anchored to fixed UTC schedule + disk cache
                cached_pooled = pooled_model_cache.get(h_tag)
                retrained = False
                cur_slot = retrain_schedule_slot(cur_boundary, h_cfg)
                if cached_pooled is None or should_retrain_on_utc_schedule(cached_pooled[0], cur_boundary, h_cfg):
                    disk_hit = load_pooled_model_cache(
                        model_cache_dir,
                        h_tag,
                        h_cfg,
                        cur_boundary_ms=cur_boundary,
                    )
                    if disk_hit is not None:
                        hit_slot, pooled_model, hit_meta = disk_hit
                        pooled_model_cache[h_tag] = (hit_slot, pooled_model)
                        trained_dt = datetime.fromtimestamp(
                            hit_meta.get("trained_at_ms", cur_boundary) / 1000.0, tz=cst_tz
                        ).strftime("%Y-%m-%d %H:%M CST")
                        print(
                            f"  [MODEL_CACHE:HIT:{h_tag}] slot={hit_slot} | trained={trained_dt} "
                            f"| samples={hit_meta.get('samples', 0):,} | {hit_meta.get('calibration', 'n/a')}",
                            flush=True,
                        )
                    else:
                        # Append-only fold `.live_cache/` into main archive before retrain so the 10d
                        # rolling cache never slides past the main archive and creates a training hole.
                        if not archive_synced_this_round:
                            arch_sync = merge_live_cache_into_archive(event_1m_dir, all_symbols)
                            archive_synced_this_round = True
                            if arch_sync["updated_series"] > 0:
                                print(
                                    f"  [ARCHIVE] 已将 .live_cache 增量归档至主库: "
                                    f"{arch_sync['updated_series']} 条序列 (+{arch_sync['added_bars']:,} 根 1m)",
                                    flush=True,
                                )
                            gap_ranges = arch_sync.get("gap_ranges") or []
                            if gap_ranges and not ip_banned:
                                max_heal_span_ms = 45 * 86_400_000
                                bounded_gaps = [
                                    (gs, gm, max(ge - max_heal_span_ms, gst), ge)
                                    for gs, gm, gst, ge in gap_ranges
                                    if gst <= ge
                                ]
                                if bounded_gaps:
                                    g_rows, g_errs, g_ban = await fetcher.fetch_1m_ranges_batch_async(
                                        bounded_gaps,
                                        reuse_connections=True,
                                        max_retries=2,
                                        timeout_s=8.0,
                                    )
                                    main_arch_store = EventParquetStore(event_1m_dir)
                                    healed_bars = 0
                                    for (gs, gm), fetched_g in g_rows.items():
                                        if fetched_g:
                                            existing_np = main_arch_store.read_numpy(gs, gm)
                                            merged_np = merge_1m_numpy(existing_np, fetched_g, min_ts_ms=None)
                                            main_arch_store.write_numpy(gs, gm, merged_np)
                                            healed_bars += len(fetched_g)
                                    if healed_bars > 0:
                                        print(
                                            f"  [ARCHIVE-HEAL] 自动回补主库与 .live_cache 之间断层: "
                                            f"{len(g_rows)} 条序列 (+{healed_bars:,} 根 1m)",
                                            flush=True,
                                        )
                                    if g_ban:
                                        ip_banned = True
                                    for (gs, gm), g_err in g_errs.items():
                                        print(f"  [WARN] 主库断层回补失败 ({gs}:{gm}): {g_err}", flush=True)
                            elif gap_ranges:
                                for g_sym, g_mkt, g_min in arch_sync["gaps"]:
                                    print(
                                        f"  [WARN] 主库与 .live_cache 存在 {g_min} 分钟断层 ({g_sym}:{g_mkt})，"
                                        "因 HTTP 418 熔断暂跳过自动回补。",
                                        flush=True,
                                    )
                        t_fit = time.perf_counter()
                        pooled_model, fit_meta = _fit_live_pooled_model(
                            event_1m_dir,
                            extractor,
                            h_cfg,
                            cur_boundary,
                            datasets,
                        )
                        if pooled_model is None:
                            print(f"  [ERR] [{h_tag}] Pooled model fit returned None, skipping round.", flush=True)
                            continue
                        pooled_model_cache[h_tag] = (cur_slot, pooled_model)
                        retrained = True
                        try:
                            save_pooled_model_cache(
                                model_cache_dir,
                                h_tag,
                                h_cfg,
                                slot=cur_slot,
                                trained_at_ms=cur_boundary,
                                model=pooled_model,
                                fit_meta=fit_meta,
                            )
                        except Exception as cache_exc:
                            print(f"  [WARN] [{h_tag}] Failed to persist model cache: {cache_exc}", flush=True)
                        print(
                            f"  [RETRAIN:{h_tag}] slot={cur_slot} | src={fit_meta['source']} | samples={fit_meta['samples']:,} "
                            f"| syms={fit_meta['symbols']}/{len(h_cfg.symbols)} | span={fit_meta['span_days']:.1f}d "
                            f"| {fit_meta['calibration']} | fit={time.perf_counter() - t_fit:.2f}s",
                            flush=True,
                        )
                        if fit_meta["source"] == "rolling_fallback":
                            print(
                                f"  [WARN] [{h_tag}] Main archive missing/short; fell back to 10d rolling pool "
                                "(run sync_event_data or incremental sync to restore 45d WFO parity).",
                                flush=True,
                            )
                else:
                    pooled_model = cached_pooled[1]

                fit_count = 1 if retrained else 0

                # Guard against stale mid-window entries after restart/network stall (still pre-warms model above!)
                if not args.once:
                    stale, stale_delay_s = is_stale_entry_window(
                        cur_boundary,
                        int(time.time() * 1000),
                        h_cfg.window_minutes,
                        max_delay_s=args.max_entry_delay_s,
                    )
                    if stale:
                        print(
                            f"  [SKIP:STALE:{h_tag}] 当前窗口延迟 +{stale_delay_s:.1f}s 超过安全阈值 "
                            f"{args.max_entry_delay_s:.0f}s，已跳过本轮开仓，等待下一整点边界。",
                            flush=True,
                        )
                        continue

                # Step A: Evaluate ALL symbols first to gather candidates for Top-EV ranking
                window_candidates: list[dict[str, Any]] = []
                for sym, ds in datasets.items():
                    try:
                        eng = EventContractEngine(symbol=sym, params=h_cfg.model_dump())

                        last_idx = len(ds.spot_close) - 1
                        if h_cfg.min_window_sigma_bps > 0.0:
                            import math as _math

                            win_sigma_bps = float(ds.sigma_1m[last_idx]) * _math.sqrt(float(h_cfg.window_minutes)) * 10_000.0
                            if win_sigma_bps < h_cfg.min_window_sigma_bps:
                                print(
                                    f"  [{h_tag}] {sym:<8} | sigma={win_sigma_bps:.1f}bps < {h_cfg.min_window_sigma_bps:.1f}bps | Signal=PASS(LOW_VOL)",
                                    flush=True,
                                )
                                continue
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
                        feat_row = ds.bar_factors[last_idx]
                        pred = pooled_model.predict_one(feat_row)
                        top_factors = {
                            ALL_EVENT_FACTORS[i]: round(float(feat_row[i]), 3)
                            for i in range(len(ALL_EVENT_FACTORS))
                            if abs(float(feat_row[i])) >= 0.75
                        }
                        plan = eng.policy.evaluate_entry(
                            symbol=sym,
                            minute_in_window=0,
                            quote=quote,
                            prob_up=pred.prob_up,
                            agreement=pred.agreement,
                            config=h_cfg,
                            fee_model=eng.fee_model,
                            top_factors=top_factors,
                        )
                        print(
                            f"  [{h_tag}] {sym:<8} | P_up={pred.prob_up:.3f} | Agg={pred.agreement:.2f} | "
                            f"Signal={plan.outcome.value if plan else 'PASS'}",
                            flush=True,
                        )
                        if plan is not None:
                            window_candidates.append(
                                {
                                    "symbol": sym,
                                    "ds": ds,
                                    "last_idx": last_idx,
                                    "eng": eng,
                                    "plan": plan,
                                }
                            )
                    except Exception as exc:
                        print(f"  [ERR] [{h_tag}] {sym}: {exc}", flush=True)
                        err_title, err_body = format_event_error_alert(
                            mode_label=mode_label,
                            detail=f"评估异常: {type(exc).__name__}: {exc}",
                            horizon_tag=h_tag,
                            symbol=sym,
                        )
                        event_notifier.notify_error(err_title, err_body, horizon_tag=h_tag, symbol=sym)

                # Step B: Rank candidates by Top net-EV & apply isolated horizon + global open risk rails
                decisions, current_open_risk = rank_and_approve_horizon_candidates(
                    window_candidates,
                    risk_gate=risk_gate,
                    account=account,
                    horizon_ladder_state=horizon_ladder_states[h_tag],
                    current_open_risk=current_open_risk,
                    max_open_risk=max_open_risk,
                    cur_boundary=cur_boundary,
                )
                for item, approval in decisions:
                    sym = item["symbol"]
                    ds = item["ds"]
                    last_idx = item["last_idx"]
                    eng = item["eng"]
                    plan = item["plan"]
                    try:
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
                            else:
                                open_live_positions.append(
                                    {
                                        "window_end_ts": plan.window_end_ts,
                                        "stake_usdt": approval.stake_usdt,
                                    }
                                )
                            sig_title, sig_body = format_event_signal_alert(
                                mode_label=mode_label,
                                horizon_tag=h_tag,
                                symbol=sym,
                                outcome=plan.outcome.value,
                                limit_price=plan.limit_price,
                                shares=approval.shares,
                                stake_usdt=approval.stake_usdt,
                                model_prob_win=plan.model_prob_win,
                                net_ev_per_share=plan.net_ev_per_share,
                                confidence_agreement=plan.confidence_agreement,
                                execution_mode=plan.execution_mode.value,
                                window_end_ts=plan.window_end_ts,
                            )
                            event_notifier.notify_signal(h_tag, sym, sig_title, sig_body)
                            order_status = str(res.get("status", ""))
                            print(
                                f"    -> [{h_tag}] {sym} APPROVED (EV=+{plan.net_ev_per_share:.3f}) | Order: {order_status}",
                                flush=True,
                            )
                            if not dry_run and order_status.upper() in {"ERROR", "FAILED", "REJECTED"}:
                                err_title, err_body = format_event_error_alert(
                                    mode_label=mode_label,
                                    detail=f"下单状态: {order_status}\n详情: {res}",
                                    horizon_tag=h_tag,
                                    symbol=sym,
                                )
                                event_notifier.notify_error(err_title, err_body, horizon_tag=h_tag, symbol=sym)
                        else:
                            print(
                                f"    -> [{h_tag}] {sym} REJECTED ({approval.reject_reason}, EV=+{plan.net_ev_per_share:.3f})",
                                flush=True,
                            )
                    except Exception as exc:
                        print(f"  [ERR] [{h_tag}] {sym}: {exc}", flush=True)
                        err_title, err_body = format_event_error_alert(
                            mode_label=mode_label,
                            detail=f"下单/落盘异常: {type(exc).__name__}: {exc}",
                            horizon_tag=h_tag,
                            symbol=sym,
                        )
                        event_notifier.notify_error(err_title, err_body, horizon_tag=h_tag, symbol=sym)

                total_delay_s = (time.time() * 1000.0 - cur_boundary) / 1000.0
                print(
                    f"  [EVAL:{h_tag}] retrain={fit_count}/1(pooled) | calc={time.perf_counter() - t_calc:.2f}s | "
                    f"delay=+{total_delay_s:.2f}s",
                    flush=True,
                )

            if args.once:
                break
    finally:
        if ws_feed is not None:
            ws_feed.stop()
        if ws_task is not None:
            ws_task.cancel()
            try:
                await ws_task
            except (asyncio.CancelledError, Exception):
                pass
        for sym_k, mkt_k in list(dirty_series):
            try:
                rolling_cache.persist_series(sym_k, mkt_k)
            except Exception:
                pass
        await fetcher.aclose()
        event_store.close()
        log_handle.close()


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
        "--no-ws",
        action="store_true",
        default=False,
        help="Disable dual-source kline_1m WebSocket feed and use concurrent Keep-Alive REST polling only",
    )
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        default=False,
        help="Skip startup network & market-data connectivity preflight check",
    )
    parser.add_argument(
        "--max-entry-delay-s",
        type=float,
        default=45.0,
        help="Skip opening new entries if window boundary delay exceeds this threshold in seconds (0 disables; ignored with --once)",
    )
    parser.add_argument(
        "--notify-horizons",
        type=str,
        default=None,
        help="Comma-separated event horizons to notify (e.g. '5m,15m' or '15m'; overrides YAML/env)",
    )
    parser.add_argument(
        "--notify-symbols",
        type=str,
        default=None,
        help="Comma-separated symbols to notify (e.g. 'BTCUSDT,ETHUSDT'; overrides YAML/env)",
    )
    args = parser.parse_args()
    asyncio.run(_run_event_loop(args))


if __name__ == "__main__":
    main()
