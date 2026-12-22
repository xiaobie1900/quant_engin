"""Optional alert notifiers (Console, Feishu Webhook, Telegram Bot) honoring ProxyConfig."""

from abc import ABC, abstractmethod
import base64
import hashlib
import hmac
import logging
import time
from typing import Any

from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import EventNotifierFilterConfig, NotifierConfig, ProxyConfig

logger = logging.getLogger(__name__)


class Notifier(ABC):
    @abstractmethod
    def send(self, title: str, message: str, level: str = "INFO") -> None:
        """Send an operational alert without interrupting trading execution."""


class ConsoleNotifier(Notifier):
    def send(self, title: str, message: str, level: str = "INFO") -> None:
        print(f"[{level}] {title}: {message}", flush=True)


class FeishuWebhookNotifier(Notifier):
    """Feishu custom robot webhook notifier with optional HMAC-SHA256 signature verification."""

    def __init__(
        self,
        webhook_url: str,
        proxy_config: ProxyConfig | None = None,
        secret: str = "",
    ) -> None:
        self._url = webhook_url.strip()
        self._secret = secret.strip()
        self._http = HttpClientFactory(proxy_config or ProxyConfig())

    @staticmethod
    def compute_sign(secret: str, timestamp: str) -> str:
        """Compute Feishu custom-bot HMAC-SHA256 base64 signature."""
        string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
        hmac_code = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
        return base64.b64encode(hmac_code).decode("utf-8")

    @staticmethod
    def build_payload(
        title: str,
        message: str,
        level: str = "INFO",
        *,
        secret: str = "",
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": f"[{level}] {title}\n{message}"},
        }
        if secret:
            ts = timestamp or str(int(time.time()))
            payload["timestamp"] = ts
            payload["sign"] = FeishuWebhookNotifier.compute_sign(secret, ts)
        return payload

    def send_with_result(self, title: str, message: str, level: str = "INFO") -> tuple[bool, str]:
        """Post to Feishu webhook and return (ok, detail) without raising."""
        if not self._url:
            return False, "未配置 feishu_webhook_url"
        try:
            payload = self.build_payload(title, message, level, secret=self._secret)
            with self._http.create_sync_client() as client:
                resp = client.post(self._url, json=payload)
            if resp.status_code != 200:
                detail = f"HTTP {resp.status_code}: {resp.text[:200]}"
                logger.warning("飞书通知发送失败: %s", detail)
                return False, detail
            # Feishu returns HTTP 200 even on business errors (e.g. bad sign / keyword mismatch)
            try:
                body = resp.json()
            except ValueError:
                return True, "HTTP 200 (non-JSON body)"
            code = body.get("code", body.get("StatusCode", 0))
            if code != 0:
                msg = body.get("msg", body.get("StatusMessage", str(body)))
                detail = f"Feishu code={code}: {msg}"
                logger.warning("飞书通知被拒绝: %s", detail)
                return False, detail
            return True, "OK"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            logger.warning("飞书通知异常: %s", detail)
            return False, detail

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        ok, detail = self.send_with_result(title, message, level)
        if not ok and self._url:
            print(f"[WARN] 飞书通知发送失败: {detail}", flush=True)


class TelegramNotifier(Notifier):
    def __init__(
        self, bot_token: str, chat_id: str, proxy_config: ProxyConfig | None = None
    ) -> None:
        self._token = bot_token
        self._chat_id = chat_id
        self._http = HttpClientFactory(proxy_config or ProxyConfig())

    @staticmethod
    def build_payload(chat_id: str, title: str, message: str, level: str = "INFO") -> dict[str, Any]:
        return {
            "chat_id": chat_id,
            "text": f"[{level}] {title}\n{message}",
        }

    def send_with_result(self, title: str, message: str, level: str = "INFO") -> tuple[bool, str]:
        if not self._token or not self._chat_id:
            return False, "未配置 telegram_bot_token / telegram_chat_id"
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        try:
            with self._http.create_sync_client() as client:
                resp = client.post(url, json=self.build_payload(self._chat_id, title, message, level))
            if resp.status_code != 200:
                detail = f"HTTP {resp.status_code}: {resp.text[:200]}"
                logger.warning("Telegram 通知发送失败: %s", detail)
                return False, detail
            return True, "OK"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            logger.warning("Telegram 通知异常: %s", detail)
            return False, detail

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        ok, detail = self.send_with_result(title, message, level)
        if not ok and self._token and self._chat_id:
            print(f"[WARN] Telegram 通知发送失败: {detail}", flush=True)


class CompositeNotifier(Notifier):
    def __init__(self, notifiers: list[Notifier]) -> None:
        self._notifiers = notifiers

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        for n in self._notifiers:
            n.send(title, message, level)


class EventContractNotifier:
    """Horizon/symbol-filtered alert dispatcher scoped to Event Contract (ec_v1) runtime."""

    def __init__(self, notifier: Notifier, filter_cfg: EventNotifierFilterConfig) -> None:
        self._notifier = notifier
        self._filter = filter_cfg

    @property
    def filter_config(self) -> EventNotifierFilterConfig:
        return self._filter

    def describe_rules(self) -> str:
        if not self._filter.enabled:
            return "已禁用"
        h_desc = ",".join(self._filter.horizons) if self._filter.horizons else "全部"
        s_desc = ",".join(self._filter.symbols) if self._filter.symbols else "全部"
        ev_parts = [
            f"信号={'开' if self._filter.notify_on_signal else '关'}",
            f"结算={'开' if self._filter.notify_on_settle else '关'}",
            f"告警={'开' if self._filter.notify_on_error else '关'}",
        ]
        return f"周期=[{h_desc}] | 标的=[{s_desc}] | {' '.join(ev_parts)}"

    def notify_signal(self, horizon_tag: str, symbol: str, title: str, message: str) -> bool:
        if not self._filter.notify_on_signal or not self._filter.allows_event(horizon_tag, symbol):
            return False
        self._notifier.send(title, message, level="INFO")
        return True

    def notify_settle(self, horizon_tag: str, symbol: str, title: str, message: str) -> bool:
        if not self._filter.notify_on_settle or not self._filter.allows_event(horizon_tag, symbol):
            return False
        self._notifier.send(title, message, level="INFO")
        return True

    def notify_error(
        self,
        title: str,
        message: str,
        *,
        horizon_tag: str | None = None,
        symbol: str | None = None,
        level: str = "ERROR",
    ) -> bool:
        """Send operational error alert; global errors ignore horizon/symbol filters when omitted."""
        if not self._filter.enabled or not self._filter.notify_on_error:
            return False
        if horizon_tag is not None and symbol is not None and not self._filter.allows_event(horizon_tag, symbol):
            return False
        self._notifier.send(title, message, level=level)
        return True


def build_notifier(config: NotifierConfig, proxy_config: ProxyConfig) -> Notifier:
    channels: list[Notifier] = [ConsoleNotifier()]
    if config.feishu_webhook_url:
        channels.append(
            FeishuWebhookNotifier(
                config.feishu_webhook_url,
                proxy_config,
                secret=config.feishu_secret,
            )
        )
    if config.telegram_bot_token and config.telegram_chat_id:
        channels.append(
            TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id, proxy_config)
        )
    return CompositeNotifier(channels)
