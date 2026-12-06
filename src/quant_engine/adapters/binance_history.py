"""Binance USDS-M Futures mainnet historical 5m kline fetcher."""

from decimal import Decimal
from typing import Any

from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import BinanceConfig, ProxyConfig
from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar


class BinanceHistoryFetcher:
    """Fetches public historical OHLCV klines from Binance USDS-M mainnet."""

    MAX_LIMIT = 1500

    def __init__(
        self,
        proxy_config: ProxyConfig | None = None,
        binance_config: BinanceConfig | None = None,
    ) -> None:
        self._proxy = proxy_config or ProxyConfig()
        self._binance = binance_config or BinanceConfig()
        self._http_factory = HttpClientFactory(self._proxy)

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
                resp = client.get(
                    "/fapi/v1/klines",
                    params={
                        "symbol": symbol,
                        "interval": timeframe.value,
                        "startTime": cursor,
                        "endTime": end_ts_ms,
                        "limit": self.MAX_LIMIT,
                    },
                )
                resp.raise_for_status()
                rows: list[list[Any]] = resp.json()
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
