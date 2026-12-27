"""Build dashboard_web/dist locally and sync it to a Termux host via SSH/SCP.

设计意图(Why):
- 前端构建产物 ``dashboard_web/dist/`` 保持在 ``.gitignore`` 中，不提交入库；
- Termux/proot 下直接执行 ``npm ci`` 速度慢且易触发 proot 缓存重命名竞态，
  因此推荐在开发机秒级构建跨平台静态产物后，通过本脚本一键同步至 Termux 并重启工作台。
- 连接配置遵循 ``CLI 参数 > OS Env > .env``（``QE_TERMUX_SSH`` / ``QE_TERMUX_PORT`` / ``QE_TERMUX_DIR``），
  严禁在仓库脚本中硬编码个人 SSH 地址或绝对路径。
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = ROOT / "scripts" / "build_dashboard.py"
DIST_DIR = ROOT / "dashboard_web" / "dist"


def _remote_cd_expr(remote_dir: str) -> str:
    """Convert a remote path (supporting leading ``~/``) into a safe POSIX shell expression."""
    if remote_dir == "~":
        return '"$HOME"'
    if remote_dir.startswith("~/"):
        suffix = remote_dir[2:]
        return f'"$HOME"/{shlex.quote(suffix)}'
    return shlex.quote(remote_dir)


def _require_tool(name: str) -> str:
    exe = shutil.which(name)
    if exe is None:
        raise SystemExit(f"[ERR] 未找到系统命令 `{name}`，请确认 OpenSSH 客户端已安装并加入 PATH。")
    return exe


def _run(cmd: list[str], *, cwd: Path | None = None) -> None:
    subprocess.run(cmd, cwd=cwd, check=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build dashboard_web/dist locally and deploy it to Termux via SSH/SCP."
    )
    parser.add_argument(
        "--target",
        default=None,
        help="SSH target, e.g. u0_a479@192.168.1.10 (falls back to QE_TERMUX_SSH)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="SSH port (falls back to QE_TERMUX_PORT, default 8022)",
    )
    parser.add_argument(
        "--remote-dir",
        default=None,
        help="Remote repo path on Termux (falls back to QE_TERMUX_DIR, default ~/project/quant_engine)",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Skip local build_dashboard.py and sync existing dashboard_web/dist/",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Pass --install to build_dashboard.py (force npm ci)",
    )
    parser.add_argument(
        "--pull",
        action="store_true",
        help="Run `git pull` on Termux before restarting the dashboard",
    )
    parser.add_argument(
        "--no-restart",
        action="store_true",
        help="Only sync dist/ without restarting Termux dashboard",
    )
    return parser.parse_args()


def main() -> int:
    # 遵循 CLI 参数 > OS Env > .env 优先级
    load_dotenv(override=False)
    args = parse_args()

    target = (args.target or os.environ.get("QE_TERMUX_SSH") or "").strip()
    if not target:
        raise SystemExit(
            "[ERR] 未指定 Termux SSH 目标：请传入 --target <user@host> 或在 .env 中设置 QE_TERMUX_SSH。"
        )
    port_raw = str(args.port) if args.port is not None else os.environ.get("QE_TERMUX_PORT", "8022")
    try:
        port = int(port_raw.strip())
    except ValueError as exc:
        raise SystemExit(f"[ERR] 无效的 SSH 端口: {port_raw!r}") from exc

    remote_dir = (args.remote_dir or os.environ.get("QE_TERMUX_DIR") or "~/project/quant_engine").strip()
    remote_expr = _remote_cd_expr(remote_dir)

    ssh_exe = _require_tool("ssh")
    scp_exe = _require_tool("scp")

    if not args.skip_build:
        build_cmd = [sys.executable, str(BUILD_SCRIPT)]
        if args.install:
            build_cmd.append("--install")
        print("[DEPLOY] 1/3 正在本机构建 dashboard_web/dist ...", flush=True)
        _run(build_cmd, cwd=ROOT)
    else:
        print("[DEPLOY] 1/3 跳过本机构建，直接同步现有 dashboard_web/dist ...", flush=True)

    if not (DIST_DIR / "index.html").is_file():
        raise SystemExit(f"[ERR] 未找到前端构建产物: {DIST_DIR / 'index.html'}")

    print(f"[DEPLOY] 2/3 正在同步 dist/ 至 {target}:{port} ({remote_dir}) ...", flush=True)
    prep_cmd = f"rm -rf {remote_expr}/dashboard_web/dist && mkdir -p {remote_expr}/dashboard_web"
    _run([ssh_exe, "-p", str(port), target, prep_cmd])
    _run([scp_exe, "-P", str(port), "-r", str(DIST_DIR), f"{target}:{remote_dir}/dashboard_web/"])

    remote_actions: list[str] = []
    if args.pull:
        remote_actions.append("git pull")
    if not args.no_restart:
        remote_actions.append("./scripts/termux/dashboard.sh restart")
        remote_actions.append("./scripts/termux/dashboard.sh status")

    if remote_actions:
        print("[DEPLOY] 3/3 正在远端执行更新与重启 ...", flush=True)
        joined = " && ".join(remote_actions)
        _run([ssh_exe, "-p", str(port), target, f"cd {remote_expr} && {joined}"])
    else:
        print("[DEPLOY] 3/3 已跳过远端重启 (--no-restart)。", flush=True)

    print("[DEPLOY] 完成！", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
