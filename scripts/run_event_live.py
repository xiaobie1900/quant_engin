"""Live Shadow Dry-Run & Gate API v4 execution loop for ec_v1 15m Event Contracts."""

import argparse
from decimal import Decimal
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.adapters.notifier import ConsoleNotifier, FeishuNotifier, TelegramNotifier
from quant_engine.adapters.rich_kline_fetcher import RichKlineFetcher
from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import EventSettlementTrack, ONE
from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
from quant_engine.storage.event_sqlite_store import (
    EventRunRecord,
    EventSignalAuditRecord,
    EventSQLiteStore,
)
from quant_engine.strategy.event_contract.config import EventStrategyConfig
from quant_engine.strategy.event_contract.engine import EventContractEngine
from quant_engine.strategy.event_contract.factors import EventFactorExtractor


def _build_notifiers(cfg: AppConfig) -> list:
    out: list = [ConsoleNotifier()]
    if cfg.notifier.feishu_webhook_url:
        out.append(FeishuNotifier(cfg.notifier.feishu_webhook_url, cfg.proxy))
    if cfg.notifier.telegram_bot_token and cfg.notifier.telegram_chat_id:
        out.append(TelegramNotifier(cfg.notifier.telegram_bot_token, cfg.notifier.telegram_chat_id, cfg.proxy))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ec_v1 live Shadow Dry-Run / Gate API v4 Event Contract engine.")
    parser.add_argument("--params-json", type=str, default=None, help="Path to EventStrategyConfig JSON snapshot")
    parser.add_argument("--window-minutes", type=int, default=None, choices=[5, 15], help="Override event window (5 or 15)")
    parser.add_argument("--equity", type=str, default="1000", help="Shadow / live reference equity in USDT")
    parser.add_argument("--live", action="store_true", default=False, help="Enable Gate API v4 order submission (Testnet or Mainnet)")
    parser.add_argument("--testnet", action="store_true", default=False, help="Force Gate Testnet (api-testnet.gateapi.io) when --live is set")
    parser.add_argument("--mainnet", action="store_true", default=False, help="Force Gate Mainnet (api.gateio.ws) when --live is set")
    parser.add_argument("--once", action="store_true", default=False, help="Evaluate the latest completed window once and exit")
    parser.add_argument("--config", type=str, default=None)
    args = parser.parse_args()

    app_cfg = AppConfig.from_yaml(args.config) if args.config else AppConfig()
    if args.params_json and Path(args.params_json).exists():
        ev_cfg = EventStrategyConfig.model_validate(json.loads(Path(args.params_json).read_text(encoding="utf-8")))
    else:
        ev_cfg = EventStrategyConfig()
    if args.window_minutes is not None:
        ev_cfg = ev_cfg.model_copy(update={"window_minutes": args.window_minutes})

    use_testnet_override: bool | None = None
    if args.testnet:
        use_testnet_override = True
    elif args.mainnet:
        use_testnet_override = False
    creds = GateApiCredentials.from_gate_config(app_cfg.gate, use_testnet_override=use_testnet_override)
    dry_run = (not args.live) or not (creds.api_key and creds.api_secret)
    # Shadow Dry-Run and Gate Testnet both write to event_demo.db (continuous); only Gate Mainnet writes to event_mainnet.db
    env_mode = EnvMode.DEMO if (dry_run or creds.use_testnet) else EnvMode.MAINNET
    mode_label = "DRY_RUN_SHADOW" if dry_run else ("GATE_TESTNET_V4" if creds.use_testnet else "GATE_MAINNET_V4")
    session_id = f"ec_{env_mode.value.lower()}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    # DEMO/MAINNET store uses continuous monotonic timeline (no session-level isolation)
    event_store = EventSQLiteStore(app_cfg.storage.event_db_path_for(env_mode), env_mode=env_mode)
    event_store.save_run(
        EventRunRecord(
            run_id=session_id,
            env_mode=env_mode,
            name=f"ec_v1 {ev_cfg.window_minutes}m {mode_label}",
            horizon_mode=f"{ev_cfg.window_minutes}m",
            symbols=ev_cfg.symbols,
            settlement_track=ev_cfg.settlement_track.value,
            execution_mode=ev_cfg.execution_mode.value,
            sizing_mode=ev_cfg.sizing_mode.value,
            started_at=int(time.time() * 1000),
            params_json=json.dumps(ev_cfg.model_dump(mode="json"), ensure_ascii=False),
        )
    )

    executor = GateEventExecutor(credentials=creds, proxy_config=app_cfg.proxy)
    fetcher = RichKlineFetcher(proxy_config=app_cfg.proxy, concurrency=4)
    extractor = EventFactorExtractor()
    risk_gate = EventRiskGate(ev_cfg)
    notifiers = _build_notifiers(app_cfg)
    account = EventRiskAccountState(equity=Decimal(args.equity), peak_equity=Decimal(args.equity))

    print(
        f"[run_event_live] Started ec_v1 | run_id={session_id} | Mode={mode_label} | Endpoint={creds.effective_base_url} "
        f"| Horizon={ev_cfg.window_minutes}m | Track={ev_cfg.settlement_track.value} "
        f"| Policy={ev_cfg.execution_mode.value} | Symbols={ev_cfg.symbols}"
    )

    last_processed_window = 0
    w_ms = ev_cfg.window_minutes * 60_000
    while True:
        now_ms = int(time.time() * 1000)
        cur_window_start = (now_ms // w_ms) * w_ms
        if cur_window_start <= last_processed_window and not args.once:
            sleep_sec = max(1.0, (cur_window_start + w_ms - now_ms) / 1000.0 + 1.5)
            time.sleep(min(sleep_sec, 15.0))
            continue

        last_processed_window = cur_window_start
        risk_gate.on_new_window(account, cur_window_start)
        lookback_ms = max(ev_cfg.train_lookback_windows + 200, 1200) * w_ms
        start_ms = cur_window_start - lookback_ms
        end_ms = cur_window_start - 60_000

        ts_label = datetime.fromtimestamp(cur_window_start / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print(f"\n[run_event_live] Evaluating 15m window {ts_label}...")

        for sym in ev_cfg.symbols:
            try:
                spot_rows = fetcher.fetch_1m_range(sym, "spot", start_ms, end_ms)
                perp_rows = fetcher.fetch_1m_range(sym, "perp", start_ms, end_ms)
                if len(spot_rows) < 500:
                    continue
                import numpy as np

                def _to_np(rows: list) -> dict[str, np.ndarray]:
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

                ds = extractor.build_dataset(
                    sym,
                    _to_np(spot_rows),
                    _to_np(perp_rows),
                    knn_lookback_windows=ev_cfg.knn_lookback_windows,
                    knn_k=ev_cfg.knn_k,
                )
                if len(ds.window_start_indices) < 200:
                    continue
                eng = EventContractEngine(symbol=sym, params=ev_cfg.model_dump())
                # Fit on all completed windows prior to current
                eng.fit_from_dataset(ds, end_window_idx=len(ds.window_start_indices))

                last_idx = len(ds.spot_close) - 1
                fair_up = Decimal("0.50")
                if ev_cfg.settlement_track is EventSettlementTrack.TWAP_60S:
                    p_bsm = extractor.bsm_fair_prob_up(
                        float(ds.spot_close[last_idx]),
                        float(ds.spot_ohlc4[last_idx]),
                        float(ds.sigma_1m[last_idx]),
                        15.0,
                    )
                    fair_up = Decimal(f"{p_bsm:.4f}")

                quote = executor.build_shadow_quote_from_spot(
                    window_start_ts=cur_window_start,
                    window_end_ts=cur_window_start + w_ms,
                    ts_event=cur_window_start,
                    fair_prob_up=fair_up,
                    half_spread_taker=ev_cfg.taker_half_spread,
                )
                pred = eng._ensemble.predict_one(ds.bar_factors[last_idx])  # type: ignore[union-attr]
                plan = eng.policy.evaluate_entry(
                    symbol=sym,
                    minute_in_window=0,
                    quote=quote,
                    prob_up=pred.prob_up,
                    agreement=pred.agreement,
                    config=ev_cfg,
                    fee_model=eng.fee_model,
                )
                print(
                    f"  {sym:<8} | P_up={pred.prob_up:.3f} | Agg={pred.agreement:.2f} | "
                    f"Signal={plan.outcome.value if plan else 'PASS'}"
                )
                if plan is not None:
                    approval = risk_gate.evaluate(plan, account)
                    event_store.save_signal(
                        session_id,
                        EventSignalAuditRecord(
                            signal_id=plan.signal_id,
                            symbol=sym,
                            horizon_tag=f"{ev_cfg.window_minutes}m",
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
                            f"[ec_v1 {'DRY' if dry_run else 'LIVE'}] {sym} {ev_cfg.window_minutes}m {plan.outcome.value} "
                            f"@ {plan.limit_price} x {approval.shares}张 ({approval.stake_usdt}U) | {plan.rationale_summary}"
                        )
                        for ntf in notifiers:
                            try:
                                ntf.notify(msg)
                            except Exception:
                                pass
                        print(f"    -> Order result: {res.get('status')}")
            except Exception as exc:
                print(f"  [ERR] {sym}: {exc}")

        if args.once:
            break


if __name__ == "__main__":
    main()
