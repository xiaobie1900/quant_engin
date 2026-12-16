"""Unified HTTP and WebSocket client factories honoring ProxyConfig."""

import httpx

from quant_engine.config import ProxyConfig


class HttpClientFactory:
    """Creates httpx clients configured with optional HTTP/SOCKS5 proxy."""

    def __init__(self, proxy_config: ProxyConfig) -> None:
        self._proxy_config = proxy_config

    def _resolved_proxy(self) -> str | None:
        _, proxy_url = self._proxy_config.effective_proxy_info()
        return proxy_url or None

    def create_sync_client(self, base_url: str = "") -> httpx.Client:
        return httpx.Client(
            base_url=base_url,
            proxy=self._resolved_proxy(),
            timeout=self._proxy_config.timeout_seconds,
        )

    def create_async_client(self, base_url: str = "") -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=base_url,
            proxy=self._resolved_proxy(),
            timeout=self._proxy_config.timeout_seconds,
        )
