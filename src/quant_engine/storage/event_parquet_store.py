"""Parquet storage for 1m Spot and Perpetual RichBar datasets used by event contract strategies."""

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


def merge_1m_numpy(
    existing: dict[str, np.ndarray] | None,
    new_rows: list[Any],
    *,
    min_ts_ms: int | None = None,
) -> dict[str, np.ndarray]:
    """Merge new raw Binance 1m rows into an existing sorted NumPy dataset with dedup by ts_open."""
    has_existing = bool(existing and len(existing.get("ts_open", ())) > 0)
    if not new_rows:
        if not has_existing:
            return {}
        assert existing is not None
        return trim_1m_numpy(existing, min_ts_ms) if min_ts_ms is not None else existing

    incoming = rows_to_1m_numpy(new_rows)
    if has_existing:
        assert existing is not None
        merged = {k: np.concatenate([existing[k], incoming[k]]) for k in NUMPY_COLUMNS}
    else:
        merged = incoming

    # Deduplicate by ts_open keeping the LATEST occurrence (incoming overrides stale bar on overlap)
    ts = merged["ts_open"]
    order = np.argsort(ts, kind="mergesort")
    ts_sorted = ts[order]
    # Keep last index for each duplicate ts_open
    keep = np.ones(len(ts_sorted), dtype=bool)
    keep[:-1] = ts_sorted[:-1] != ts_sorted[1:]
    final_idx = order[keep]
    result = {k: merged[k][final_idx] for k in NUMPY_COLUMNS}
    if min_ts_ms is not None:
        return trim_1m_numpy(result, min_ts_ms)
    return result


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
        """Persist pre-sorted NumPy 1m arrays directly into Zstd-compressed Parquet."""
        table = pa.table(
            {col: pa.array(data[col], type=self.SCHEMA.field(col).type) for col in NUMPY_COLUMNS},
            schema=self.SCHEMA,
        )
        target = self.path_for(symbol, market)
        pq.write_table(table, target, compression="zstd")
        return target

    def read_numpy(self, symbol: str, market: str = "spot") -> dict[str, np.ndarray]:
        """Load 1m dataset directly into contiguous NumPy arrays for ultra-fast research & WFO."""
        target = self.path_for(symbol, market)
        if not target.exists():
            return {}
        table = pq.read_table(target)
        return {name: table[name].to_numpy(zero_copy_only=False) for name in table.column_names}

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
        step_ms = 60_000
        # Keep 1 extra minute slack so boundary lookbacks never clip the opening bar
        min_keep_ms = start_ms - step_ms

        cur = self._mem.get(key)
        if not cur or len(cur.get("ts_open", ())) == 0:
            cur = self._load_best_seed(key[0], key[1], min_keep_ms)
            if cur:
                self._mem[key] = cur

        ranges_to_fetch: list[tuple[int, int]] = []
        if not cur or len(cur.get("ts_open", ())) == 0:
            ranges_to_fetch.append((start_ms, end_ms))
        else:
            first_ts = int(cur["ts_open"][0])
            last_ts = int(cur["ts_open"][-1])
            # Stale cache older than entire lookback window -> fetch full window
            if last_ts < start_ms - step_ms:
                cur = {}
                ranges_to_fetch.append((start_ms, end_ms))
            else:
                if first_ts > start_ms + step_ms:
                    ranges_to_fetch.append((start_ms, first_ts - step_ms))
                if last_ts < end_ms:
                    ranges_to_fetch.append((last_ts + step_ms, end_ms))

        cached_before = len(cur["ts_open"]) if (cur and len(cur.get("ts_open", ())) > 0) else 0
        new_rows: list[Any] = []
        http_calls = 0
        for rs, re_ts in ranges_to_fetch:
            if rs > re_ts:
                continue
            http_calls += 1
            batch = fetch_range_fn(key[0], key[1], rs, re_ts)
            if batch:
                new_rows.extend(batch)

        if new_rows:
            cur = merge_1m_numpy(cur, new_rows, min_ts_ms=min_keep_ms)
            self._mem[key] = cur
            if persist and cur and len(cur.get("ts_open", ())) > 0:
                self._live_store.write_numpy(key[0], key[1], cur)
        elif cur:
            cur = trim_1m_numpy(cur, min_keep_ms)
            self._mem[key] = cur

        return cur or {}, {
            "fetched_bars": len(new_rows),
            "cached_bars": cached_before,
            "http_calls": http_calls,
        }

