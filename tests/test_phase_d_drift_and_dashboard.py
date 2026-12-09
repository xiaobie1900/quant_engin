"""Phase D unit tests: DriftMonitor escalation & Dashboard rationale/experiments API."""

import json
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from quant_engine.adapters.notifier import Notifier
from quant_engine.dashboard.app import create_app
from quant_engine.domain.enums import (
    CloseReason,
    DriftSeverity,
    EnvMode,
    OrderPurpose,
    OrderType,
    RiskDecision,
    Side,
    SignalSource,
)
from quant_engine.domain.models import (
    DecisionRationale,
    ExperimentRecord,
    OrderSpec,
    ParamVersionRecord,
    PlanRationale,
    RunRecord,
    SignalRecord,
    TradeRecord,
)
from quant_engine.evolution import DriftMonitor, DriftMonitorConfig
from quant_engine.storage.sqlite_store import SQLiteStore


class _MemoryNotifier(Notifier):
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, str]] = []

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        self.messages.append((level, title, message))


def _trade(idx: int, r: str, mfe: str = "1.5") -> TradeRecord:
    r_dec = Decimal(r)
    return TradeRecord(
        position_id=f"pos_{idx}",
        symbol="BTCUSDT",
        side=Side.LONG,
        open_scenario="H2_L2_PULLBACK",
        open_ts=1000 + idx * 1000,
        close_ts=1500 + idx * 1000,
        close_reason=CloseReason.LIMIT_TP if r_dec > 0 else CloseReason.INITIAL_SL,
        gross_pnl=r_dec * Decimal("100"),
        total_fee=Decimal("5"),
        net_pnl=r_dec * Decimal("100") - Decimal("5"),
        realized_r=r_dec,
        mfe_r=Decimal(mfe),
        mae_r=Decimal("-0.5"),
    )


def test_drift_monitor_green_yellow_red_escalation() -> None:
    monitor = DriftMonitor(
        DriftMonitorConfig(
            rolling_window=15,
            min_trades_for_alert=10,
            baseline_expectancy_r=Decimal("0.20"),
            baseline_mfe_capture=Decimal("0.40"),
            baseline_max_dd_r=Decimal("5.0"),
            cusum_yellow_threshold=Decimal("2.5"),
            cusum_red_threshold=Decimal("5.0"),
        )
    )

    # 1. Healthy trades -> GREEN
    healthy = [
        _trade(i, "1.2", mfe="1.6") if i % 2 == 0 else _trade(i, "-0.5", mfe="0.15")
        for i in range(12)
    ]
    rep_green = monitor.evaluate(healthy)
    assert rep_green.severity is DriftSeverity.GREEN
    assert rep_green.should_trigger_evolution is False

    # 2. Regime shift + MFE capture collapse -> YELLOW
    weak_mfe = [_trade(i, "0.1" if i % 2 == 0 else "-0.2", mfe="1.8") for i in range(12)]
    rep_yellow = monitor.evaluate(
        weak_mfe,
        baseline_regime_dist={"TREND_UP": 0.7, "LOW_VOL_CHOP": 0.3},
        current_regime_dist={"TREND_UP": 0.1, "LOW_VOL_CHOP": 0.9},
    )
    assert rep_yellow.severity is DriftSeverity.YELLOW
    assert rep_yellow.regime_shift_score >= 0.5
    assert rep_yellow.should_trigger_evolution is False

    # 3. Severe losing streak -> RED + notifier alert + re-evolution callback
    losing = [_trade(i, "-0.9", mfe="0.4") for i in range(12)]
    notifier = _MemoryNotifier()
    triggered_reports = []
    rep_red = monitor.evaluate_and_notify(
        losing,
        notifier=notifier,
        on_red_evolution_callback=lambda r: triggered_reports.append(r),
    )
    assert rep_red.severity is DriftSeverity.RED
    assert rep_red.should_trigger_evolution is True
    assert len(notifier.messages) == 1
    assert notifier.messages[0][0] == "CRITICAL"
    assert len(triggered_reports) == 1


def test_dashboard_exposes_chinese_rationale_and_experiments(tmp_path: Path) -> None:
    db_path = tmp_path / "dash_p2.db"
    store = SQLiteStore(db_path)
    run_id = "bt_pa2_dash"
    store.upsert_run(
        RunRecord(
            run_id=run_id,
            env_mode=EnvMode.BACKTEST,
            name="PA_V2 回测验证",
            symbol="BTCUSDT",
            started_at=1000,
            finished_at=5000,
        )
    )
    rationale = PlanRationale(
        signal=DecisionRationale(code="H2_PULLBACK_LONG", summary="1H多头宽通道，15m二次回调做多"),
        entry=DecisionRationale(code="STOP_CONFIRM_BREAK", summary="信号K高点+1 tick突破入场"),
        stop_loss=DecisionRationale(code="SL_STRUCTURAL_ATR_BUFFER", summary="结构止损"),
        take_profit=DecisionRationale(code="PARTIAL_LIMIT_AND_SWING_TRAIL", summary="分批限价止盈"),
        signal_bar_score=Decimal("0.88"),
    )
    store.save_signal(
        SignalRecord(
            signal_id="sig_p2",
            ts_event=2000,
            symbol="BTCUSDT",
            source=SignalSource.PYTHON_PA,
            scenario_tag="H2_L2_PULLBACK",
            plan_json='{"side": "LONG"}',
            risk_decision=RiskDecision.APPROVED,
            strategy_id="pa_v2",
            strategy_version="2.0",
            timeframe_pair="15m+1h",
            signal_rationale_json=json.dumps(rationale.to_dict(), ensure_ascii=False),
        ),
        run_id=run_id,
    )
    store.save_order(
        OrderSpec(
            client_order_id="ord_p2",
            position_id="pos_p2",
            symbol="BTCUSDT",
            side=Side.LONG,
            purpose=OrderPurpose.ENTRY,
            order_type=OrderType.STOP_MARKET,
            quantity=Decimal("0.1"),
            stop_price=Decimal("50000"),
            ts_event=2000,
            reason_code="STOP_CONFIRM_BREAK",
            reason_detail="信号K高点+1 tick突破入场",
        ),
        run_id=run_id,
    )
    store.save_trade(
        TradeRecord(
            position_id="pos_p2",
            symbol="BTCUSDT",
            side=Side.LONG,
            open_scenario="H2_L2_PULLBACK",
            open_ts=2000,
            close_ts=4000,
            close_reason=CloseReason.LIMIT_TP,
            gross_pnl=Decimal("180"),
            total_fee=Decimal("8"),
            net_pnl=Decimal("172"),
            realized_r=Decimal("1.72"),
            mfe_r=Decimal("2.0"),
            mae_r=Decimal("-0.2"),
            strategy_id="pa_v2",
            strategy_version="2.0",
            timeframe_pair="15m+1h",
            entry_rationale_json=json.dumps(rationale.to_dict(), ensure_ascii=False),
            exit_rationale_json=json.dumps(
                DecisionRationale(code="EXIT_LIMIT_TP", summary="触及限价止盈离场").to_dict(),
                ensure_ascii=False,
            ),
            fee_r_cost=Decimal("0.08"),
        ),
        run_id=run_id,
    )
    store.save_experiment(
        ExperimentRecord(
            experiment_id="exp_p2",
            strategy_id="pa_v2",
            symbol="BTCUSDT",
            timeframe_pair="15m+1h",
            slice_mode="RECENT_ADAPTIVE",
            created_at=6000,
            params_json='{"min_clv": "0.65"}',
            is_metrics_json='{"expectancy_r": "0.30"}',
            oos_metrics_json='{"trades": 30, "expectancy_r": "0.25"}',
            gate_passed=True,
            status="PROMOTED_SHADOW",
        )
    )
    store.save_param_version(
        ParamVersionRecord(
            version_id="pv_p2",
            strategy_id="pa_v2",
            symbol="BTCUSDT",
            timeframe_pair="15m+1h",
            created_at=6001,
            params_json='{"min_clv": "0.65"}',
            source_experiment_id="exp_p2",
            status="SHADOW",
        )
    )
    store.close()

    app = create_app({EnvMode.BACKTEST: db_path})
    client = TestClient(app)

    detail_resp = client.get(f"/api/runs/{run_id}/detail")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["trades"][0]["strategy_id"] == "pa_v2"
    assert "二次回调做多" in detail["trades"][0]["entry_rationale"]["signal"]["summary"]
    assert "限价止盈" in detail["trades"][0]["exit_rationale"]["summary"]
    assert detail["orders"][0]["reason_code"] == "STOP_CONFIRM_BREAK"
    assert "突破入场" in detail["orders"][0]["reason_detail"]

    exp_resp = client.get("/api/experiments")
    assert exp_resp.status_code == 200
    assert len(exp_resp.json()) == 1
    assert exp_resp.json()[0]["status"] == "PROMOTED_SHADOW"

    pv_resp = client.get("/api/param-versions")
    assert pv_resp.status_code == 200
    assert len(pv_resp.json()) == 1
    assert pv_resp.json()[0]["status"] == "SHADOW"
