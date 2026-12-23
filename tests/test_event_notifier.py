"""Tests for Feishu HMAC signing, response error handling, and ec_v1 event notification filters."""

import base64
import hashlib
import hmac
from unittest.mock import MagicMock, patch

from quant_engine.adapters.notifier import EventContractNotifier, FeishuWebhookNotifier, Notifier
from quant_engine.config import EventNotifierFilterConfig


class _CaptureNotifier(Notifier):
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        self.events.append((title, message, level))


def test_feishu_payload_signature_verification() -> None:
    payload_unsigned = FeishuWebhookNotifier.build_payload("标题", "内容", "INFO")
    assert "timestamp" not in payload_unsigned
    assert "sign" not in payload_unsigned

    ts = "1700000000"
    secret = "my_feishu_secret"
    payload_signed = FeishuWebhookNotifier.build_payload("标题", "内容", "WARN", secret=secret, timestamp=ts)
    expected = base64.b64encode(
        hmac.new(f"{ts}\n{secret}".encode("utf-8"), digestmod=hashlib.sha256).digest()
    ).decode("utf-8")
    assert payload_signed["timestamp"] == ts
    assert payload_signed["sign"] == expected
    assert "[WARN] 标题\n内容" == payload_signed["content"]["text"]


def test_feishu_send_with_result_handles_business_errors_and_exceptions() -> None:
    notifier = FeishuWebhookNotifier("https://open.feishu.cn/open-apis/bot/v2/hook/test")

    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {"code": 0, "msg": "success"}
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.post.return_value = ok_resp

    with patch.object(notifier._http, "create_sync_client", return_value=mock_client):
        ok, detail = notifier.send_with_result("t", "m")
    assert ok is True and detail == "OK"

    biz_err_resp = MagicMock(status_code=200)
    biz_err_resp.json.return_value = {"code": 19024, "msg": "Key Words Not Match"}
    mock_client.post.return_value = biz_err_resp
    with patch.object(notifier._http, "create_sync_client", return_value=mock_client):
        ok, detail = notifier.send_with_result("t", "m")
    assert ok is False and "19024" in detail

    mock_client.post.side_effect = RuntimeError("network timeout")
    with patch.object(notifier._http, "create_sync_client", return_value=mock_client):
        ok, detail = notifier.send_with_result("t", "m")
    assert ok is False and "network timeout" in detail


def test_event_contract_notifier_horizon_symbol_and_event_filters() -> None:
    cap = _CaptureNotifier()
    cfg = EventNotifierFilterConfig(
        enabled=True,
        notify_on_signal=True,
        notify_on_settle=True,
        notify_on_error=True,
        horizons=["15M"],
        symbols=["btcusdt", "ethusdt"],
    )
    ev = EventContractNotifier(cap, cfg)
    assert cfg.horizons == ["15m"]
    assert cfg.symbols == ["BTCUSDT", "ETHUSDT"]

    assert ev.notify_signal("5m", "BTCUSDT", "sig5", "skip horizon") is False
    assert ev.notify_signal("15m", "SOLUSDT", "sigSol", "skip symbol") is False
    assert ev.notify_signal("15m", "BTCUSDT", "sigBtc", "allow") is True
    assert ev.notify_settle("5m", "BTCUSDT", "settle5", "skip") is False
    assert ev.notify_settle("15m", "ETHUSDT", "settleEth", "allow") is True
    # Global runtime error (no horizon/symbol) bypasses horizon/symbol filter
    assert ev.notify_error("global", "418 ban") is True
    # Scoped error honors horizon/symbol filter
    assert ev.notify_error("scoped5m", "err", horizon_tag="5m", symbol="BTCUSDT") is False
    assert ev.notify_error("scoped15m", "err", horizon_tag="15m", symbol="BTCUSDT") is True

    assert [e[0] for e in cap.events] == ["sigBtc", "settleEth", "global", "scoped15m"]

    disabled = EventContractNotifier(cap, EventNotifierFilterConfig(enabled=False))
    assert disabled.notify_signal("15m", "BTCUSDT", "x", "y") is False
    assert disabled.notify_error("global", "418") is False


def test_human_readable_event_alert_formatters() -> None:
    from decimal import Decimal
    from quant_engine.adapters.notifier import (
        format_event_error_alert,
        format_event_settle_alert,
        format_event_signal_alert,
        format_spot_price,
    )

    assert format_spot_price(47182.94) == "47,182.94"
    assert format_spot_price(185.2) == "185.20"
    assert format_spot_price(2.45123) == "2.4512"
    assert format_spot_price(0.1425) == "0.14250"

    # INFO omits noisy [INFO] prefix on Feishu
    info_payload = FeishuWebhookNotifier.build_payload("📈 看涨 | BTCUSDT 5m · 模拟", "内容", "INFO")
    assert info_payload["content"]["text"].startswith("📈 看涨 | BTCUSDT 5m · 模拟\n")
    assert "[INFO]" not in info_payload["content"]["text"]

    sig_title, sig_body = format_event_signal_alert(
        mode_label="DRY_RUN_SHADOW",
        horizon_tag="5m",
        symbol="BTCUSDT",
        outcome="DOWN",
        limit_price=Decimal("0.51"),
        shares=Decimal("9.46"),
        stake_usdt=Decimal("4.99"),
        model_prob_win=Decimal("0.597"),
        net_ev_per_share=Decimal("0.0698"),
        confidence_agreement=Decimal("1.00"),
        execution_mode="anchor_5050_hold",
        window_end_ts=1_798_042_800_000,
    )
    assert sig_title == "📉 看跌 | BTCUSDT 5m · 模拟"
    assert "入场：0.51 U × 9.46 张（投入 4.99 U）" in sig_body
    assert "胜率：59.7%" in sig_body
    assert "净EV：+0.070 U/份" in sig_body
    assert "50:50 锚定持有" in sig_body
    assert "共识：100%" in sig_body
    assert "ec_v1" in sig_body

    st_title, st_body = format_event_settle_alert(
        mode_label="DRY_RUN_SHADOW",
        horizon_tag="5m",
        symbol="BTCUSDT",
        outcome="DOWN",
        close_reason="EXPIRY_LOSS",
        start_spot=47182.94,
        end_spot=47255.12,
        net_pnl_usdt=Decimal("-4.99"),
        roi_on_stake=Decimal("-1.00"),
        equity_after=Decimal("902.40"),
        window_end_ts=1_798_042_800_000,
    )
    assert st_title == "❌ 亏损 -4.99 U | BTCUSDT 5m · 模拟"
    assert "方向：看跌 (DOWN)" in st_body
    assert "收益：-100.0%" in st_body
    assert "47,182.94 → 47,255.12 (+0.15%)" in st_body
    assert "权益：902.40 U" in st_body

    err_title, err_body = format_event_error_alert(
        mode_label="GATE_MAINNET_V4",
        detail="HTTP 418",
        horizon_tag="5m",
        symbol="BTCUSDT",
    )
    assert err_title == "🚨 异常告警 | ec_v1 实盘 (5m BTCUSDT)"
    assert err_body == "HTTP 418"
