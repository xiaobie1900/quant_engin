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


def test_binance_demo_tradfi_4411_auto_signs_on_demo_only(monkeypatch) -> None:
    import pytest

    from quant_engine.config import BinanceConfig

    entry = OrderSpec(
        client_order_id="ord_xag_1",
        position_id="pos_1",
        symbol="XAGUSDT",
        side=Side.LONG,
        purpose=OrderPurpose.ENTRY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("10"),
        price=Decimal("42.86"),
        ts_event=1700000000000,
    )

    # 1. Demo mode: auto-signs via POST /fapi/v1/stock/contract (even plain-text 'SUCCESS') and retries once
    demo_ex = BinanceDemoExecutor(BinanceConfig(api_key="k", api_secret="s", use_demo=True))
    calls: list[tuple[str, str, bool]] = []
    order_attempts = 0

    def _fake_demo_req(method, path, params=None, *, allow_non_json=False):
        nonlocal order_attempts
        calls.append((method, path, allow_non_json))
        if path == "/fapi/v1/order":
            order_attempts += 1
            if order_attempts == 1:
                raise RuntimeError(
                    'Binance API error 400 on POST /fapi/v1/order: '
                    '{"code":-4411,"msg":"Please sign TradFi-Perps agreement contract fapi."}'
                )
            return {"orderId": 999001}
        if path == "/fapi/v1/stock/contract":
            assert allow_non_json is True
            return "SUCCESS"
        raise AssertionError(f"Unexpected path {path}")

    monkeypatch.setattr(demo_ex, "_signed_request", _fake_demo_req)
    assert demo_ex.place_order(entry) == "999001"
    assert calls == [
        ("POST", "/fapi/v1/order", False),
        ("POST", "/fapi/v1/stock/contract", True),
        ("POST", "/fapi/v1/order", False),
    ]

    # 2. Mainnet mode: must NOT auto-sign legal agreement; raise clear error
    mainnet_ex = BinanceDemoExecutor(BinanceConfig(api_key="k", api_secret="s", use_demo=False))
    mainnet_calls: list[str] = []

    def _fake_mainnet_req(method, path, params=None, *, allow_non_json=False):
        mainnet_calls.append(f"{method} {path}")
        raise RuntimeError(
            'Binance API error 400 on POST /fapi/v1/order: '
            '{"code":-4411,"msg":"Please sign TradFi-Perps agreement contract fapi."}'
        )

    monkeypatch.setattr(mainnet_ex, "_signed_request", _fake_mainnet_req)
    with pytest.raises(RuntimeError, match="手动签署"):
        mainnet_ex.place_order(entry)
    assert mainnet_calls == ["POST /fapi/v1/order"]


def test_binance_demo_signed_request_allow_non_json(monkeypatch) -> None:
    import httpx

    from quant_engine.config import BinanceConfig

    ex = BinanceDemoExecutor(BinanceConfig(api_key="k", api_secret="s", use_demo=True))

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, path, params=None, headers=None):
            # Mimics real Binance /fapi/v1/stock/contract response: HTTP 200 plain text 'SUCCESS'
            return httpx.Response(
                200,
                content=b"SUCCESS",
                headers={"content-type": "application/json"},
            )

    monkeypatch.setattr(ex._http_factory, "create_sync_client", lambda base_url: _FakeClient())
    assert ex.sign_tradfi_agreement() == "SUCCESS"


def test_position_manager_reject_pending_entry_guards_open_positions() -> None:
    from quant_engine.domain.enums import ExitMode, MarketRegime, PositionState, SignalSource
    from quant_engine.domain.models import EntrySpec, ExitPolicySpec, InstrumentSpec, TradePlan
    from quant_engine.oms.position_sm import PositionManager

    inst = InstrumentSpec(
        symbol="XAGUSDT",
        tick_size=Decimal("0.01"),
        step_size=Decimal("0.001"),
        min_notional=Decimal("5"),
    )
    pm = PositionManager({"XAGUSDT": inst})
    plan = TradePlan(
        signal_id="sig_xag_1",
        symbol="XAGUSDT",
        side=Side.LONG,
        scenario_tag="COMPRESSION_BREAKOUT",
        source=SignalSource.PYTHON_PA,
        ts_event=1700000000000,
        entry_spec=EntrySpec(OrderType.LIMIT, Decimal("42.86")),
        initial_stop_loss=Decimal("42.00"),
        exit_policy=ExitPolicySpec(ExitMode.FIXED_LIMIT_TP),
        regime=MarketRegime.RANGE_SWEEP,
    )
    ctx, _ = pm.submit_plan(plan, Decimal("10"), 1700000000000)
    assert len(pm.active_positions()) == 1
    assert pm.reject_pending_entry(ctx.position_id, "-4411") is True
    assert ctx.state is PositionState.CLOSED
    assert ctx.active_entry_order_id is None
    assert len(pm.active_positions()) == 0
    assert ctx.exit_rationale is not None and ctx.exit_rationale.code == "ENTRY_ORDER_REJECTED"

    # Must not roll back already open positions
    ctx2, _ = pm.submit_plan(plan, Decimal("10"), 1700000000000)
    ctx2.state = PositionState.OPEN_INITIAL
    assert pm.reject_pending_entry(ctx2.position_id, "err") is False
    assert ctx2.state is PositionState.OPEN_INITIAL


def test_binance_demo_set_leverage_and_2027_auto_downgrade(monkeypatch) -> None:
    import pytest

    from quant_engine.config import BinanceConfig

    # Real Binance XAGUSDT leverage brackets: 20x->5k, 10x->10k, 5x->50k, 4x->100k
    xag_brackets = [
        {
            "symbol": "XAGUSDT",
            "brackets": [
                {"bracket": 1, "initialLeverage": 20, "notionalFloor": 0, "notionalCap": 5000},
                {"bracket": 2, "initialLeverage": 10, "notionalFloor": 5000, "notionalCap": 10000},
                {"bracket": 3, "initialLeverage": 5, "notionalFloor": 10000, "notionalCap": 50000},
                {"bracket": 4, "initialLeverage": 4, "notionalFloor": 50000, "notionalCap": 100000},
            ],
        }
    ]

    ex = BinanceDemoExecutor(BinanceConfig(api_key="k", api_secret="s", use_demo=True))
    state = {"leverage": 20, "set_calls": [], "order_attempts": 0}

    def _fake_req(method, path, params=None, *, allow_non_json=False):
        if path == "/fapi/v1/leverageBracket":
            return xag_brackets
        if path == "/fapi/v2/positionRisk":
            return [{"symbol": "XAGUSDT", "leverage": str(state["leverage"]), "positionAmt": "0", "markPrice": "42.64"}]
        if path == "/fapi/v1/leverage":
            lev = int(params["leverage"])
            state["leverage"] = lev
            state["set_calls"].append((params["symbol"], lev))
            return {"symbol": params["symbol"], "leverage": lev}
        if path == "/fapi/v1/order":
            state["order_attempts"] += 1
            notional = Decimal(params["quantity"]) * Decimal(params["price"])
            cap = Decimal("5000") if state["leverage"] > 10 else (Decimal("10000") if state["leverage"] > 5 else Decimal("50000"))
            if notional > cap:
                raise RuntimeError(
                    'Binance API error 400 on POST /fapi/v1/order: '
                    '{"code":-2027,"msg":"Exceeded the maximum allowable position at current leverage."}'
                )
            return {"orderId": 888001}
        raise AssertionError(f"Unexpected request: {method} {path}")

    monkeypatch.setattr(ex, "_signed_request", _fake_req)

    # Case 1: XAGUSDT 205 * 42.64 = 8,741.2 USDT at 20x (cap 5,000) -> auto-downgrades to 10x (cap 10,000)
    ord_4 = OrderSpec(
        client_order_id="ord_4",
        position_id="pos_4",
        symbol="XAGUSDT",
        side=Side.SHORT,
        purpose=OrderPurpose.ENTRY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("205"),
        price=Decimal("42.64"),
        ts_event=1700000000000,
    )
    assert ex.place_order(ord_4) == "888001"
    assert state["set_calls"] == [("XAGUSDT", 10)]
    assert state["leverage"] == 10

    # Case 2: Larger order 300 * 42.64 = 12,792 USDT at 8x (cap 10,000) -> auto-downgrades to 5x (cap 50,000)
    state["leverage"] = 8
    state["set_calls"].clear()
    big_ord = OrderSpec(
        client_order_id="ord_5",
        position_id="pos_5",
        symbol="XAGUSDT",
        side=Side.LONG,
        purpose=OrderPurpose.ENTRY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("300"),
        price=Decimal("42.64"),
        ts_event=1700000001000,
    )
    assert ex.place_order(big_ord) == "888001"
    assert state["set_calls"] == [("XAGUSDT", 5)]

    # Case 3: reduce_only order must NOT trigger leverage mutation on -2027
    state["leverage"] = 20
    state["set_calls"].clear()
    reduce_ord = OrderSpec(
        client_order_id="ord_reduce",
        position_id="pos_5",
        symbol="XAGUSDT",
        side=Side.SHORT,
        purpose=OrderPurpose.LIMIT_TP,
        order_type=OrderType.LIMIT,
        quantity=Decimal("300"),
        price=Decimal("42.64"),
        reduce_only=True,
        ts_event=1700000002000,
    )
    with pytest.raises(RuntimeError, match="-2027"):
        ex.place_order(reduce_ord)
    assert state["set_calls"] == []


def test_live_engine_syncs_exchange_leverage_once_on_startup(tmp_path) -> None:
    import asyncio

    from quant_engine.adapters.execution_base import ExecutionAdapter
    from quant_engine.config import AppConfig
    from quant_engine.live.engine import LiveTradingEngine
    from quant_engine.storage.sqlite_store import SQLiteStore

    class _LeverageSpyExecutor(ExecutionAdapter):
        def __init__(self) -> None:
            self.lev_calls: list[tuple[str, int]] = []

        def set_leverage(self, symbol: str, leverage: int) -> int | None:
            self.lev_calls.append((symbol, leverage))
            if symbol == "ETHUSDT":
                raise RuntimeError("simulated transient leverage error")
            return leverage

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

    cfg = AppConfig.from_yaml("config/settings.example.yaml")
    store = SQLiteStore(tmp_path / "demo_lev.db")
    ex = _LeverageSpyExecutor()
    try:
        engine = LiveTradingEngine(
            config=cfg,
            executor=ex,
            store=store,
            dry_run=False,
            strategy_id="pa_v2.1",
            exec_tf=Timeframe.H1,
        )
        expected_lev = int(engine._effective_risk.max_leverage)
        asyncio.run(engine.on_reconnect("STARTUP"))
        assert {sym for sym, _ in ex.lev_calls} == set(cfg.instrument_map().keys())
        assert all(lev == expected_lev for _, lev in ex.lev_calls)

        # Subsequent WS reconnect must not spam set_leverage again
        call_count = len(ex.lev_calls)
        asyncio.run(engine.on_reconnect("WS_RECONNECT"))
        assert len(ex.lev_calls) == call_count
    finally:
        store.close()
