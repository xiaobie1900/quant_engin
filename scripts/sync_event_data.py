"""CLI script to sync multi-symbol 1m Spot and Perpetual klines for Event Contract research."""

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.adapters.rich_kline_fetcher import RichKlineFetcher
from quant_engine.config import AppConfig
from quant_engine.storage.event_parquet_store import EventParquetStore

DEFAULT_SYMBOLS = ("ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync 1m Spot & Perp klines for Event Contracts.")
    parser.add_argument(
        "--symbols",
        type=str,
        default=",".join(DEFAULT_SYMBOLS),
        help="Comma-separated symbols (default: ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT)",
    )
    parser.add_argument("--days", type=int, default=150, help="Historical days to sync (default: 150)")
    parser.add_argument(
        "--markets",
        type=str,
        default="spot,perp",
        help="Comma-separated markets to sync: spot,perp",
    )
    parser.add_argument("--concurrency", type=int, default=8, help="Concurrent HTTP requests")
    parser.add_argument("--config", type=str, default=None, help="Optional YAML config path")
    args = parser.parse_args()

    cfg = AppConfig.from_yaml(args.config) if args.config else AppConfig()
    fetcher = RichKlineFetcher(proxy_config=cfg.proxy, concurrency=args.concurrency)
    store = EventParquetStore(Path(cfg.storage.parquet_dir) / "event_1m")

    # Align end_ts cleanly to the most recently completed 15m boundary
    now_ms = int(time.time() * 1000)
    end_ts_ms = (now_ms // 900_000) * 900_000 - 60_000
    start_ts_ms = end_ts_ms - args.days * 86_400_000 + 60_000

    start_iso = datetime.fromtimestamp(start_ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    end_iso = datetime.fromtimestamp(end_ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"[sync_event_data] Range: {start_iso} -> {end_iso} ({args.days} days)")

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    markets = [m.strip().lower() for m in args.markets.split(",") if m.strip()]

    for sym in symbols:
        for mkt in markets:
            t0 = time.perf_counter()
            rows = fetcher.fetch_1m_range(sym, mkt, start_ts_ms, end_ts_ms)
            out_path = store.write_raw_rows(sym, mkt, rows)
            dt = time.perf_counter() - t0
            print(f"  [OK] {sym:<8} {mkt:<4} -> {len(rows):>7,} bars ({dt:.1f}s) -> {out_path}")


if __name__ == "__main__":
    main()
