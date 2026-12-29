"""Phase A unit tests: MultiTimeframeResampler, StrategyRegistry, 3-layer config, SQLite lossless migration."""

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from quant_engine.config import (
    AppConfig,
    AssetClassProfile,
    StrategyProfileConfig,
    SymbolOverride,
)
from quant_engine.domain.enums import (
    AssetClass,
    CloseReason,
    OrderPurpose,
    OrderType,
    RiskDecision,
    Side,
    SignalSource,
    Timeframe,
)
from quant_engine.domain.models import (
    Bar,
    DecisionRationale,
    ExperimentRecord,
    OrderSpec,
    ParamVersionRecord,
    PlanRationale,
    SignalRecord,
    TradeRecord,
)
from quant_engine.storage.sqlite_store import SQLiteStore
from quant_engine.strategy.multi_resampler import MultiTimeframeResampler
from quant_engine.strategy.registry import StrategyEngineProtocol, default_strategy_registry


def _make_bar(
    ts_open: int,
    tf: Timeframe,
    o: str,
    h: str,
    l: str,
    c: str,
    v: str = "10",
    is_closed: bool = True,
) -> Bar:
    return Bar(
        symbol="BTCUSDT",
        timeframe=tf,
        ts_open=ts_open,
        ts_close=ts_open + tf.interval_ms - 1,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(l),
        close=Decimal(c),
        volume=Decimal(v),
        is_closed=is_closed,
    )


def test_multi_resampler_anti_lookahead_5m_to_15m_1h_4h() -> None:
    resampler = MultiTimeframeResampler(
        symbol="BTCUSDT",
        base_tf=Timeframe.M5,
        target_tfs=(Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.H4),
    )
    # 48 bars of 5m = exactly 4 hours (UTC 00:00 .. 03:55)
    emitted_15m: list[Bar] = []
    emitted_1h: list[Bar] = []
    emitted_4h: list[Bar] = []

    # Unclosed bar must be ignored
    unclosed = _make_bar(0, Timeframe.M5, "100", "105", "99", "102", is_closed=False)
    assert resampler.on_bar(unclosed) == {}

    for i in range(48):
        ts_open = i * Timeframe.M5.interval_ms
        price = Decimal("100") + Decimal(i)
        bar = _make_bar(
            ts_open=ts_open,
            tf=Timeframe.M5,
            o=str(price),
            h=str(price + Decimal("2")),
            l=str(price - Decimal("1")),
            c=str(price + Decimal("1")),
            v="5",
        )
        out = resampler.on_bar(bar)
        assert Timeframe.M5 in out
        if Timeframe.M15 in out:
            emitted_15m.append(out[Timeframe.M15])
        if Timeframe.H1 in out:
            emitted_1h.append(out[Timeframe.H1])
        if Timeframe.H4 in out:
            emitted_4h.append(out[Timeframe.H4])

        # Strict anti-lookahead checks before boundary close
        if i < 2:
            assert len(emitted_15m) == 0
        if i < 11:
            assert len(emitted_1h) == 0
        if i < 47:
            assert len(emitted_4h) == 0

    assert len(emitted_15m) == 16
    assert len(emitted_1h) == 4
    assert len(emitted_4h) == 1

    h4 = emitted_4h[0]
    assert h4.ts_open == 0
    assert h4.ts_close == Timeframe.H4.interval_ms - 1
    assert h4.open == Decimal("100")
    assert h4.high == Decimal("149")  # 100 + 47 + 2
    assert h4.low == Decimal("99")    # 100 - 1
    assert h4.close == Decimal("148") # 100 + 47 + 1
    assert h4.volume == Decimal("240")


def test_strategy_registry_and_protocol() -> None:
    assert not default_strategy_registry.has("pa_v1_mvp")
    assert default_strategy_registry.has("pa_v2")
    assert default_strategy_registry.has("pa_v2.1")
    engine = default_strategy_registry.create(
        "pa_v2.1",
        symbol="BTCUSDT",
        exec_tf=Timeframe.M15,
        ctx_tf=None,
    )
    assert isinstance(engine, StrategyEngineProtocol)
    assert engine.strategy_id == "pa_v2.1"
    assert engine.timeframe_pair == "15m"


def test_three_layer_parameter_inheritance() -> None:
    cfg = StrategyProfileConfig(
        global_defaults={
            "pa_v2": {
                "min_clv": "0.60",
                "sl_buffer_atr": "0.15",
                "time_stop_bars": 24,
            }
        },
        asset_class_profiles={
            AssetClass.CRYPTO_PERP.value: AssetClassProfile(
                asset_class=AssetClass.CRYPTO_PERP,
                params={"sl_buffer_atr": "0.18", "be_trigger_r": "1.2"},
            )
        },
        symbol_overrides={
            "BTCUSDT": SymbolOverride(
                symbol="BTCUSDT",
                params={"min_clv": "0.65"},
            )
        },
        active_snapshots={
            "pa_v2:BTCUSDT": {"time_stop_bars": 30},
        },
    )
    resolved = cfg.resolve_params(
        strategy_id="pa_v2",
        symbol="BTCUSDT",
        asset_class=AssetClass.CRYPTO_PERP,
        active_snapshot={"be_trigger_r": "1.4"},
    )
    assert resolved["min_clv"] == "0.65"         # Layer 2 overrides Layer 0
    assert resolved["sl_buffer_atr"] == "0.18"   # Layer 1 overrides Layer 0
    assert resolved["time_stop_bars"] == 30      # Layer 3 configured snapshot
    assert resolved["be_trigger_r"] == "1.4"     # Layer 3 explicit snapshot override

    # AppConfig still loads defaults cleanly
    app_cfg = AppConfig()
    assert app_cfg.risk.max_fee_to_risk_ratio == Decimal("0.15")
    assert app_cfg.instrument_map()["BTCUSDT"].asset_class is AssetClass.CRYPTO_PERP


def test_shared_base_params_1xn_and_yaml_full_pa_v2_1_coverage(tmp_path: Path) -> None:
    """Verify 1xN base_params inheritance across strategies and full PaV21Config coverage in settings.example.yaml."""
    from quant_engine.strategy.pa_v2_1.config import PaV21Config

    # 1. settings.example.yaml covers 100% of PaV21Config fields via base_params + global_defaults
    yaml_cfg = AppConfig.from_yaml("config/settings.example.yaml")
    expected_keys = set(PaV21Config().to_dict().keys())
    yaml_merged_v21 = set(yaml_cfg.strategy.base_params.keys()) | set(
        yaml_cfg.strategy.global_defaults.get("pa_v2.1", {}).keys()
    )
    assert expected_keys.issubset(yaml_merged_v21)

    # 2. Modifying shared base_params propagates 1xN to multiple strategies unless overridden
    custom_yaml = tmp_path / "custom.yaml"
    custom_yaml.write_text(
        """
strategy:
  base_params:
    ema_period: 21
    entry_ttl_bars: 4
    be_trigger_r: "1.35"
  global_defaults:
    pa_v2.1:
      wr_tight_trend: "0.61"
    pa_v2:
      entry_ttl_bars: 5
""",
        encoding="utf-8",
    )
    loaded = AppConfig.from_yaml(custom_yaml)
    v21_params = loaded.strategy.resolve_params("pa_v2.1", "UNKNOWN_SYM")
    v2_params = loaded.strategy.resolve_params("pa_v2", "UNKNOWN_SYM")

    # Shared base_params apply to both strategies (1 x N)
    assert v21_params["ema_period"] == 21
    assert v2_params["ema_period"] == 21
    assert v21_params["be_trigger_r"] == "1.35"
    assert v2_params["be_trigger_r"] == "1.35"
    # Strategy-specific global_defaults override base_params cleanly
    assert v21_params["entry_ttl_bars"] == 4
    assert v2_params["entry_ttl_bars"] == 5
    assert v21_params["wr_tight_trend"] == "0.61"
    # Strategy profiles also inherit base_params & global_defaults
    profiles = loaded.strategy.all_strategy_profiles("pa_v2.1")
    assert profiles["moderate"]["ema_period"] == 21
    assert profiles["moderate"]["wr_tight_trend"] == "0.61"

    # 3. Verify Risk : Strategy : Symbol = 1 : 1 : N nested strategy blocks
    nested_yaml = tmp_path / "nested_strategy.yaml"
    nested_yaml.write_text(
        """
strategy:
  base_params:
    ema_period: 20
  strategies:
    pa_v2.1:
      risk:
        risk_per_trade_pct: "0.015"
        max_leverage: "6"
      params:
        min_ev_r: "0.03"
      symbols:
        BTCUSDT:
          exec_tf: "15m"
          risk:
            min_stop_loss_pct: "0.0030"
          params:
            scalp_target_r: "2.10"
        ETHUSDT:
          exec_tf: "30m"
          risk: {}
          params:
            scalp_target_r: "1.30"
    pa_v2:
      risk:
        risk_per_trade_pct: "0.008"
      params:
        min_clv: "0.65"
""",
        encoding="utf-8",
    )
    ncfg = AppConfig.from_yaml(nested_yaml)
    assert ncfg.strategy.resolve_exec_tf("pa_v2.1", "BTCUSDT") is Timeframe.M15
    assert ncfg.strategy.resolve_exec_tf("pa_v2.1", "ETHUSDT") is Timeframe.M30
    assert ncfg.strategy.resolve_params("pa_v2.1", "BTCUSDT")["scalp_target_r"] == "2.10"
    assert ncfg.strategy.resolve_params("pa_v2.1", "ETHUSDT")["scalp_target_r"] == "1.30"
    # 1:1 strategy risk + 1:N symbol risk override
    btc_risk = ncfg.resolve_risk_config(None, strategy_id="pa_v2.1", symbol="BTCUSDT")
    eth_risk = ncfg.resolve_risk_config(None, strategy_id="pa_v2.1", symbol="ETHUSDT")
    v2_risk = ncfg.resolve_risk_config(None, strategy_id="pa_v2")
    assert btc_risk.risk_per_trade_pct == Decimal("0.015")
    assert btc_risk.max_leverage == Decimal("6")
    assert btc_risk.min_stop_loss_pct == Decimal("0.0030")
    assert eth_risk.risk_per_trade_pct == Decimal("0.015")
    assert eth_risk.min_stop_loss_pct == Decimal("0.0025")
    assert v2_risk.risk_per_trade_pct == Decimal("0.008")


def test_sqlite_lossless_phase2_migration_and_rationale_storage(tmp_path: Path) -> None:
    db_path = tmp_path / "pre_phase2.db"
    # Simulate an existing Phase 1 database without Phase 2 columns
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE runs (
            run_id TEXT PRIMARY KEY, env_mode TEXT NOT NULL, name TEXT NOT NULL,
            symbol TEXT NOT NULL DEFAULT '', started_at INTEGER NOT NULL,
            finished_at INTEGER, params_json TEXT NOT NULL DEFAULT '{}',
            summary_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE bars_snapshot (
            run_id TEXT NOT NULL DEFAULT 'default', symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL, ts_open INTEGER NOT NULL, ts_close INTEGER NOT NULL,
            open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL,
            close TEXT NOT NULL, volume TEXT NOT NULL, is_closed INTEGER NOT NULL,
            PRIMARY KEY (run_id, symbol, timeframe, ts_open)
        );
        CREATE TABLE signals (
            run_id TEXT NOT NULL DEFAULT 'default', signal_id TEXT NOT NULL,
            ts_event INTEGER NOT NULL, symbol TEXT NOT NULL, source TEXT NOT NULL,
            scenario_tag TEXT NOT NULL, plan_json TEXT NOT NULL,
            risk_decision TEXT NOT NULL, reject_reason TEXT NOT NULL,
            PRIMARY KEY (run_id, signal_id)
        );
        CREATE TABLE orders (
            run_id TEXT NOT NULL DEFAULT 'default', client_order_id TEXT NOT NULL,
            position_id TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
            purpose TEXT NOT NULL, order_type TEXT NOT NULL, quantity TEXT NOT NULL,
            price TEXT, stop_price TEXT, reduce_only INTEGER NOT NULL, ts_event INTEGER NOT NULL,
            PRIMARY KEY (run_id, client_order_id)
        );
        CREATE TABLE trades (
            run_id TEXT NOT NULL DEFAULT 'default', position_id TEXT NOT NULL,
            symbol TEXT NOT NULL, side TEXT NOT NULL, open_scenario TEXT NOT NULL,
            open_ts INTEGER NOT NULL, close_ts INTEGER NOT NULL, close_reason TEXT NOT NULL,
            gross_pnl TEXT NOT NULL, total_fee TEXT NOT NULL, net_pnl TEXT NOT NULL,
            realized_r TEXT NOT NULL, mfe_r TEXT NOT NULL, mae_r TEXT NOT NULL,
            PRIMARY KEY (run_id, position_id)
        );
        INSERT INTO signals VALUES ('r1', 's_old', 1000, 'BTCUSDT', 'PYTHON_PA', 'TREND_PULLBACK', '{}', 'APPROVED', '');
        """
    )
    conn.commit()
    conn.close()

    # Open with Phase 2 SQLiteStore -> should migrate losslessly
    store = SQLiteStore(db_path)
    old_signals = store.list_signals("r1")
    assert len(old_signals) == 1
    assert old_signals[0].signal_id == "s_old"
    assert old_signals[0].strategy_id == "pa_v2.1"

    # Save new Phase 2 rationale-enriched records
    rationale = PlanRationale(
        signal=DecisionRationale(
            code="H2_EMA_FLIP_LONG",
            summary="1H多头宽通道，15m二次回调触及S/R Flip带",
            tags=("HTF_BULL_BOS", "H2_PULLBACK"),
            evidence={"clv": "0.82", "rr": "2.35"},
        ),
        signal_bar_score=Decimal("0.85"),
    )
    store.save_signal(
        SignalRecord(
            signal_id="s_new",
            ts_event=2000,
            symbol="BTCUSDT",
            source=SignalSource.PYTHON_PA,
            scenario_tag="H2_L2_PULLBACK",
            plan_json="{}",
            risk_decision=RiskDecision.APPROVED,
            strategy_id="pa_v2",
            strategy_version="2.0",
            timeframe_pair="15m+1h",
            signal_rationale_json=json.dumps(rationale.to_dict(), ensure_ascii=False),
        ),
        run_id="r2",
    )
    store.save_order(
        OrderSpec(
            client_order_id="ord_1",
            position_id="pos_1",
            symbol="BTCUSDT",
            side=Side.LONG,
            purpose=OrderPurpose.ENTRY,
            order_type=OrderType.STOP_MARKET,
            quantity=Decimal("0.1"),
            stop_price=Decimal("50000"),
            ts_event=2000,
            reason_code="H2_STOP_CONFIRM",
            reason_detail="信号K高点+1 tick突破入场",
        ),
        run_id="r2",
    )
    store.save_trade(
        TradeRecord(
            position_id="pos_1",
            symbol="BTCUSDT",
            side=Side.LONG,
            open_scenario="H2_L2_PULLBACK",
            open_ts=2000,
            close_ts=5000,
            close_reason=CloseReason.LIMIT_TP,
            gross_pnl=Decimal("200"),
            total_fee=Decimal("10"),
            net_pnl=Decimal("190"),
            realized_r=Decimal("1.9"),
            mfe_r=Decimal("2.1"),
            mae_r=Decimal("-0.3"),
            strategy_id="pa_v2",
            strategy_version="2.0",
            timeframe_pair="15m+1h",
            entry_rationale_json=json.dumps(rationale.to_dict(), ensure_ascii=False),
            exit_rationale_json=json.dumps(
                DecisionRationale(code="LIMIT_TP_HIT", summary="到达目标位止盈").to_dict(),
                ensure_ascii=False,
            ),
            fee_r_cost=Decimal("0.1"),
        ),
        run_id="r2",
    )
    store.save_experiment(
        ExperimentRecord(
            experiment_id="exp_001",
            strategy_id="pa_v2",
            symbol="BTCUSDT",
            timeframe_pair="15m+1h",
            slice_mode="RECENT_ADAPTIVE",
            created_at=3000,
            params_json='{"min_clv": "0.65"}',
            gate_passed=True,
            status="PROMOTED_SHADOW",
        )
    )
    store.save_param_version(
        ParamVersionRecord(
            version_id="pv_001",
            strategy_id="pa_v2",
            symbol="BTCUSDT",
            timeframe_pair="15m+1h",
            created_at=3001,
            params_json='{"min_clv": "0.65"}',
            source_experiment_id="exp_001",
            status="SHADOW",
        )
    )

    loaded_sig = store.list_signals("r2")[0]
    assert loaded_sig.strategy_id == "pa_v2"
    assert "H2_EMA_FLIP_LONG" in loaded_sig.signal_rationale_json

    loaded_ord = store.list_orders("r2")[0]
    assert loaded_ord.reason_code == "H2_STOP_CONFIRM"
    assert "信号K" in loaded_ord.reason_detail

    loaded_tr = store.list_trades("r2")[0]
    assert loaded_tr.strategy_id == "pa_v2"
    assert loaded_tr.fee_r_cost == Decimal("0.1")

    assert len(store.list_experiments("pa_v2", "BTCUSDT")) == 1
    assert len(store.list_param_versions("pa_v2", "BTCUSDT", "SHADOW")) == 1
    store.close()
