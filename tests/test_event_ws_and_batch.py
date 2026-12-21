"""Tests for BinanceDual1mWSFeed, Keep-Alive concurrent batch REST, WS fast-path cache, and model caching."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import Any

import httpx

from quant_engine.adapters.event_ws import BinanceDual1mWSFeed
from quant_engine.adapters.rich_kline_fetcher import BinanceIpBannedError, RichKlineFetcher
from quant_engine.config import BinanceConfig
from quant_engine.storage.event_parquet_store import RollingEvent1mCache
from quant_engine.strategy.event_contract.config import EventStrategyConfig

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import run_event_live  # noqa: E402


def _make_row(ts_open: int, close: float = 100.0) -> list[Any]:
    return [
        ts_open,
        str(close),
        str(close + 1.0),
        str(close - 1.0),
        str(close),
        "10.0",
        ts_open + 59_999,
        "1000.0",
        50,
        "5.0",
        "500.0",
    ]


def test_event_ws_uses_split_perp_market_stream_and_parses_11_fields() -> None:
    feed = BinanceDual1mWSFeed(["BTCUSDT", "ethusdt", "BTCUSDT"])
    spot_urls = feed.build_stream_urls("spot")
    perp_urls = feed.build_stream_urls("perp")

    assert spot_urls[0] == "wss://stream.binance.com:9443/stream?streams=btcusdt@kline_1m/ethusdt@kline_1m"
    assert spot_urls[1] == "wss://stream.binance.com/stream?streams=btcusdt@kline_1m/ethusdt@kline_1m"
    # USDS-M Futures kline_1m MUST use /market/stream (and PA BinanceConfig default matches)
    assert perp_urls == ("wss://fstream.binance.com/market/stream?streams=btcusdt@kline_1m/ethusdt@kline_1m",)
    assert BinanceConfig().mainnet_ws_url == "wss://fstream.binance.com/market/stream"

    # Unclosed tick ignored
    unclosed = {
        "stream": "btcusdt@kline_1m",
        "data": {
            "e": "kline",
            "k": {"s": "BTCUSDT", "i": "1m", "t": 1000, "T": 60999, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "v": "10", "q": "15", "n": 5, "V": "4", "Q": "6", "x": False},
        },
    }
    assert feed.parse_kline_row(unclosed) is None

    # Wrong timeframe ignored
    wrong_tf = {
        "stream": "btcusdt@kline_5m",
        "data": {
            "e": "kline",
            "k": {"s": "BTCUSDT", "i": "5m", "t": 1000, "T": 300999, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "v": "10", "q": "15", "n": 5, "V": "4", "Q": "6", "x": True},
        },
    }
    assert feed.parse_kline_row(wrong_tf) is None

    # Closed 1m bar converts to exact 11-field REST schema
    closed = {
        "stream": "ethusdt@kline_1m",
        "data": {
            "e": "kline",
            "k": {
                "s": "ETHUSDT",
                "i": "1m",
                "t": 1700000040000,
                "T": 1700000099999,
                "o": "2000.1",
                "h": "2005.2",
                "l": "1998.0",
                "c": "2003.4",
                "v": "123.4",
                "q": "246800.0",
                "n": 849,
                "V": "65.1",
                "Q": "130200.0",
                "x": True,
            },
        },
    }
    parsed = feed.parse_kline_row(closed)
    assert parsed is not None
    sym, row = parsed
    assert sym == "ETHUSDT"
    assert row == [
        1700000040000,
        "2000.1",
        "2005.2",
        "1998.0",
        "2003.4",
        "123.4",
        1700000099999,
        "246800.0",
        849,
        "65.1",
        "130200.0",
    ]


def test_rolling_cache_ws_ingest_and_plan_missing_zero_http(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000
    step = 60_000
    cache = RollingEvent1mCache(tmp_path / "event_1m")

    # Stream 6 consecutive closed bars for BTCUSDT spot & perp via WS fast path
    for i in range(6):
        cache.ingest_closed_bar("BTCUSDT", "spot", _make_row(t0 + i * step, 100.0 + i))
        cache.ingest_closed_bar("BTCUSDT", "perp", _make_row(t0 + i * step, 100.5 + i))

    # Duplicate/updated bar overrides in place cleanly
    cache.ingest_closed_bar("BTCUSDT", "spot", _make_row(t0 + 4 * step, 999.0))
    assert cache.has_bar_at("BTCUSDT", "spot", t0 + 5 * step)
    assert not cache.has_bar_at("BTCUSDT", "spot", t0 + 6 * step)
    spot = cache.get_cached("BTCUSDT", "spot")
    assert len(spot["ts_open"]) == 6
    assert float(spot["close"][4]) == 999.0

    # When WS covers the full range, plan_missing_ranges emits ZERO HTTP calls
    reqs, cached_counts = cache.plan_missing_ranges(["BTCUSDT"], t0, t0 + 5 * step)
    assert reqs == []
    assert cached_counts[("BTCUSDT", "spot")] == 6
    assert cached_counts[("BTCUSDT", "perp")] == 6

    # Missing trailing bar produces only the exact 1-bar gap
    reqs2, _ = cache.plan_missing_ranges(["BTCUSDT"], t0, t0 + 6 * step)
    assert reqs2 == [
        ("BTCUSDT", "spot", t0 + 6 * step, t0 + 6 * step),
        ("BTCUSDT", "perp", t0 + 6 * step, t0 + 6 * step),
    ]

    # Applying fetched rows fills gap cleanly
    cache.apply_fetched_rows("BTCUSDT", "spot", [_make_row(t0 + 6 * step, 106.0)], start_ms=t0, persist=True)
    assert cache.has_bar_at("BTCUSDT", "spot", t0 + 6 * step)


def test_rich_fetcher_concurrent_batch_and_418_fast_abort() -> None:
    t0 = 1_700_000_000_000
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sym = request.url.params["symbol"]
        calls.append(sym)
        if sym == "ETHUSDT":
            return httpx.Response(418, text='{"code":-1003,"msg":"IP banned until 1700000600000"}')
        return httpx.Response(200, json=[_make_row(t0, 100.0)])

    async def _run_test() -> None:
        fetcher = RichKlineFetcher(concurrency=4, default_max_retries=2)
        # Inject MockTransport clients for spot & perp
        fetcher._clients = {
            "spot": httpx.AsyncClient(base_url=fetcher.SPOT_BASE_URL, transport=httpx.MockTransport(handler)),
            "perp": httpx.AsyncClient(base_url=fetcher.PERP_BASE_URL, transport=httpx.MockTransport(handler)),
        }
        fetcher._client_loop = asyncio.get_running_loop()
        try:
            rows_by_key, errors_by_key, ip_banned = await fetcher.fetch_1m_ranges_batch_async(
                [
                    ("BTCUSDT", "spot", t0, t0),
                    ("ETHUSDT", "spot", t0, t0),
                    ("SOLUSDT", "perp", t0, t0),
                ],
                reuse_connections=True,
                max_retries=2,
                timeout_s=2.0,
            )
            assert ip_banned is True
            assert isinstance(errors_by_key[("ETHUSDT", "spot")], BinanceIpBannedError)
            # ETHUSDT must NOT be retried on 418
            assert calls.count("ETHUSDT") == 1
            assert ("BTCUSDT", "spot") in rows_by_key or ("SOLUSDT", "perp") in rows_by_key
        finally:
            await fetcher.aclose()

    asyncio.run(_run_test())


def test_should_retrain_model_respects_interval() -> None:
    cfg = EventStrategyConfig(window_minutes=5, retrain_interval_windows=576)  # 2 days
    t0 = 1_700_000_000_000
    assert run_event_live.should_retrain_model(None, t0, cfg) is True
    assert run_event_live.should_retrain_model(t0, t0 + 575 * 5 * 60_000, cfg) is False
    assert run_event_live.should_retrain_model(t0, t0 + 576 * 5 * 60_000, cfg) is True
