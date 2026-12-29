"""Tests for unified PA + EC connectivity diagnostics, HTTP 418 ban parsing, and preflight gates."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx

from quant_engine.adapters.connectivity import (
    NetworkCheckReport,
    ProbeItem,
    diagnose_exception,
    diagnose_http_status,
    extract_binance_ban_info,
    format_preflight_failure_text,
)
from quant_engine.adapters.rich_kline_fetcher import RichKlineFetcher
from quant_engine.config import AppConfig, ProxyConfig
from quant_engine.dashboard.app import create_app
from quant_engine.domain.enums import EnvMode


def test_extract_binance_418_ban_info_and_diagnosis() -> None:
    raw = (
        '{"code":-1003,"msg":"Way too many requests; '
        'IP(50.7.158.114) banned until 1797785456779. '
        'Please use the websocket for live updates to avoid bans."}'
    )
    info = extract_binance_ban_info(raw, now_ms=1797781856779)
    assert info is not None
    assert info["banned_ip"] == "50.7.158.114"
    assert info["until_ms"] == 1797785456779
    assert info["until_cst"] == "2026-12-21 00:50:56 CST"
    assert info["remaining_minutes"] == 60

    reason, suggestion = diagnose_http_status(418, raw, "https://fapi.binance.com/fapi/v1/klines", now_ms=1797781856779)
    assert "50.7.158.114" in reason
    assert "2026-12-21 00:50:56 CST" in reason
    assert "切换 VPN" in suggestion


def test_diagnose_other_http_statuses_and_proxy_errors() -> None:
    r429, s429 = diagnose_http_status(429, "Too many requests", "https://api.binance.com")
    assert "429" in r429 and "限流" in s429

    r451, s451 = diagnose_http_status(451, "Service unavailable from restricted location", "https://fapi.binance.com")
    assert "451" in r451 and "地区" in s451

    r401, s401 = diagnose_http_status(401, "INVALID_KEY", "https://api.gateio.ws")
    assert "401" in r401 and "API Key" in s401

    exc = httpx.ConnectError("Connection refused")
    reason, suggestion = diagnose_exception(
        exc,
        ProxyConfig(enabled=True, http_proxy="http://127.0.0.1:7890"),
        "https://fapi.binance.com",
    )
    assert "显式代理" in reason and "QE_PROXY__ENABLED" in suggestion


def test_rich_kline_fetcher_fails_fast_on_418_without_retry(monkeypatch: Any) -> None:
    assert 418 not in RichKlineFetcher.RETRYABLE
    calls = 0

    class _FakeResp:
        status_code = 418
        text = '{"code":-1003,"msg":"Way too many requests; IP(1.2.3.4) banned until 1797785456779."}'
        headers: dict[str, str] = {}
        request = httpx.Request("GET", "https://fapi.binance.com/fapi/v1/klines")

    class _FakeClient:
        async def get(self, endpoint: str, params: dict[str, Any] | None = None) -> _FakeResp:
            nonlocal calls
            calls += 1
            return _FakeResp()

    fetcher = RichKlineFetcher()
    sem = asyncio.Semaphore(1)
    try:
        asyncio.run(fetcher._fetch_chunk(_FakeClient(), sem, "/fapi/v1/klines", "BTCUSDT", 0, 60_000, 100))  # type: ignore[arg-type]
        assert False, "Expected RuntimeError on HTTP 418"
    except RuntimeError as exc:
        assert "1.2.3.4" in str(exc)
        assert "2026-12-21 00:50:56 CST" in str(exc)
    assert calls == 1


class _FakeDaemon:
    def __init__(self) -> None:
        self.started = 0

    def status(self) -> dict[str, Any]:
        return {"running": self.started > 0, "pid": 123 if self.started else None, "recent_logs": []}

    def start(self, req: Any) -> dict[str, Any]:
        self.started += 1
        return {"running": True, "pid": 123, "cli_command": "fake", "recent_logs": []}

    def stop(self) -> dict[str, Any]:
        return {"running": False, "pid": None, "recent_logs": []}

    def shutdown(self) -> None:
        pass


def test_dashboard_network_check_and_preflight_blocks_start(tmp_path: Path) -> None:
    blocker = ProbeItem(
        key="binance_perp_rest",
        name="币安永续主网 REST",
        scope="common",
        url="https://fapi.binance.com/fapi/v1/klines",
        required_for=["pa_dry_run", "ec_shadow"],
        status="FAIL",
        http_status=418,
        duration_ms=250,
        detail="HTTP 418 异常",
        error_reason="IP 50.7.158.114 被币安临时封禁",
        suggestion="立即切换代理节点",
    )
    bad_report = NetworkCheckReport(
        checked_at_ms=1797781856779,
        proxy_mode="system",
        proxy_url="http://127.0.0.1:7890",
        exit_ip="50.7.158.114",
        items=[blocker],
        overall_status="FAIL",
        blocking_errors=[blocker.error_reason],
    )
    txt = format_preflight_failure_text("ec_shadow", bad_report, [blocker])
    assert "50.7.158.114" in txt and "立即切换代理节点" in txt

    pa_daemon = _FakeDaemon()
    ec_daemon = _FakeDaemon()

    app = create_app(
        db_paths={EnvMode.BACKTEST: tmp_path / "pa_bt.db"},
        event_db_paths={
            EnvMode.BACKTEST: tmp_path / "ec_bt.db",
            EnvMode.DEMO: tmp_path / "ec_demo.db",
            EnvMode.MAINNET: tmp_path / "ec_live.db",
        },
        app_config=AppConfig(),
        live_controller=pa_daemon,  # type: ignore[arg-type]
        event_live_controller=ec_daemon,  # type: ignore[arg-type]
        network_checker=lambda _cfg: bad_report,
        preflight_checker=lambda _cfg, _target: (False, bad_report, [blocker]),
    )
    client = TestClient(app)

    # 1. Unified full check endpoint returns structured report
    r_net = client.post("/api/network/check")
    assert r_net.status_code == 200
    body = r_net.json()
    assert body["overall_status"] == "FAIL"
    assert body["exit_ip"] == "50.7.158.114"
    assert body["items"][0]["http_status"] == 418

    # 2. PA live start is blocked with 503 + structured blockers (always targets pa_demo)
    r_pa = client.post("/api/live/start", json={"strategy": "pa_v2.1"})
    assert r_pa.status_code == 503
    assert r_pa.json()["detail"]["code"] == "PREFLIGHT_FAILED"
    assert r_pa.json()["detail"]["target"] == "pa_demo"
    assert pa_daemon.started == 0

    # 3. EC shadow start is blocked with 503 + structured blockers
    r_ec = client.post("/api/event/live/start", json={"mode": "shadow", "horizon_mode": "dual_5m_15m"})
    assert r_ec.status_code == 503
    assert r_ec.json()["detail"]["code"] == "PREFLIGHT_FAILED"
    assert ec_daemon.started == 0

    # 4. Explicit skip_preflight bypasses gate when needed for offline debug
    r_pa_skip = client.post("/api/live/start", json={"strategy": "pa_v2.1", "skip_preflight": True})
    assert r_pa_skip.status_code == 200
    assert pa_daemon.started == 1
