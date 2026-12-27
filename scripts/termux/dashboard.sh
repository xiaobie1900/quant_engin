#!/usr/bin/env bash
# Termux 后台管理脚本：启动 / 查看状态 / 查看日志 / 重启 / 优雅停止 Quant Engine 工作台
# 兼容两种执行环境：
#   1) 直接在 Termux 原生 shell 执行（自动通过 proot-distro login debian 调起 Debian 内的 .venv）
#   2) 已进入 proot-distro debian（或普通 Linux）内执行（直接使用项目 .venv）
#
# 用法：
#   ./scripts/termux/dashboard.sh            # 默认等于 start（后台启动，退出 SSH 不受影响）
#   ./scripts/termux/dashboard.sh start      # 后台启动工作台
#   ./scripts/termux/dashboard.sh status     # 查看工作台及下挂引擎运行状态
#   ./scripts/termux/dashboard.sh logs       # 实时跟踪工作台日志（Ctrl+C 仅退出查看）
#   ./scripts/termux/dashboard.sh restart    # 重启工作台
#   ./scripts/termux/dashboard.sh stop       # 优雅停止工作台及其子进程
#
# 可选环境变量：
#   QE_HOST=0.0.0.0   QE_PORT=8000   QE_WAKE_LOCK=1   QE_PROOT_DISTRO=debian

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

HOST="${QE_HOST:-0.0.0.0}"
PORT="${QE_PORT:-8000}"
WAKE_LOCK="${QE_WAKE_LOCK:-1}"
PROOT_DISTRO="${QE_PROOT_DISTRO:-debian}"

STATE_DIR="${ROOT}/logs/dashboard"
PID_FILE="${STATE_DIR}/dashboard.pid"
LOG_FILE="${STATE_DIR}/dashboard.log"

mkdir -p "${STATE_DIR}"

venv_python_usable() {
  [[ -x "${ROOT}/.venv/bin/python" ]] && "${ROOT}/.venv/bin/python" -c "import uvicorn" >/dev/null 2>&1
}

is_pid_running() {
  local pid="${1:-}"
  [[ -n "${pid}" && "${pid}" =~ ^[0-9]+$ ]] && kill -0 "${pid}" 2>/dev/null
}

find_running_pid() {
  # 1) Prefer recorded PID file if alive
  if [[ -f "${PID_FILE}" ]]; then
    local pid
    pid="$(tr -d '[:space:]' < "${PID_FILE}" || true)"
    if is_pid_running "${pid}"; then
      echo "${pid}"
      return 0
    fi
  fi
  # 2) Fallback: detect any manually started run_dashboard.py on this port
  if command -v pgrep >/dev/null 2>&1; then
    local matched
    matched="$(pgrep -f "scripts/run_dashboard\.py.*--port ${PORT}" | head -n 1 || true)"
    if is_pid_running "${matched}"; then
      echo "${matched}"
      return 0
    fi
  fi
  return 1
}

http_alive() {
  command -v curl >/dev/null 2>&1 && curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/api/auth/status" >/dev/null 2>&1
}

read_dashboard_token() {
  # 遵循 OS Env > .env 优先级读取访问令牌，用于受保护的 /api/* 调用
  if [[ -n "${QE_DASHBOARD_TOKEN:-}" ]]; then
    printf '%s' "${QE_DASHBOARD_TOKEN}" | tr -d '\r\n'
    return 0
  fi
  if [[ -f "${ROOT}/.env" ]]; then
    local line val
    line="$(grep -E '^[[:space:]]*QE_DASHBOARD_TOKEN[[:space:]]*=' "${ROOT}/.env" | tail -n 1 || true)"
    if [[ -n "${line}" ]]; then
      val="${line#*=}"
      val="$(printf '%s' "${val}" | tr -d '\r' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
      val="${val#\"}"
      val="${val%\"}"
      val="${val#\'}"
      val="${val%\'}"
      printf '%s' "${val}"
    fi
  fi
}

api_curl() {
  local token
  token="$(read_dashboard_token)"
  if [[ -n "${token}" ]]; then
    curl -fsS -H "Authorization: Bearer ${token}" "$@"
  else
    curl -fsS "$@"
  fi
}

print_lan_ip() {
  local ip=""
  if command -v python3 >/dev/null 2>&1; then
    ip="$(python3 -c 'import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(("8.8.8.8",80)); print(s.getsockname()[0]); s.close()' 2>/dev/null || true)"
  fi
  echo "${ip:-127.0.0.1}"
}

acquire_wake_lock() {
  if [[ "${WAKE_LOCK}" != "0" ]] && command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock >/dev/null 2>&1 || true
    echo "[INFO] 已申请 termux-wake-lock（降低 Android 锁屏杀后台概率）"
  fi
}

release_wake_lock() {
  if [[ "${WAKE_LOCK}" != "0" ]] && command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock >/dev/null 2>&1 || true
    echo "[INFO] 已释放 termux-wake-lock"
  fi
}

cmd_start() {
  local existing_pid=""
  if existing_pid="$(find_running_pid)"; then
    echo "[OK] 工作台已在运行 (PID=${existing_pid}, 端口=${PORT})"
    echo "     访问地址: http://$(print_lan_ip):${PORT}"
    echo "     查看状态: $0 status"
    echo "     查看日志: $0 logs"
    echo "     关闭退出: $0 stop"
    return 0
  fi

  local launch_mode=""
  if venv_python_usable; then
    launch_mode="direct"
  elif command -v proot-distro >/dev/null 2>&1; then
    launch_mode="proot"
  elif command -v python3 >/dev/null 2>&1 && python3 -c "import uvicorn" >/dev/null 2>&1; then
    launch_mode="system_py"
  else
    echo "[ERR] 未找到包含 uvicorn 的 Python 环境（已检查 ${ROOT}/.venv/bin/python、proot-distro 与系统 python3）" >&2
    exit 1
  fi

  acquire_wake_lock

  if [[ ! -f "${ROOT}/dashboard_web/dist/index.html" ]]; then
    echo "[WARN] 未检测到前端构建产物 (${ROOT}/dashboard_web/dist/index.html)"
    echo "       建议在电脑执行 scripts/build_dashboard.py 后同步 dashboard_web/dist/ 到本机。"
  fi

  echo "[INFO] 正在后台启动工作台 (mode=${launch_mode}, ${HOST}:${PORT}) ..."
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] START dashboard (mode=${launch_mode}, ${HOST}:${PORT}) ===" >> "${LOG_FILE}"

  # Detach stdin/stdout/stderr and start a new session so closing SSH never sends SIGHUP
  (
    cd "${ROOT}"
    if [[ "${launch_mode}" == "direct" ]]; then
      if command -v setsid >/dev/null 2>&1; then
        setsid nohup "${ROOT}/.venv/bin/python" -u scripts/run_dashboard.py --host "${HOST}" --port "${PORT}" \
          </dev/null >>"${LOG_FILE}" 2>&1 &
      else
        nohup "${ROOT}/.venv/bin/python" -u scripts/run_dashboard.py --host "${HOST}" --port "${PORT}" \
          </dev/null >>"${LOG_FILE}" 2>&1 &
      fi
    elif [[ "${launch_mode}" == "proot" ]]; then
      local inner_cmd
      inner_cmd="cd '${ROOT}' && exec '${ROOT}/.venv/bin/python' -u scripts/run_dashboard.py --host '${HOST}' --port '${PORT}'"
      if command -v setsid >/dev/null 2>&1; then
        setsid nohup proot-distro login "${PROOT_DISTRO}" -- bash -lc "${inner_cmd}" \
          </dev/null >>"${LOG_FILE}" 2>&1 &
      else
        nohup proot-distro login "${PROOT_DISTRO}" -- bash -lc "${inner_cmd}" \
          </dev/null >>"${LOG_FILE}" 2>&1 &
      fi
    else
      if command -v setsid >/dev/null 2>&1; then
        setsid nohup python3 -u scripts/run_dashboard.py --host "${HOST}" --port "${PORT}" \
          </dev/null >>"${LOG_FILE}" 2>&1 &
      else
        nohup python3 -u scripts/run_dashboard.py --host "${HOST}" --port "${PORT}" \
          </dev/null >>"${LOG_FILE}" 2>&1 &
      fi
    fi
    echo $! > "${PID_FILE}"
  )

  local new_pid
  new_pid="$(tr -d '[:space:]' < "${PID_FILE}")"

  local i
  for i in $(seq 1 24); do
    if ! is_pid_running "${new_pid}"; then
      echo "[ERR] 工作台启动后异常退出，最近日志：" >&2
      tail -n 30 "${LOG_FILE}" >&2 || true
      rm -f "${PID_FILE}"
      exit 1
    fi
    if http_alive; then
      local lan_ip
      lan_ip="$(print_lan_ip)"
      echo "[OK] 工作台已在后台启动成功！(退出 SSH 不影响运行)"
      echo "     PID     : ${new_pid} (mode=${launch_mode})"
      echo "     访问地址: http://${lan_ip}:${PORT}  (本机: http://127.0.0.1:${PORT})"
      echo "     日志文件: ${LOG_FILE}"
      echo "     常用命令: $0 status | $0 logs | $0 restart | $0 stop"
      return 0
    fi
    sleep 0.5
  done

  echo "[WARN] 进程已启动 (PID=${new_pid})，但 ${PORT} 端口暂未响应健康检查，请查看日志："
  echo "       $0 logs"
}

cmd_stop() {
  local pid=""
  if ! pid="$(find_running_pid)"; then
    echo "[INFO] 工作台未在运行。"
    rm -f "${PID_FILE}"
    return 0
  fi

  echo "[INFO] 正在优雅停止工作台 (PID=${pid}) ..."

  # Try graceful shutdown of managed EC / PA child daemons first via local HTTP API
  if command -v curl >/dev/null 2>&1; then
    api_curl --max-time 3 -X POST "http://127.0.0.1:${PORT}/api/event/live/stop" >/dev/null 2>&1 || true
    api_curl --max-time 3 -X POST "http://127.0.0.1:${PORT}/api/live/stop" >/dev/null 2>&1 || true
  fi

  # Signal the whole session/process group (stops proot + python + any remaining children cleanly)
  kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "${pid}" 2>/dev/null || true

  local i
  for i in $(seq 1 16); do
    if ! is_pid_running "${pid}"; then
      break
    fi
    sleep 0.5
  done

  if is_pid_running "${pid}"; then
    echo "[WARN] 优雅停止超时，强制结束 (SIGKILL PID=${pid}) ..."
    kill -KILL -- "-${pid}" 2>/dev/null || kill -KILL "${pid}" 2>/dev/null || true
    sleep 0.5
  fi

  # Safety cleanup for any detached child left behind on Termux/proot
  if command -v pkill >/dev/null 2>&1; then
    pkill -TERM -f "scripts/run_dashboard\.py.*--port ${PORT}" 2>/dev/null || true
  fi

  rm -f "${PID_FILE}"
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] STOP dashboard (PID=${pid}) ===" >> "${LOG_FILE}"
  release_wake_lock
  echo "[OK] 工作台已关闭。"
}

cmd_status() {
  local pid=""
  if pid="$(find_running_pid)"; then
    echo "[RUNNING] 工作台运行中 | PID=${pid} | 端口=${PORT}"
    if http_alive; then
      echo "          HTTP 健康检查: OK (http://$(print_lan_ip):${PORT})"
    else
      echo "          HTTP 健康检查: 未响应（可能仍在启动中）"
    fi
    if command -v curl >/dev/null 2>&1; then
      api_curl --max-time 2 "http://127.0.0.1:${PORT}/api/event/live/status" 2>/dev/null | \
        python3 -c 'import sys,json; d=json.load(sys.stdin); print("          事件合约引擎:", "运行中 PID="+str(d.get("pid"))+" ("+str(d.get("mode"))+" "+str(d.get("horizon_mode"))+")" if d.get("running") else "未运行")' 2>/dev/null || true
    fi
    if [[ -f "${LOG_FILE}" ]]; then
      echo "          日志路径: ${LOG_FILE}"
      echo "          --- 最近 5 行日志 ---"
      tail -n 5 "${LOG_FILE}" | sed 's/^/          /'
    fi
  elif http_alive; then
    echo "[RUNNING] 端口 ${PORT} 有工作台响应，但未匹配到 PID 文件（可能是其他会话手动启动）"
  else
    echo "[STOPPED] 工作台未运行 (端口=${PORT})"
    return 1
  fi
}

cmd_logs() {
  if [[ ! -f "${LOG_FILE}" ]]; then
    echo "[INFO] 暂无日志文件: ${LOG_FILE}"
    exit 0
  fi
  echo "[INFO] 正在跟踪工作台日志（按 Ctrl+C 仅退出查看，不会停止后台工作台）..."
  tail -n 60 -f "${LOG_FILE}"
}

ACTION="${1:-start}"
case "${ACTION}" in
  start)   cmd_start ;;
  stop)    cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status)  cmd_status ;;
  logs)    cmd_logs ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs}" >&2
    exit 2
    ;;
esac
