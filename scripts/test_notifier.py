"""CLI smoke test for configured alert notifiers (Feishu / Telegram) and ec_v1 filter rules."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.adapters.notifier import (
    EventContractNotifier,
    FeishuWebhookNotifier,
    TelegramNotifier,
    build_notifier,
)
from quant_engine.config import AppConfig


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Send a test alert via configured Feishu/Telegram channels.")
    parser.add_argument("--config", type=str, default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument("--title", type=str, default="ec_v1 通知连通性测试", help="Alert title")
    parser.add_argument(
        "--message",
        type=str,
        default="这是一条来自 quant_engine 事件合约通知测试的验证消息。",
        help="Alert body text",
    )
    args = parser.parse_args()

    app_cfg = AppConfig.from_yaml(args.config) if Path(args.config).exists() else AppConfig()
    ev_notifier = EventContractNotifier(
        build_notifier(app_cfg.notifier, app_cfg.proxy),
        app_cfg.notifier.event_contract,
    )
    print(f"[FILTER] 事件合约通知规则: {ev_notifier.describe_rules()}")

    sent_any = False
    all_ok = True

    if app_cfg.notifier.feishu_webhook_url:
        sent_any = True
        feishu = FeishuWebhookNotifier(
            app_cfg.notifier.feishu_webhook_url,
            app_cfg.proxy,
            secret=app_cfg.notifier.feishu_secret,
        )
        ok, detail = feishu.send_with_result(args.title, args.message, level="INFO")
        sign_mode = "已启用签名" if app_cfg.notifier.feishu_secret else "无签名"
        print(f"[FEISHU] ({sign_mode}) {'PASS' if ok else 'FAIL'} | {detail}")
        all_ok = all_ok and ok
    else:
        print("[FEISHU] SKIP | 未配置 QE_NOTIFIER__FEISHU_WEBHOOK_URL")

    if app_cfg.notifier.telegram_bot_token and app_cfg.notifier.telegram_chat_id:
        sent_any = True
        tg = TelegramNotifier(
            app_cfg.notifier.telegram_bot_token,
            app_cfg.notifier.telegram_chat_id,
            app_cfg.proxy,
        )
        ok, detail = tg.send_with_result(args.title, args.message, level="INFO")
        print(f"[TELEGRAM] {'PASS' if ok else 'FAIL'} | {detail}")
        all_ok = all_ok and ok

    if not sent_any:
        print("[WARN] 未配置任何外部通知渠道，请在 .env 中设置 QE_NOTIFIER__FEISHU_WEBHOOK_URL。")
        sys.exit(2)
    if not all_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
