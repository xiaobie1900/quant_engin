"""Unit tests for Quant Engine Studio workbench APIs, async task manager, and live daemon."""

from decimal import Decimal
from pathlib import Path
import sys
import time
from typing import Any

from fastapi.testclient import TestClient

from quant_engine.config import AppConfig, BinanceConfig, NotifierConfig, StorageConfig
from quant_engine.dashboard.app import create_app
from quant_engine.dashboard.tasks import LiveDaemonController, WorkbenchTaskManager
from quant_engine.domain.enums import EnvMode, Timeframe
from quant_engine.domain.models import Bar, OrderSpec, ParamVersionRecord
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore


def _make_bars(symbol: str = "BTCUSDT", count: int = 80) -> list[Bar]:
    bars: list[Bar] = []
    base = 1700006400000
    m5 = Timeframe.M5.interval_ms
    px = Decimal("50000")
    for i in range(count):
        delta = Decimal("180") if (15 <= i < 20 or 55 <= i < 60) else Decimal("12")
        if i % 7 == 0:
            delta = -delta
        o = px
        c = px + delta
        bars.append(
            Bar(
                symbol=symbol,
                timeframe=Timeframe.M5,
                ts_open=base + i * m5,
                ts_close=base + (i + 1) * m5 - 1,
                open=o,
                high=max(o, c) + Decimal("25"),
                low=min(o, c) - Decimal("25"),
                close=c,
                volume=Decimal("120"),
            )
        )
        px = c
    return bars


def _wait_job(client: TestClient, job_id: str, timeout_s: float = 15.0) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s")


class _FakeFetcher:
    def __init__(self, bars: list[Bar]) -> None:
        self._bars = bars

    def fetch_klines(
        self, symbol: str, start_ms: int, end_ms: int, timeframe: Timeframe = Timeframe.M5
    ) -> list[Bar]:
        return list(self._bars)


class _FakeExecutor:
    def __init__(self) -> None:
        self.placed: list[OrderSpec] = []
        self.canceled: list[tuple[str, str]] = []

    def get_account_equity(self) -> Decimal:
        return Decimal("12345.67")

    def get_positions(self) -> list[Any]:
        return []

    def get_open_orders(self, symbol: str | None = None) -> list[OrderSpec]:
        return [o for o in self.placed if symbol is None or o.symbol == symbol]

    def place_order(self, order: OrderSpec) -> str:
        self.placed.append(order)
        return "EX_SMOKE_999"

    def cancel_order(self, symbol: str, client_order_id: str) -> None:
        self.canceled.append((symbol, client_order_id))
        self.placed = [o for o in self.placed if o.client_order_id != client_order_id]


def test_workbench_meta_masks_secrets_and_reports_parquet_cache(tmp_path: Path) -> None:
    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, _make_bars("BTCUSDT", 30))

    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        ),
        binance=BinanceConfig(
            api_key="SUPER_SECRET_KEY_1234",
            api_secret="TOP_SECRET_VALUE_9876",
            use_demo=True,
        ),
        notifier=NotifierConfig(
            feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/abcd5678",
        ),
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        resp = client.get("/api/workbench/meta")
        assert resp.status_code == 200
        body = resp.text
        assert "SUPER_SECRET_KEY_1234" not in body
        assert "TOP_SECRET_VALUE_9876" not in body
        assert "open.feishu.cn" not in body

        meta = resp.json()
        assert "pa_v2" in meta["strategies"]
        assert "pa_v2.1" in meta["strategies"]
        assert "pa_v1_mvp" not in meta["strategies"]
        assert "****1234" in meta["environment"]["binance_api_key_status"]
        assert "****9876" in meta["environment"]["binance_api_secret_status"]
        assert "****5678" in meta["environment"]["feishu_status"]

        btc_cache = next(item for item in meta["parquet_cache"] if item["symbol"] == "BTCUSDT")
        assert btc_cache["exists"] is True
        assert btc_cache["bar_count"] == 30


def test_backtest_job_execution_sse_and_db_persistence(tmp_path: Path) -> None:
    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, _make_bars("BTCUSDT", 80))

    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        )
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        # Invalid symbol rejected with 422
        bad = client.post("/api/jobs/backtest", json={"symbols": ["INVALIDUSDT"]})
        assert bad.status_code == 422

        # Submit compare backtest job
        resp = client.post(
            "/api/jobs/backtest",
            json={
                "symbols": ["BTCUSDT"],
                "mode": "compare",
                "compare_strategies": ["pa_v2", "pa_v2.1"],
                "exec_tf": "15m",
                "ctx_tf": "1h",
                "data_mode": "cache",
                "save_db": True,
            },
        )
        assert resp.status_code == 200
        job_id = resp.json()["job_id"]

        done = _wait_job(client, job_id)
        assert done["status"] == "SUCCEEDED", done.get("error")
        assert done["progress"] == 100
        assert len(done["result"]["run_ids"]) == 4  # 2 strategies * (IS + OOS)
        assert len(done["result"]["symbols"][0]["strategies"]) == 2

        # SSE stream replays completed job cleanly
        sse_resp = client.get(f"/api/jobs/{job_id}/stream")
        assert sse_resp.status_code == 200
        assert "event: snapshot" in sse_resp.text
        assert "event: done" in sse_resp.text

        # Persisted runs are visible via /api/runs
        runs = client.get("/api/runs?env_mode=BACKTEST").json()
        assert len(runs) == 4


def test_data_sync_and_smoke_test_jobs(tmp_path: Path) -> None:
    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    bars = _make_bars("BTCUSDT", 24)
    fake_exec = _FakeExecutor()

    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        ),
        binance=BinanceConfig(api_key="demo_key_1234", api_secret="demo_sec_5678", use_demo=True),
    )
    mgr = WorkbenchTaskManager(
        app_config=cfg,
        backtest_db_path=bt_db,
        fetcher_factory=lambda _c: _FakeFetcher(bars),  # type: ignore[arg-type]
        executor_factory=lambda _c: fake_exec,  # type: ignore[arg-type]
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg, task_manager=mgr)) as client:
        # 1. Data sync job
        sync_resp = client.post(
            "/api/jobs/data-sync",
            json={"symbols": ["BTCUSDT"], "mode": "refresh", "days": 7},
        )
        assert sync_resp.status_code == 200
        sync_done = _wait_job(client, sync_resp.json()["job_id"])
        assert sync_done["status"] == "SUCCEEDED", sync_done.get("error")
        assert sync_done["result"]["items"][0]["bars_total"] == 24

        # 2. Smoke test 5-step job
        smoke_resp = client.post("/api/jobs/smoke-test", json={"symbol": "BTCUSDT"})
        assert smoke_resp.status_code == 200
        smoke_done = _wait_job(client, smoke_resp.json()["job_id"])
        assert smoke_done["status"] == "SUCCEEDED", smoke_done.get("error")
        assert len(smoke_done["result"]["steps"]) == 5
        assert all(s["status"] == "OK" for s in smoke_done["result"]["steps"])
        assert len(fake_exec.canceled) == 1


def test_param_version_promotion_and_archival(tmp_path: Path) -> None:
    bt_db = tmp_path / "backtest.db"
    store = SQLiteStore(bt_db)
    store.save_param_version(
        ParamVersionRecord(
            version_id="pv_1",
            strategy_id="pa_v2",
            symbol="BTCUSDT",
            timeframe_pair="15m+1h",
            created_at=1000,
            params_json='{"min_clv": "0.60"}',
            status="SHADOW",
        )
    )
    store.save_param_version(
        ParamVersionRecord(
            version_id="pv_2",
            strategy_id="pa_v2",
            symbol="BTCUSDT",
            timeframe_pair="15m+1h",
            created_at=2000,
            params_json='{"min_clv": "0.65"}',
            status="SHADOW",
        )
    )
    store.close()

    with TestClient(create_app({EnvMode.BACKTEST: bt_db})) as client:
        r1 = client.post(
            "/api/param-versions/pv_1/status",
            json={"status": "ACTIVE", "notes": "Approved v1"},
        )
        assert r1.status_code == 200
        assert r1.json()["status"] == "ACTIVE"

        # Promoting pv_2 automatically archives pv_1 for same (strategy, symbol)
        r2 = client.post(
            "/api/param-versions/pv_2/status",
            json={"status": "ACTIVE", "notes": "Approved v2"},
        )
        assert r2.status_code == 200

        versions = {v["version_id"]: v for v in client.get("/api/param-versions").json()}
        assert versions["pv_2"]["status"] == "ACTIVE"
        assert versions["pv_1"]["status"] == "ARCHIVED"

        missing = client.post("/api/param-versions/nonexistent/status", json={"status": "ARCHIVED"})
        assert missing.status_code == 404


def test_live_daemon_start_status_and_stop(tmp_path: Path) -> None:
    bt_db = tmp_path / "backtest.db"
    controller = LiveDaemonController(
        project_root=tmp_path,
        command_builder=lambda _req: [
            sys.executable,
            "-u",
            "-c",
            "import time; print('[LIVE] 启动实时引擎 run_id=demo_test_999 started', flush=True); time.sleep(30)",
        ],
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, live_controller=controller)) as client:
        st0 = client.get("/api/live/status").json()
        assert st0["running"] is False

        start_resp = client.post(
            "/api/live/start",
            json={
                "warmup_bars": 200,
                "strategy": "pa_v2",
                "exec_tf": "15m",
                "ctx_tf": "1h",
            },
        )
        assert start_resp.status_code == 200
        assert start_resp.json()["running"] is True

        # Wait briefly for stdout line with run_id to be parsed
        deadline = time.time() + 5.0
        parsed_run_id = None
        while time.time() < deadline:
            st = client.get("/api/live/status").json()
            if st["run_id"] == "demo_test_999":
                parsed_run_id = st["run_id"]
                break
            time.sleep(0.05)
        assert parsed_run_id == "demo_test_999"
        log_msgs = [item["message"] for item in st["recent_logs"]]
        assert any("启动实时引擎" in m and "\ufffd" not in m for m in log_msgs)

        # Starting again while running returns 409
        dup = client.post("/api/live/start", json={})
        assert dup.status_code == 409

        stop_resp = client.post("/api/live/stop")
        assert stop_resp.status_code == 200
        assert stop_resp.json()["running"] is False


def test_live_daemon_supports_risk_and_strategy_levels(tmp_path: Path) -> None:
    from quant_engine.dashboard.schemas import LiveDaemonStartRequest
    from quant_engine.dashboard.tasks import LiveDaemonController, build_live_cli

    req_v21 = LiveDaemonStartRequest(
        warmup_bars=300,
        strategy="pa_v2.1",
        exec_tf="15m",
        ctx_tf="1h",
        risk_level="aggressive",
        strategy_level="conservative",
    )
    assert req_v21.ctx_tf is None
    assert req_v21.risk_level == "aggressive"
    assert req_v21.strategy_level == "conservative"

    cli = build_live_cli(req_v21)
    assert "--dry-run" not in cli
    assert "--ctx-tf" not in cli
    assert "--risk-level aggressive" in cli
    assert "--strategy-level conservative" in cli

    ctrl = LiveDaemonController(project_root=tmp_path, config_path="config/settings.example.yaml")
    cmd = ctrl._default_command_builder(req_v21)
    assert "--dry-run" not in cmd
    assert "--ctx-tf" not in cmd
    assert "--risk-level" in cmd and "aggressive" in cmd
    assert "--strategy-level" in cmd and "conservative" in cmd

    # Non-pa_v2.1 strategy normalizes strategy_level to None
    req_v2 = LiveDaemonStartRequest(
        strategy="pa_v2",
        exec_tf="15m",
        ctx_tf="1h",
        risk_level="moderate",
        strategy_level="aggressive",
    )
    assert req_v2.strategy_level is None
    assert "--strategy-level" not in build_live_cli(req_v2)
    assert "--risk-level moderate" in build_live_cli(req_v2)


def test_studio_static_assets_and_html_shell(tmp_path: Path) -> None:
    bt_db = tmp_path / "backtest.db"
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><html><head><title>Quant Engine Studio</title></head><body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, web_dist_dir=dist)) as client:
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        assert "Quant Engine Studio" in html_resp.text
        assert html_resp.headers.get("cache-control") == "no-cache"
        asset_resp = client.get("/assets/app.js")
        assert asset_resp.status_code == 200
        assert "console.log('ok')" in asset_resp.text


def test_pa_v2_1_single_tf_backtest_and_evolution_normalization(tmp_path: Path) -> None:
    from quant_engine.dashboard.schemas import BacktestJobRequest, EvolutionJobRequest
    from quant_engine.dashboard.tasks import build_backtest_cli, build_evolution_cli

    # 1. BacktestJobRequest strips ctx_tf for pa_v2.1 and omits --ctx-tf / --exec-tf when default
    bt_req = BacktestJobRequest(
        symbols=["BTCUSDT", "ETHUSDT"],
        mode="single",
        strategy="pa_v2.1",
        exec_tf=None,
        ctx_tf="1h",
    )
    assert bt_req.ctx_tf is None
    bt_cli = build_backtest_cli(bt_req)
    assert "--ctx-tf" not in bt_cli
    assert "--exec-tf" not in bt_cli
    assert "--strategy pa_v2.1" in bt_cli

    # 2. EvolutionJobRequest strips +ctx suffix for pa_v2.1
    evo_req = EvolutionJobRequest(
        symbols=["BTCUSDT"],
        strategy="pa_v2.1",
        tf_pairs=["5m+1h", "15m+1h", "15m+4h", "30m"],
    )
    assert evo_req.tf_pairs == ["5m", "15m", "30m"]
    evo_cli = build_evolution_cli(evo_req)
    assert "--strategy pa_v2.1" in evo_cli
    assert "+1h" not in evo_cli
    assert "--tf-pairs 5m 15m 30m" in evo_cli

    # 3. End-to-end pa_v2.1 single-TF backtest resolves per-symbol default exec_tf (BTC 15m, ETH 30m)
    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, _make_bars("BTCUSDT", 80))
    ParquetBarStore(pq_dir).write_bars("ETHUSDT", Timeframe.M5, _make_bars("ETHUSDT", 80))
    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        )
    )
    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        meta = client.get("/api/workbench/meta").json()
        assert meta["default_strategy"] == cfg.strategy.default_strategy_id
        assert "pa_v2.1" in meta["single_tf_strategies"]
        assert meta["strategy_exec_tfs"]["pa_v2.1:BTCUSDT"] == "1h"
        assert meta["strategy_exec_tfs"]["pa_v2.1:ETHUSDT"] == "1h"
        assert meta["strategy_exec_tfs_multi"]["pa_v2.1:BTCUSDT"] == ["30m", "1h", "4h"]
        assert meta["strategy_exec_tfs_multi"]["pa_v2.1:ETHUSDT"] == ["1h", "4h"]
        assert meta["strategy_exec_tfs_multi"]["pa_v2.1:XAUUSDT"] == ["4h", "1d"]
        assert meta["strategy_exec_tfs_multi"]["pa_v2.1:XAGUSDT"] == ["1h", "4h"]

        resp = client.post(
            "/api/jobs/backtest",
            json={
                "symbols": ["BTCUSDT", "ETHUSDT"],
                "mode": "single",
                "strategy": "pa_v2.1",
                "exec_tf": None,
                "ctx_tf": "1h",
                "data_mode": "cache",
                "save_db": False,
            },
        )
        assert resp.status_code == 200
        snap = resp.json()
        assert snap["params"]["ctx_tf"] is None
        assert "--ctx-tf" not in snap["cli_command"]
        done = _wait_job(client, snap["job_id"])
        assert done["status"] == "SUCCEEDED", done.get("error")
        tf_by_sym = {
            item["symbol"]: item["strategies"][0]["timeframe_pair"]
            for item in done["result"]["symbols"]
        }
        assert tf_by_sym == {"BTCUSDT": "30m,1h,4h", "ETHUSDT": "1h,4h"}


def test_backtest_local_cache_recent_days_slicing(tmp_path: Path) -> None:
    # Create 40 days of 5m bars (288 bars/day -> use 10 days = 2880 bars for fast test)
    bars_10d = _make_bars("BTCUSDT", 288 * 10)
    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, bars_10d)

    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        )
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        # 1. Request recent 3 days from local cache
        r_3d = client.post(
            "/api/jobs/backtest",
            json={
                "symbols": ["BTCUSDT"],
                "mode": "single",
                "strategy": "pa_v2.1",
                "exec_tf": "15m",
                "data_mode": "cache",
                "days": 3,
                "save_db": False,
            },
        )
        assert r_3d.status_code == 200
        snap_3d = r_3d.json()
        assert "--days 3" in snap_3d["cli_command"]
        done_3d = _wait_job(client, snap_3d["job_id"])
        assert done_3d["status"] == "SUCCEEDED", done_3d.get("error")
        bars_used_3d = done_3d["result"]["symbols"][0]["bar_count"]
        assert 288 * 3 - 2 <= bars_used_3d <= 288 * 3 + 2

        # 2. Request full local cache (days=None)
        r_all = client.post(
            "/api/jobs/backtest",
            json={
                "symbols": ["BTCUSDT"],
                "mode": "single",
                "strategy": "pa_v2.1",
                "exec_tf": "15m",
                "data_mode": "cache",
                "days": None,
                "save_db": False,
            },
        )
        assert r_all.status_code == 200
        snap_all = r_all.json()
        assert "--days" not in snap_all["cli_command"]
        done_all = _wait_job(client, snap_all["job_id"])
        assert done_all["status"] == "SUCCEEDED", done_all.get("error")
        assert done_all["result"]["symbols"][0]["bar_count"] == len(bars_10d)


def test_app_config_from_yaml_env_precedence(tmp_path: Path, monkeypatch: Any) -> None:
    yaml_file = tmp_path / "settings.yaml"
    yaml_file.write_text(
        "proxy:\n  enabled: false\n  http_proxy: 'http://127.0.0.1:7890'\n  socks5_proxy: 'socks5://127.0.0.1:7891'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("QE_PROXY__ENABLED", "true")
    monkeypatch.setenv("QE_PROXY__SOCKS5_PROXY", "socks5://127.0.0.1:7897")

    cfg = AppConfig.from_yaml(yaml_file)
    assert cfg.proxy.enabled is True
    assert cfg.proxy.socks5_proxy == "socks5://127.0.0.1:7897"
    assert cfg.proxy.httpx_proxy_url == "socks5://127.0.0.1:7897"


def test_binance_history_fetcher_connect_error_includes_proxy_hint(monkeypatch: Any) -> None:
    import httpx
    import pytest
    from quant_engine.adapters.binance_history import BinanceHistoryFetcher
    from quant_engine.config import ProxyConfig

    class _FailClient:
        def __enter__(self) -> "_FailClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str, params: dict[str, Any] | None = None) -> Any:
            raise httpx.ConnectError("[WinError 10061] connection refused")

    fetcher = BinanceHistoryFetcher(
        proxy_config=ProxyConfig(enabled=True, socks5_proxy="socks5://127.0.0.1:7891")
    )
    monkeypatch.setattr(fetcher._http_factory, "create_sync_client", lambda _url: _FailClient())

    with pytest.raises(httpx.ConnectError, match="socks5://127.0.0.1:7891"):
        fetcher.fetch_klines("BTCUSDT", 1700000000000, 1700000300000, Timeframe.M5)


def test_risk_presets_resolution_and_backtest_job_levels(tmp_path: Path) -> None:
    import pytest

    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, _make_bars("BTCUSDT", 80))

    example_cfg = AppConfig.from_yaml("config/settings.example.yaml")
    assert set(example_cfg.all_risk_presets()) >= {"conservative", "moderate", "aggressive"}
    assert example_cfg.resolve_risk_config("conservative").risk_per_trade_pct == Decimal("0.005")
    assert example_cfg.resolve_risk_config("moderate").risk_per_trade_pct == Decimal("0.01")
    assert example_cfg.resolve_risk_config("aggressive").risk_per_trade_pct == Decimal("0.02")
    assert example_cfg.resolve_risk_config(None) == example_cfg.risk
    with pytest.raises(ValueError, match="Unsupported risk_level"):
        example_cfg.resolve_risk_config("yolo")

    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        )
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        meta = client.get("/api/workbench/meta").json()
        assert meta["risk_preset_order"] == ["conservative", "moderate", "aggressive"]
        assert meta["risk_presets"]["conservative"]["params"]["max_leverage"] == "3"
        assert meta["risk_presets"]["moderate"]["params"]["max_leverage"] == "5"
        assert meta["risk_presets"]["aggressive"]["params"]["max_leverage"] == "8"

        bad = client.post(
            "/api/jobs/backtest",
            json={"symbols": ["BTCUSDT"], "strategy": "pa_v2.1", "risk_level": "yolo"},
        )
        assert bad.status_code == 422

        for level, expected_risk, expected_lev in [
            ("conservative", "0.005", "3"),
            ("aggressive", "0.02", "8"),
        ]:
            resp = client.post(
                "/api/jobs/backtest",
                json={
                    "symbols": ["BTCUSDT"],
                    "mode": "single",
                    "strategy": "pa_v2.1",
                    "exec_tf": "15m",
                    "risk_level": level,
                    "data_mode": "cache",
                    "save_db": True,
                },
            )
            assert resp.status_code == 200
            snap = resp.json()
            assert f"--risk-level {level}" in snap["cli_command"]
            done = _wait_job(client, snap["job_id"])
            assert done["status"] == "SUCCEEDED", done.get("error")
            assert done["result"]["risk_level"] == level
            assert done["result"]["risk_config"]["risk_per_trade_pct"] == expected_risk
            assert done["result"]["risk_config"]["max_leverage"] == expected_lev

        runs = client.get("/api/runs?env_mode=BACKTEST").json()
        levels_in_runs = {r["params"].get("risk_level") for r in runs}
        assert {"conservative", "aggressive"}.issubset(levels_in_runs)


def test_pa_v2_1_strategy_profiles_and_backtest_job_levels(tmp_path: Path) -> None:
    import pytest

    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, _make_bars("BTCUSDT", 80))

    example_cfg = AppConfig.from_yaml("config/settings.example.yaml")
    profiles = example_cfg.strategy.all_strategy_profiles("pa_v2.1")
    assert set(profiles) == {"conservative", "moderate", "aggressive"}

    con_p = example_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", strategy_level="conservative")
    mod_p = example_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", strategy_level="moderate")
    agg_p = example_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", strategy_level="aggressive")
    assert con_p["signal_bar_clv_min"] == "0.62"
    assert con_p["partial_close_pct"] == "0.70"
    assert con_p["enable_breakout_pullback"] is False
    assert mod_p["signal_bar_clv_min"] == "0.58"
    assert mod_p["be_trigger_r"] == "1.60"
    assert agg_p["signal_bar_clv_min"] == "0.52"
    assert agg_p["enable_tr_fade"] is True

    # Default (None) still resolves per-symbol V3 active_snapshots + per-TF tf_params cleanly
    snap_p = example_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", strategy_level=None, exec_tf=Timeframe.H4)
    snap_1h = example_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", strategy_level=None, exec_tf=Timeframe.H1)
    assert snap_p["enable_h1_l1_tight"] is True
    assert snap_p["slow_ema_align_ema20"] is True
    assert snap_p["limit_entry_retrace"] == "0.18"
    assert snap_1h["slow_ema_period"] == 200
    assert snap_1h["min_ema_slope_atr"] == "0.05"

    with pytest.raises(ValueError, match="Unsupported strategy_level"):
        example_cfg.strategy.resolve_params("pa_v2.1", "BTCUSDT", strategy_level="yolo")

    cfg = AppConfig(
        storage=StorageConfig(
            backtest_db_path=bt_db,
            demo_db_path=tmp_path / "demo.db",
            mainnet_db_path=tmp_path / "mainnet.db",
            parquet_dir=pq_dir,
        )
    )

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        meta = client.get("/api/workbench/meta").json()
        assert meta["strategy_profile_order"] == ["conservative", "moderate", "aggressive"]
        v21_profiles = meta["strategy_profiles"]["pa_v2.1"]
        assert v21_profiles["conservative"]["params"]["partial_close_pct"] == "0.70"
        assert v21_profiles["moderate"]["params"]["be_trigger_r"] == "1.60"
        assert v21_profiles["aggressive"]["params"]["enable_tr_fade"] is True

        bad = client.post(
            "/api/jobs/backtest",
            json={"symbols": ["BTCUSDT"], "strategy": "pa_v2.1", "strategy_level": "yolo"},
        )
        assert bad.status_code == 422

        for level, expected_clv, expected_ts in [
            ("conservative", "0.62", 16),
            ("aggressive", "0.52", 28),
        ]:
            resp = client.post(
                "/api/jobs/backtest",
                json={
                    "symbols": ["BTCUSDT"],
                    "mode": "single",
                    "strategy": "pa_v2.1",
                    "exec_tf": "15m",
                    "risk_level": level,
                    "strategy_level": level,
                    "data_mode": "cache",
                    "save_db": True,
                },
            )
            assert resp.status_code == 200
            snap = resp.json()
            assert f"--risk-level {level}" in snap["cli_command"]
            assert f"--strategy-level {level}" in snap["cli_command"]
            done = _wait_job(client, snap["job_id"])
            assert done["status"] == "SUCCEEDED", done.get("error")
            assert done["result"]["strategy_level"] == level
            assert done["result"]["strategy_profile_params"]["signal_bar_clv_min"] == expected_clv
            assert done["result"]["strategy_profile_params"]["time_stop_bars"] == expected_ts

        runs = client.get("/api/runs?env_mode=BACKTEST").json()
        slevels = {r["params"].get("strategy_level") for r in runs}
        assert {"conservative", "aggressive"}.issubset(slevels)


def test_detect_system_proxy_ignores_standalone_no_proxy(monkeypatch) -> None:
    import urllib.request

    from quant_engine.adapters.network import HttpClientFactory
    from quant_engine.config import ProxyConfig, detect_system_proxy

    monkeypatch.setattr(urllib.request, "getproxies_environment", lambda: {"no": "localhost,127.0.0.1"})
    monkeypatch.setattr(
        urllib.request,
        "getproxies_registry",
        lambda: {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"},
        raising=False,
    )
    assert detect_system_proxy() == "http://127.0.0.1:7897"
    factory = HttpClientFactory(ProxyConfig(enabled=False))
    assert factory._resolved_proxy() == "http://127.0.0.1:7897"


def test_workbench_v2_champion_meta_and_multi_tf_jobs(tmp_path: Path) -> None:
    """Verify workbench meta exposes pa_champion/strategy_risks and API accepts comma-separated multi-TF exec_tf."""
    from quant_engine.dashboard.schemas import BacktestJobRequest, LiveDaemonStartRequest
    from quant_engine.dashboard.tasks import build_backtest_cli, build_live_cli

    # 1. Comma-separated multi-TF validation & deduplication
    bt_req = BacktestJobRequest(
        symbols=["BTCUSDT"],
        mode="single",
        strategy="pa_v2.1",
        exec_tf="5m, 15m, 5m",
        ctx_tf="1h",
    )
    assert bt_req.exec_tf == "5m,15m"
    assert bt_req.ctx_tf is None
    assert "--exec-tf 5m,15m" in build_backtest_cli(bt_req)

    live_req = LiveDaemonStartRequest(
        warmup_bars=3000,
        strategy="pa_v2.1",
        exec_tf="4h,1d",
    )
    assert live_req.exec_tf == "4h,1d"
    assert live_req.ctx_tf is None
    live_cli = build_live_cli(live_req)
    assert "--dry-run" not in live_cli
    assert "--exec-tf 4h,1d" in live_cli
    assert "--warmup-bars 3000" in live_cli

    # 2. Load actual settings.example.yaml and verify /api/workbench/meta & multi-TF backtest execution
    pq_dir = tmp_path / "parquet"
    bt_db = tmp_path / "backtest.db"
    ParquetBarStore(pq_dir).write_bars("BTCUSDT", Timeframe.M5, _make_bars("BTCUSDT", 80))

    yaml_path = Path(__file__).resolve().parents[1] / "config" / "settings.example.yaml"
    cfg = AppConfig.from_yaml(yaml_path)
    cfg.storage.parquet_dir = pq_dir
    cfg.storage.backtest_db_path = bt_db

    # Seed ACTIVE + ARCHIVED param_versions to verify metadata count
    st = SQLiteStore(bt_db)
    st.save_param_version(
        ParamVersionRecord(
            version_id="pa_v2_1_BTCUSDT_v1",
            strategy_id="pa_v2.1",
            symbol="BTCUSDT",
            timeframe_pair="4h",
            created_at=1000,
            params_json='{"entry_order_mode": "stop"}',
            status="ARCHIVED",
            notes="Archived V1",
        )
    )
    st.save_param_version(
        ParamVersionRecord(
            version_id="pa_v2_1_BTCUSDT_v2",
            strategy_id="pa_v2.1",
            symbol="BTCUSDT",
            timeframe_pair="4h",
            created_at=2000,
            params_json='{"entry_order_mode": "limit_pullback"}',
            status="ACTIVE",
            notes="Active V2",
        )
    )
    st.close()

    with TestClient(create_app({EnvMode.BACKTEST: bt_db}, app_config=cfg)) as client:
        meta = client.get("/api/workbench/meta").json()
        assert "strategy_risks" in meta
        v21_risk = meta["strategy_risks"]["pa_v2.1"]
        assert v21_risk["sizing_mode"] == "fractional_kelly"
        assert v21_risk["max_positions_per_symbol"] == 0
        assert v21_risk["max_positions_per_tf"] == 2
        assert v21_risk["tf_risk_multipliers"] == {"30m": "0.75", "1h": "0.45", "4h": "1.10", "1d": "0.90"}
        assert v21_risk["allow_hedge"] is True

        champ = meta["pa_champion"]
        assert champ["strategy_id"] == "pa_v2.1"
        assert set(champ["symbols"]) == {"BTCUSDT", "ETHUSDT", "XAUUSDT", "XAGUSDT"}
        assert champ["exec_tfs_by_symbol"]["BTCUSDT"] == ["30m", "1h", "4h"]
        assert champ["exec_tfs_by_symbol"]["ETHUSDT"] == ["1h", "4h"]
        assert champ["exec_tfs_by_symbol"]["XAUUSDT"] == ["4h", "1d"]
        assert champ["exec_tfs_by_symbol"]["XAGUSDT"] == ["1h", "4h"]
        assert champ["total_setup_count"] == 12
        assert champ["enabled_setup_count"] == 6
        assert champ["params"]["entry_order_mode"] == "limit_pullback"
        assert champ["params"]["limit_entry_retrace"] == "0.18"
        assert champ["tf_1h_params"]["slow_ema_period"] == 200
        assert champ["tf_30m_params"]["slow_ema_period"] == 400
        assert champ["active_version"]["version_id"] == "pa_v2_1_BTCUSDT_v2"
        assert champ["archived_version_count"] == 1

        # Invalid exec_tf rejected with 422
        bad = client.post(
            "/api/jobs/backtest",
            json={"symbols": ["BTCUSDT"], "strategy": "pa_v2.1", "exec_tf": "5m,99m"},
        )
        assert bad.status_code == 422

        # Real multi-TF "5m,15m" backtest succeeds and reports strategy-scoped Kelly risk_config
        ok = client.post(
            "/api/jobs/backtest",
            json={
                "symbols": ["BTCUSDT"],
                "mode": "single",
                "strategy": "pa_v2.1",
                "exec_tf": "5m,15m",
                "data_mode": "cache",
                "save_db": False,
            },
        )
        assert ok.status_code == 200
        done = _wait_job(client, ok.json()["job_id"])
        assert done["status"] == "SUCCEEDED", done.get("error")
        assert done["result"]["symbols"][0]["strategies"][0]["timeframe_pair"] == "5m,15m"
        assert done["result"]["risk_config"]["sizing_mode"] == "fractional_kelly"
        assert done["result"]["risk_config"]["max_positions_per_symbol"] == 0




