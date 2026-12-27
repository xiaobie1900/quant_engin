"""Build the React dashboard (dashboard_web/) into dashboard_web/dist/.

Requires Node >= 20. Output is git-ignored and served by FastAPI automatically.
默认智能检测 package-lock.json 变更：仅在首次或依赖变动时自动执行 `npm ci`，平时直接秒级构建。
"""

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "dashboard_web"
NODE_MODULES = WEB_DIR / "node_modules"
LOCK_FILE = WEB_DIR / "package-lock.json"
LOCK_STAMP = NODE_MODULES / ".qe_lock_sha256"


def run(cmd: list[str]) -> None:
    exe = shutil.which(cmd[0])
    if exe is None:
        raise SystemExit(f"未找到 {cmd[0]}，请先安装 Node.js >= 20")
    subprocess.run([exe, *cmd[1:]], cwd=WEB_DIR, check=True)


def _lock_sha256() -> str:
    return hashlib.sha256(LOCK_FILE.read_bytes()).hexdigest() if LOCK_FILE.exists() else ""


def _needs_install() -> bool:
    if not NODE_MODULES.exists():
        return True
    current = _lock_sha256()
    if not current:
        return False
    saved = LOCK_STAMP.read_text(encoding="utf-8").strip() if LOCK_STAMP.exists() else ""
    return saved != current


def main() -> None:
    parser = argparse.ArgumentParser(description="Build dashboard_web into dist/")
    parser.add_argument("--install", action="store_true", help="Force `npm ci` even if lockfile is unchanged")
    parser.add_argument("--skip-install", action="store_true", help="Skip `npm ci` unconditionally")
    args = parser.parse_args()

    should_install = (not args.skip_install) and (args.install or _needs_install())
    if should_install:
        print("[BUILD] 检测到首次构建或依赖变更，正在执行 npm ci ...", flush=True)
        run(["npm", "ci"])
        lock_hash = _lock_sha256()
        if lock_hash and NODE_MODULES.exists():
            LOCK_STAMP.write_text(lock_hash, encoding="utf-8")
    else:
        print("[BUILD] 依赖无变化，跳过 npm ci 直接构建。", flush=True)

    run(["npm", "run", "build"])
    print("[BUILD] dashboard_web/dist 已生成；运行 scripts/run_dashboard.py 即可使用新前端。")


if __name__ == "__main__":
    sys.exit(main())
