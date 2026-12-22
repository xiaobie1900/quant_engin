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
