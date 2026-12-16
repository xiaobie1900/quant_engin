"""Binance Mainnet 5m kline WebSocket client with ProxyConfig, Watchdog, and auto-reconnect."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import websockets

from quant_engine.config import BinanceConfig, ProxyConfig
from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar


class BinanceMainnetWSFeed:
    """Streams closed 5m klines from Binance USDS-M mainnet with heartbeat watchdog."""

    def __init__(
        self,
        symbols: list[str],
        binance_config: BinanceConfig | None = None,
        proxy_config: ProxyConfig | None = None,
    ) -> None:
        self._symbols = [s.upper() for s in symbols]
        self._binance = binance_config or BinanceConfig()
        self._proxy = proxy_config or ProxyConfig()
        self._stop_event = asyncio.Event()
        self.last_message_monotonic: float = 0.0

    def build_stream_url(self) -> str:
        streams = "/".join(f"{s.lower()}@kline_5m" for s in self._symbols)
        return f"{self._binance.mainnet_ws_url}?streams={streams}"

    @staticmethod
    def parse_kline_message(payload: dict[str, Any]) -> Bar | None:
        """Parse a Binance combined-stream kline JSON payload into a closed domain Bar."""
        data = payload.get("data", payload)
        if data.get("e") != "kline":
            return None
        k = data.get("k")
        if not isinstance(k, dict) or not k.get("x", False):
            # Ignore unclosed in-progress kline ticks
            return None
        return Bar(
            symbol=str(k["s"]).upper(),
            timeframe=Timeframe.M5,
            ts_open=int(k["t"]),
            ts_close=int(k["T"]),
            open=Decimal(str(k["o"])),
            high=Decimal(str(k["h"])),
            low=Decimal(str(k["l"])),
            close=Decimal(str(k["c"])),
            volume=Decimal(str(k["v"])),
            is_closed=True,
        )

    def stop(self) -> None:
        self._stop_event.set()

    async def run(
        self,
        on_bar: Callable[[Bar], Awaitable[None]],
        on_reconnect: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        """Connect to Binance WS, enforce heartbeat watchdog, and auto-reconnect on drops."""
        url = self.build_stream_url()
        if self._proxy.enabled:
            proxy_arg: str | bool | None = self._proxy.ws_proxy or self._proxy.httpx_proxy_url
        else:
            # Resolve OS registry proxy explicitly so standalone NO_PROXY does not bypass it
            _, detected_proxy = self._proxy.effective_proxy_info()
            proxy_arg = detected_proxy or True
        backoff = 1.0
        first_connect = True
        zero_frame_timeouts = 0

        while not self._stop_event.is_set():
            try:
                if zero_frame_timeouts == 0:
                    print(f"[WS] 正在连接主网行情流: {url}", flush=True)
                async with websockets.connect(
                    url,
                    proxy=proxy_arg,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    backoff = 1.0
                    received_any = False
                    self.last_message_monotonic = asyncio.get_running_loop().time()
                    if on_reconnect is not None and (first_connect or zero_frame_timeouts == 0):
                        reason = "STARTUP" if first_connect else "WS_RECONNECT"
                        first_connect = False
                        await on_reconnect(reason)

                    while not self._stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(
                                ws.recv(),
                                timeout=self._binance.ws_heartbeat_timeout_s,
                            )
                        except asyncio.TimeoutError:
                            if not received_any:
                                zero_frame_timeouts += 1
                                if zero_frame_timeouts == 1:
                                    print(
                                        f"[WS] {self._binance.ws_heartbeat_timeout_s:.0f}s 未收到 WS 推送，已切换由 REST 5m 轮询稳定接管（每 5 分钟静默探测 WS 恢复）",
                                        flush=True,
                                    )
                            else:
                                zero_frame_timeouts = 0
                                print(
                                    f"[WS] 心跳超时 ({self._binance.ws_heartbeat_timeout_s:.0f}s 未收到推送)，准备重连...",
                                    flush=True,
                                )
                            break

                        received_any = True
                        zero_frame_timeouts = 0
                        self.last_message_monotonic = asyncio.get_running_loop().time()
                        payload = json.loads(raw)
                        bar = self.parse_kline_message(payload)
                        if bar is not None:
                            await on_bar(bar)
                if zero_frame_timeouts >= 1 and not self._stop_event.is_set():
                    await asyncio.sleep(300.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                if zero_frame_timeouts >= 1:
                    print(
                        f"[WS] 合约 WS 重试失败 ({type(exc).__name__})，本会话已停用 WS 重试，继续使用 REST 5m 轮询。",
                        flush=True,
                    )
                    break
                print(f"[WS] 连接异常 ({type(exc).__name__}: {exc})，{backoff:.0f}s 后重连...", flush=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
