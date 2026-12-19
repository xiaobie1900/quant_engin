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
    db_paths = cfg.storage.all_db_paths()
    event_db_paths = cfg.storage.all_event_db_paths()
    app = create_app(
        db_paths,
        app_config=cfg,
        config_path=args.config,
        event_db_paths=event_db_paths,
    )
    dbs_str = ", ".join(f"{m.value}={p}" for m, p in db_paths.items())
    ev_dbs_str = ", ".join(f"{m.value}={p}" for m, p in event_db_paths.items())
    print(
        f"[STUDIO] Quant Engine Studio running at http://{args.host}:{args.port} "
        f"(PA: {dbs_str} | EC: {ev_dbs_str})",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
