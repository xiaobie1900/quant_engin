"""High-throughput concurrent Binance Spot & Futures 1m rich kline fetcher."""

import asyncio
from collections.abc import Sequence
from typing import Any

import httpx

from quant_engine.adapters.connectivity import diagnose_http_status
from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import ProxyConfig


class BinanceIpBannedError(RuntimeError):
    """Raised immediately on HTTP 418 IP ban so callers stop issuing further requests."""


class RichKlineFetcher:
    """Fetches public 1m klines (with taker buy volume & trade count) from Binance Spot & Perp.

    Supports both one-shot range downloads (backfill/sync) and Keep-Alive concurrent batch
    fetching (low-latency live incremental refresh / WS fallback).
    """

    SPOT_BASE_URL = "https://api.binance.com"
    PERP_BASE_URL = "https://fapi.binance.com"
    # Never retry HTTP 418 (IP ban) — retrying hammers the banned IP and extends the ban duration.
    RETRYABLE = {429, 500, 502, 503, 504}

    def __init__(
        self,
        proxy_config: ProxyConfig | None = None,
        concurrency: int = 8,
        *,
        default_max_retries: int = 8,
    ) -> None:
        self._proxy = proxy_config or ProxyConfig()
        self._http_factory = HttpClientFactory(self._proxy)
        self._concurrency = max(1, min(concurrency, 12))
        self._default_max_retries = max(1, default_max_retries)
        self._clients: dict[str, httpx.AsyncClient] = {}
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _create_client(self, market: str, timeout_s: float | None = None) -> httpx.AsyncClient:
        is_spot = market.lower() == "spot"
        base_url = self.SPOT_BASE_URL if is_spot else self.PERP_BASE_URL
        limits = httpx.Limits(
            max_keepalive_connections=max(self._concurrency, 6),
            max_connections=max(self._concurrency * 2, 12),
            # Keep TLS connections warm across 5m boundaries so fallback REST avoids handshake cost
            keepalive_expiry=330.0,
        )
        effective_timeout = timeout_s if timeout_s is not None else self._proxy.timeout_seconds
        _, proxy_url = self._proxy.effective_proxy_info()
        return httpx.AsyncClient(
            base_url=base_url,
            proxy=proxy_url or None,
            timeout=effective_timeout,
            limits=limits,
        )

    def _get_or_create_pooled_client(self, market: str, timeout_s: float | None = None) -> httpx.AsyncClient:
        """Return a loop-bound Keep-Alive AsyncClient for `spot` or `perp`."""
        mkt = "spot" if market.lower() == "spot" else "perp"
        running_loop = asyncio.get_running_loop()
        if self._client_loop is not running_loop:
            self._clients.clear()
            self._client_loop = running_loop
        client = self._clients.get(mkt)
        if client is None or client.is_closed:
            client = self._create_client(mkt, timeout_s=timeout_s)
            self._clients[mkt] = client
        return client

    async def aclose(self) -> None:
        """Close any pooled Keep-Alive AsyncClients owned by the current event loop."""
        for client in list(self._clients.values()):
            if not client.is_closed:
                await client.aclose()
        self._clients.clear()
        self._client_loop = None

    async def _fetch_chunk(
        self,
        client: httpx.AsyncClient,
        sem: asyncio.Semaphore,
        endpoint: str,
        symbol: str,
        start_ms: int,
        end_ms: int,
        limit: int,
        *,
        max_retries: int | None = None,
        timeout_s: float | None = None,
        ban_event: asyncio.Event | None = None,
    ) -> list[list[Any]]:
        params = {
            "symbol": symbol.upper(),
            "interval": "1m",
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": limit,
        }
        retries = max(1, max_retries if max_retries is not None else self._default_max_retries)
        req_kwargs: dict[str, Any] = {"params": params}
        if timeout_s is not None:
            req_kwargs["timeout"] = timeout_s
        async with sem:
            if ban_event is not None and ban_event.is_set():
                raise BinanceIpBannedError("先前请求已触发 HTTP 418 封禁，跳过本分片请求")
            last_exc: Exception | None = None
            last_status: int | None = None
            for attempt in range(1, retries + 1):
                if ban_event is not None and ban_event.is_set():
                    raise BinanceIpBannedError("先前请求已触发 HTTP 418 封禁，中止重试")
                try:
                    resp = await client.get(endpoint, **req_kwargs)
                    last_status = resp.status_code
                    if resp.status_code == 418:
                        if ban_event is not None:
                            ban_event.set()
                        reason, suggestion = diagnose_http_status(418, resp.text, str(resp.request.url))
                        raise BinanceIpBannedError(f"{reason} | 建议: {suggestion}")
                    if resp.status_code in self.RETRYABLE:
                        if attempt >= retries:
                            break
                        retry_after = float(resp.headers.get("Retry-After", "0") or 0)
                        wait_s = max(retry_after, min(0.8 * (1.8 ** (attempt - 1)), 12.0))
                        await asyncio.sleep(wait_s)
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError) as exc:
                    last_exc = exc
                    if attempt < retries:
                        await asyncio.sleep(min(0.6 * attempt, 6.0))
                        continue
                    raise
            if last_exc is not None:
                raise last_exc
            raise RuntimeError(f"Exhausted retries for {symbol} {endpoint} [{start_ms}, {end_ms}] (HTTP {last_status})")

    @staticmethod
    def _build_chunks(market: str, start_ts_ms: int, end_ts_ms: int) -> tuple[str, int, list[tuple[int, int]]]:
        is_spot = market.lower() == "spot"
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
        return endpoint, limit, chunks

    async def fetch_1m_range_async(
        self,
        symbol: str,
        market: str,
        start_ts_ms: int,
        end_ts_ms: int,
        *,
        client: httpx.AsyncClient | None = None,
        sem: asyncio.Semaphore | None = None,
        max_retries: int | None = None,
        timeout_s: float | None = None,
        ban_event: asyncio.Event | None = None,
    ) -> list[list[Any]]:
        """Concurrently download all 1m klines in [start_ts_ms, end_ts_ms] for spot or perp."""
        endpoint, limit, chunks = self._build_chunks(market, start_ts_ms, end_ts_ms)
        if not chunks:
            return []
        eff_sem = sem or asyncio.Semaphore(self._concurrency)

        async def _run_with(c: httpx.AsyncClient) -> list[list[Any]]:
            tasks = [
                self._fetch_chunk(
                    c,
                    eff_sem,
                    endpoint,
                    symbol,
                    s,
                    e,
                    limit,
                    max_retries=max_retries,
                    timeout_s=timeout_s,
                    ban_event=ban_event,
                )
                for s, e in chunks
            ]
            results = await asyncio.gather(*tasks)
            rows: list[list[Any]] = []
            for batch in results:
                rows.extend(batch)
            return rows

        if client is not None:
            all_rows = await _run_with(client)
        else:
            is_spot = market.lower() == "spot"
            base_url = self.SPOT_BASE_URL if is_spot else self.PERP_BASE_URL
            async with self._http_factory.create_async_client(base_url) as owned_client:
                all_rows = await _run_with(owned_client)

        dedup = {int(r[0]): r for r in all_rows if start_ts_ms <= int(r[0]) <= end_ts_ms}
        return [dedup[k] for k in sorted(dedup.keys())]

    async def fetch_1m_ranges_batch_async(
        self,
        requests: Sequence[tuple[str, str, int, int]],
        *,
        reuse_connections: bool = True,
        max_retries: int = 2,
        timeout_s: float = 5.0,
    ) -> tuple[dict[tuple[str, str], list[list[Any]]], dict[tuple[str, str], Exception], bool]:
        """Concurrently fetch multiple (symbol, market, start_ms, end_ms) ranges over Keep-Alive pools.

        Returns `(rows_by_key, errors_by_key, ip_banned)`.
        Aborts remaining queued requests immediately if any HTTP 418 IP ban is detected.
        """
        rows_by_key: dict[tuple[str, str], list[list[Any]]] = {}
        errors_by_key: dict[tuple[str, str], Exception] = {}
        if not requests:
            return rows_by_key, errors_by_key, False

        sem = asyncio.Semaphore(self._concurrency)
        ban_event = asyncio.Event()
        owned_clients: dict[str, httpx.AsyncClient] = {}

        def _client_for(market: str) -> httpx.AsyncClient:
            mkt = "spot" if market.lower() == "spot" else "perp"
            if reuse_connections:
                return self._get_or_create_pooled_client(mkt, timeout_s=timeout_s)
            if mkt not in owned_clients:
                owned_clients[mkt] = self._create_client(mkt, timeout_s=timeout_s)
            return owned_clients[mkt]

        async def _one(sym: str, mkt: str, s_ms: int, e_ms: int) -> tuple[tuple[str, str], list[list[Any]]]:
            key = (sym.upper(), "spot" if mkt.lower() == "spot" else "perp")
            rows = await self.fetch_1m_range_async(
                key[0],
                key[1],
                s_ms,
                e_ms,
                client=_client_for(key[1]),
                sem=sem,
                max_retries=max_retries,
                timeout_s=timeout_s,
                ban_event=ban_event,
            )
            return key, rows

        try:
            task_keys = [(sym.upper(), "spot" if mkt.lower() == "spot" else "perp") for sym, mkt, _, _ in requests]
            tasks = [_one(sym, mkt, s_ms, e_ms) for sym, mkt, s_ms, e_ms in requests]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for key, res in zip(task_keys, results):
                if isinstance(res, BinanceIpBannedError):
                    ban_event.set()
                    errors_by_key[key] = res
                elif isinstance(res, Exception):
                    errors_by_key[key] = res
                else:
                    r_key, rows = res
                    rows_by_key.setdefault(r_key, []).extend(rows)
        finally:
            for c in owned_clients.values():
                if not c.is_closed:
                    await c.aclose()

        return rows_by_key, errors_by_key, ban_event.is_set()

    def fetch_1m_ranges_batch(
        self,
        requests: Sequence[tuple[str, str, int, int]],
        *,
        max_retries: int = 2,
        timeout_s: float = 5.0,
    ) -> tuple[dict[tuple[str, str], list[list[Any]]], dict[tuple[str, str], Exception], bool]:
        """Synchronous wrapper for concurrent batch fetching (one-shot pool per call)."""
        return asyncio.run(
            self.fetch_1m_ranges_batch_async(
                requests,
                reuse_connections=False,
                max_retries=max_retries,
                timeout_s=timeout_s,
            )
        )

    def fetch_1m_range(
        self,
        symbol: str,
        market: str,
        start_ts_ms: int,
        end_ts_ms: int,
    ) -> list[list[Any]]:
        """Synchronous convenience wrapper around fetch_1m_range_async."""
        return asyncio.run(self.fetch_1m_range_async(symbol, market, start_ts_ms, end_ts_ms))
