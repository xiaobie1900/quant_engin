"""Optional alert notifiers (Console, Feishu Webhook, Telegram Bot) honoring ProxyConfig."""

from abc import ABC, abstractmethod
from typing import Any

from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import NotifierConfig, ProxyConfig


class Notifier(ABC):
    @abstractmethod
    def send(self, title: str, message: str, level: str = "INFO") -> None:
        """Send an operational alert without interrupting trading execution."""


class ConsoleNotifier(Notifier):
    def send(self, title: str, message: str, level: str = "INFO") -> None:
        print(f"[{level}] {title}: {message}", flush=True)


class FeishuWebhookNotifier(Notifier):
    def __init__(self, webhook_url: str, proxy_config: ProxyConfig | None = None) -> None:
        self._url = webhook_url
        self._http = HttpClientFactory(proxy_config or ProxyConfig())

    @staticmethod
    def build_payload(title: str, message: str, level: str = "INFO") -> dict[str, Any]:
        return {
            "msg_type": "text",
            "content": {"text": f"[{level}] {title}\n{message}"},
        }

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        if not self._url:
            return
        try:
            with self._http.create_sync_client() as client:
                client.post(self._url, json=self.build_payload(title, message, level))
        except Exception:
            pass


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

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        if not self._token or not self._chat_id:
            return
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        try:
            with self._http.create_sync_client() as client:
                client.post(url, json=self.build_payload(self._chat_id, title, message, level))
        except Exception:
            pass


class CompositeNotifier(Notifier):
    def __init__(self, notifiers: list[Notifier]) -> None:
        self._notifiers = notifiers

    def send(self, title: str, message: str, level: str = "INFO") -> None:
        for n in self._notifiers:
            n.send(title, message, level)


def build_notifier(config: NotifierConfig, proxy_config: ProxyConfig) -> Notifier:
    channels: list[Notifier] = [ConsoleNotifier()]
    if config.feishu_webhook_url:
        channels.append(FeishuWebhookNotifier(config.feishu_webhook_url, proxy_config))
    if config.telegram_bot_token and config.telegram_chat_id:
        channels.append(
            TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id, proxy_config)
        )
    return CompositeNotifier(channels)
