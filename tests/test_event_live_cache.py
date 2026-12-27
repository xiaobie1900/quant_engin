"""Tests for RollingEvent1mCache incremental fetching, dedup, seed isolation, and 418 abort."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from quant_engine.storage.event_parquet_store import (
    EventParquetStore,
    RollingEvent1mCache,
    merge_1m_numpy,
    merge_live_cache_into_archive,
    read_event_1m_with_live_cache,
)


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


def test_merge_1m_numpy_dedup_sort_and_trim() -> None:
    t0 = 1_700_000_000_000
    step = 60_000
    existing = merge_1m_numpy(None, [_make_row(t0 + i * step, 100.0 + i) for i in range(5)])
    assert list(existing["ts_open"]) == [t0 + i * step for i in range(5)]

    # Incoming overlaps ts_open = t0 + 4*step with updated close=999.0 and adds bars 5, 6
    updated = merge_1m_numpy(
        existing,
        [
            _make_row(t0 + 4 * step, 999.0),
            _make_row(t0 + 6 * step, 106.0),
            _make_row(t0 + 5 * step, 105.0),
        ],
        min_ts_ms=t0 + 2 * step,
    )
    assert list(updated["ts_open"]) == [t0 + i * step for i in range(2, 7)]
    # Overlap bar keeps incoming value (999.0)
    idx_4 = list(updated["ts_open"]).index(t0 + 4 * step)
    assert float(updated["close"][idx_4]) == 999.0


def test_rolling_cache_seeds_readonly_and_fetches_only_delta(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000
    step = 60_000
    seed_dir = tmp_path / "event_1m"
    seed_store = EventParquetStore(seed_dir)
    # Seed 20 bars in main backtest parquet
    seed_rows = [_make_row(t0 + i * step, 100.0 + i) for i in range(20)]
    seed_store.write_raw_rows("BTCUSDT", "spot", seed_rows)

    calls: list[tuple[int, int]] = []

    def _fake_fetch(symbol: str, market: str, start_ms: int, end_ms: int) -> list[list[Any]]:
        calls.append((start_ms, end_ms))
        out = []
        cur = start_ms
        while cur <= end_ms:
            out.append(_make_row(cur, 200.0))
            cur += step
        return out

    cache = RollingEvent1mCache(seed_dir)
    # Round 1: needs [t0 + 5*step, t0 + 24*step] -> should ONLY fetch tail [t0 + 20*step, t0 + 24*step] (5 bars!)
    data1, st1 = cache.refresh_series("BTCUSDT", "spot", t0 + 5 * step, t0 + 24 * step, _fake_fetch)
    assert calls == [(t0 + 20 * step, t0 + 24 * step)]
    assert st1["http_calls"] == 1
    assert st1["fetched_bars"] == 5
    assert st1["cached_bars"] == 16  # bars 4..19 (min_keep = t0 + 4*step)
    assert int(data1["ts_open"][-1]) == t0 + 24 * step

    # Verify main 150d backtest parquet was NOT modified or truncated (still has all 20 bars)
    orig = seed_store.read_numpy("BTCUSDT", "spot")
    assert len(orig["ts_open"]) == 20

    # Round 2: already up to date -> ZERO HTTP calls
    calls.clear()
    data2, st2 = cache.refresh_series("BTCUSDT", "spot", t0 + 5 * step, t0 + 24 * step, _fake_fetch)
    assert calls == []
    assert st2["http_calls"] == 0
    assert st2["fetched_bars"] == 0
    assert int(data2["ts_open"][-1]) == t0 + 24 * step

    # Round 3: brand new cache instance simulating process restart -> loads .live_cache/ & fetches only 3 new bars!
    calls.clear()
    restarted_cache = RollingEvent1mCache(seed_dir)
    data3, st3 = restarted_cache.refresh_series("BTCUSDT", "spot", t0 + 10 * step, t0 + 27 * step, _fake_fetch)
    assert calls == [(t0 + 25 * step, t0 + 27 * step)]
    assert st3["http_calls"] == 1
    assert st3["fetched_bars"] == 3
    assert int(data3["ts_open"][0]) == t0 + 9 * step  # trimmed to start_ms - step
    assert int(data3["ts_open"][-1]) == t0 + 27 * step


def test_rolling_cache_cold_start_and_stale_seed_refetch(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000
    step = 60_000
    calls: list[tuple[int, int]] = []

    def _fake_fetch(symbol: str, market: str, start_ms: int, end_ms: int) -> list[list[Any]]:
        calls.append((start_ms, end_ms))
        return [_make_row(cur, 150.0) for cur in range(start_ms, end_ms + 1, step)]

    cache = RollingEvent1mCache(tmp_path / "empty_event_1m")
    # Cold start pulls full requested window once
    data, st = cache.refresh_series("ETHUSDT", "perp", t0, t0 + 5 * step, _fake_fetch)
    assert calls == [(t0, t0 + 5 * step)]
    assert st["fetched_bars"] == 6
    assert len(data["ts_open"]) == 6

    # If window jumps far beyond cache (stale cache), re-fetches cleanly
    calls.clear()
    far_s = t0 + 100 * step
    far_e = t0 + 104 * step
    data2, st2 = cache.refresh_series("ETHUSDT", "perp", far_s, far_e, _fake_fetch)
    assert calls == [(far_s, far_e)]
    assert st2["fetched_bars"] == 5
    assert list(data2["ts_open"]) == [far_s + i * step for i in range(5)]


def test_read_event_1m_with_live_cache_merges_and_prefers_live(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000
    step = 60_000
    base_dir = tmp_path / "event_1m"
    live_dir = base_dir / ".live_cache"
    main_store = EventParquetStore(base_dir)
    live_store = EventParquetStore(live_dir)

    # Main holds bars 0..4, live cache holds bars 3..7 with updated close at bar 4
    main_store.write_raw_rows("BTCUSDT", "spot", [_make_row(t0 + i * step, 100.0 + i) for i in range(5)])
    live_rows = [_make_row(t0 + i * step, 200.0 + i) for i in range(3, 8)]
    live_store.write_raw_rows("BTCUSDT", "spot", live_rows)

    merged = read_event_1m_with_live_cache(base_dir, "BTCUSDT", "spot")
    assert list(merged["ts_open"]) == [t0 + i * step for i in range(8)]
    # Bar 2 comes from main (102.0), bar 4 comes from live cache (204.0), bar 7 from live (207.0)
    assert float(merged["close"][2]) == 102.0
    assert float(merged["close"][4]) == 204.0
    assert float(merged["close"][7]) == 207.0

    # Time range slicing spans seamlessly across main and live cache
    sliced = read_event_1m_with_live_cache(
        base_dir,
        "BTCUSDT",
        "spot",
        start_ts=t0 + 1 * step,
        end_ts=t0 + 6 * step,
    )
    assert list(sliced["ts_open"]) == [t0 + i * step for i in range(1, 7)]
    assert float(sliced["close"][0]) == 101.0
    assert float(sliced["close"][-1]) == 206.0


def test_merge_live_cache_into_archive_appends_without_truncating_and_detects_gap(tmp_path: Path) -> None:
    t0 = 1_700_000_000_000
    step = 60_000
    base_dir = tmp_path / "event_1m"
    live_dir = base_dir / ".live_cache"
    main_store = EventParquetStore(base_dir)
    live_store = EventParquetStore(live_dir)

    # Contiguous overlap: main has 0..9, live has 7..14 -> append-only merge yields 0..14 (zero truncation)
    main_store.write_raw_rows("BTCUSDT", "spot", [_make_row(t0 + i * step, 100.0 + i) for i in range(10)])
    live_store.write_raw_rows("BTCUSDT", "spot", [_make_row(t0 + i * step, 200.0 + i) for i in range(7, 15)])

    # Disjoint gap: main has 0..4, live has 10..14 -> 5-minute gap detected and reported
    main_store.write_raw_rows("ETHUSDT", "spot", [_make_row(t0 + i * step, 100.0 + i) for i in range(5)])
    live_store.write_raw_rows("ETHUSDT", "spot", [_make_row(t0 + i * step, 200.0 + i) for i in range(10, 15)])

    summary = merge_live_cache_into_archive(base_dir, ("BTCUSDT", "ETHUSDT"), markets=("spot",))
    assert summary["updated_series"] == 2
    assert summary["added_bars"] == 10  # +5 for BTC, +5 for ETH
    assert summary["gaps"] == [("ETHUSDT", "spot", 5)]

    btc_merged = main_store.read_numpy("BTCUSDT", "spot")
    assert list(btc_merged["ts_open"]) == [t0 + i * step for i in range(15)]
    assert float(btc_merged["close"][0]) == 100.0  # Old archive rows strictly preserved
    assert float(btc_merged["close"][14]) == 214.0
    assert summary["gap_ranges"] == [("ETHUSDT", "spot", t0 + 5 * step, t0 + 9 * step)]


def test_rolling_cache_detects_and_heals_internal_ws_reconnect_hole(tmp_path: Path) -> None:
    """If WS drops for 2 minutes and reconnects before the 5m boundary, internal 1m hole is detected and filled."""
    t0 = 1_700_000_000_000
    step = 60_000
    cache = RollingEvent1mCache(tmp_path / "event_1m")
    # WS streams bar 0, drops bars 1 & 2, then reconnects and streams bars 3 & 4
    for idx in (0, 3, 4):
        cache.ingest_closed_bar("BTCUSDT", "spot", _make_row(t0 + idx * step, 100.0 + idx))

    reqs, counts = cache.plan_missing_ranges(("BTCUSDT",), t0, t0 + 4 * step, markets=("spot",))
    assert counts[("BTCUSDT", "spot")] == 3
    # Must detect the internal [bar 1, bar 2] hole even though first_ts==t0 and last_ts==t0+4*step!
    assert reqs == [("BTCUSDT", "spot", t0 + 1 * step, t0 + 2 * step)]

    cache.apply_fetched_rows(
        "BTCUSDT",
        "spot",
        [_make_row(t0 + 1 * step, 101.0), _make_row(t0 + 2 * step, 102.0)],
        start_ms=t0,
    )
    reqs_after, _ = cache.plan_missing_ranges(("BTCUSDT",), t0, t0 + 4 * step, markets=("spot",))
    assert reqs_after == []
    assert list(cache.get_cached("BTCUSDT", "spot")["ts_open"]) == [t0 + i * step for i in range(5)]
