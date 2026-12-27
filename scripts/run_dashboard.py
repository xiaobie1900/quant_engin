"""CLI entry point to start the local FastAPI + React review dashboard."""

import argparse
import os
import socket
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from quant_engine.config import AppConfig
from quant_engine.dashboard.app import WEB_DIST_DIR, create_app
from quant_engine.dashboard.auth import is_loopback_host


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start Quant Engine local review dashboard.")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host address (use 0.0.0.0 for LAN/phone access; requires --token or QE_DASHBOARD_TOKEN)",
    )
    parser.add_argument("--port", type=int, default=8000, help="HTTP server port")
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument(
        "--token",
        default=None,
        help="Access token for /api (falls back to env QE_DASHBOARD_TOKEN). Mandatory when host is non-loopback.",
    )
    return parser.parse_args()


def _lan_ips() -> list[str]:
    """Best-effort LAN IPv4 discovery for printing phone-accessible URLs."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


def main() -> None:
    # 遵循 init > OS Env > .env 优先级：仅补全未在 OS Env 设置的 .env 项（含 QE_DASHBOARD_TOKEN）
    load_dotenv(override=False)
    args = parse_args()
    token = (args.token or os.environ.get("QE_DASHBOARD_TOKEN") or "").strip()
    # 红线：非回环地址暴露工作台(含启停实盘能力)必须设置令牌，否则拒绝启动
    if not is_loopback_host(args.host) and not token:
        print(
            "[STUDIO] 拒绝启动：绑定非回环地址必须设置访问令牌 "
            "(--token <值> 或环境变量 QE_DASHBOARD_TOKEN)。",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(2)

    cfg = AppConfig.from_yaml(args.config)
    db_paths = cfg.storage.all_db_paths()
    event_db_paths = cfg.storage.all_event_db_paths()
    app = create_app(
        db_paths,
        app_config=cfg,
        config_path=args.config,
        event_db_paths=event_db_paths,
        access_token=token or None,
    )
    dbs_str = ", ".join(f"{m.value}={p}" for m, p in db_paths.items())
    ev_dbs_str = ", ".join(f"{m.value}={p}" for m, p in event_db_paths.items())
    print(
        f"[STUDIO] Quant Engine Studio running at http://{args.host}:{args.port} "
        f"(PA: {dbs_str} | EC: {ev_dbs_str})",
        flush=True,
    )
    if not (Path(WEB_DIST_DIR) / "index.html").exists():
        print(
            "[STUDIO] 未找到前端构建产物 (dashboard_web/dist/index.html)。"
            "请先运行: python scripts/build_dashboard.py",
            flush=True,
        )
    if not is_loopback_host(args.host):
        hosts = _lan_ips() if args.host in {"0.0.0.0", "::"} else [args.host]
        for ip in hosts:
            print(f"[STUDIO] 内网访问地址: http://{ip}:{args.port} (需输入访问令牌)", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
