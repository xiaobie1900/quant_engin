from decimal import Decimal

from quant_engine.adapters.binance_demo import BinanceDemoExecutor
from quant_engine.adapters.binance_ws import BinanceMainnetWSFeed
from quant_engine.adapters.notifier import FeishuWebhookNotifier, TelegramNotifier
from quant_engine.domain.enums import OrderPurpose, OrderType, Side, Timeframe
from quant_engine.domain.models import OrderSpec


def test_binance_demo_hmac_signing_and_order_params() -> None:
    sig = BinanceDemoExecutor.sign_params({"symbol": "BTCUSDT", "timestamp": 1700000000000}, "secret123")
    assert len(sig) == 64

    sl_order = OrderSpec(
        client_order_id="ord_sl_1",
        position_id="pos_1",
        symbol="BTCUSDT",
        side=Side.SHORT,
        purpose=OrderPurpose.INITIAL_SL,
        order_type=OrderType.STOP_MARKET,
        quantity=Decimal("0.150"),
        stop_price=Decimal("49500.0"),
        reduce_only=True,
        ts_event=1700000000000,
    )
    params = BinanceDemoExecutor.build_algo_order_params(sl_order, 1700000000000)
    assert params["algoType"] == "CONDITIONAL"
    assert params["side"] == "SELL"
    assert params["type"] == "STOP_MARKET"
    assert params["triggerPrice"] == "49500.0"
    assert params["clientAlgoId"] == "ord_sl_1"
    assert params["reduceOnly"] == "true"
    assert params["workingType"] == "MARK_PRICE"


def test_binance_ws_kline_parser_ignores_unclosed_bars() -> None:
    feed = BinanceMainnetWSFeed(["BTCUSDT", "ETHUSDT"])
    assert "btcusdt@kline_5m/ethusdt@kline_5m" in feed.build_stream_url()

    unclosed_msg = {
        "stream": "btcusdt@kline_5m",
        "data": {
            "e": "kline",
            "k": {
                "s": "BTCUSDT",
                "t": 1700006400000,
                "T": 1700006699999,
                "o": "50000",
                "h": "50100",
                "l": "49900",
                "c": "50050",
                "v": "12.5",
                "x": False,
            },
        },
    }
    assert BinanceMainnetWSFeed.parse_kline_message(unclosed_msg) is None

    unclosed_msg["data"]["k"]["x"] = True
    bar = BinanceMainnetWSFeed.parse_kline_message(unclosed_msg)
    assert bar is not None
    assert bar.symbol == "BTCUSDT"
    assert bar.timeframe is Timeframe.M5
    assert bar.close == Decimal("50050")


def test_notifier_payload_builders() -> None:
    feishu = FeishuWebhookNotifier.build_payload("告警", "测试内容", "WARNING")
    assert feishu["msg_type"] == "text"
    assert "[WARNING] 告警" in feishu["content"]["text"]

    tg = TelegramNotifier.build_payload("12345", "告警", "测试内容", "INFO")
    assert tg["chat_id"] == "12345"
    assert "[INFO] 告警" in tg["text"]


def test_live_engine_handles_none_exec_tf_and_records_per_symbol_tfs(tmp_path) -> None:
    import json

    from quant_engine.adapters.paper_executor import PaperExecutor
    from quant_engine.config import AppConfig
    from quant_engine.live.engine import LiveTradingEngine
    from quant_engine.storage.sqlite_store import SQLiteStore

    cfg = AppConfig()
    store = SQLiteStore(tmp_path / "demo.db")
    try:
        engine = LiveTradingEngine(
            config=cfg,
            executor=PaperExecutor(cfg.instrument_map()),
            store=store,
            dry_run=True,
            strategy_id="pa_v2.1",
            exec_tf=None,
            ctx_tf=Timeframe.H1,
        )
        run = store.get_run(engine.run_id)
        assert run is not None
        params = json.loads(run.params_json)
        assert params["exec_tf"] is None
        assert params["ctx_tf"] is None
        assert set(params["exec_tfs_by_symbol"].keys()) == set(cfg.instrument_map().keys())
    finally:
        store.close()


def test_live_engine_adopts_existing_position_with_strategy_and_ignores_5m_bar_for_1h_advisor(
    tmp_path,
) -> None:
    import asyncio

    from quant_engine.adapters.execution_base import ExchangeOrder, ExchangePosition, ExecutionAdapter
    from quant_engine.config import AppConfig
    from quant_engine.domain.enums import ExitMode
    from quant_engine.domain.models import Bar
    from quant_engine.live.engine import LiveTradingEngine
    from quant_engine.storage.sqlite_store import SQLiteStore

    class _MockDemoExecutor(ExecutionAdapter):
        def __init__(self) -> None:
            self.placed: list[OrderSpec] = []
            self.canceled: list[tuple[str, str]] = []
            self.positions = [
                ExchangePosition("BTCUSDT", Side.LONG, Decimal("0.079"), Decimal("47760.2"))
            ]
            self.open_orders: list[ExchangeOrder] = [
                ExchangeOrder(
                    symbol="BTCUSDT",
                    client_order_id="old_sl_1",
                    exchange_order_id="algo_1",
                    side=Side.SHORT,
                    order_type=OrderType.STOP_MARKET,
                    quantity=Decimal("0.079"),
                    stop_price=Decimal("47043.8"),
                    reduce_only=True,
                    update_time_ms=100,
                )
            ]

        def place_order(self, order: OrderSpec) -> str:
            self.placed.append(order)
            return f"ex_{len(self.placed)}"

        def cancel_order(self, symbol: str, client_order_id: str) -> None:
            self.canceled.append((symbol, client_order_id))

        def get_positions(self) -> list[ExchangePosition]:
            return list(self.positions)

        def get_open_orders(self, symbol: str | None = None) -> list[ExchangeOrder]:
            return [o for o in self.open_orders if symbol is None or o.symbol == symbol]

        def get_user_trades(self, symbol: str, start_time_ms: int | None = None):
            return []

        def get_account_equity(self) -> Decimal:
            return Decimal("10000")

    cfg = AppConfig.from_yaml("config/settings.example.yaml")
    store = SQLiteStore(tmp_path / "demo_adopt.db")
    ex = _MockDemoExecutor()
    try:
        engine = LiveTradingEngine(
            config=cfg,
            executor=ex,
            store=store,
            dry_run=False,
            strategy_id="pa_v2.1",
            exec_tf=Timeframe.H1,
        )
        asyncio.run(engine.on_reconnect("INITIAL"))

        active = list(engine._oms.active_positions().values())
        assert len(active) == 1
        ctx = active[0]
        assert ctx.plan.strategy_id == "pa_v2.1"
        assert ctx.plan.timeframe_pair == "1h"
        assert ctx.plan.scenario_tag == "ADOPTED_POSITION"
        assert ctx.plan.exit_policy.exit_mode is ExitMode.FIXED_LIMIT_TP
        assert ctx.active_sl_order_id == "old_sl_1"
        assert ctx.current_stop_loss == Decimal("47043.8")
        # Fixed TP order placed automatically for BTCUSDT pa_v2.1 config; no duplicate SL placed
        assert len(ex.placed) == 1
        assert ex.placed[0].order_type is OrderType.LIMIT
        assert ex.placed[0].purpose is OrderPurpose.LIMIT_TP
        assert ex.placed[0].reduce_only is True

        # Feed an intermediate 5m bar (12:00-12:05 UTC): must NOT advance bars_held or pollute 1h ChartContext
        base_ts = 1797422400000  # aligned to exact hour boundary UTC
        btc_eng = engine._engines["BTCUSDT"]
        before_exec_bars = len(btc_eng.exec_bars)
        m5_bar = Bar(
            symbol="BTCUSDT",
            timeframe=Timeframe.M5,
            ts_open=base_ts,
            ts_close=base_ts + Timeframe.M5.interval_ms - 1,
            open=Decimal("47800"),
            high=Decimal("47850"),
            low=Decimal("47750"),
            close=Decimal("47820"),
            volume=Decimal("10"),
        )
        asyncio.run(engine.on_5m_bar(m5_bar, source="WS"))
        assert ctx.bars_held == 0
        assert len(btc_eng.exec_bars) == before_exec_bars
    finally:
        store.close()


def test_binance_demo_cancel_order_ignores_unknown_order_2011(monkeypatch) -> None:
    from quant_engine.config import BinanceConfig

    ex = BinanceDemoExecutor(BinanceConfig(api_key="k", api_secret="s", use_demo=True))
    calls: list[str] = []

    def _fake_req(method, path, params=None):
        calls.append(f"{method} {path}")
        raise RuntimeError(f'Binance API error 400 on {method} {path}: {{"code":-2011,"msg":"Unknown order sent."}}')

    monkeypatch.setattr(ex, "_signed_request", _fake_req)
    # Must not raise when both /order and /algoOrder return -2011
    ex.cancel_order("ETHUSDT", "cid_gone")
    assert calls == ["DELETE /fapi/v1/order", "DELETE /fapi/v1/algoOrder"]

    def _fake_other_err(method, path, params=None):
        raise RuntimeError("Binance API error 500 on DELETE: internal error")

    monkeypatch.setattr(ex, "_signed_request", _fake_other_err)
    import pytest

    with pytest.raises(RuntimeError, match="500"):
        ex.cancel_order("ETHUSDT", "cid_err")


def test_live_engine_notifies_on_clean_ws_reconnect(tmp_path) -> None:
    import asyncio

    from quant_engine.adapters.execution_base import ExecutionAdapter
    from quant_engine.adapters.notifier import Notifier
    from quant_engine.config import AppConfig
    from quant_engine.live.engine import LiveTradingEngine
    from quant_engine.storage.sqlite_store import SQLiteStore

    class _EmptyExecutor(ExecutionAdapter):
        def place_order(self, order: OrderSpec) -> str:
            return "ex_1"

        def cancel_order(self, symbol: str, client_order_id: str) -> None:
            pass

        def get_positions(self):
            return []

        def get_open_orders(self, symbol: str | None = None):
            return []

        def get_user_trades(self, symbol: str, start_time_ms: int | None = None):
            return []

        def get_account_equity(self) -> Decimal:
            return Decimal("10000")

    class _SpyNotifier(Notifier):
        def __init__(self) -> None:
            self.sent: list[tuple[str, str]] = []

        def send(self, title: str, message: str, level: str = "INFO") -> None:
            self.sent.append((title, message))

    cfg = AppConfig.from_yaml("config/settings.example.yaml")
    store = SQLiteStore(tmp_path / "demo_notify.db")
    spy = _SpyNotifier()
    try:
        engine = LiveTradingEngine(
            config=cfg,
            executor=_EmptyExecutor(),
            store=store,
            notifier=spy,
            dry_run=False,
            strategy_id="pa_v2.1",
            exec_tf=Timeframe.H1,
        )
        asyncio.run(engine.on_reconnect("STARTUP"))
        assert len(spy.sent) == 1
        assert "启动" in spy.sent[0][0]

        asyncio.run(engine.on_reconnect("WS_RECONNECT"))
        # User prefers receiving reconnect reconciliation alerts even when no state drifted
        assert len(spy.sent) == 2
        assert "重连" in spy.sent[1][0]
    finally:
        store.close()
