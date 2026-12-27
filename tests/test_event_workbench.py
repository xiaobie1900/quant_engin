"""Tests for dedicated EventSQLiteStore isolation semantics and Event Contract workbench APIs."""

from decimal import Decimal
import json
from pathlib import Path

from fastapi.testclient import TestClient

from quant_engine.config import AppConfig
from quant_engine.dashboard.app import create_app
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.event_models import (
    EventCloseReason,
    EventExecutionMode,
    EventOutcome,
    EventSettlementTrack,
    EventTradeRecord,
)
from quant_engine.storage.event_sqlite_store import (
    EventParamVersionRecord,
    EventRunRecord,
    EventSignalAuditRecord,
    EventSQLiteStore,
)


def _sample_trade(
    trade_id: str,
    *,
    symbol: str = "BTCUSDT",
    window_start_ts: int = 1_700_000_000_000,
    horizon_min: int = 15,
    net_pnl: str = "8.50",
    equity_after: str = "1008.50",
) -> EventTradeRecord:
    w_ms = horizon_min * 60_000
    return EventTradeRecord(
        trade_id=trade_id,
        symbol=symbol,
        window_start_ts=window_start_ts,
        window_end_ts=window_start_ts + w_ms,
        entry_ts=window_start_ts,
        exit_ts=window_start_ts + w_ms,
        minute_in_window=0,
        outcome=EventOutcome.UP,
        execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
        settlement_track=EventSettlementTrack.SPOT_INDEX,
        is_maker_entry=False,
        entry_price=Decimal("0.51"),
        exit_price=Decimal("1.00") if Decimal(net_pnl) > 0 else Decimal("0.00"),
        shares=Decimal("20"),
        stake_usdt=Decimal("10.20"),
        entry_fee_usdt=Decimal("0.35"),
        exit_fee_usdt=Decimal("0.00"),
        gross_pnl_usdt=Decimal("9.80") if Decimal(net_pnl) > 0 else Decimal("-10.20"),
        net_pnl_usdt=Decimal(net_pnl),
        roi_on_stake=Decimal("0.8333") if Decimal(net_pnl) > 0 else Decimal("-1.0000"),
        model_prob_win=Decimal("0.62"),
        net_ev_predicted=Decimal("0.09"),
        ladder_step=0,
        close_reason=EventCloseReason.EXPIRY_WIN if Decimal(net_pnl) > 0 else EventCloseReason.EXPIRY_LOSS,
        equity_after=Decimal(equity_after),
        regime_tag=f"{horizon_min}m",
    )


def test_event_sqlite_store_isolation_semantics(tmp_path: Path) -> None:
    # 1. BACKTEST must be session-isolated by run_id (can replay overlapping windows)
    bt_store = EventSQLiteStore(tmp_path / "event_backtest.db", env_mode=EnvMode.BACKTEST)
    try:
        assert not bt_store.is_continuous
        t1 = _sample_trade("t1", window_start_ts=1_700_000_000_000, net_pnl="8.50")
        t2 = _sample_trade("t1", window_start_ts=1_700_000_000_000, net_pnl="-10.20")
        bt_store.save_trades("bt_run_1", [t1])
        bt_store.save_trades("bt_run_2", [t2])

        r1_trades = bt_store.list_trades("bt_run_1")
        r2_trades = bt_store.list_trades("bt_run_2")
        assert len(r1_trades) == 1 and r1_trades[0].net_pnl_usdt == Decimal("8.50")
        assert len(r2_trades) == 1 and r2_trades[0].net_pnl_usdt == Decimal("-10.20")
    finally:
        bt_store.close()

    # 2. DEMO & MAINNET must NOT isolate by session (single continuous monotonic timeline)
    demo_store = EventSQLiteStore(tmp_path / "event_demo.db", env_mode=EnvMode.DEMO)
    try:
        assert demo_store.is_continuous
        t_a = _sample_trade("t_a", window_start_ts=1_700_000_000_000, equity_after="1008.50")
        t_b = _sample_trade("t_b", window_start_ts=1_700_000_900_000, equity_after="1017.00")
        # Two different process restart sessions write to the same continuous timeline
        demo_store.save_trades("session_restart_1", [t_a])
        demo_store.save_trades("session_restart_2", [t_b])
        # Duplicate natural key on restart must be deduplicated idempotently
        demo_store.save_trades("session_restart_3", [t_b])

        all_demo = demo_store.list_trades()
        assert len(all_demo) == 2
        assert [t.window_start_ts for t in all_demo] == [1_700_000_000_000, 1_700_000_900_000]
    finally:
        demo_store.close()


def test_dashboard_excludes_ec_v1_from_pa_and_serves_event_apis(tmp_path: Path) -> None:
    pa_dbs = {
        EnvMode.BACKTEST: tmp_path / "pa_bt.db",
        EnvMode.DEMO: tmp_path / "pa_demo.db",
        EnvMode.MAINNET: tmp_path / "pa_live.db",
    }
    ec_dbs = {
        EnvMode.BACKTEST: tmp_path / "ec_bt.db",
        EnvMode.DEMO: tmp_path / "ec_demo.db",
        EnvMode.MAINNET: tmp_path / "ec_live.db",
    }

    # Seed event backtest & demo continuous stores
    bt_store = EventSQLiteStore(ec_dbs[EnvMode.BACKTEST], env_mode=EnvMode.BACKTEST)
    bt_store.save_run(
        EventRunRecord(
            run_id="ec_dual_test",
            env_mode=EnvMode.BACKTEST,
            name="ec_v1 dual test",
            horizon_mode="dual_5m_15m",
            symbols=("BTCUSDT", "ETHUSDT"),
            settlement_track="SPOT_INDEX",
            execution_mode="anchor_5050_hold",
            sizing_mode="fixed_pct",
            started_at=1_700_000_000_000,
            finished_at=1_700_003_600_000,
            summary_json=json.dumps({"return_30d_equiv_pct": 120.5, "win_rate_pct": 60.0}),
        )
    )
    bt_store.save_trades(
        "ec_dual_test",
        [
            _sample_trade("tr1", symbol="BTCUSDT", horizon_min=5, net_pnl="5.00", equity_after="1005.00"),
            _sample_trade("tr2", symbol="ETHUSDT", horizon_min=15, net_pnl="9.00", equity_after="1014.00"),
        ],
    )
    bt_store.save_param_version(
        EventParamVersionRecord(
            version_id="ec_v_001",
            horizon_mode="dual_5m_15m",
            created_at=1_700_000_000_000,
            status="SHADOW",
            notes="initial",
        )
    )
    bt_store.close()

    demo_store = EventSQLiteStore(ec_dbs[EnvMode.DEMO], env_mode=EnvMode.DEMO)
    demo_store.save_signal(
        "sess_1",
        EventSignalAuditRecord(
            signal_id="sig_1",
            symbol="BTCUSDT",
            horizon_tag="15m",
            window_start_ts=1_700_000_000_000,
            ts_event=1_700_000_000_000,
            outcome="UP",
            model_prob_win=Decimal("0.61"),
            market_implied_prob=Decimal("0.51"),
            net_ev_per_share=Decimal("0.08"),
            decision="APPROVED",
        ),
    )
    demo_store.close()

    from quant_engine.config import StorageConfig

    test_cfg = AppConfig(storage=StorageConfig(parquet_dir=tmp_path / "empty_parquet"))
    app = create_app(pa_dbs, app_config=test_cfg, event_db_paths=ec_dbs)
    with TestClient(app) as client:
        # 1. PA workbench meta must NOT include ec_v1
        pa_meta = client.get("/api/workbench/meta")
        assert pa_meta.status_code == 200
        pa_data = pa_meta.json()
        assert "ec_v1" not in pa_data["strategies"]
        assert "pa_v2.1" in pa_data["strategies"]
        assert "pa_v2.1" in pa_data["pa_strategy_meta"]

        # 2. Event meta & session-isolated backtest runs
        ec_meta = client.get("/api/event/meta")
        assert ec_meta.status_code == 200
        assert ec_meta.json()["strategy_id"] == "ec_v1"

        ec_runs = client.get("/api/event/runs")
        assert ec_runs.status_code == 200
        assert len(ec_runs.json()) == 1
        assert ec_runs.json()[0]["run_id"] == "ec_dual_test"

        ec_detail = client.get("/api/event/runs/ec_dual_test/detail")
        assert ec_detail.status_code == 200
        d = ec_detail.json()
        assert d["is_continuous"] is False
        assert d["summary"]["total_trades"] == 2
        assert len(d["summary"]["by_horizon"]) == 2

        # 3. Event DEMO continuous timeline (no session split)
        ec_demo = client.get("/api/event/env/DEMO/detail")
        assert ec_demo.status_code == 200
        demo_d = ec_demo.json()
        assert demo_d["is_continuous"] is True
        assert len(demo_d["signals"]) == 1

        # 4. Event param version status promotion
        pv_resp = client.post(
            "/api/event/param-versions/ec_v_001/status",
            json={"status": "ACTIVE", "notes": "approved"},
        )
        assert pv_resp.status_code == 200
        assert pv_resp.json()["status"] == "ACTIVE"

        # 5. Independent Event Live daemon status
        ec_live = client.get("/api/event/live/status")
        assert ec_live.status_code == 200
        assert ec_live.json()["running"] is False

        # 6. Verify event async job worker signature matches WorkbenchTaskManager._spawn_job(job)
        import time

        job_resp = client.post(
            "/api/event/jobs/backtest",
            json={"horizon_mode": "15m", "symbols": ["BTCUSDT"], "days": 5, "save_db": False},
        )
        assert job_resp.status_code == 200
        job_id = job_resp.json()["job_id"]
        final_snap = None
        for _ in range(50):
            s = client.get(f"/api/jobs/{job_id}").json()
            if s["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                final_snap = s
                break
            time.sleep(0.05)
        assert final_snap is not None
        # Should never fail with TypeError (worker signature mismatch)
        assert not (final_snap.get("error") or "").startswith("TypeError:")


def test_shadow_auto_settlement_and_continuous_equity_recovery(tmp_path: Path) -> None:
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from run_event_live import _restore_continuous_account, settle_shadow_position
    from quant_engine.domain.event_models import EventSignalPlan
    from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
    from quant_engine.strategy.event_contract.config import EventStrategyConfig

    demo_store = EventSQLiteStore(tmp_path / "event_demo.db", env_mode=EnvMode.DEMO)
    try:
        cfg = EventStrategyConfig(window_minutes=5)
        gate = EventRiskGate(cfg)
        account = EventRiskAccountState(equity=Decimal("1000.00"), peak_equity=Decimal("1000.00"))

        def _make_pos(sig_id: str, start_ts: int, start_px: float) -> dict:
            plan = EventSignalPlan(
                signal_id=sig_id,
                symbol="BTCUSDT",
                window_start_ts=start_ts,
                window_end_ts=start_ts + 300_000,
                ts_event=start_ts,
                minute_in_window=0,
                outcome=EventOutcome.UP,
                execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
                settlement_track=EventSettlementTrack.SPOT_INDEX,
                is_maker_entry=False,
                limit_price=Decimal("0.51"),
                model_prob_win=Decimal("0.60"),
                market_implied_prob=Decimal("0.51"),
                net_ev_per_share=Decimal("0.07"),
                confidence_agreement=Decimal("1.00"),
            )
            return {
                "plan": plan,
                "horizon_tag": "5m",
                "window_end_ts": plan.window_end_ts,
                "entry_price": Decimal("0.51"),
                "shares": Decimal("20"),
                "stake_usdt": Decimal("10.20"),
                "entry_fee_usdt": Decimal("0.35"),
                "ladder_step": 0,
                "start_spot_price": start_px,
            }

        # 1. EXPIRY_WIN
        rec_win = settle_shadow_position(
            _make_pos("s_win", 1_700_000_000_000, 90000.0),
            end_spot_price=90050.0,
            account=account,
            risk_gate=gate,
        )
        assert rec_win.close_reason is EventCloseReason.EXPIRY_WIN
        assert rec_win.net_pnl_usdt == Decimal("9.45")
        assert account.equity == Decimal("1009.45")
        demo_store.save_trades("sess_1", [rec_win])

        # 2. EXPIRY_LOSS
        rec_loss = settle_shadow_position(
            _make_pos("s_loss", 1_700_000_300_000, 90050.0),
            end_spot_price=89990.0,
            account=account,
            risk_gate=gate,
        )
        assert rec_loss.close_reason is EventCloseReason.EXPIRY_LOSS
        assert rec_loss.net_pnl_usdt == Decimal("-10.55")
        assert account.equity == Decimal("998.90")
        demo_store.save_trades("sess_1", [rec_loss])

        # 3. EXPIRY_TIE_HALF
        rec_tie = settle_shadow_position(
            _make_pos("s_tie", 1_700_000_600_000, 89990.0),
            end_spot_price=89990.0,
            account=account,
            risk_gate=gate,
        )
        assert rec_tie.close_reason is EventCloseReason.EXPIRY_TIE_HALF
        assert rec_tie.exit_price == Decimal("0.50")
        demo_store.save_trades("sess_1", [rec_tie])

        # 4. Restart recovery restores latest equity & peak watermark seamlessly
        restored = _restore_continuous_account(demo_store, Decimal("1000.00"))
        assert restored.equity == rec_tie.equity_after
        assert restored.peak_equity == Decimal("1009.45")
    finally:
        demo_store.close()


def test_champion_version_archive_isolated_by_db_and_strategy(tmp_path: Path) -> None:
    from quant_engine.domain.models import ParamVersionRecord
    from quant_engine.storage.sqlite_store import SQLiteStore

    # 1. Event Contract DB: promoting new ec_v1 champion archives (never deletes) prior ec_v1 ACTIVE only
    ec_store = EventSQLiteStore(tmp_path / "event_backtest.db", env_mode=EnvMode.BACKTEST)
    try:
        ec_store.promote_champion_version(
            EventParamVersionRecord(
                version_id="ec_v1_old",
                strategy_id="ec_v1",
                horizon_mode="dual_5m_15m",
                created_at=1_700_000_000_000,
                notes="old ec champion",
            )
        )
        ec_store.promote_champion_version(
            EventParamVersionRecord(
                version_id="ec_v2_other",
                strategy_id="ec_v2",
                horizon_mode="dual_5m_15m",
                created_at=1_700_000_001_000,
                notes="different strategy must stay untouched",
            )
        )
        archived = ec_store.promote_champion_version(
            EventParamVersionRecord(
                version_id="ec_v1_new",
                strategy_id="ec_v1",
                horizon_mode="dual_5m_15m",
                created_at=1_700_000_002_000,
                notes="new ec champion",
            )
        )
        assert archived == ["ec_v1_old"]
        all_ec = {pv.version_id: pv for pv in ec_store.list_param_versions()}
        assert len(all_ec) == 3  # Never deleted
        assert all_ec["ec_v1_old"].status == "ARCHIVED"
        assert "归档" in all_ec["ec_v1_old"].notes
        assert all_ec["ec_v1_old"].saved_at_iso != ""
        assert all_ec["ec_v1_new"].status == "ACTIVE"
        assert all_ec["ec_v2_other"].status == "ACTIVE"
    finally:
        ec_store.close()

    # 2. Perpetual Contract DB: promoting new pa_v2.1 BTCUSDT archives prior pa_v2.1 BTCUSDT only
    pa_store = SQLiteStore(tmp_path / "backtest.db")
    try:
        pa_store.promote_param_version(
            ParamVersionRecord(
                version_id="pa21_btc_old",
                strategy_id="pa_v2.1",
                symbol="BTCUSDT",
                timeframe_pair="1h",
                created_at=1_700_000_000_000,
                params_json='{"min_sl_atr": "3.0"}',
                source_experiment_id="exp1",
                status="ACTIVE",
                notes="old btc champ",
            )
        )
        pa_store.promote_param_version(
            ParamVersionRecord(
                version_id="pa2_btc_other",
                strategy_id="pa_v2",
                symbol="BTCUSDT",
                timeframe_pair="15m+1h",
                created_at=1_700_000_001_000,
                params_json="{}",
                source_experiment_id="exp2",
                status="ACTIVE",
                notes="pa_v2 must stay untouched",
            )
        )
        pa_archived = pa_store.promote_param_version(
            ParamVersionRecord(
                version_id="pa21_btc_new",
                strategy_id="pa_v2.1",
                symbol="BTCUSDT",
                timeframe_pair="1h",
                created_at=1_700_000_002_000,
                params_json='{"min_sl_atr": "3.2"}',
                source_experiment_id="exp3",
                status="ACTIVE",
                notes="new btc champ",
            )
        )
        assert pa_archived == ["pa21_btc_old"]
        all_pa = {pv.version_id: pv for pv in pa_store.list_param_versions()}
        assert len(all_pa) == 3  # Never deleted
        assert all_pa["pa21_btc_old"].status == "ARCHIVED"
        assert "归档" in all_pa["pa21_btc_old"].notes
        assert all_pa["pa21_btc_new"].status == "ACTIVE"
        assert all_pa["pa2_btc_other"].status == "ACTIVE"
    finally:
        pa_store.close()


def test_build_event_backtest_cli_reflects_all_options() -> None:
    from quant_engine.dashboard.event_tasks import build_event_backtest_cli
    from quant_engine.dashboard.schemas import EventBacktestJobRequest

    dual_req = EventBacktestJobRequest(
        horizon_mode="dual_5m_15m",
        symbols=["BTCUSDT", "ETHUSDT"],
        settlement_track="TWAP_60S",
        execution_mode="dynamic_edge_hold",
        sizing_mode="controlled_ladder",
        use_maker_entry=False,
        taker_half_spread=0.01,
        days=45,
        initial_equity=2500.0,
        min_prob_5m=0.59,
        min_prob_15m=0.61,
        min_ev=0.03,
        stake_pct_5m=0.012,
        stake_pct_15m=0.022,
        use_champion_preset=True,
        save_db=False,
    )
    cli_dual = build_event_backtest_cli(dual_req)
    assert "scripts/run_event_backtest.py" in cli_dual
    assert "evolve_dual_horizon.py" not in cli_dual
    for token in (
        "--horizon dual_5m_15m",
        "--symbols BTCUSDT,ETHUSDT",
        "--track TWAP_60S",
        "--mode dynamic_edge_hold",
        "--sizing controlled_ladder",
        "--days 45",
        "--initial-equity 2500.0",
        "--min-ev 0.03",
        "--min-prob-5m 0.59",
        "--stake-pct-5m 0.012",
        "--min-prob-15m 0.61",
        "--stake-pct-15m 0.022",
        "--taker --taker-half-spread 0.01",
        "--champion-preset",
        "--no-save-db",
    ):
        assert token in cli_dual

    single_req = EventBacktestJobRequest(
        horizon_mode="5m",
        symbols=["SOLUSDT"],
        use_maker_entry=True,
        use_champion_preset=False,
        save_db=True,
    )
    cli_5m = build_event_backtest_cli(single_req)
    assert "--horizon 5m" in cli_5m
    assert "--min-prob-5m" in cli_5m and "--min-prob-15m" not in cli_5m
    assert "--maker" in cli_5m and "--taker" not in cli_5m
    assert "--no-champion-preset" in cli_5m
    assert "--no-save-db" not in cli_5m


def test_champion_5m_factors_matches_validated_report() -> None:
    from quant_engine.dashboard.event_tasks import CHAMPION_15M_FACTORS, CHAMPION_5M_FACTORS

    assert len(CHAMPION_5M_FACTORS) == 17
    assert "F16_lorentzian_knn_prob" in CHAMPION_5M_FACTORS
    assert "F12_true_ofi_perp_minus_spot" not in CHAMPION_5M_FACTORS
    assert "F18_mkt_mr_30m_consensus" not in CHAMPION_5M_FACTORS
    assert "F19_idio_mr_30m_residual" not in CHAMPION_5M_FACTORS
    assert len(CHAMPION_15M_FACTORS) == 16
    assert "F12_true_ofi_perp_minus_spot" in CHAMPION_15M_FACTORS
    assert "F16_lorentzian_knn_prob" in CHAMPION_15M_FACTORS


def test_event_live_skip_preflight_passthrough() -> None:
    from quant_engine.dashboard.event_tasks import EventLiveDaemonController, build_event_live_cli
    from quant_engine.dashboard.schemas import EventLiveDaemonStartRequest

    ctrl = EventLiveDaemonController(project_root=".")
    req_default = EventLiveDaemonStartRequest(mode="shadow", horizon_mode="dual_5m_15m", equity=1000.0)
    assert "--skip-preflight" not in build_event_live_cli(req_default)
    assert "--skip-preflight" not in ctrl._default_command_builder(req_default)

    req_skip = EventLiveDaemonStartRequest(
        mode="shadow", horizon_mode="dual_5m_15m", equity=1000.0, skip_preflight=True
    )
    assert "--skip-preflight" in build_event_live_cli(req_skip)
    assert "--skip-preflight" in ctrl._default_command_builder(req_skip)


def _make_1m_kline(ts_open: int, close: float = 100.0) -> list:
    return [
        ts_open,
        str(close),
        str(close + 1.0),
        str(close - 1.0),
        str(close),
        "10.0",
        ts_open + 59_999,
        "1000.0",
        50,
        "5.0",
        "500.0",
    ]


def test_event_parquet_summary_and_bars_include_live_cache(tmp_path: Path) -> None:
    import time
    from quant_engine.config import StorageConfig
    from quant_engine.dashboard.event_tasks import get_event_parquet_summary
    from quant_engine.storage.event_parquet_store import EventParquetStore

    now_min = (int(time.time() * 1000) // 60_000) * 60_000
    step = 60_000
    pq_root = tmp_path / "parquet"
    main_dir = pq_root / "event_1m"
    live_dir = main_dir / ".live_cache"
    main_store = EventParquetStore(main_dir)
    live_store = EventParquetStore(live_dir)

    # Main archive lags 3 days behind; `.live_cache/` is up to 1 minute ago and overlaps 3 bars
    main_end = now_min - 3 * 86_400_000
    main_rows = [_make_1m_kline(main_end - i * step, 100.0) for i in range(9, -1, -1)]
    live_rows = [_make_1m_kline(main_end - 2 * step + i * step, 200.0) for i in range(5)]
    live_rows.append(_make_1m_kline(now_min - step, 250.0))
    main_store.write_raw_rows("BTCUSDT", "spot", main_rows)
    live_store.write_raw_rows("BTCUSDT", "spot", live_rows)

    summary = get_event_parquet_summary(pq_root, symbols=("BTCUSDT", "ETHUSDT"))
    btc_spot = summary[0]["spot"]
    assert btc_spot["exists"] is True
    assert btc_spot["source"] == "live_cache"
    # 10 main + 6 live with 3 overlapping -> 13 unique bars
    assert btc_spot["bar_count"] == 13
    assert btc_spot["main_bar_count"] == 10
    assert btc_spot["live_bar_count"] == 6
    assert btc_spot["last_ts"] == now_min - step
    assert btc_spot["lag_minutes"] < 10.0
    assert btc_spot["main_lag_minutes"] > 4000.0

    eth_spot = summary[1]["spot"]
    assert eth_spot["exists"] is False
    assert eth_spot["source"] == "none"

    # `/api/event/bars` must serve live_cache bars too
    pa_dbs = {
        EnvMode.BACKTEST: tmp_path / "pa_bt.db",
        EnvMode.DEMO: tmp_path / "pa_demo.db",
        EnvMode.MAINNET: tmp_path / "pa_live.db",
    }
    ec_dbs = {
        EnvMode.BACKTEST: tmp_path / "ec_bt.db",
        EnvMode.DEMO: tmp_path / "ec_demo.db",
        EnvMode.MAINNET: tmp_path / "ec_live.db",
    }
    cfg = AppConfig(storage=StorageConfig(parquet_dir=pq_root))
    app = create_app(pa_dbs, app_config=cfg, event_db_paths=ec_dbs)
    with TestClient(app) as client:
        resp = client.get(
            "/api/event/bars",
            params={"symbol": "BTCUSDT", "start_ts": now_min - 5 * step, "end_ts": now_min},
        )
        assert resp.status_code == 200
        bars = resp.json()["bars"]
        assert len(bars) == 1
        assert bars[0]["time"] == (now_min - step) // 1000
        assert bars[0]["close"] == 250.0


def test_event_data_sync_merges_live_cache_and_delta_without_overwrite(tmp_path: Path, monkeypatch) -> None:
    import threading
    import time
    from quant_engine.config import StorageConfig
    from quant_engine.dashboard import event_tasks
    from quant_engine.dashboard.schemas import EventDataSyncRequest
    from quant_engine.storage.event_parquet_store import EventParquetStore

    now_min = (int(time.time() * 1000) // 60_000) * 60_000
    step = 60_000
    pq_root = tmp_path / "parquet"
    main_store = EventParquetStore(pq_root / "event_1m")
    live_store = EventParquetStore(pq_root / "event_1m" / ".live_cache")

    # Main holds 10 bars ending 10 min ago; live_cache overlaps last 2 and adds 4 newer bars
    main_end = now_min - 10 * step
    main_store.write_raw_rows("BTCUSDT", "spot", [_make_1m_kline(main_end - i * step, 100.0) for i in range(9, -1, -1)])
    live_end = now_min - 6 * step
    live_store.write_raw_rows(
        "BTCUSDT",
        "spot",
        [_make_1m_kline(main_end - step + i * step, 200.0) for i in range(6)],
    )

    fetch_calls: list[tuple[int, int]] = []

    class _FakeFetcher:
        def __init__(self, **kwargs) -> None:
            pass

        def fetch_1m_range(self, symbol: str, market: str, start_ms: int, end_ms: int) -> list:
            fetch_calls.append((start_ms, end_ms))
            out = []
            cur = start_ms
            while cur <= end_ms:
                out.append(_make_1m_kline(cur, 300.0))
                cur += step
            return out

    monkeypatch.setattr(event_tasks, "RichKlineFetcher", _FakeFetcher)

    class _DummyJob:
        cancel_event = threading.Event()

    class _DummyMgr:
        def _append_log(self, job, msg, level="INFO") -> None:
            pass

        def _set_progress(self, job, pct) -> None:
            pass

        def _spawn_job(self, kind, title, params, cli, worker):
            return worker(_DummyJob())

    cfg = AppConfig(storage=StorageConfig(parquet_dir=pq_root))
    req = EventDataSyncRequest(symbols=["BTCUSDT"], days=1, markets=["spot"], concurrency=2)
    result = event_tasks.submit_event_data_sync_job(_DummyMgr(), cfg, req)

    # REST must start right AFTER live_cache tail (no re-fetch of live bars, no overwrite of main history)
    assert len(fetch_calls) == 1
    assert fetch_calls[0][0] == live_end + step
    btc_summary = next(item for item in result["summary"] if item["symbol"] == "BTCUSDT")
    assert btc_summary["spot"]["last_ts"] >= now_min - step
    assert result["synced"] == [{"symbol": "BTCUSDT", "market": "spot", "bar_count": 19}]
    persisted = main_store.read_numpy("BTCUSDT", "spot")
    assert len(persisted["ts_open"]) == 19
    assert int(persisted["ts_open"][0]) == main_end - 9 * step
    assert float(persisted["close"][0]) == 100.0
    assert float(persisted["close"][-1]) == 300.0


def test_restore_continuous_account_preserves_daily_halt_and_resets_next_utc_day(tmp_path: Path) -> None:
    import sys
    from datetime import datetime, timezone

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from run_event_live import _restore_continuous_account

    demo_store = EventSQLiteStore(tmp_path / "event_demo.db", env_mode=EnvMode.DEMO)
    try:
        d1_ts = int(datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
        d2_ts = int(datetime(2026, 12, 23, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
        d2_later_ts = int(datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
        d3_ts = int(datetime(2026, 12, 24, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)

        # Day 1 ends at 1000.00; Day 2 loses 55.00 (-5.5% >= 5.0%) -> must halt on same UTC day restart
        demo_store.save_trades(
            "s1",
            [
                _sample_trade("t_d1", window_start_ts=d1_ts, net_pnl="0.00", equity_after="1000.00"),
                _sample_trade("t_d2", window_start_ts=d2_ts, net_pnl="-55.00", equity_after="945.00"),
            ],
        )

        same_day = _restore_continuous_account(
            demo_store,
            Decimal("1000.00"),
            as_of_ts_ms=d2_later_ts,
            daily_loss_limit_pct=Decimal("0.05"),
        )
        assert same_day.current_day_utc == "2026-12-23"
        assert same_day.day_start_equity == Decimal("1000.00")
        assert same_day.equity == Decimal("945.00")
        assert same_day.daily_halted is True

        # Next UTC day starts fresh from 945.00 with daily_halted=False
        next_day = _restore_continuous_account(
            demo_store,
            Decimal("1000.00"),
            as_of_ts_ms=d3_ts,
            daily_loss_limit_pct=Decimal("0.05"),
        )
        assert next_day.current_day_utc == "2026-12-24"
        assert next_day.day_start_equity == Decimal("945.00")
        assert next_day.equity == Decimal("945.00")
        assert next_day.daily_halted is False
    finally:
        demo_store.close()


def test_fit_pooled_event_ensemble_pools_multiple_symbols_and_respects_bounds() -> None:
    import numpy as np
    from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
    from quant_engine.strategy.event_contract.engine import fit_pooled_event_ensemble
    from quant_engine.strategy.event_contract.factors import EventFactorDataset

    rng = np.random.default_rng(42)
    step = 300_000
    n_win = 140
    base_ts = 1_700_000_000_000
    n_feat = len(ALL_EVENT_FACTORS)

    datasets: dict[str, EventFactorDataset] = {}
    for sym_idx, sym in enumerate(("BTCUSDT", "ETHUSDT")):
        n_bars = n_win + 2
        w_idx = np.arange(1, n_win + 1, dtype=np.int64)
        w_ts = np.array([base_ts + i * step for i in range(n_win)], dtype=np.int64)
        feats = rng.normal(0.0, 1.0, size=(n_bars, n_feat))
        # Strong linear signal in F02 so pooled model learns clean weights & non-collapsed Platt
        logits = 1.4 * feats[w_idx - 1, 1] + (0.05 * sym_idx)
        y = (logits > 0).astype(np.float64)
        zeros = np.zeros(n_bars, dtype=np.float64)
        datasets[sym] = EventFactorDataset(
            symbol=sym,
            window_minutes=5,
            ts_open=np.arange(n_bars, dtype=np.int64) * 60_000,
            spot_open=zeros,
            spot_high=zeros,
            spot_low=zeros,
            spot_close=zeros,
            spot_vol=zeros,
            spot_taker_buy_vol=zeros,
            spot_ohlc4=zeros,
            perp_close=zeros,
            perp_vol=zeros,
            perp_taker_buy_vol=zeros,
            sigma_1m=zeros,
            factor_names=ALL_EVENT_FACTORS,
            bar_factors=feats,
            window_start_indices=w_idx,
            window_start_ts=w_ts,
            window_end_ts=w_ts + step,
            y_up_spot=y,
            y_up_twap=y,
            strike_spot=np.zeros(n_win, dtype=np.float64),
            strike_twap=np.zeros(n_win, dtype=np.float64),
        )

    cfg = EventStrategyConfig(
        window_minutes=5,
        weight_logistic=1.0,
        weight_gated=0.0,
        weight_gbdt=0.0,
        l2_reg=20.0,
        calibration_method="platt",
    )
    # Train on first 110 windows per symbol -> 220 pooled samples (single symbol would fail min_samples=200!)
    model, sample_count = fit_pooled_event_ensemble(
        datasets,
        cfg,
        train_start_ts=base_ts,
        train_end_ts=base_ts + 109 * step,
        active_symbols=("BTCUSDT", "ETHUSDT"),
        min_samples=200,
    )
    assert model is not None
    assert sample_count == 220
    assert "platt(" in model.calibration_summary()
    # Directionally strong positive vs negative signal must separate cleanly
    x_pos = np.zeros(n_feat)
    x_pos[1] = 2.0
    x_neg = np.zeros(n_feat)
    x_neg[1] = -2.0
    assert model.predict_one(x_pos).prob_up > 0.65
    assert model.predict_one(x_neg).prob_up < 0.35


def test_restore_continuous_account_preserves_settlement_order_on_tie_timestamps(tmp_path: Path) -> None:
    """Simultaneous multi-symbol settlements with identical exit_ts must restore in rowid order, not UUID order."""
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from run_event_live import _restore_continuous_account

    demo_store = EventSQLiteStore(tmp_path / "event_demo.db", env_mode=EnvMode.DEMO)
    try:
        t_start = 1_700_000_000_000
        t_end = t_start + 300_000
        # First settled trade has lexicographically LARGER trade_id ("ev_zzz"); second has SMALLER ("ev_aaa")
        t1 = _sample_trade(
            "ev_zzz_first",
            symbol="SOLUSDT",
            window_start_ts=t_start,
            horizon_min=5,
            net_pnl="9.86",
            equity_after="1009.86",
        )
        t2 = _sample_trade(
            "ev_aaa_second",
            symbol="BNBUSDT",
            window_start_ts=t_start,
            horizon_min=5,
            net_pnl="9.86",
            equity_after="1019.72",
        )
        assert t1.exit_ts == t2.exit_ts == t_end

        demo_store.save_trades("sess_1", [t1], session_id="sess_1")
        demo_store.save_trades("sess_1", [t2], session_id="sess_1")

        listed = demo_store.list_trades()
        assert [t.trade_id for t in listed] == ["ev_zzz_first", "ev_aaa_second"]

        restored = _restore_continuous_account(demo_store, Decimal("1000.00"), as_of_ts_ms=t_end + 60_000)
        assert restored.equity == Decimal("1019.72")
        assert restored.peak_equity == Decimal("1019.72")
    finally:
        demo_store.close()


def test_live_rank_and_approve_top_ev_global_cap_and_stale_guard() -> None:
    """Live approval helper must pick Top-EV symbols, enforce global open risk cap, and guard stale windows."""
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from run_event_live import is_stale_entry_window, rank_and_approve_horizon_candidates
    from quant_engine.domain.event_models import EventSignalPlan, EventSizingMode
    from quant_engine.risk.event_gate import EventRiskAccountState, EventRiskGate
    from quant_engine.strategy.event_contract.config import EventStrategyConfig

    cur_ts = 1_700_000_400_000

    def _cand(sym: str, ev: str, prob: str) -> dict:
        plan = EventSignalPlan(
            signal_id=f"sig_{sym}",
            symbol=sym,
            window_start_ts=cur_ts,
            window_end_ts=cur_ts + 300_000,
            ts_event=cur_ts,
            minute_in_window=0,
            outcome=EventOutcome.UP,
            execution_mode=EventExecutionMode.ANCHOR_5050_HOLD,
            settlement_track=EventSettlementTrack.SPOT_INDEX,
            is_maker_entry=False,
            limit_price=Decimal("0.51"),
            model_prob_win=Decimal(prob),
            market_implied_prob=Decimal("0.51"),
            net_ev_per_share=Decimal(ev),
            confidence_agreement=Decimal("1.00"),
        )
        return {"symbol": sym, "plan": plan}

    # 1. Top-EV ranking: DOGEUSDT (EV 0.12) must beat earlier-listed ETHUSDT (EV 0.06) when max_conc=1
    cfg = EventStrategyConfig(
        window_minutes=5,
        sizing_mode=EventSizingMode.FIXED_PCT,
        base_stake_pct=Decimal("0.01"),
        max_stake_pct=Decimal("0.02"),
        max_concurrent_correlated=1,
        max_window_portfolio_risk_pct=Decimal("0.048"),
    )
    gate = EventRiskGate(cfg)
    acc = EventRiskAccountState(equity=Decimal("1000"), peak_equity=Decimal("1000"))
    ladder_state = {"ladder_step": 0, "cooldown_remaining_windows": 0, "consecutive_losses": 0}

    decisions, open_risk = rank_and_approve_horizon_candidates(
        [_cand("ETHUSDT", "0.06", "0.59"), _cand("DOGEUSDT", "0.12", "0.65")],
        risk_gate=gate,
        account=acc,
        horizon_ladder_state=ladder_state,
        current_open_risk=Decimal("0"),
        max_open_risk=Decimal("48.00"),
        cur_boundary=cur_ts,
    )
    assert decisions[0][0]["symbol"] == "DOGEUSDT" and decisions[0][1].approved is True
    assert decisions[1][0]["symbol"] == "ETHUSDT" and decisions[1][1].reject_reason == "MAX_CORRELATED_CONCURRENT"
    assert open_risk > Decimal("0")

    # 2. Global open risk cap blocks order that pushes total 5m+15m open exposure above 4.8% (48U)
    decisions_cap, open_risk_cap = rank_and_approve_horizon_candidates(
        [_cand("BTCUSDT", "0.10", "0.63")],
        risk_gate=gate,
        account=acc,
        horizon_ladder_state=ladder_state,
        current_open_risk=Decimal("42.00"),
        max_open_risk=Decimal("48.00"),
        cur_boundary=cur_ts,
    )
    assert decisions_cap[0][1].approved is False
    assert decisions_cap[0][1].reject_reason == "GLOBAL_OPEN_RISK_CAP"
    assert open_risk_cap == Decimal("42.00")

    # 3. Stale entry window guard: allows 15s normal retrain lag, rejects 95s mid-window restart
    stale_ok, d1 = is_stale_entry_window(cur_ts, cur_ts + 15_000, 5, max_delay_s=45.0)
    stale_bad, d2 = is_stale_entry_window(cur_ts, cur_ts + 95_000, 5, max_delay_s=45.0)
    assert stale_ok is False and d1 == 15.0
    assert stale_bad is True and d2 == 95.0


def test_live_utc_schedule_and_disk_model_cache_roundtrip(tmp_path: Path) -> None:
    """Pooled model disk cache must hot-load within same UTC slot and invalidate on next slot or config drift."""
    import sys
    import numpy as np

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from run_event_live import (
        load_pooled_model_cache,
        retrain_schedule_slot,
        save_pooled_model_cache,
        should_retrain_on_utc_schedule,
    )
    from quant_engine.strategy.event_contract.config import EventStrategyConfig
    from quant_engine.strategy.event_contract.probability import EventProbabilityEnsemble

    cfg = EventStrategyConfig(
        window_minutes=5,
        retrain_interval_windows=2016,  # 7 days
        chronological_cal_split=True,
        center_prior_bias=True,
        weight_logistic=1.0,
        weight_gated=0.0,
        weight_gbdt=0.0,
    )
    rng = np.random.default_rng(99)
    X = rng.normal(0.0, 1.0, size=(200, len(cfg.enabled_factors)))
    y = (X[:, 1] > 0).astype(np.float64)
    model = EventProbabilityEnsemble(weight_logistic=1.0, weight_gated=0.0, weight_gbdt=0.0)
    model.fit(X, y, center_prior_bias=True)

    interval_ms = 2016 * 5 * 60_000
    t_slot_start = 2800 * interval_ms
    slot = retrain_schedule_slot(t_slot_start + 3_600_000, cfg)
    assert should_retrain_on_utc_schedule(slot, t_slot_start + 6 * 86_400_000, cfg) is False
    assert should_retrain_on_utc_schedule(slot, t_slot_start + interval_ms, cfg) is True

    cache_dir = tmp_path / ".model_cache"
    saved_path = save_pooled_model_cache(
        cache_dir,
        "5m",
        cfg,
        slot=slot,
        trained_at_ms=t_slot_start + 3_600_000,
        model=model,
        fit_meta={"samples": 200, "calibration": model.calibration_summary()},
    )
    assert saved_path.exists()

    # 1. Restart within same fixed UTC 7d slot -> cache HIT with identical predictions
    hit = load_pooled_model_cache(cache_dir, "5m", cfg, cur_boundary_ms=t_slot_start + 3 * 86_400_000)
    assert hit is not None
    hit_slot, loaded_model, hit_meta = hit
    assert hit_slot == slot
    assert hit_meta["samples"] == 200
    assert abs(loaded_model.predict_one(X[0]).prob_up - model.predict_one(X[0]).prob_up) < 1e-12

    # 2. Next UTC 7d slot -> cache MISS (triggers scheduled weekly retrain)
    assert load_pooled_model_cache(cache_dir, "5m", cfg, cur_boundary_ms=t_slot_start + interval_ms) is None

    # 3. Config drift (e.g. toggling center_prior_bias) -> cache MISS
    cfg_drift = cfg.model_copy(update={"center_prior_bias": False})
    assert load_pooled_model_cache(cache_dir, "5m", cfg_drift, cur_boundary_ms=t_slot_start + 3 * 86_400_000) is None
