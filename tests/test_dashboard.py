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


def test_dashboard_computes_trade_margin_roi_from_entry_fills(tmp_path: Path) -> None:
    import json

    from quant_engine.domain.enums import CloseReason, OrderPurpose, OrderStatus, OrderType, Side
    from quant_engine.domain.models import FillEvent, RunRecord, TradeRecord

    bt_db = tmp_path / "backtest.db"
    store = SQLiteStore(bt_db)
    store.upsert_run(
        RunRecord(
            run_id="bt_roi_test",
            env_mode=EnvMode.BACKTEST,
            name="保证金收益率测试",
            symbol="ETHUSDT",
            started_at=1700006400000,
            params_json=json.dumps({"max_leverage": "5"}),
        )
    )
    # 2 ENTRY fills summing to notional 2000 * 1.5 + 2000 * 0.5 = 4000 U -> margin @ 5x = 800 U
    store.save_fill(
        FillEvent(
            client_order_id="ord_e1",
            exchange_order_id="ex_e1",
            position_id="pos_1",
            symbol="ETHUSDT",
            purpose=OrderPurpose.ENTRY,
            side=Side.LONG,
            order_type=OrderType.MARKET,
            expected_price=Decimal("2000"),
            fill_price=Decimal("2000"),
            quantity=Decimal("1.5"),
            fee=Decimal("1.2"),
            fee_asset="USDT",
            status=OrderStatus.FILLED,
            ts_event=1700006400000,
        ),
        run_id="bt_roi_test",
    )
    store.save_fill(
        FillEvent(
            client_order_id="ord_e2",
            exchange_order_id="ex_e2",
            position_id="pos_1",
            symbol="ETHUSDT",
            purpose=OrderPurpose.ENTRY,
            side=Side.LONG,
            order_type=OrderType.LIMIT,
            expected_price=Decimal("2000"),
            fill_price=Decimal("2000"),
            quantity=Decimal("0.5"),
            fee=Decimal("0.4"),
            fee_asset="USDT",
            status=OrderStatus.FILLED,
            ts_event=1700006700000,
        ),
        run_id="bt_roi_test",
    )
    # net_pnl = 80 U -> margin_roi_pct = 80 / 800 * 100 = 10.00%
    store.save_trade(
        TradeRecord(
            position_id="pos_1",
            symbol="ETHUSDT",
            side=Side.LONG,
            open_scenario="H2_L2_EMA",
            open_ts=1700006400000,
            close_ts=1700009000000,
            close_reason=CloseReason.LIMIT_TP,
            gross_pnl=Decimal("82.0"),
            total_fee=Decimal("2.0"),
            net_pnl=Decimal("80.0"),
            realized_r=Decimal("2.0"),
            mfe_r=Decimal("2.2"),
            mae_r=Decimal("-0.3"),
        ),
        run_id="bt_roi_test",
    )
    # Trade without ENTRY fill -> margin_roi_pct should be None
    store.save_trade(
        TradeRecord(
            position_id="pos_no_fill",
            symbol="ETHUSDT",
            side=Side.SHORT,
            open_scenario="MTR",
            open_ts=1700010000000,
            close_ts=1700012000000,
            close_reason=CloseReason.INITIAL_SL,
            gross_pnl=Decimal("-20.0"),
            total_fee=Decimal("1.0"),
            net_pnl=Decimal("-21.0"),
            realized_r=Decimal("-1.0"),
            mfe_r=Decimal("0.1"),
            mae_r=Decimal("-1.0"),
        ),
        run_id="bt_roi_test",
    )
    store.close()

    client = TestClient(create_app({EnvMode.BACKTEST: bt_db}))
    resp = client.get("/api/runs/bt_roi_test/detail?timeframe=5m")
    assert resp.status_code == 200
    trades = {t["position_id"]: t for t in resp.json()["trades"]}

    assert trades["pos_1"]["entry_notional"] == "4000.00"
    assert trades["pos_1"]["margin_used"] == "800.00"
    assert trades["pos_1"]["leverage"] == "5"
    assert trades["pos_1"]["margin_roi_pct"] == "10.00"

    assert trades["pos_no_fill"]["margin_used"] is None
    assert trades["pos_no_fill"]["margin_roi_pct"] is None


def test_dashboard_computes_order_notional_usdt(tmp_path: Path) -> None:
    from quant_engine.domain.enums import OrderPurpose, OrderStatus, OrderType, Side
    from quant_engine.domain.models import FillEvent, OrderSpec, RunRecord

    bt_db = tmp_path / "backtest.db"
    store = SQLiteStore(bt_db)
    store.upsert_run(
        RunRecord(
            run_id="bt_ord_usdt",
            env_mode=EnvMode.BACKTEST,
            name="委托单U本位测试",
            symbol="ETHUSDT",
            started_at=1700006400000,
        )
    )
    # 1. LIMIT order with price -> 2.0 * 2500 = 5000.00 U
    store.save_order(
        OrderSpec(
            client_order_id="ord_limit",
            position_id="pos_1",
            symbol="ETHUSDT",
            side=Side.LONG,
            purpose=OrderPurpose.LIMIT_TP,
            order_type=OrderType.LIMIT,
            quantity=Decimal("2.0"),
            price=Decimal("2500"),
            reduce_only=True,
            ts_event=1700006400000,
        ),
        run_id="bt_ord_usdt",
    )
    # 2. STOP_MARKET order with stop_price -> 1.5 * 1900 = 2850.00 U
    store.save_order(
        OrderSpec(
            client_order_id="ord_stop",
            position_id="pos_1",
            symbol="ETHUSDT",
            side=Side.SHORT,
            purpose=OrderPurpose.INITIAL_SL,
            order_type=OrderType.STOP_MARKET,
            quantity=Decimal("1.5"),
            stop_price=Decimal("1900"),
            reduce_only=True,
            ts_event=1700006500000,
        ),
        run_id="bt_ord_usdt",
    )
    # 3. MARKET order without price/stop_price -> falls back to actual fill price 2000 -> 1.25 * 2000 = 2500.00 U
    store.save_order(
        OrderSpec(
            client_order_id="ord_mkt",
            position_id="pos_1",
            symbol="ETHUSDT",
            side=Side.LONG,
            purpose=OrderPurpose.ENTRY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1.25"),
            ts_event=1700006400000,
        ),
        run_id="bt_ord_usdt",
    )
    store.save_fill(
        FillEvent(
            client_order_id="ord_mkt",
            exchange_order_id="ex_mkt",
            position_id="pos_1",
            symbol="ETHUSDT",
            purpose=OrderPurpose.ENTRY,
            side=Side.LONG,
            order_type=OrderType.MARKET,
            fill_price=Decimal("2000"),
            quantity=Decimal("1.25"),
            fee=Decimal("1.0"),
            fee_asset="USDT",
            status=OrderStatus.FILLED,
            ts_event=1700006400000,
        ),
        run_id="bt_ord_usdt",
    )
    store.close()

    client = TestClient(create_app({EnvMode.BACKTEST: bt_db}))
    resp = client.get("/api/runs/bt_ord_usdt/detail?timeframe=5m")
    assert resp.status_code == 200
    orders = {o["client_order_id"]: o for o in resp.json()["orders"]}

    assert orders["ord_limit"]["notional_usdt"] == "5000.00"
    assert orders["ord_stop"]["notional_usdt"] == "2850.00"
    assert orders["ord_mkt"]["notional_usdt"] == "2500.00"
    assert orders["ord_mkt"]["ref_price"] == "2000"


def test_dashboard_sorts_runs_by_execution_time_and_pairs_is_oos(tmp_path: Path) -> None:
    import json

    from quant_engine.domain.models import RunRecord

    bt_db = tmp_path / "backtest.db"
    store = SQLiteStore(bt_db)

    # Older execution on newer bar range (2026-06)
    store.upsert_run(
        RunRecord(
            run_id="bt_old_exec_new_bars",
            env_mode=EnvMode.BACKTEST,
            name="较早运行的2026行情回测",
            symbol="BTCUSDT",
            started_at=1780000000000,
            created_at=1700000001000,
        )
    )
    # Newer execution IS/OOS batch on older bar range (2025-12)
    store.upsert_run(
        RunRecord(
            run_id="bt_new_batch_is",
            env_mode=EnvMode.BACKTEST,
            name="最新批次 [IS 70%]",
            symbol="BTCUSDT",
            started_at=1765000000000,
            created_at=1700000005000,
            params_json=json.dumps({"batch_tag": "b2", "split_role": "IS"}),
        )
    )
    store.upsert_run(
        RunRecord(
            run_id="bt_new_batch_oos",
            env_mode=EnvMode.BACKTEST,
            name="最新批次 [OOS 30%]",
            symbol="BTCUSDT",
            started_at=1770000000000,
            created_at=1700000005000,
            params_json=json.dumps({"batch_tag": "b2", "split_role": "OOS"}),
        )
    )
    # Legacy run with created_at=None -> falls back to started_at
    store.upsert_run(
        RunRecord(
            run_id="bt_legacy_no_created_at",
            env_mode=EnvMode.BACKTEST,
            name="历史旧记录",
            symbol="BTCUSDT",
            started_at=1690000000000,
            created_at=None,
        )
    )
    store.close()

    client = TestClient(create_app({EnvMode.BACKTEST: bt_db}))
    runs = client.get("/api/runs").json()
    assert [r["run_id"] for r in runs] == [
        "bt_new_batch_oos",
        "bt_new_batch_is",
        "bt_old_exec_new_bars",
        "bt_legacy_no_created_at",
    ]


def test_dashboard_continuous_env_detail_merges_demo_restarts(tmp_path: Path) -> None:
    from quant_engine.domain.enums import OrderPurpose, OrderType, Side
    from quant_engine.domain.models import OrderSpec, RunRecord

    demo_db = tmp_path / "demo.db"
    store = SQLiteStore(demo_db)
    bars = _make_bars(10)
    # Simulate two separate demo restarts with overlapping bars and distinct orders
    store.upsert_run(
        RunRecord(
            run_id="demo_part_1",
            env_mode=EnvMode.DEMO,
            name="模拟盘1",
            symbol="BTCUSDT",
            started_at=bars[0].ts_open,
            created_at=1700001000000,
        )
    )
    store.save_bars_bulk(bars[:6], run_id="demo_part_1")
    store.save_order(
        OrderSpec(
            client_order_id="ord_demo_1",
            position_id="pos_d1",
            symbol="BTCUSDT",
            side=Side.LONG,
            purpose=OrderPurpose.ENTRY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("0.1"),
            price=Decimal("50000"),
            ts_event=bars[2].ts_open,
        ),
        run_id="demo_part_1",
    )

    store.upsert_run(
        RunRecord(
            run_id="demo_part_2",
            env_mode=EnvMode.DEMO,
            name="模拟盘2",
            symbol="BTCUSDT",
            started_at=bars[4].ts_open,
            created_at=1700002000000,
        )
    )
    store.save_bars_bulk(bars[4:], run_id="demo_part_2")
    store.save_order(
        OrderSpec(
            client_order_id="ord_demo_2",
            position_id="pos_d2",
            symbol="BTCUSDT",
            side=Side.SHORT,
            purpose=OrderPurpose.ENTRY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("0.2"),
            price=Decimal("50500"),
            ts_event=bars[8].ts_open,
        ),
        run_id="demo_part_2",
    )
    store.close()

    client = TestClient(create_app({EnvMode.DEMO: demo_db}))
    resp = client.get("/api/env/DEMO/detail?timeframe=5m&symbol=BTCUSDT")
    assert resp.status_code == 200
    detail = resp.json()
    assert detail["run"]["run_id"] == "demo_continuous"
    assert len(detail["bars"]) == 10  # Deduplicated across restarts
    assert {o["client_order_id"] for o in detail["orders"]} == {"ord_demo_1", "ord_demo_2"}

    # BACKTEST is rejected on /api/env/{mode}/detail
    assert client.get("/api/env/BACKTEST/detail").status_code == 400
