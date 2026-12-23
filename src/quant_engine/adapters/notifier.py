"""Optional alert notifiers (Console, Feishu Webhook, Telegram Bot) honoring ProxyConfig."""

from abc import ABC, abstractmethod
import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import logging
import time
from typing import Any

from quant_engine.adapters.network import HttpClientFactory
from quant_engine.config import EventNotifierFilterConfig, NotifierConfig, ProxyConfig

logger = logging.getLogger(__name__)
_CST = timezone(timedelta(hours=8))

_MODE_LABELS: dict[str, str] = {
    "DRY_RUN_SHADOW": "模拟",
    "GATE_TESTNET_V4": "测试网",
    "GATE_MAINNET_V4": "实盘",
}

_EXEC_MODE_LABELS: dict[str, str] = {
    "anchor_5050_hold": "50:50 锚定持有",
    "dynamic_edge_hold": "动态期望持有",
    "intra_window_swing": "盘中波段平仓",
    "hybrid_ensemble": "混合集成模式",
}


def format_event_mode_label(mode_label: str) -> str:
    """Convert raw runtime mode label into concise Chinese tag."""
    return _MODE_LABELS.get(mode_label.upper(), mode_label)


def format_spot_price(price: float) -> str:
    """Format spot price with readable thousand separators and scale-aware precision."""
    abs_px = abs(price)
    if abs_px >= 1000:
        return f"{price:,.2f}"
    if abs_px >= 10:
        return f"{price:.2f}"
    if abs_px >= 1:
        return f"{price:.4f}"
    return f"{price:.5f}"


def _fmt_cst_hm(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=_CST).strftime("%H:%M CST")


def format_event_signal_alert(
    *,
    mode_label: str,
    horizon_tag: str,
    symbol: str,
    outcome: str,
    limit_price: Decimal,
    shares: Decimal,
    stake_usdt: Decimal,
    model_prob_win: Decimal,
    net_ev_per_share: Decimal,
    confidence_agreement: Decimal,
    execution_mode: str,
    window_end_ts: int,
) -> tuple[str, str]:
    """Format concise, scannable (title, body) for an APPROVED ec_v1 signal."""
    is_up = outcome.upper() == "UP"
    dir_icon = "📈" if is_up else "📉"
    dir_zh = "看涨" if is_up else "看跌"
    mode_zh = format_event_mode_label(mode_label)
    exec_zh = _EXEC_MODE_LABELS.get(execution_mode, execution_mode)
    title = f"{dir_icon} {dir_zh} | {symbol} {horizon_tag} · {mode_zh}"
    body = "\n".join(
        [
            f"入场：{limit_price.normalize()} U × {shares} 张（投入 {stake_usdt:.2f} U）",
            f"胜率：{float(model_prob_win) * 100:.1f}%  |  净EV：{float(net_ev_per_share):+.3f} U/份",
            f"策略：{exec_zh}  |  共识：{float(confidence_agreement) * 100:.0f}%",
            f"到期：{_fmt_cst_hm(window_end_ts)}（ec_v1）",
        ]
    )
    return title, body


def format_event_settle_alert(
    *,
    mode_label: str,
    horizon_tag: str,
    symbol: str,
    outcome: str,
    close_reason: str,
    start_spot: float,
    end_spot: float,
    net_pnl_usdt: Decimal,
    roi_on_stake: Decimal,
    equity_after: Decimal,
    window_end_ts: int,
) -> tuple[str, str]:
    """Format concise, scannable (title, body) for an ec_v1 expiry settlement."""
    mode_zh = format_event_mode_label(mode_label)
    dir_zh = "看涨 (UP)" if outcome.upper() == "UP" else "看跌 (DOWN)"
    reason_up = close_reason.upper()
    if "WIN" in reason_up:
        status_icon, status_zh = "✅", "盈利"
    elif "TIE" in reason_up:
        status_icon, status_zh = "➖", "平局"
    else:
        status_icon, status_zh = "❌", "亏损"

    pct_move = ((end_spot - start_spot) / start_spot * 100.0) if start_spot > 0 else 0.0
    title = f"{status_icon} {status_zh} {net_pnl_usdt:+.2f} U | {symbol} {horizon_tag} · {mode_zh}"
    body = "\n".join(
        [
            f"方向：{dir_zh}  |  收益：{float(roi_on_stake) * 100:+.1f}%",
            f"现货：{format_spot_price(start_spot)} → {format_spot_price(end_spot)} ({pct_move:+.2f}%)",
            f"权益：{equity_after:.2f} U  |  ec_v1 · {_fmt_cst_hm(window_end_ts)}",
        ]
    )
    return title, body


def format_event_error_alert(
    *,
    mode_label: str,
    detail: str,
    horizon_tag: str | None = None,
    symbol: str | None = None,
) -> tuple[str, str]:
    """Format concise operational error alert keeping ec_v1 keyword tag."""
    mode_zh = format_event_mode_label(mode_label)
    scope = f" ({horizon_tag} {symbol})" if (horizon_tag and symbol) else ""
    return f"🚨 异常告警 | ec_v1 {mode_zh}{scope}", detail.strip()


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
        # Omit noisy [INFO] prefix on routine human-facing alerts; keep [WARN]/[ERROR] visible
        header = title if level.upper() == "INFO" else f"[{level}] {title}"
        payload: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": f"{header}\n{message}"},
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
