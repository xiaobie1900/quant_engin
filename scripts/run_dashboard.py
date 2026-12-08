"""CLI entry point to start the local FastAPI + lightweight-charts review dashboard."""

import argparse
import uvicorn

from quant_engine.config import AppConfig
from quant_engine.dashboard.app import create_app


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start Quant Engine local review dashboard.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host address")
    parser.add_argument("--port", type=int, default=8000, help="HTTP server port")
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = AppConfig.from_yaml(args.config)
    app = create_app(cfg.storage.sqlite_path)
    print(f"[DASHBOARD] Open http://{args.host}:{args.port} (db={cfg.storage.sqlite_path})", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
