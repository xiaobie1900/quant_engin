import sqlite3
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.dashboard.app import create_app
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.domain.models import Bar, InstrumentSpec
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.scenarios.breakout_ail import BreakoutAILScenario


def _make_bars(count: int = 40) -> list[Bar]:
    bars: list[Bar] = []
    base = 1700006400000
    m5 = Timeframe.M5.interval_ms
    px = Decimal("50000")
    for i in range(count):
        delta = Decimal("260") if 15 <= i < 19 else Decimal("15")
        o = px
        c = px + delta
        bars.append(
            Bar(
                symbol="BTCUSDT",
                timeframe=Timeframe.M5,
                ts_open=base + i * m5,
                ts_close=base + (i + 1) * m5 - 1,
                open=o,
                high=max(o, c) + Decimal("30"),
                low=min(o, c) - Decimal("30"),
                close=c,
                volume=Decimal("100"),
            )
        )
        px = c
    return bars


def test_legacy_sqlite_migration_preserves_demo_data(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE bars_snapshot (
            symbol TEXT NOT NULL, timeframe TEXT NOT NULL, ts_open INTEGER NOT NULL,
            ts_close INTEGER NOT NULL, open TEXT NOT NULL, high TEXT NOT NULL,
            low TEXT NOT NULL, close TEXT NOT NULL, volume TEXT NOT NULL,
            is_closed INTEGER NOT NULL, PRIMARY KEY (symbol, timeframe, ts_open)
        );
        CREATE TABLE context_snapshots (
            snapshot_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, ts_event INTEGER NOT NULL,
            regime TEXT NOT NULL, htf_zones_json TEXT NOT NULL, indicators_json TEXT NOT NULL
        );
        CREATE TABLE signals (
            signal_id TEXT PRIMARY KEY, ts_event INTEGER NOT NULL, symbol TEXT NOT NULL,
            source TEXT NOT NULL, scenario_tag TEXT NOT NULL, plan_json TEXT NOT NULL,
            risk_decision TEXT NOT NULL, reject_reason TEXT NOT NULL
        );
        CREATE TABLE orders (
            client_order_id TEXT PRIMARY KEY, position_id TEXT NOT NULL, symbol TEXT NOT NULL,
            side TEXT NOT NULL, purpose TEXT NOT NULL, order_type TEXT NOT NULL,
            quantity TEXT NOT NULL, price TEXT, stop_price TEXT, reduce_only INTEGER NOT NULL,
            ts_event INTEGER NOT NULL
        );
        CREATE TABLE fills (
            id INTEGER PRIMARY KEY AUTOINCREMENT, client_order_id TEXT NOT NULL,
            exchange_order_id TEXT NOT NULL, position_id TEXT NOT NULL, symbol TEXT NOT NULL,
            purpose TEXT NOT NULL, side TEXT NOT NULL, order_type TEXT NOT NULL,
            expected_price TEXT, fill_price TEXT NOT NULL, slippage_bps TEXT NOT NULL,
            quantity TEXT NOT NULL, fee TEXT NOT NULL, fee_asset TEXT NOT NULL,
            status TEXT NOT NULL, ts_event INTEGER NOT NULL
        );
        CREATE TABLE trades (
            position_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, side TEXT NOT NULL,
            open_scenario TEXT NOT NULL, open_ts INTEGER NOT NULL, close_ts INTEGER NOT NULL,
            close_reason TEXT NOT NULL, gross_pnl TEXT NOT NULL, total_fee TEXT NOT NULL,
            net_pnl TEXT NOT NULL, realized_r TEXT NOT NULL, mfe_r TEXT NOT NULL, mae_r TEXT NOT NULL
        );
        INSERT INTO orders VALUES ('ord_legacy', 'pos_legacy', 'ETHUSDT', 'LONG', 'ENTRY', 'MARKET', '2.0', NULL, NULL, 0, 1700006400000);
        """
    )
    conn.commit()
    conn.close()

    store = SQLiteStore(db_file)
    runs = store.list_runs(env_mode=EnvMode.DEMO)
    assert len(runs) == 1
    assert runs[0].run_id == "demo_legacy"
    orders = store.list_orders("demo_legacy")
    assert len(orders) == 1
    assert orders[0].client_order_id == "ord_legacy"
    store.close()


def test_dashboard_isolates_multiple_backtest_rounds_and_three_dbs(tmp_path: Path) -> None:
    bt_db = tmp_path / "backtest.db"
    demo_db = tmp_path / "demo.db"
    live_db = tmp_path / "mainnet.db"

    bt_store = SQLiteStore(bt_db)
    inst = InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR")
    runner = BacktestRunner(inst, [BreakoutAILScenario()], store=bt_store)
    bars = _make_bars(40)

    r1 = runner.run(bars, run_name="第1轮回测")
    r2 = runner.run(bars, run_name="第2轮回测")
    assert r1.run_id != r2.run_id
    bt_store.close()

    # Seed an independent DEMO run in demo.db to verify physical 3-DB isolation
    from quant_engine.domain.models import RunRecord

    demo_store = SQLiteStore(demo_db)
    demo_store.upsert_run(
        RunRecord(
            run_id="demo_session_1",
            env_mode=EnvMode.DEMO,
            name="模拟盘测试",
            symbol="BTCUSDT",
            started_at=1700009999000,
        )
    )
    demo_store.close()

    client = TestClient(
        create_app(
            {
                EnvMode.BACKTEST: bt_db,
                EnvMode.DEMO: demo_db,
                EnvMode.MAINNET: live_db,
            }
        )
    )
    all_runs = client.get("/api/runs").json()
    assert len(all_runs) == 3

    bt_runs = client.get("/api/runs?env_mode=BACKTEST").json()
    assert len(bt_runs) == 2
    assert {r["run_id"] for r in bt_runs} == {r1.run_id, r2.run_id}

    demo_runs = client.get("/api/runs?env_mode=DEMO").json()
    assert len(demo_runs) == 1
    assert demo_runs[0]["run_id"] == "demo_session_1"

    live_runs = client.get("/api/runs?env_mode=MAINNET").json()
    assert live_runs == []

    resp_detail = client.get(f"/api/runs/{r1.run_id}/detail?timeframe=5m")
    assert resp_detail.status_code == 200
    detail = resp_detail.json()
    assert len(detail["bars"]) == 40
    assert detail["run"]["name"] == "第1轮回测"

    resp_html = client.get("/")
    assert resp_html.status_code == 200
    assert "Quant Engine" in resp_html.text

    resp_js = client.get("/static/lightweight-charts.standalone.production.js")
    assert resp_js.status_code == 200
