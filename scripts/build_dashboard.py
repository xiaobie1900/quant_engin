"""Build the React dashboard (dashboard_web/) into dashboard_web/dist/.

Requires Node >= 20. Output is git-ignored and served by FastAPI automatically.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "dashboard_web"


def run(cmd: list[str]) -> None:
    exe = shutil.which(cmd[0])
    if exe is None:
        raise SystemExit(f"未找到 {cmd[0]}，请先安装 Node.js >= 20")
    subprocess.run([exe, *cmd[1:]], cwd=WEB_DIR, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build dashboard_web into dist/")
    parser.add_argument("--skip-install", action="store_true", help="Skip `npm ci`")
    args = parser.parse_args()
    if not args.skip_install:
        run(["npm", "ci"])
    run(["npm", "run", "build"])
    print("[BUILD] dashboard_web/dist 已生成；运行 scripts/run_dashboard.py 即可使用新前端。")


if __name__ == "__main__":
    sys.exit(main())
