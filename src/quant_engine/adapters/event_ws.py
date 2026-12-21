"""Dual-source Binance Spot & USDS-M Futures 1m rich kline WebSocket feed for ec_v1.

Important routing note (verified live against Binance in 2026):
  - Spot kline_1m uses `wss://stream.binance.com:9443/stream?streams=...` (fallback port 443)
  - USDS-M Futures kline_1m MUST use the split market route
    `wss://fstream.binance.com/market/stream?streams=...`
    (the legacy unrouted `/stream` endpoint accepts the handshake but silently stops pushing klines).

Each closed `kline_1m` frame (`k.x == True`) is converted into the exact 11-element raw row format
matching REST `/api/v3/klines` and `/fapi/v1/klines`, preserving `trade_count` (`n`),
`taker_buy_base_vol` (`V`), and `taker_buy_quote_vol` (`Q`) with zero fidelity loss.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import time
from typing import Any

import websockets

from quant_engine.config import ProxyConfig

ClosedBarCallback = Callable[[str, str, list[Any]], Awaitable[None] | None]


class BinanceDual1mWSFeed:
    """Streams closed 1m rich klines concurrently from Binance Spot and USDS-M Perp WebSockets."""

    SPOT_STREAM_URLS: tuple[str, ...] = (
        "wss://stream.binance.com:9443/stream",
        "wss://stream.binance.com/stream",
    )
    PERP_STREAM_URLS: tuple[str, ...] = (
        "wss://fstream.binance.com/market/stream",
    )

    def __init__(
        self,
        symbols: list[str] | tuple[str, ...],
        proxy_config: ProxyConfig | None = None,
        *,
        heartbeat_timeout_s: float = 35.0,
        max_conn_age_s: float = 85_800.0,  # Proactively recycle before Binance 24h connection limit
    ) -> None:
        self._symbols = tuple(dict.fromkeys(s.upper() for s in symbols))
        self._proxy = proxy_config or ProxyConfig()
        self._heartbeat_timeout_s = max(10.0, heartbeat_timeout_s)
        self._max_conn_age_s = max_conn_age_s
        self._stop_event = asyncio.Event()

        self._last_frame_mono: dict[str, float] = {"spot": 0.0, "perp": 0.0}
        self._connected: dict[str, bool] = {"spot": False, "perp": False}
        self._last_closed_ts: dict[tuple[str, str], int] = {}
        self._closed_bar_count: dict[str, int] = {"spot": 0, "perp": 0}
        self._reconnect_count: dict[str, int] = {"spot": 0, "perp": 0}

    def _resolve_proxy_arg(self) -> str | None:
        if self._proxy.enabled:
            return self._proxy.ws_proxy or self._proxy.httpx_proxy_url
        _, detected = self._proxy.effective_proxy_info()
        return detected or None

    def build_stream_urls(self, market: str) -> tuple[str, ...]:
        mkt = "spot" if market.lower() == "spot" else "perp"
        streams = "/".join(f"{s.lower()}@kline_1m" for s in self._symbols)
        bases = self.SPOT_STREAM_URLS if mkt == "spot" else self.PERP_STREAM_URLS
        return tuple(f"{b}?streams={streams}" for b in bases)

    @staticmethod
    def parse_kline_row(payload: dict[str, Any]) -> tuple[str, list[Any]] | None:
        """Parse a Binance combined-stream 1m kline JSON frame into `(symbol, raw_11_row)`.

        Returns None for non-kline frames or unclosed in-progress kline ticks (`k.x == False`).
        """
        data = payload.get("data", payload)
        if not isinstance(data, dict) or data.get("e") != "kline":
            return None
        k = data.get("k")
        if not isinstance(k, dict) or not k.get("x", False):
            return None
        if k.get("i") not in (None, "1m"):
            return None
        symbol = str(k["s"]).upper()
        # Matches Binance REST /api/v3/klines & /fapi/v1/klines 11-field schema exactly
        row: list[Any] = [
            int(k["t"]),
            str(k["o"]),
            str(k["h"]),
            str(k["l"]),
            str(k["c"]),
            str(k["v"]),
            int(k["T"]),
            str(k["q"]),
            int(k["n"]),
            str(k["V"]),
            str(k["Q"]),
        ]
        return symbol, row

    def stop(self) -> None:
        self._stop_event.set()

    def is_market_healthy(self, market: str, max_silence_s: float = 45.0) -> bool:
        mkt = "spot" if market.lower() == "spot" else "perp"
        last = self._last_frame_mono.get(mkt, 0.0)
        return self._connected.get(mkt, False) and last > 0.0 and (time.monotonic() - last) <= max_silence_s

    def last_frame_age_s(self, market: str) -> float | None:
        mkt = "spot" if market.lower() == "spot" else "perp"
        last = self._last_frame_mono.get(mkt, 0.0)
        if last <= 0.0:
            return None
        return max(0.0, time.monotonic() - last)

    def has_closed_bar(self, symbol: str, market: str, ts_open_ms: int) -> bool:
        mkt = "spot" if market.lower() == "spot" else "perp"
        return self._last_closed_ts.get((symbol.upper(), mkt), -1) >= ts_open_ms

    def status_summary(self) -> str:
        parts = []
        for mkt in ("spot", "perp"):
            state = "UP" if self.is_market_healthy(mkt) else "DOWN"
            age = self.last_frame_age_s(mkt)
            age_txt = f"{age:.1f}s" if age is not None else "-"
            parts.append(f"{mkt}={state}(age={age_txt},bars={self._closed_bar_count[mkt]},rc={self._reconnect_count[mkt]})")
        return " | ".join(parts)

    async def _run_market_stream(
        self,
        market: str,
        on_closed_bar: ClosedBarCallback,
        on_reconnect: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> None:
        urls = self.build_stream_urls(market)
        proxy_arg = self._resolve_proxy_arg()
        backoff = 1.0
        url_idx = 0
        first_connect = True
        label = f"WS-1M:{market.upper()}"

        while not self._stop_event.is_set():
            url = urls[url_idx % len(urls)]
            url_idx += 1
            try:
                async with websockets.connect(
                    url,
                    proxy=proxy_arg,
                    open_timeout=10.0,
                    close_timeout=3.0,
                    ping_interval=20.0,
                    ping_timeout=20.0,
                ) as ws:
                    conn_started = time.monotonic()
                    self._connected[market] = True
                    self._last_frame_mono[market] = conn_started
                    backoff = 1.0
                    if first_connect:
                        print(f"[{label}] 已连接: {url} (proxy={proxy_arg or 'direct'})", flush=True)
                        first_connect = False
                    else:
                        self._reconnect_count[market] += 1
                        print(f"[{label}] 已恢复连接 (#{self._reconnect_count[market]}): {url}", flush=True)
                    if on_reconnect is not None:
                        res = on_reconnect(market)
                        if asyncio.iscoroutine(res):
                            await res

                    while not self._stop_event.is_set():
                        if (time.monotonic() - conn_started) >= self._max_conn_age_s:
                            print(f"[{label}] 达到单连接 23.8h 主动轮换阈值，准备平滑重连...", flush=True)
                            break
                        raw = await asyncio.wait_for(ws.recv(), timeout=self._heartbeat_timeout_s)
                        self._last_frame_mono[market] = time.monotonic()
                        payload = json.loads(raw)
                        parsed = self.parse_kline_row(payload)
                        if parsed is None:
                            continue
                        symbol, row = parsed
                        ts_open = int(row[0])
                        self._last_closed_ts[(symbol, market)] = max(
                            self._last_closed_ts.get((symbol, market), -1), ts_open
                        )
                        self._closed_bar_count[market] += 1
                        cb_res = on_closed_bar(symbol, market, row)
                        if asyncio.iscoroutine(cb_res):
                            await cb_res
            except asyncio.CancelledError:
                break
            except asyncio.TimeoutError:
                self._connected[market] = False
                if not self._stop_event.is_set():
                    print(
                        f"[{label}] {self._heartbeat_timeout_s:.0f}s 未收到任何推送帧，断开重连 ({backoff:.0f}s 后)...",
                        flush=True,
                    )
            except Exception as exc:
                self._connected[market] = False
                if not self._stop_event.is_set():
                    print(
                        f"[{label}] 连接异常 ({type(exc).__name__}: {exc})，{backoff:.0f}s 后重试...",
                        flush=True,
                    )
            finally:
                self._connected[market] = False

            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                break
            except asyncio.TimeoutError:
                backoff = min(backoff * 2.0, 30.0)

    async def run(
        self,
        on_closed_bar: ClosedBarCallback,
        on_reconnect: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> None:
        """Run Spot and Perp 1m kline WebSocket loops concurrently until `stop()` is called."""
        self._stop_event.clear()
        await asyncio.gather(
            self._run_market_stream("spot", on_closed_bar, on_reconnect),
            self._run_market_stream("perp", on_closed_bar, on_reconnect),
        )
