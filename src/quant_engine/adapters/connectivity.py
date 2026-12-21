"""Unified network, proxy, and market-data connectivity diagnostics & startup preflight gate.

Covers both Perpetual Contract (PA) and Event Contract (EC) product lines:
  - Exit IP & proxy mode resolution (explicit / system / direct)
  - Binance Spot REST (`api.binance.com`) — required by EC 1m spot feed
  - Binance Futures Mainnet REST (`fapi.binance.com`) — required by PA warmup/fallback & EC 1m perp feed
  - Binance Futures Mainnet WebSocket (`wss://fstream.binance.com/market/stream`) — required by PA live/demo loop
  - Binance Futures Demo/Target REST & Clock Skew (`/fapi/v1/time`) — required by PA live/demo signing
  - Binance Futures Signed Auth (optional if keys configured)
  - Gate API v4 Testnet REST (`api-testnet.gateapi.io`)
  - Gate API v4 Mainnet REST (`api.gateio.ws`)
  - Gate API v4 HMAC-SHA512 Private Auth (optional if keys configured)

Design rules:
  - Single-shot lightweight requests with short timeouts: NEVER retry HTTP 418/429 bans.
  - Decode Binance `-1003` IP ban timestamps directly into Beijing time (CST / UTC+8).
  - Return structured error reasons and actionable remediation suggestions for CLI & UI.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re
import time
from typing import Any, Literal

import httpx
import websockets

from quant_engine.adapters.binance_demo import BinanceDemoExecutor
from quant_engine.adapters.gate_event import GateApiCredentials, GateEventExecutor
from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import AppConfig, ProxyConfig

CST = timezone(timedelta(hours=8))
BINANCE_SPOT_BASE_URL = "https://api.binance.com"

PreflightTarget = Literal[
    "pa_dry_run",
    "pa_demo",
    "pa_mainnet",
    "ec_shadow",
    "ec_testnet",
    "ec_mainnet",
]

_BANNED_UNTIL_RE = re.compile(r"banned\s+until\s+(\d{10,16})", re.IGNORECASE)
_BANNED_IP_RE = re.compile(r"IP\(([^)]+)\)", re.IGNORECASE)

# Required probe keys per runtime mode (kept strict so broken feeds fail fast before launch)
TARGET_REQUIRED_PROBES: dict[str, tuple[str, ...]] = {
    "pa_dry_run": ("binance_perp_rest", "binance_perp_ws"),
    "pa_demo": ("binance_perp_rest", "binance_perp_ws", "binance_demo_rest", "binance_demo_auth"),
    "pa_mainnet": ("binance_perp_rest", "binance_perp_ws", "binance_demo_auth"),
    "ec_shadow": ("binance_spot_rest", "binance_perp_rest"),
    "ec_testnet": ("binance_spot_rest", "binance_perp_rest", "gate_testnet_rest", "gate_auth"),
    "ec_mainnet": ("binance_spot_rest", "binance_perp_rest", "gate_mainnet_rest", "gate_auth"),
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt_cst(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=CST).strftime("%Y-%m-%d %H:%M:%S CST")


def extract_binance_ban_info(body_text: str, now_ms: int | None = None) -> dict[str, Any] | None:
    """Parse Binance HTTP 418 / code -1003 IP ban metadata from response text."""
    if not body_text:
        return None
    m_until = _BANNED_UNTIL_RE.search(body_text)
    if not m_until and "-1003" not in body_text and "Way too many requests" not in body_text:
        return None
    ip_match = _BANNED_IP_RE.search(body_text)
    banned_ip = ip_match.group(1).strip() if ip_match else ""
    until_ms: int | None = None
    until_cst = ""
    remain_min: int | None = None
    if m_until:
        raw = int(m_until.group(1))
        until_ms = raw if raw > 10_000_000_000 else raw * 1000
        until_cst = _fmt_cst(until_ms)
        cur_ms = _now_ms() if now_ms is None else now_ms
        remain_min = max(0, int((until_ms - cur_ms + 59_999) // 60_000))
    return {
        "banned_ip": banned_ip,
        "until_ms": until_ms,
        "until_cst": until_cst,
        "remaining_minutes": remain_min,
    }


def diagnose_http_status(
    status_code: int,
    body_text: str,
    url: str,
    *,
    now_ms: int | None = None,
) -> tuple[str, str]:
    """Return (error_reason, suggestion) in Chinese for non-2xx HTTP responses."""
    snippet = (body_text or "").strip().replace("\n", " ")[:240]
    ban = extract_binance_ban_info(body_text, now_ms=now_ms)
    if status_code == 418 or (ban is not None and status_code in (403, 418, 429)):
        if ban and ban["until_cst"]:
            ip_part = f"IP {ban['banned_ip']} " if ban["banned_ip"] else "当前出口 IP "
            rem_part = f"（剩余约 {ban['remaining_minutes']} 分钟）" if ban["remaining_minutes"] is not None else ""
            reason = f"{ip_part}被币安临时封禁 (HTTP {status_code} / -1003)，解封时间：{ban['until_cst']}{rem_part}"
        else:
            reason = f"出口 IP 被交易所临时封禁 (HTTP {status_code})：{snippet}"
        suggestion = (
            "1) 立即切换 VPN/代理节点更换干净出口 IP（共享节点易触发限流）；"
            "2) 停止重试以免延长封禁；"
            "3) 确认本地缓存充足后优先依赖 WebSocket 降低 HTTP 拉取。"
        )
        return reason, suggestion

    if status_code == 429:
        return (
            f"请求频率超限 (HTTP 429)：{snippet or url}",
            "当前出口 IP 触发限流，请稍候重试或切换低负载代理节点，并降低数据同步并发数。",
        )
    if status_code == 451:
        return (
            f"地区访问受限 (HTTP 451)：{snippet or url}",
            "交易所拦截了当前出口 IP 所在地区，请将代理节点切换至日本/新加坡/台湾等支持地区。",
        )
    if status_code in (401, 403):
        return (
            f"鉴权或权限被拒 (HTTP {status_code})：{snippet or url}",
            "请核对 .env 中的 API Key / Secret 是否匹配当前 Testnet/Mainnet 环境，以及交易所 IP 白名单配置。",
        )
    return (
        f"接口返回异常状态 HTTP {status_code}：{snippet or url}",
        "请检查目标交易所服务状态、代理节点连通性或稍后重新检测。",
    )


def diagnose_exception(exc: Exception, proxy_config: ProxyConfig, url: str) -> tuple[str, str]:
    """Return (error_reason, suggestion) in Chinese for network/TLS/WS exceptions."""
    mode, proxy_url = proxy_config.effective_proxy_info()
    msg = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, (httpx.ConnectError, httpx.ProxyError)):
        if mode == "explicit":
            return (
                f"显式代理连接失败 ({proxy_url})：{msg}",
                "若本机使用 VPN 系统代理，请将 config/env 中 QE_PROXY__ENABLED 设为 false；否则核对代理客户端是否运行及端口是否正确。",
            )
        if mode == "system":
            return (
                f"系统代理连接失败 ({proxy_url})：{msg}",
                "请确认 VPN/代理客户端已启动且当前节点可用，或切换代理节点后重测。",
            )
        return (
            f"直连 {url} 失败：{msg}",
            "当前为直连模式，网络可能无法直接访问交易所接口，请开启代理或检查 DNS/防火墙。",
        )
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
        return (
            f"连接超时 ({url})：{msg}",
            "当前网络延迟过高或代理节点丢包，请切换更稳定的代理节点或检查本地网络。",
        )
    if "418" in msg or "-1003" in msg:
        return diagnose_http_status(418, msg, url)
    return (
        f"连接异常 ({url})：{msg}",
        "请检查代理设置、VPN 节点可用性及系统时间后重新检测。",
    )


@dataclass(slots=True)
class ProbeItem:
    """Single network / market-data / auth diagnostic probe result."""

    key: str
    name: str
    scope: Literal["common", "pa", "ec"]
    url: str
    required_for: list[str]
    status: Literal["OK", "WARN", "FAIL", "SKIP"]
    http_status: int | None = None
    duration_ms: int | None = None
    detail: str = ""
    error_reason: str = ""
    suggestion: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "scope": self.scope,
            "url": self.url,
            "required_for": list(self.required_for),
            "status": self.status,
            "http_status": self.http_status,
            "duration_ms": self.duration_ms,
            "detail": self.detail,
            "error_reason": self.error_reason,
            "suggestion": self.suggestion,
        }


@dataclass(slots=True)
class NetworkCheckReport:
    """Aggregated connectivity check report covering both PA and EC product lines."""

    checked_at_ms: int
    proxy_mode: str
    proxy_url: str
    exit_ip: str = ""
    items: list[ProbeItem] = field(default_factory=list)
    pa_dry_run_ready: bool = False
    pa_demo_ready: bool = False
    pa_mainnet_ready: bool = False
    ec_shadow_ready: bool = False
    ec_testnet_ready: bool = False
    ec_mainnet_ready: bool = False
    overall_status: Literal["OK", "WARN", "FAIL"] = "OK"
    blocking_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at_ms": self.checked_at_ms,
            "checked_at_cst": _fmt_cst(self.checked_at_ms),
            "proxy_mode": self.proxy_mode,
            "proxy_url": self.proxy_url,
            "exit_ip": self.exit_ip,
            "items": [it.to_dict() for it in self.items],
            "readiness": {
                "pa_dry_run": self.pa_dry_run_ready,
                "pa_demo": self.pa_demo_ready,
                "pa_mainnet": self.pa_mainnet_ready,
                "ec_shadow": self.ec_shadow_ready,
                "ec_testnet": self.ec_testnet_ready,
                "ec_mainnet": self.ec_mainnet_ready,
            },
            "overall_status": self.overall_status,
            "blocking_errors": list(self.blocking_errors),
        }


def _short_timeout_factory(proxy_config: ProxyConfig, timeout_s: float = 6.0) -> HttpClientFactory:
    short_cfg = proxy_config.model_copy(update={"timeout_seconds": min(timeout_s, proxy_config.timeout_seconds or timeout_s)})
    return HttpClientFactory(short_cfg)


def _probe_exit_ip(app_cfg: AppConfig) -> ProbeItem:
    t0 = time.perf_counter()
    mode, proxy_url = app_cfg.proxy.effective_proxy_info()
    mode_zh = {"explicit": "显式代理", "system": "跟随系统代理", "direct": "直连无代理"}.get(mode, mode)
    factory = _short_timeout_factory(app_cfg.proxy, timeout_s=4.5)
    for url in ("https://api.ipify.org?format=json", "https://ifconfig.me/ip"):
        try:
            with factory.create_sync_client() as client:
                resp = client.get(url)
                if resp.status_code == 200:
                    ip = resp.json().get("ip", "").strip() if "ipify" in url else resp.text.strip()
                    if ip:
                        return ProbeItem(
                            key="exit_ip",
                            name="代理模式与出口 IP",
                            scope="common",
                            url=url,
                            required_for=[],
                            status="OK",
                            http_status=200,
                            duration_ms=int((time.perf_counter() - t0) * 1000),
                            detail=f"{mode_zh}{f' ({proxy_url})' if proxy_url else ''} | 出口 IP: {ip}",
                        )
        except Exception:
            continue
    return ProbeItem(
        key="exit_ip",
        name="代理模式与出口 IP",
        scope="common",
        url="https://api.ipify.org",
        required_for=[],
        status="WARN",
        duration_ms=int((time.perf_counter() - t0) * 1000),
        detail=f"{mode_zh}{f' ({proxy_url})' if proxy_url else ''} | 出口 IP 查询失败（非阻塞）",
        error_reason="公网 IP 探测服务不可达",
        suggestion="若后续交易所接口也失败，请优先检查 VPN/代理节点是否正常。",
    )


def _probe_http_endpoint(
    *,
    key: str,
    name: str,
    scope: Literal["common", "pa", "ec"],
    base_url: str,
    path: str,
    params: dict[str, Any] | None,
    required_for: list[str],
    app_cfg: AppConfig,
    detail_parser: Any = None,
) -> ProbeItem:
    t0 = time.perf_counter()
    full_url = f"{base_url.rstrip('/')}{path}"
    factory = _short_timeout_factory(app_cfg.proxy, timeout_s=6.0)
    try:
        with factory.create_sync_client(base_url) as client:
            resp = client.get(path, params=params)
        dur_ms = int((time.perf_counter() - t0) * 1000)
        if resp.status_code == 200:
            detail = f"HTTP 200 正常 ({dur_ms}ms)"
            status: Literal["OK", "WARN", "FAIL", "SKIP"] = "OK"
            err_reason = ""
            suggestion = ""
            if detail_parser is not None:
                parsed = detail_parser(resp)
                if isinstance(parsed, tuple):
                    status, detail, err_reason, suggestion = parsed
                else:
                    detail = str(parsed)
            return ProbeItem(
                key=key,
                name=name,
                scope=scope,
                url=full_url,
                required_for=required_for,
                status=status,
                http_status=200,
                duration_ms=dur_ms,
                detail=detail,
                error_reason=err_reason,
                suggestion=suggestion,
            )
        reason, suggestion = diagnose_http_status(resp.status_code, resp.text, full_url)
        return ProbeItem(
            key=key,
            name=name,
            scope=scope,
            url=full_url,
            required_for=required_for,
            status="FAIL",
            http_status=resp.status_code,
            duration_ms=dur_ms,
            detail=f"HTTP {resp.status_code} 异常 ({dur_ms}ms)",
            error_reason=reason,
            suggestion=suggestion,
        )
    except Exception as exc:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        reason, suggestion = diagnose_exception(exc, app_cfg.proxy, full_url)
        return ProbeItem(
            key=key,
            name=name,
            scope=scope,
            url=full_url,
            required_for=required_for,
            status="FAIL",
            duration_ms=dur_ms,
            detail=f"连接失败 ({dur_ms}ms)",
            error_reason=reason,
            suggestion=suggestion,
        )


def _probe_binance_ws(app_cfg: AppConfig) -> ProbeItem:
    t0 = time.perf_counter()
    url = f"{app_cfg.binance.mainnet_ws_url}?streams=btcusdt@kline_5m"
    if app_cfg.proxy.enabled:
        proxy_arg: str | bool | None = app_cfg.proxy.ws_proxy or app_cfg.proxy.httpx_proxy_url
    else:
        _, detected = app_cfg.proxy.effective_proxy_info()
        proxy_arg = detected or True

    async def _handshake() -> None:
        async with websockets.connect(url, proxy=proxy_arg, open_timeout=6.0, close_timeout=2.0) as ws:
            await ws.close()

    try:
        asyncio.run(_handshake())
        dur_ms = int((time.perf_counter() - t0) * 1000)
        return ProbeItem(
            key="binance_perp_ws",
            name="币安永续主网 WebSocket 行情流",
            scope="pa",
            url=app_cfg.binance.mainnet_ws_url,
            required_for=["pa_dry_run", "pa_demo", "pa_mainnet"],
            status="OK",
            duration_ms=dur_ms,
            detail=f"WS 握手成功 ({dur_ms}ms)",
        )
    except Exception as exc:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        reason, suggestion = diagnose_exception(exc, app_cfg.proxy, app_cfg.binance.mainnet_ws_url)
        return ProbeItem(
            key="binance_perp_ws",
            name="币安永续主网 WebSocket 行情流",
            scope="pa",
            url=app_cfg.binance.mainnet_ws_url,
            required_for=["pa_dry_run", "pa_demo", "pa_mainnet"],
            status="FAIL",
            duration_ms=dur_ms,
            detail=f"WS 握手失败 ({dur_ms}ms)",
            error_reason=reason,
            suggestion=suggestion,
        )


def _probe_binance_auth(app_cfg: AppConfig) -> ProbeItem:
    t0 = time.perf_counter()
    env_label = "DEMO 模拟盘" if app_cfg.binance.use_demo else "MAINNET 实盘"
    base_url = app_cfg.binance.demo_fapi_url if app_cfg.binance.use_demo else app_cfg.binance.mainnet_fapi_url
    if not (app_cfg.binance.api_key and app_cfg.binance.api_secret):
        return ProbeItem(
            key="binance_demo_auth",
            name=f"币安合约私有鉴权 ({env_label})",
            scope="pa",
            url=base_url,
            required_for=["pa_demo", "pa_mainnet"],
            status="WARN",
            duration_ms=0,
            detail="未配置 QE_BINANCE__API_KEY / SECRET（仅可运行 Dry-Run）",
            error_reason="缺少币安合约 API 密钥",
            suggestion="如需正式发单，请在 .env 中配置 QE_BINANCE__API_KEY 与 QE_BINANCE__API_SECRET。",
        )
    short_proxy = app_cfg.proxy.model_copy(update={"timeout_seconds": min(6.0, app_cfg.proxy.timeout_seconds or 6.0)})
    try:
        executor = BinanceDemoExecutor(app_cfg.binance, short_proxy)
        equity = executor.get_account_equity()
        dur_ms = int((time.perf_counter() - t0) * 1000)
        return ProbeItem(
            key="binance_demo_auth",
            name=f"币安合约私有鉴权 ({env_label})",
            scope="pa",
            url=base_url,
            required_for=["pa_demo", "pa_mainnet"],
            status="OK",
            http_status=200,
            duration_ms=dur_ms,
            detail=f"{env_label} 鉴权成功 | 权益: {equity} USDT",
        )
    except Exception as exc:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        msg = str(exc)
        if "418" in msg or "-1003" in msg:
            reason, suggestion = diagnose_http_status(418, msg, base_url)
        elif "-1021" in msg:
            reason = f"本机时钟偏差导致签名失效 (-1021)：{msg[:180]}"
            suggestion = "请同步操作系统时间（Windows 设置 -> 时间和语言 -> 立即同步）。"
        elif "401" in msg or "-2015" in msg or "-2014" in msg:
            reason = f"API Key/Secret 或 IP 白名单校验失败：{msg[:180]}"
            suggestion = "请检查 .env 中的币安 API 密钥是否匹配当前 DEMO/MAINNET 模式及合约权限。"
        else:
            reason, suggestion = diagnose_exception(exc, app_cfg.proxy, base_url)
        return ProbeItem(
            key="binance_demo_auth",
            name=f"币安合约私有鉴权 ({env_label})",
            scope="pa",
            url=base_url,
            required_for=["pa_demo", "pa_mainnet"],
            status="FAIL",
            duration_ms=dur_ms,
            detail=f"鉴权失败 ({dur_ms}ms)",
            error_reason=reason,
            suggestion=suggestion,
        )


def _probe_gate_auth(app_cfg: AppConfig, use_testnet_override: bool | None = None) -> ProbeItem:
    t0 = time.perf_counter()
    creds = GateApiCredentials.from_gate_config(app_cfg.gate, use_testnet_override=use_testnet_override)
    env_label = "TESTNET 模拟盘" if creds.use_testnet else "MAINNET 实盘"
    if not (creds.api_key and creds.api_secret):
        return ProbeItem(
            key="gate_auth",
            name=f"Gate API v4 HMAC-SHA512 私有鉴权 ({env_label})",
            scope="ec",
            url=creds.effective_base_url,
            required_for=["ec_testnet", "ec_mainnet"],
            status="WARN",
            duration_ms=0,
            detail="未配置 QE_GATE__API_KEY / SECRET（仅可运行 Shadow Dry-Run）",
            error_reason="缺少 Gate API v4 密钥",
            suggestion="如需正式 Gate 实盘/联调下单，请在 .env 中填写 QE_GATE__API_KEY 与 QE_GATE__API_SECRET。",
        )
    short_proxy = app_cfg.proxy.model_copy(update={"timeout_seconds": min(6.0, app_cfg.proxy.timeout_seconds or 6.0)})
    try:
        executor = GateEventExecutor(credentials=creds, proxy_config=short_proxy)
        auth = executor.verify_private_auth()
        dur_ms = int((time.perf_counter() - t0) * 1000)
        if auth.get("ok"):
            return ProbeItem(
                key="gate_auth",
                name=f"Gate API v4 HMAC-SHA512 私有鉴权 ({env_label})",
                scope="ec",
                url=creds.effective_base_url,
                required_for=["ec_testnet", "ec_mainnet"],
                status="OK",
                http_status=auth.get("status_code"),
                duration_ms=dur_ms,
                detail=str(auth.get("detail") or "鉴权成功"),
            )
        reason, suggestion = diagnose_http_status(
            int(auth.get("status_code") or 401),
            str(auth.get("detail") or ""),
            creds.effective_base_url,
        )
        return ProbeItem(
            key="gate_auth",
            name=f"Gate API v4 HMAC-SHA512 私有鉴权 ({env_label})",
            scope="ec",
            url=creds.effective_base_url,
            required_for=["ec_testnet", "ec_mainnet"],
            status="FAIL",
            http_status=auth.get("status_code"),
            duration_ms=dur_ms,
            detail=str(auth.get("detail") or "鉴权失败"),
            error_reason=reason,
            suggestion=suggestion,
        )
    except Exception as exc:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        reason, suggestion = diagnose_exception(exc, app_cfg.proxy, creds.effective_base_url)
        return ProbeItem(
            key="gate_auth",
            name=f"Gate API v4 HMAC-SHA512 私有鉴权 ({env_label})",
            scope="ec",
            url=creds.effective_base_url,
            required_for=["ec_testnet", "ec_mainnet"],
            status="FAIL",
            duration_ms=dur_ms,
            detail=f"鉴权异常 ({dur_ms}ms)",
            error_reason=reason,
            suggestion=suggestion,
        )


def _parse_binance_kline_resp(resp: httpx.Response) -> str:
    rows = resp.json()
    if isinstance(rows, list) and rows:
        return f"HTTP 200 正常 | 最新收盘价: {rows[-1][4]}"
    return "HTTP 200 正常（空响应）"


def _parse_binance_time_resp(resp: httpx.Response) -> tuple[Literal["OK", "WARN", "FAIL", "SKIP"], str, str, str]:
    data = resp.json()
    server_ms = int(data.get("serverTime", 0))
    if not server_ms:
        return ("OK", "HTTP 200 正常", "", "")
    skew_ms = _now_ms() - server_ms
    if abs(skew_ms) > 3000:
        return (
            "WARN",
            f"HTTP 200 连通，但本机时钟偏差 {skew_ms}ms",
            f"本机与币安服务器时间偏差 {skew_ms}ms（超过 ±3000ms 可能导致签名 -1021 失败）",
            "请立即同步 Windows 系统时间（设置 -> 时间和语言 -> 立即同步）。",
        )
    return ("OK", f"HTTP 200 正常 | 时钟偏差: {skew_ms:+d}ms", "", "")


def _parse_gate_ticker_resp(resp: httpx.Response) -> str:
    rows = resp.json()
    if isinstance(rows, list) and rows:
        px = rows[0].get("last") or rows[0].get("highest_bid") or "-"
        return f"HTTP 200 正常 | ETH_USDT: {px}"
    return "HTTP 200 正常"


def _finalize_report(app_cfg: AppConfig, items: list[ProbeItem]) -> NetworkCheckReport:
    mode, proxy_url = app_cfg.proxy.effective_proxy_info()
    by_key = {it.key: it for it in items}

    exit_ip = ""
    ip_item = by_key.get("exit_ip")
    if ip_item and "出口 IP:" in ip_item.detail:
        exit_ip = ip_item.detail.split("出口 IP:", 1)[1].strip()

    def _is_ready(target: str) -> bool:
        keys = TARGET_REQUIRED_PROBES[target]
        return all(by_key[k].status == "OK" for k in keys if k in by_key) and all(k in by_key for k in keys)

    blocking: list[str] = []
    has_fail = False
    has_warn = False
    for it in items:
        if it.status == "FAIL":
            has_fail = True
            blocking.append(f"{it.name}: {it.error_reason or it.detail}")
        elif it.status == "WARN":
            has_warn = True

    overall: Literal["OK", "WARN", "FAIL"] = "FAIL" if has_fail else ("WARN" if has_warn else "OK")
    return NetworkCheckReport(
        checked_at_ms=_now_ms(),
        proxy_mode=mode,
        proxy_url=proxy_url,
        exit_ip=exit_ip,
        items=items,
        pa_dry_run_ready=_is_ready("pa_dry_run"),
        pa_demo_ready=_is_ready("pa_demo"),
        pa_mainnet_ready=_is_ready("pa_mainnet"),
        ec_shadow_ready=_is_ready("ec_shadow"),
        ec_testnet_ready=_is_ready("ec_testnet"),
        ec_mainnet_ready=_is_ready("ec_mainnet"),
        overall_status=overall,
        blocking_errors=blocking,
    )


def run_network_diagnostics(
    app_cfg: AppConfig,
    *,
    keys: tuple[str, ...] | None = None,
    gate_use_testnet_override: bool | None = None,
) -> NetworkCheckReport:
    """Run full (or scoped) connectivity diagnostics in parallel with short timeouts."""
    tasks: dict[str, Any] = {
        "exit_ip": lambda: _probe_exit_ip(app_cfg),
        "binance_spot_rest": lambda: _probe_http_endpoint(
            key="binance_spot_rest",
            name="币安现货主网 REST (1m 现货源)",
            scope="ec",
            base_url=BINANCE_SPOT_BASE_URL,
            path="/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1m", "limit": 1},
            required_for=["ec_shadow", "ec_testnet", "ec_mainnet"],
            app_cfg=app_cfg,
            detail_parser=_parse_binance_kline_resp,
        ),
        "binance_perp_rest": lambda: _probe_http_endpoint(
            key="binance_perp_rest",
            name="币安永续主网 REST (PA回补 & EC 1m永续源)",
            scope="common",
            base_url=app_cfg.binance.mainnet_fapi_url,
            path="/fapi/v1/klines",
            params={"symbol": "BTCUSDT", "interval": "5m", "limit": 1},
            required_for=["pa_dry_run", "pa_demo", "pa_mainnet", "ec_shadow", "ec_testnet", "ec_mainnet"],
            app_cfg=app_cfg,
            detail_parser=_parse_binance_kline_resp,
        ),
        "binance_perp_ws": lambda: _probe_binance_ws(app_cfg),
        "binance_demo_rest": lambda: _probe_http_endpoint(
            key="binance_demo_rest",
            name="币安模拟合约 REST 与时钟同步",
            scope="pa",
            base_url=app_cfg.binance.demo_fapi_url,
            path="/fapi/v1/time",
            params=None,
            required_for=["pa_demo"],
            app_cfg=app_cfg,
            detail_parser=_parse_binance_time_resp,
        ),
        "binance_demo_auth": lambda: _probe_binance_auth(app_cfg),
        "gate_testnet_rest": lambda: _probe_http_endpoint(
            key="gate_testnet_rest",
            name="Gate API v4 测试网 REST",
            scope="ec",
            base_url=app_cfg.gate.testnet_base_url,
            path="/api/v4/spot/tickers",
            params={"currency_pair": "ETH_USDT"},
            required_for=["ec_testnet"],
            app_cfg=app_cfg,
            detail_parser=_parse_gate_ticker_resp,
        ),
        "gate_mainnet_rest": lambda: _probe_http_endpoint(
            key="gate_mainnet_rest",
            name="Gate API v4 主网 REST",
            scope="ec",
            base_url=app_cfg.gate.mainnet_base_url,
            path="/api/v4/spot/tickers",
            params={"currency_pair": "ETH_USDT"},
            required_for=["ec_mainnet"],
            app_cfg=app_cfg,
            detail_parser=_parse_gate_ticker_resp,
        ),
        "gate_auth": lambda: _probe_gate_auth(app_cfg, use_testnet_override=gate_use_testnet_override),
    }

    selected_keys = list(keys) if keys else list(tasks.keys())
    with ThreadPoolExecutor(max_workers=min(len(selected_keys), 8)) as pool:
        futs = {k: pool.submit(tasks[k]) for k in selected_keys if k in tasks}
        items = [futs[k].result() for k in selected_keys if k in futs]

    return _finalize_report(app_cfg, items)


def run_preflight_check(
    app_cfg: AppConfig,
    target: PreflightTarget,
    *,
    include_exit_ip: bool = True,
) -> tuple[bool, NetworkCheckReport, list[ProbeItem]]:
    """Run fast targeted preflight check before launching a PA or EC live/demo engine.

    Returns (ok, report, blocking_items). Any required probe with status != 'OK' blocks launch.
    """
    required_keys = TARGET_REQUIRED_PROBES[target]
    keys = ("exit_ip",) + required_keys if include_exit_ip else required_keys
    gate_override: bool | None = None
    if target == "ec_testnet":
        gate_override = True
    elif target == "ec_mainnet":
        gate_override = False
    report = run_network_diagnostics(app_cfg, keys=keys, gate_use_testnet_override=gate_override)
    by_key = {it.key: it for it in report.items}
    blockers = [by_key[k] for k in required_keys if k in by_key and by_key[k].status != "OK"]
    return (len(blockers) == 0, report, blockers)


def format_preflight_failure_text(target: str, report: NetworkCheckReport, blockers: list[ProbeItem]) -> str:
    """Format a concise Chinese multi-line preflight rejection summary for CLI & API logs."""
    lines = [
        f"[PREFLIGHT] 启动前网络与行情体检未通过 (target={target} | 代理={report.proxy_mode}"
        + (f" {report.proxy_url}" if report.proxy_url else "")
        + (f" | 出口IP={report.exit_ip}" if report.exit_ip else "")
        + ")，已阻止启动：",
    ]
    for it in blockers:
        lines.append(f"  ✖ {it.name} [{it.status}] {it.url}")
        if it.error_reason:
            lines.append(f"    原因: {it.error_reason}")
        if it.suggestion:
            lines.append(f"    建议: {it.suggestion}")
    lines.append("  提示: 修复网络/切换代理节点后重试（或在确认仅需离线调试时显式传 --skip-preflight）。")
    return "\n".join(lines)
