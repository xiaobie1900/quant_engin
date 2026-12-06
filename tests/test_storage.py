from decimal import Decimal
from pathlib import Path

from quant_engine.adapters.binance_history import BinanceHistoryFetcher
from quant_engine.config import AppConfig
from quant_engine.domain.enums import (
    CloseReason,
    MarketRegime,
    RiskDecision,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import Bar, ContextSnapshot, SignalRecord, TradeRecord
from quant_engine.storage.parquet_store import ParquetBarStore
from quant_engine.storage.sqlite_store import SQLiteStore


def test_sqlite_and_parquet_roundtrip(tmp_path: Path) -> None:
    db = SQLiteStore(tmp_path / "test.db")
    pq_store = ParquetBarStore(tmp_path / "parquet")

    bar = Bar(
        symbol="BTCUSDT",
        timeframe=Timeframe.M5,
        ts_open=1700006400000,
        ts_close=1700006699999,
        open=Decimal("50000.1"),
        high=Decimal("50100.5"),
        low=Decimal("49950.0"),
        close=Decimal("50050.2"),
        volume=Decimal("123.45"),
    )
    db.save_bar(bar)
    db.save_context_snapshot(
        ContextSnapshot(
            snapshot_id="snap-1",
            symbol="BTCUSDT",
            ts_event=bar.ts_close,
            regime=MarketRegime.TREND_PULLBACK,
            htf_zones=[{"low": "49800", "high": "49950"}],
            indicators={"atr_1h": "250.5"},
        )
    )
    db.save_signal(
        SignalRecord(
            signal_id="sig-1",
            ts_event=bar.ts_close,
            symbol="BTCUSDT",
            source=SignalSource.PYTHON_PA,
            scenario_tag="TREND_PULLBACK",
            plan_json="{}",
            risk_decision=RiskDecision.APPROVED,
        )
    )
    db.save_trade(
        TradeRecord(
            position_id="pos-1",
            symbol="BTCUSDT",
            side=Side.LONG,
            open_scenario="TREND_PULLBACK",
            open_ts=bar.ts_close,
            close_ts=bar.ts_close + 300_000,
            close_reason=CloseReason.LIMIT_TP,
            gross_pnl=Decimal("200"),
            total_fee=Decimal("10"),
            net_pnl=Decimal("190"),
            realized_r=Decimal("1.9"),
            mfe_r=Decimal("2.1"),
            mae_r=Decimal("-0.3"),
        )
    )

    assert db.count_rows("bars_snapshot") == 1
    assert db.count_rows("context_snapshots") == 1
    assert db.count_rows("signals") == 1
    trades = db.list_trades()
    assert len(trades) == 1
    assert trades[0].net_pnl == Decimal("190")
    db.close()

    pq_store.write_bars("BTCUSDT", Timeframe.M5, [bar])
    loaded = pq_store.read_bars("BTCUSDT", Timeframe.M5)
    assert loaded == [bar]


def test_config_and_kline_parser() -> None:
    cfg = AppConfig.from_yaml("config/settings.example.yaml")
    assert cfg.proxy.enabled is False
    assert "BTCUSDT" in cfg.instrument_map()

    raw_row = [1700006400000, "50000.0", "50100.0", "49900.0", "50050.0", "42.5", 1700006699999]
    bar = BinanceHistoryFetcher.parse_kline_row("BTCUSDT", Timeframe.M5, raw_row)
    assert bar.close == Decimal("50050.0")
    assert bar.ts_close == 1700006699999
