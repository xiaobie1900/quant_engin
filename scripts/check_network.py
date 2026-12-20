"""CLI tool to diagnose network, proxy, exit IP, and PA/EC market-data connectivity."""

from __future__ import annotations

import argparse
import json
import sys

from quant_engine.adapters.connectivity import run_network_diagnostics, run_preflight_check
from quant_engine.config import AppConfig


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Diagnose PA & EC network, proxy, and API connectivity.")
    parser.add_argument("--config", default="config/settings.example.yaml", help="YAML config path")
    parser.add_argument(
        "--target",
        choices=["all", "pa_dry_run", "pa_demo", "pa_mainnet", "ec_shadow", "ec_testnet", "ec_mainnet"],
        default="all",
        help="Check all endpoints or enforce preflight for a specific runtime target",
    )
    parser.add_argument("--json", action="store_true", help="Output structured JSON report")
    args = parser.parse_args()

    cfg = AppConfig.from_yaml(args.config)
    if args.target == "all":
        report = run_network_diagnostics(cfg)
        blockers = [it for it in report.items if it.status == "FAIL"]
        ok = len(blockers) == 0
    else:
        ok, report, blockers = run_preflight_check(cfg, args.target)  # type: ignore[arg-type]

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        sys.exit(0 if ok else 2)

    print(
        f"=== 网络与行情连通性体检 ({report.checked_at_ms}) ===\n"
        f"代理模式: {report.proxy_mode}"
        + (f" ({report.proxy_url})" if report.proxy_url else "")
        + f" | 出口 IP: {report.exit_ip or '未知'} | 总状态: {report.overall_status}\n"
    )
    for it in report.items:
        dur = f"{it.duration_ms}ms" if it.duration_ms is not None else "-"
        print(f"  [{it.status:<4}] ({it.scope:<6}) {it.name} | {dur:<6} | {it.detail}")
        if it.error_reason:
            print(f"         原因: {it.error_reason}")
        if it.suggestion:
            print(f"         建议: {it.suggestion}")

    print("\n就绪矩阵:")
    print(
        f"  PA Dry-Run: {'OK' if report.pa_dry_run_ready else 'BLOCK'} | "
        f"PA Demo: {'OK' if report.pa_demo_ready else 'BLOCK'} | "
        f"PA Mainnet: {'OK' if report.pa_mainnet_ready else 'BLOCK'}"
    )
    print(
        f"  EC Shadow:  {'OK' if report.ec_shadow_ready else 'BLOCK'} | "
        f"EC Testnet: {'OK' if report.ec_testnet_ready else 'BLOCK'} | "
        f"EC Mainnet: {'OK' if report.ec_mainnet_ready else 'BLOCK'}"
    )
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
