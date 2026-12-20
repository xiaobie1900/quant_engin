"""High-throughput concurrent Binance Spot & Futures 1m rich kline fetcher."""

import asyncio
from typing import Any

import httpx

from quant_engine.adapters.connectivity import diagnose_http_status
from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import ProxyConfig


class BinanceIpBannedError(RuntimeError):
    """Raised immediately on HTTP 418 IP ban so callers stop issuing further requests."""


class RichKlineFetcher:
    """Fetches public 1m klines (with taker buy volume & trade count) from Binance Spot & Perp."""

    SPOT_BASE_URL = "https://api.binance.com"
    PERP_BASE_URL = "https://fapi.binance.com"
    # Never retry HTTP 418 (IP ban) — retrying hammers the banned IP and extends the ban duration.
    RETRYABLE = {429, 500, 502, 503, 504}

    def __init__(
        self,
        proxy_config: ProxyConfig | None = None,
        concurrency: int = 8,
    ) -> None:
        self._proxy = proxy_config or ProxyConfig()
        self._http_factory = HttpClientFactory(self._proxy)
        self._concurrency = max(1, min(concurrency, 12))

    async def _fetch_chunk(
        self,
        client: httpx.AsyncClient,
        sem: asyncio.Semaphore,
        endpoint: str,
        symbol: str,
        start_ms: int,
        end_ms: int,
        limit: int,
    ) -> list[list[Any]]:
        params = {
            "symbol": symbol.upper(),
            "interval": "1m",
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": limit,
        }
        async with sem:
            last_exc: Exception | None = None
            last_status: int | None = None
            for attempt in range(1, 9):
                try:
                    resp = await client.get(endpoint, params=params)
                    last_status = resp.status_code
                    if resp.status_code == 418:
                        reason, suggestion = diagnose_http_status(418, resp.text, str(resp.request.url))
                        raise BinanceIpBannedError(f"{reason} | 建议: {suggestion}")
                    if resp.status_code in self.RETRYABLE:
                        retry_after = float(resp.headers.get("Retry-After", "0") or 0)
                        wait_s = max(retry_after, min(1.0 * (1.8 ** (attempt - 1)), 20.0))
                        await asyncio.sleep(wait_s)
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError) as exc:
                    last_exc = exc
                    if attempt < 8:
                        await asyncio.sleep(min(1.0 * attempt, 10.0))
                        continue
                    raise
            if last_exc is not None:
                raise last_exc
            raise RuntimeError(f"Exhausted retries for {symbol} {endpoint} [{start_ms}, {end_ms}] (HTTP {last_status})")

    async def fetch_1m_range_async(
        self,
        symbol: str,
        market: str,
        start_ts_ms: int,
        end_ts_ms: int,
    ) -> list[list[Any]]:
        """Concurrently download all 1m klines in [start_ts_ms, end_ts_ms] for spot or perp."""
        is_spot = market.lower() == "spot"
        base_url = self.SPOT_BASE_URL if is_spot else self.PERP_BASE_URL
        endpoint = "/api/v3/klines" if is_spot else "/fapi/v1/klines"
        limit = 1000 if is_spot else 1500
        step_ms = 60_000
        chunk_span_ms = limit * step_ms

        chunks: list[tuple[int, int]] = []
        cursor = start_ts_ms
        while cursor <= end_ts_ms:
            chunk_end = min(cursor + chunk_span_ms - step_ms, end_ts_ms)
            chunks.append((cursor, chunk_end))
            cursor = chunk_end + step_ms

        sem = asyncio.Semaphore(self._concurrency)
        all_rows: list[list[Any]] = []
        async with self._http_factory.create_async_client(base_url) as client:
            tasks = [
                self._fetch_chunk(client, sem, endpoint, symbol, s, e, limit)
                for s, e in chunks
            ]
            results = await asyncio.gather(*tasks)
            for batch in results:
                all_rows.extend(batch)

        dedup = {int(r[0]): r for r in all_rows if start_ts_ms <= int(r[0]) <= end_ts_ms}
        return [dedup[k] for k in sorted(dedup.keys())]

    def fetch_1m_range(
        self,
        symbol: str,
        market: str,
        start_ts_ms: int,
        end_ts_ms: int,
    ) -> list[list[Any]]:
        """Synchronous convenience wrapper around fetch_1m_range_async."""
        return asyncio.run(self.fetch_1m_range_async(symbol, market, start_ts_ms, end_ts_ms))
