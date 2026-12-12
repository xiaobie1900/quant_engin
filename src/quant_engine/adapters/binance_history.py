"""Binance USDS-M Futures mainnet historical 5m kline fetcher."""

from decimal import Decimal
import time
from typing import Any

import httpx

from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import BinanceConfig, ProxyConfig
from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar


class BinanceHistoryFetcher:
    """Fetches public historical OHLCV klines from Binance USDS-M mainnet."""

    MAX_LIMIT = 1500
    MAX_RETRIES = 3
    RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

    def __init__(
        self,
        proxy_config: ProxyConfig | None = None,
        binance_config: BinanceConfig | None = None,
    ) -> None:
        self._proxy = proxy_config or ProxyConfig()
        self._binance = binance_config or BinanceConfig()
        self._http_factory = HttpClientFactory(self._proxy)

    def _build_connect_error_hint(self, exc: httpx.ConnectError) -> str:
        """Attach actionable proxy diagnostics when connection to Binance or local proxy fails."""
        mode, proxy_url = self._proxy.effective_proxy_info()
        if mode == "explicit":
            return (
                f"{exc} (当前显式代理 {proxy_url} 无法连接；"
                "若本机已开启 VPN 系统代理，请将 proxy.enabled / QE_PROXY__ENABLED 设为 false，"
                "或核对实际代理端口)"
            )
        if mode == "system":
            return f"{exc} (当前跟随系统代理 {proxy_url} 连接失败，请确认 VPN 客户端正在运行且节点可用)"
        return f"{exc} (当前为直连模式，请确认网络可访问 {self._binance.mainnet_fapi_url} 或开启系统代理)"

    def _get_page(self, client: httpx.Client, params: dict[str, Any]) -> list[list[Any]]:
        """Fetch a single kline page with bounded retries on transient errors."""
        last_exc: Exception | None = None
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                resp = client.get("/fapi/v1/klines", params=params)
                if resp.status_code in self.RETRYABLE_STATUS_CODES and attempt < self.MAX_RETRIES:
                    time.sleep(0.5 * attempt)
                    continue
                resp.raise_for_status()
                return resp.json()
            except httpx.ConnectError as exc:
                # Local refused proxy ports (e.g. WinError 10061) fail deterministically; surface diagnostic immediately.
                req = getattr(exc, "_request", None)
                raise httpx.ConnectError(self._build_connect_error_hint(exc), request=req) from exc
            except (httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                if attempt < self.MAX_RETRIES:
                    time.sleep(0.5 * attempt)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def parse_kline_row(symbol: str, timeframe: Timeframe, row: list[Any]) -> Bar:
        """Convert one Binance /fapi/v1/klines row into a domain Bar."""
        ts_open = int(row[0])
        ts_close = int(row[6])
        return Bar(
            symbol=symbol,
            timeframe=timeframe,
            ts_open=ts_open,
            ts_close=ts_close,
            open=Decimal(str(row[1])),
            high=Decimal(str(row[2])),
            low=Decimal(str(row[3])),
            close=Decimal(str(row[4])),
            volume=Decimal(str(row[5])),
            is_closed=True,
        )

    def fetch_klines(
        self,
        symbol: str,
        start_ts_ms: int,
        end_ts_ms: int,
        timeframe: Timeframe = Timeframe.M5,
    ) -> list[Bar]:
        """Paginate public klines between [start_ts_ms, end_ts_ms] inclusive."""
        bars: list[Bar] = []
        cursor = start_ts_ms
        step_ms = timeframe.interval_ms

        with self._http_factory.create_sync_client(self._binance.mainnet_fapi_url) as client:
            while cursor <= end_ts_ms:
                rows = self._get_page(
                    client,
                    {
                        "symbol": symbol,
                        "interval": timeframe.value,
                        "startTime": cursor,
                        "endTime": end_ts_ms,
                        "limit": self.MAX_LIMIT,
                    },
                )
                if not rows:
                    break
                for row in rows:
                    bar = self.parse_kline_row(symbol, timeframe, row)
                    if bar.ts_open <= end_ts_ms:
                        bars.append(bar)
                last_open = int(rows[-1][0])
                next_cursor = last_open + step_ms
                if next_cursor <= cursor or len(rows) < self.MAX_LIMIT:
                    break
                cursor = next_cursor
        return bars
