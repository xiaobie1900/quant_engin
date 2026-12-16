"""Golden trade-by-trade regression guard ensuring default switches preserve exact legacy behavior."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from quant_engine.backtest.runner import BacktestRunner
from quant_engine.config import AppConfig, RiskConfig
from quant_engine.domain.enums import Timeframe
from quant_engine.storage.parquet_store import ParquetBarStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "pa_v2_1_golden.json"
CONFIG_PATH = PROJECT_ROOT / "config" / "settings.example.yaml"
PARQUET_DIR = PROJECT_ROOT / "data" / "parquet"


def _load_golden() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "case_name",
    ["eth_30m_current", "btc_15m_legacy", "btc_15m_defaults", "pa_v2_btc_15m1h"],
)
def test_golden_regression_trade_by_trade(case_name: str) -> None:
    """Every default switch must yield identical signals, trades, net PnL, and first-20 trade fingerprints."""
    golden = _load_golden()
    case = golden["cases"][case_name]
    sym = case["symbol"]
    parquet_file = PARQUET_DIR / f"{sym}_5m.parquet"
    if not parquet_file.exists():
        pytest.skip(f"{parquet_file.name} not present")

    start_ts = golden["window_start_ts"]
    end_ts = golden["window_end_ts"]
    pq = ParquetBarStore(PARQUET_DIR)
    bars = [b for b in pq.read_bars(sym, Timeframe.M5) if start_ts <= b.ts_open < end_ts]
    assert len(bars) == case["bar_count"], f"Unexpected bar count in golden window for {sym}"

    cfg = AppConfig.from_yaml(CONFIG_PATH)
    inst = cfg.instrument_map()[sym]
    risk = RiskConfig.model_validate(case["risk"])

    # For ETH and pa_v2, also assert live YAML config remains semantically identical to the golden baseline
    if case_name == "eth_30m_current":
        from quant_engine.strategy.pa_v2_1.config import PaV21Config

        live_eth_params = cfg.strategy.resolve_params("pa_v2.1", "ETHUSDT", inst.asset_class)
        assert PaV21Config.from_dict(live_eth_params) == PaV21Config.from_dict(
            case["params"]
        ), "ETHUSDT pa_v2.1 config must remain untouched!"
    elif case_name == "pa_v2_btc_15m1h":
        live_v2_params = cfg.strategy.resolve_params("pa_v2", "BTCUSDT", inst.asset_class)
        assert live_v2_params == case["params"], "pa_v2 config must remain untouched!"

    runner = BacktestRunner(
        instrument=inst,
        risk_config=risk,
        strategy_id=case["strategy_id"],
        exec_tf=Timeframe(case["exec_tf"]),
        ctx_tf=Timeframe(case["ctx_tf"]) if case["ctx_tf"] else None,
        strategy_params=case["params"],
        fast_eval=True,
        check_same_bar_sl=True,
    )
    rep = runner.run(bars)
    net_pnl = sum((t.net_pnl for t in rep.trades), Decimal("0"))

    assert rep.total_signals == case["total_signals"]
    assert rep.approved_signals == case["approved_signals"]
    assert rep.rejected_signals == case["rejected_signals"]
    assert rep.total_trades == case["total_trades"]
    assert str(net_pnl) == case["sum_net_pnl"]
    assert str(rep.ending_equity) == case["ending_equity"]

    actual_first_20 = [
        {
            "open_ts": t.open_ts,
            "close_ts": t.close_ts,
            "side": t.side.value,
            "scenario": t.open_scenario,
            "close_reason": t.close_reason.value,
            "realized_r": str(t.realized_r),
            "net_pnl": str(t.net_pnl),
        }
        for t in rep.trades[:20]
    ]
    assert actual_first_20 == case["first_20_trades"]
