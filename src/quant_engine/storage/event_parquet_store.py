"""Parquet storage for 1m Spot and Perpetual RichBar datasets used by event contract strategies."""

from decimal import Decimal
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from quant_engine.domain.event_models import RichBar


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
