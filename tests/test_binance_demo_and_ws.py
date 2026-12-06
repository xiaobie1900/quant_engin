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
