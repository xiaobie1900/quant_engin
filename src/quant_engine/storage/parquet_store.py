"""Parquet store for large-volume historical 5m/1H OHLCV bars."""

from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from quant_engine.domain.enums import Timeframe
from quant_engine.domain.models import Bar


class ParquetBarStore:
    """Reads and writes historical Bar sequences as Parquet files."""

    SCHEMA = pa.schema(
        [
            ("symbol", pa.string()),
            ("timeframe", pa.string()),
            ("ts_open", pa.int64()),
            ("ts_close", pa.int64()),
            ("open", pa.string()),
            ("high", pa.string()),
            ("low", pa.string()),
            ("close", pa.string()),
            ("volume", pa.string()),
            ("is_closed", pa.bool_()),
        ]
    )

    def __init__(self, base_dir: Path | str) -> None:
        self._base_dir = Path(base_dir)
        self._base_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, symbol: str, timeframe: Timeframe) -> Path:
        return self._base_dir / f"{symbol}_{timeframe.value}.parquet"

    def write_bars(self, symbol: str, timeframe: Timeframe, bars: list[Bar]) -> Path:
        target = self.path_for(symbol, timeframe)
        table = pa.table(
            {
                "symbol": [b.symbol for b in bars],
                "timeframe": [b.timeframe.value for b in bars],
                "ts_open": [b.ts_open for b in bars],
                "ts_close": [b.ts_close for b in bars],
                "open": [str(b.open) for b in bars],
                "high": [str(b.high) for b in bars],
                "low": [str(b.low) for b in bars],
                "close": [str(b.close) for b in bars],
                "volume": [str(b.volume) for b in bars],
                "is_closed": [b.is_closed for b in bars],
            },
            schema=self.SCHEMA,
        )
        pq.write_table(table, target)
        return target

    def read_bars(self, symbol: str, timeframe: Timeframe) -> list[Bar]:
        target = self.path_for(symbol, timeframe)
        if not target.exists():
            return []
        table = pq.read_table(target)
        rows = table.to_pylist()
        return [
            Bar(
                symbol=row["symbol"],
                timeframe=Timeframe(row["timeframe"]),
                ts_open=int(row["ts_open"]),
                ts_close=int(row["ts_close"]),
                open=Decimal(row["open"]),
                high=Decimal(row["high"]),
                low=Decimal(row["low"]),
                close=Decimal(row["close"]),
                volume=Decimal(row["volume"]),
                is_closed=bool(row["is_closed"]),
            )
            for row in rows
        ]
