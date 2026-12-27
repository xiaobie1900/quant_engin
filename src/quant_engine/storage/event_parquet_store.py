"""Parquet storage for 1m Spot and Perpetual RichBar datasets used by event contract strategies."""

import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from quant_engine.domain.event_models import RichBar

NUMPY_COLUMNS: tuple[str, ...] = (
    "ts_open",
    "ts_close",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume",
    "trade_count",
    "taker_buy_base_vol",
    "taker_buy_quote_vol",
)


def rows_to_1m_numpy(rows: list[Any]) -> dict[str, np.ndarray]:
    """Convert raw Binance 1m kline rows into contiguous NumPy arrays matching EventParquetStore."""
    return {
        "ts_open": np.array([int(r[0]) for r in rows], dtype=np.int64),
        "ts_close": np.array([int(r[6]) for r in rows], dtype=np.int64),
        "open": np.array([float(r[1]) for r in rows], dtype=np.float64),
        "high": np.array([float(r[2]) for r in rows], dtype=np.float64),
        "low": np.array([float(r[3]) for r in rows], dtype=np.float64),
        "close": np.array([float(r[4]) for r in rows], dtype=np.float64),
        "volume": np.array([float(r[5]) for r in rows], dtype=np.float64),
        "quote_volume": np.array([float(r[7]) for r in rows], dtype=np.float64),
        "trade_count": np.array([int(r[8]) for r in rows], dtype=np.int64),
        "taker_buy_base_vol": np.array([float(r[9]) for r in rows], dtype=np.float64),
        "taker_buy_quote_vol": np.array([float(r[10]) for r in rows], dtype=np.float64),
    }


def trim_1m_numpy(data: dict[str, np.ndarray], min_ts_ms: int) -> dict[str, np.ndarray]:
    """Keep only bars with ts_open >= min_ts_ms to bound rolling memory & file size."""
    if not data or len(data.get("ts_open", ())) == 0:
        return {}
    mask = data["ts_open"] >= min_ts_ms
    if mask.all():
        return data
    if not mask.any():
        return {}
    return {k: data[k][mask] for k in NUMPY_COLUMNS if k in data}


def merge_1m_arrays(
    existing: dict[str, np.ndarray] | None,
    incoming: dict[str, np.ndarray] | None,
    *,
    min_ts_ms: int | None = None,
) -> dict[str, np.ndarray]:
    """Merge two sorted/unsorted 1m NumPy datasets, deduping by ts_open (incoming wins)."""
    has_existing = bool(existing and len(existing.get("ts_open", ())) > 0)
    has_incoming = bool(incoming and len(incoming.get("ts_open", ())) > 0)
    if not has_incoming:
        if not has_existing:
            return {}
        assert existing is not None
        return trim_1m_numpy(existing, min_ts_ms) if min_ts_ms is not None else existing

    assert incoming is not None
    if has_existing:
        assert existing is not None
        merged = {k: np.concatenate([existing[k], incoming[k]]) for k in NUMPY_COLUMNS}
    else:
        merged = incoming

    # Deduplicate by ts_open keeping the LATEST occurrence (incoming overrides stale bar on overlap)
    ts = merged["ts_open"]
    order = np.argsort(ts, kind="mergesort")
    ts_sorted = ts[order]
    keep = np.ones(len(ts_sorted), dtype=bool)
    keep[:-1] = ts_sorted[:-1] != ts_sorted[1:]
    final_idx = order[keep]
    result = {k: merged[k][final_idx] for k in NUMPY_COLUMNS}
    if min_ts_ms is not None:
        return trim_1m_numpy(result, min_ts_ms)
    return result


def merge_1m_numpy(
    existing: dict[str, np.ndarray] | None,
    new_rows: list[Any],
    *,
    min_ts_ms: int | None = None,
) -> dict[str, np.ndarray]:
    """Merge new raw Binance 1m rows into an existing sorted NumPy dataset with dedup by ts_open."""
    incoming = rows_to_1m_numpy(new_rows) if new_rows else None
    return merge_1m_arrays(existing, incoming, min_ts_ms=min_ts_ms)


class EventParquetStore:
    """Stores and loads high-resolution 1m Spot/Perp RichBars as columnar Parquet files."""

    SCHEMA = pa.schema(
        [
            ("ts_open", pa.int64()),
            ("ts_close", pa.int64()),
            ("open", pa.float64()),
            ("high", pa.float64()),
            ("low", pa.float64()),
            ("close", pa.float64()),
            ("volume", pa.float64()),
            ("quote_volume", pa.float64()),
            ("trade_count", pa.int64()),
            ("taker_buy_base_vol", pa.float64()),
            ("taker_buy_quote_vol", pa.float64()),
        ]
    )

    def __init__(self, base_dir: Path | str = "data/parquet/event_1m") -> None:
        self._base_dir = Path(base_dir)
        self._base_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, symbol: str, market: str = "spot") -> Path:
        return self._base_dir / f"{symbol.upper()}_{market.lower()}_1m.parquet"

    def write_rich_bars(self, symbol: str, market: str, bars: list[RichBar]) -> Path:
        """Persist sorted, deduplicated RichBars into Parquet."""
        dedup: dict[int, RichBar] = {b.ts_open: b for b in bars}
        ordered = [dedup[k] for k in sorted(dedup.keys())]
        table = pa.table(
            {
                "ts_open": [b.ts_open for b in ordered],
                "ts_close": [b.ts_close for b in ordered],
                "open": [float(b.open) for b in ordered],
                "high": [float(b.high) for b in ordered],
                "low": [float(b.low) for b in ordered],
                "close": [float(b.close) for b in ordered],
                "volume": [float(b.volume) for b in ordered],
                "quote_volume": [float(b.quote_volume) for b in ordered],
                "trade_count": [int(b.trade_count) for b in ordered],
                "taker_buy_base_vol": [float(b.taker_buy_base_vol) for b in ordered],
                "taker_buy_quote_vol": [float(b.taker_buy_quote_vol) for b in ordered],
            },
            schema=self.SCHEMA,
        )
        target = self.path_for(symbol, market)
        pq.write_table(table, target, compression="zstd")
        return target

    def write_raw_rows(self, symbol: str, market: str, rows: list[list]) -> Path:
        """Fast write directly from Binance kline list rows without Decimal roundtrip overhead."""
        dedup: dict[int, list] = {int(r[0]): r for r in rows}
        ordered = [dedup[k] for k in sorted(dedup.keys())]
        table = pa.table(
            {
                "ts_open": [int(r[0]) for r in ordered],
                "ts_close": [int(r[6]) for r in ordered],
                "open": [float(r[1]) for r in ordered],
                "high": [float(r[2]) for r in ordered],
                "low": [float(r[3]) for r in ordered],
                "close": [float(r[4]) for r in ordered],
                "volume": [float(r[5]) for r in ordered],
                "quote_volume": [float(r[7]) for r in ordered],
                "trade_count": [int(r[8]) for r in ordered],
                "taker_buy_base_vol": [float(r[9]) for r in ordered],
                "taker_buy_quote_vol": [float(r[10]) for r in ordered],
            },
            schema=self.SCHEMA,
        )
        target = self.path_for(symbol, market)
        pq.write_table(table, target, compression="zstd")
        return target

    def write_numpy(self, symbol: str, market: str, data: dict[str, np.ndarray]) -> Path:
        """Atomically persist pre-sorted NumPy 1m arrays into Zstd-compressed Parquet."""
        table = pa.table(
            {col: pa.array(data[col], type=self.SCHEMA.field(col).type) for col in NUMPY_COLUMNS},
            schema=self.SCHEMA,
        )
        target = self.path_for(symbol, market)
        # Write via temp file + atomic replace so concurrent dashboard reads never see partial files
        tmp_target = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        pq.write_table(table, tmp_target, compression="zstd")
        os.replace(tmp_target, target)
        return target

    def read_ts_open(self, symbol: str, market: str = "spot") -> np.ndarray:
        """Lightweight single-column read of `ts_open` for freshness/coverage checks."""
        target = self.path_for(symbol, market)
        if not target.exists():
            return np.empty(0, dtype=np.int64)
        table = pq.read_table(target, columns=["ts_open"])
        return table["ts_open"].to_numpy(zero_copy_only=False)

    def read_numpy(self, symbol: str, market: str = "spot") -> dict[str, np.ndarray]:
        """Load 1m dataset directly into contiguous NumPy arrays for ultra-fast research & WFO."""
        target = self.path_for(symbol, market)
        if not target.exists():
            return {}
        table = pq.read_table(target)
        return {name: table[name].to_numpy(zero_copy_only=False) for name in table.column_names}


def _slice_1m_numpy(
    data: dict[str, np.ndarray],
    start_ts: int | None,
    end_ts: int | None,
) -> dict[str, np.ndarray]:
    if not data or len(data.get("ts_open", ())) == 0:
        return {}
    if start_ts is None and end_ts is None:
        return data
    ts_arr = data["ts_open"]
    mask = np.ones(len(ts_arr), dtype=bool)
    if start_ts is not None:
        mask &= ts_arr >= start_ts
    if end_ts is not None:
        mask &= ts_arr <= end_ts
    if mask.all():
        return data
    if not mask.any():
        return {}
    return {k: data[k][mask] for k in NUMPY_COLUMNS if k in data}


def read_event_1m_with_live_cache(
    base_dir: Path | str = "data/parquet/event_1m",
    symbol: str = "BTCUSDT",
    market: str = "spot",
    *,
    start_ts: int | None = None,
    end_ts: int | None = None,
    live_cache_dir: Path | str | None = None,
) -> dict[str, np.ndarray]:
    """Read merged 1m bars from main `event_1m/` archive and `.live_cache/` (live wins on overlap)."""
    base_path = Path(base_dir)
    live_path = Path(live_cache_dir) if live_cache_dir is not None else (base_path / ".live_cache")
    main_data: dict[str, np.ndarray] = {}
    live_data: dict[str, np.ndarray] = {}

    main_store = EventParquetStore(base_path) if base_path.exists() else None
    if main_store is not None and main_store.path_for(symbol, market).exists():
        try:
            main_data = _slice_1m_numpy(main_store.read_numpy(symbol, market), start_ts, end_ts)
        except Exception:
            main_data = {}

    live_store = EventParquetStore(live_path) if live_path.exists() else None
    if live_store is not None and live_store.path_for(symbol, market).exists():
        try:
            live_data = _slice_1m_numpy(live_store.read_numpy(symbol, market), start_ts, end_ts)
        except Exception:
            live_data = {}

    if main_data and live_data:
        return merge_1m_arrays(main_data, live_data)
    return live_data or main_data


def merge_live_cache_into_archive(
    base_dir: Path | str = "data/parquet/event_1m",
    symbols: list[str] | tuple[str, ...] = (),
    *,
    markets: tuple[str, ...] = ("spot", "perp"),
    live_cache_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Append-only merge of `.live_cache/` into main `event_1m/` parquet files.

    Prevents a permanent data gap once the 10-day rolling `.live_cache/` slides past the last
    synced timestamp of the main 45d+ training archive. Never truncates historical archive rows.
    """
    base_path = Path(base_dir)
    live_path = Path(live_cache_dir) if live_cache_dir is not None else (base_path / ".live_cache")
    summary: dict[str, Any] = {"updated_series": 0, "added_bars": 0, "gaps": []}
    if not base_path.exists() or not live_path.exists():
        return summary

    main_store = EventParquetStore(base_path)
    live_store = EventParquetStore(live_path)

    for sym in symbols:
        su = sym.upper()
        for mkt in markets:
            ml = mkt.lower()
            main_p = main_store.path_for(su, ml)
            live_p = live_store.path_for(su, ml)
            if not main_p.exists() or not live_p.exists():
                continue
            try:
                main_ts = main_store.read_ts_open(su, ml)
                live_ts = live_store.read_ts_open(su, ml)
                if len(main_ts) == 0 or len(live_ts) == 0:
                    continue
                main_last = int(main_ts[-1])
                live_first = int(live_ts[0])
                live_last = int(live_ts[-1])
                if live_first > main_last + 60_000:
                    gap_min = (live_first - main_last) // 60_000 - 1
                    summary["gaps"].append((su, ml, gap_min))
                    summary.setdefault("gap_ranges", []).append(
                        (su, ml, main_last + 60_000, live_first - 60_000)
                    )
                if live_last <= main_last:
                    continue
                main_data = main_store.read_numpy(su, ml)
                live_data = live_store.read_numpy(su, ml)
                merged = merge_1m_arrays(main_data, live_data, min_ts_ms=None)
                added = max(0, len(merged["ts_open"]) - len(main_data["ts_open"]))
                main_store.write_numpy(su, ml, merged)
                summary["updated_series"] += 1
                summary["added_bars"] += added
            except Exception:
                continue
    return summary

    def read_rich_bars(
        self,
        symbol: str,
        market: str = "spot",
        start_ts: int | None = None,
        end_ts: int | None = None,
    ) -> list[RichBar]:
        """Load 1m dataset as immutable Decimal RichBar domain objects."""
        data = self.read_numpy(symbol, market)
        if not data:
            return []
        ts_open = data["ts_open"]
        mask = np.ones(len(ts_open), dtype=bool)
        if start_ts is not None:
            mask &= ts_open >= start_ts
        if end_ts is not None:
            mask &= ts_open <= end_ts
        idx = np.nonzero(mask)[0]
        bars: list[RichBar] = []
        sym = symbol.upper()
        mkt = market.lower()
        for i in idx:
            bars.append(
                RichBar(
                    symbol=sym,
                    market=mkt,
                    ts_open=int(data["ts_open"][i]),
                    ts_close=int(data["ts_close"][i]),
                    open=Decimal(f"{data['open'][i]:.8f}"),
                    high=Decimal(f"{data['high'][i]:.8f}"),
                    low=Decimal(f"{data['low'][i]:.8f}"),
                    close=Decimal(f"{data['close'][i]:.8f}"),
                    volume=Decimal(f"{data['volume'][i]:.8f}"),
                    quote_volume=Decimal(f"{data['quote_volume'][i]:.8f}"),
                    trade_count=int(data["trade_count"][i]),
                    taker_buy_base_vol=Decimal(f"{data['taker_buy_base_vol'][i]:.8f}"),
                    taker_buy_quote_vol=Decimal(f"{data['taker_buy_quote_vol'][i]:.8f}"),
                    is_closed=True,
                )
            )
        return bars


class RollingEvent1mCache:
    """In-memory + compact disk-backed incremental 1m cache for live event contract loops.

    - Seeds read-only from main backtest Parquet (`seed_dir`, never modified/truncated).
    - Persists only the rolling window (default 10d) inside `live_cache_dir` (`.live_cache/`)
      so restarts resume cleanly with a tiny delta HTTP request instead of re-fetching 10 days.
    - Each subsequent 5m boundary fetches only `[last_ts_open + 60_000, end_ms]` (~5 bars = 1 HTTP req).
    """

    def __init__(
        self,
        base_dir: Path | str = "data/parquet/event_1m",
        *,
        live_cache_dir: Path | str | None = None,
    ) -> None:
        self._seed_store = EventParquetStore(base_dir)
        cache_path = Path(live_cache_dir) if live_cache_dir is not None else (Path(base_dir) / ".live_cache")
        self._live_store = EventParquetStore(cache_path)
        self._mem: dict[tuple[str, str], dict[str, np.ndarray]] = {}

    def _load_best_seed(self, symbol: str, market: str, min_ts_ms: int) -> dict[str, np.ndarray]:
        """Pick whichever existing parquet (live rolling cache vs main backtest parquet) is fresher."""
        best: dict[str, np.ndarray] = {}
        best_last = -1
        for store in (self._live_store, self._seed_store):
            if not store.path_for(symbol, market).exists():
                continue
            try:
                loaded = trim_1m_numpy(store.read_numpy(symbol, market), min_ts_ms)
            except Exception:
                continue
            if loaded and len(loaded["ts_open"]) > 0:
                last_ts = int(loaded["ts_open"][-1])
                if last_ts > best_last:
                    best = loaded
                    best_last = last_ts
        return best

    def get_cached(self, symbol: str, market: str) -> dict[str, np.ndarray]:
        return self._mem.get((symbol.upper(), market.lower()), {})

    def _ensure_loaded(self, symbol: str, market: str, min_keep_ms: int) -> dict[str, np.ndarray]:
        key = (symbol.upper(), market.lower())
        cur = self._mem.get(key)
        if not cur or len(cur.get("ts_open", ())) == 0:
            cur = self._load_best_seed(key[0], key[1], min_keep_ms)
            if cur:
                self._mem[key] = cur
        return cur or {}

    def has_bar_at(self, symbol: str, market: str, ts_open_ms: int) -> bool:
        """Return True if the exact 1m bar `ts_open_ms` is present in memory cache."""
        cur = self._mem.get((symbol.upper(), market.lower()))
        if not cur or len(cur.get("ts_open", ())) == 0:
            return False
        ts_arr = cur["ts_open"]
        if int(ts_arr[-1]) == ts_open_ms:
            return True
        idx = int(np.searchsorted(ts_arr, ts_open_ms))
        return idx < len(ts_arr) and int(ts_arr[idx]) == ts_open_ms

    @staticmethod
    def _compute_missing_ranges(
        cur: dict[str, np.ndarray],
        start_ms: int,
        end_ms: int,
    ) -> tuple[dict[str, np.ndarray], list[tuple[int, int]]]:
        """Compute uncovered [range_start, range_end] gaps for [start_ms, end_ms]."""
        step_ms = 60_000
        if not cur or len(cur.get("ts_open", ())) == 0:
            return {}, [(start_ms, end_ms)]
        first_ts = int(cur["ts_open"][0])
        last_ts = int(cur["ts_open"][-1])
        # Stale cache older than entire lookback window -> fetch full window
        if last_ts < start_ms - step_ms:
            return {}, [(start_ms, end_ms)]
        ranges: list[tuple[int, int]] = []
        if first_ts > start_ms + step_ms:
            ranges.append((start_ms, first_ts - step_ms))
        # Detect any internal 1m holes inside [start_ms, end_ms] (e.g. WS drop + mid-window reconnect)
        ts_arr = cur["ts_open"]
        in_win = ts_arr[(ts_arr >= start_ms) & (ts_arr <= end_ms)]
        if len(in_win) >= 2:
            diffs = np.diff(in_win)
            gap_idxs = np.nonzero(diffs > step_ms)[0]
            for gi in gap_idxs:
                ranges.append((int(in_win[gi]) + step_ms, int(in_win[gi + 1]) - step_ms))
        if last_ts < end_ms:
            ranges.append((last_ts + step_ms, end_ms))
        return cur, [(rs, re_ts) for rs, re_ts in ranges if rs <= re_ts]

    def ingest_closed_bar(
        self,
        symbol: str,
        market: str,
        raw_row: list[Any],
        *,
        min_ts_ms: int | None = None,
        persist: bool = False,
    ) -> bool:
        """Fast-path append one closed 1m WebSocket bar into memory cache (deduped by ts_open)."""
        key = (symbol.upper(), market.lower())
        ts_open = int(raw_row[0])
        cur = self._mem.get(key)
        if not cur or len(cur.get("ts_open", ())) == 0:
            updated = merge_1m_numpy(None, [raw_row], min_ts_ms=min_ts_ms)
            self._mem[key] = updated
            if persist and updated:
                self._live_store.write_numpy(key[0], key[1], updated)
            return True

        last_ts = int(cur["ts_open"][-1])
        if ts_open > last_ts:
            # Common streaming case: strictly monotonic append without full mergesort
            incoming = rows_to_1m_numpy([raw_row])
            updated = {k: np.concatenate([cur[k], incoming[k]]) for k in NUMPY_COLUMNS}
            if min_ts_ms is not None:
                updated = trim_1m_numpy(updated, min_ts_ms)
            self._mem[key] = updated
            if persist and updated:
                self._live_store.write_numpy(key[0], key[1], updated)
            return True

        # Out-of-order or duplicate timestamp -> safe merge override
        updated = merge_1m_numpy(cur, [raw_row], min_ts_ms=min_ts_ms)
        self._mem[key] = updated
        if persist and updated:
            self._live_store.write_numpy(key[0], key[1], updated)
        return True

    def persist_series(self, symbol: str, market: str) -> None:
        """Flush one cached (symbol, market) 1m series to `.live_cache/` Parquet."""
        key = (symbol.upper(), market.lower())
        cur = self._mem.get(key)
        if cur and len(cur.get("ts_open", ())) > 0:
            self._live_store.write_numpy(key[0], key[1], cur)

    def plan_missing_ranges(
        self,
        symbols: list[str] | tuple[str, ...],
        start_ms: int,
        end_ms: int,
        *,
        markets: tuple[str, ...] = ("spot", "perp"),
    ) -> tuple[list[tuple[str, str, int, int]], dict[tuple[str, str], int]]:
        """Seed all series from disk if needed and collect all missing REST gap requests."""
        min_keep_ms = start_ms - 60_000
        requests: list[tuple[str, str, int, int]] = []
        cached_counts: dict[tuple[str, str], int] = {}
        for sym in symbols:
            su = sym.upper()
            for mkt in markets:
                ml = mkt.lower()
                key = (su, ml)
                cur = self._ensure_loaded(su, ml, min_keep_ms)
                trimmed_cur, gaps = self._compute_missing_ranges(cur, start_ms, end_ms)
                if not trimmed_cur and cur:
                    self._mem[key] = {}
                cached_counts[key] = len(trimmed_cur["ts_open"]) if trimmed_cur else 0
                for rs, re_ts in gaps:
                    requests.append((su, ml, rs, re_ts))
        return requests, cached_counts

    def apply_fetched_rows(
        self,
        symbol: str,
        market: str,
        new_rows: list[Any],
        *,
        start_ms: int,
        persist: bool = True,
    ) -> dict[str, np.ndarray]:
        """Merge newly fetched REST rows into cache, trim to window, and optionally persist."""
        key = (symbol.upper(), market.lower())
        min_keep_ms = start_ms - 60_000
        cur = self._mem.get(key) or {}
        if new_rows:
            cur = merge_1m_numpy(cur, new_rows, min_ts_ms=min_keep_ms)
            self._mem[key] = cur
            if persist and cur and len(cur.get("ts_open", ())) > 0:
                self._live_store.write_numpy(key[0], key[1], cur)
        elif cur:
            cur = trim_1m_numpy(cur, min_keep_ms)
            self._mem[key] = cur
        return cur or {}

    def refresh_series(
        self,
        symbol: str,
        market: str,
        start_ms: int,
        end_ms: int,
        fetch_range_fn: Any,
        *,
        persist: bool = True,
    ) -> tuple[dict[str, np.ndarray], dict[str, int]]:
        """Incrementally update one (symbol, market) 1m series covering [start_ms, end_ms].

        Returns `(numpy_data, stats)` where stats contains `fetched_bars`, `cached_bars`, `http_calls`.
        """
        key = (symbol.upper(), market.lower())
        min_keep_ms = start_ms - 60_000
        cur = self._ensure_loaded(key[0], key[1], min_keep_ms)
        cur, ranges_to_fetch = self._compute_missing_ranges(cur, start_ms, end_ms)
        if not cur:
            self._mem.pop(key, None)

        cached_before = len(cur["ts_open"]) if (cur and len(cur.get("ts_open", ())) > 0) else 0
        new_rows: list[Any] = []
        http_calls = 0
        for rs, re_ts in ranges_to_fetch:
            http_calls += 1
            batch = fetch_range_fn(key[0], key[1], rs, re_ts)
            if batch:
                new_rows.extend(batch)

        cur = self.apply_fetched_rows(key[0], key[1], new_rows, start_ms=start_ms, persist=persist)
        return cur or {}, {
            "fetched_bars": len(new_rows),
            "cached_bars": cached_before,
            "http_calls": http_calls,
        }

