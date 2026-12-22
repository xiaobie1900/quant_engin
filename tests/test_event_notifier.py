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
