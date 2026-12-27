import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { PreflightBanner } from "@/components/Network";
import { ApiError, apiPost } from "@/lib/api";
import { fmtClock } from "@/lib/format";
import { LiveStatus, useEventSource, useRefreshLiveStatus } from "@/lib/queries";
import { setActiveCli, showToast, useUiStore } from "@/lib/stores";

export type EcLiveMode = "shadow" | "testnet" | "mainnet";
export type EcHorizonMode = "dual_5m_15m" | "5m" | "15m";

interface LogEntry {
  ts?: number;
  level?: string;
  message?: string;
}

interface Props {
  meta: any;
  liveStatus: LiveStatus | undefined;
  onCliChange?: (cli: string) => void;
}

const MAX_LOG_LINES = 250;
const FALLBACK_PRESET_ID = "DUAL_V4_CHR_CTR_W7_20261227_1250";

function logSig(entry: LogEntry): string {
  return `${entry.ts ?? ""}|${entry.level ?? "INFO"}|${entry.message ?? ""}`;
}

export function buildEcLiveCli(mode: EcLiveMode, horizonMode: EcHorizonMode, equity: number): string {
  const parts = [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/run_event_live.py",
    "--horizon",
    horizonMode,
    "--equity",
    String(equity),
  ];
  if (mode === "testnet") parts.push("--live", "--testnet");
  else if (mode === "mainnet") parts.push("--live", "--mainnet");
  return parts.join(" ");
}

export function EventLiveDaemonCard({ meta, liveStatus, onCliChange }: Props) {
  const navigate = useNavigate();
  const refreshLiveStatus = useRefreshLiveStatus();

  const [mode, setMode] = useState<EcLiveMode>("shadow");
  const [horizonMode, setHorizonMode] = useState<EcHorizonMode>("dual_5m_15m");
  const [equityInput, setEquityInput] = useState("1000");
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [startError, setStartError] = useState<Error | ApiError | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);

  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const seenLogSigsRef = useRef<Set<string>>(new Set());

  const isRunning = !!liveStatus?.running;
  const presetId: string = meta?.champion_preset?.preset_id || FALLBACK_PRESET_ID;

  const parsedEquity = useMemo(() => {
    const n = Number(equityInput);
    return Number.isFinite(n) && n > 0 ? n : 1000;
  }, [equityInput]);

  const cliPreview = useMemo(
    () => buildEcLiveCli(mode, horizonMode, parsedEquity),
    [mode, horizonMode, parsedEquity],
  );

  // 未运行时随表单变化即时更新顶栏 CLI 预览（修复旧版 equity 仅监听 change 且切回视图被 --once 覆盖的问题）
  useEffect(() => {
    onCliChange?.(cliPreview);
    if (!isRunning) {
      setActiveCli(cliPreview);
    } else if (liveStatus?.cli_command) {
      setActiveCli(liveStatus.cli_command);
    }
  }, [cliPreview, isRunning, liveStatus?.cli_command, onCliChange]);

  // 预加载 recent_logs（首次进入或刷新页面时恢复已有日志）
  useEffect(() => {
    const recent = liveStatus?.recent_logs;
    if (!recent?.length) return;
    setLogs((prev) => {
      if (prev.length > 0) return prev;
      const next: LogEntry[] = [];
      const seen = new Set<string>();
      for (const item of recent.slice(-MAX_LOG_LINES)) {
        const sig = logSig(item);
        if (!seen.has(sig)) {
          seen.add(sig);
          next.push(item);
        }
      }
      seenLogSigsRef.current = seen;
      return next;
    });
  }, [liveStatus?.recent_logs]);

  // 守护进程运行期间自动订阅实时日志 SSE（修复旧版刷新页面后断流不重连的问题）
  useEventSource(isRunning ? "/api/event/live/logs/stream" : null, {
    log: (entry: LogEntry) => {
      const sig = logSig(entry);
      if (seenLogSigsRef.current.has(sig)) return;
      seenLogSigsRef.current.add(sig);
      setLogs((prev) => {
        const merged = [...prev, entry];
        if (merged.length > MAX_LOG_LINES) {
          const trimmed = merged.slice(-MAX_LOG_LINES);
          seenLogSigsRef.current = new Set(trimmed.map(logSig));
          return trimmed;
        }
        return merged;
      });
    },
  });

  // 日志更新时自动滚动到底部
  useEffect(() => {
    const box = logBoxRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [logs]);

  const horizonDesc = useMemo(() => {
    const risk = meta?.champion_preset?.shared_risk || {};
    const dailyPct = ((risk.daily_loss_limit_pct ?? 0.05) * 100).toFixed(0);
    const ddPct = ((risk.dd_half_size_pct ?? 0.09) * 100).toFixed(0);
    if (horizonMode === "dual_5m_15m") {
      if (meta?.champion_preset?.description) {
        return `冠军双周期 (${presetId})：${meta.champion_preset.description} · 共享日熔断 -${dailyPct}% / 回撤≥${ddPct}%半仓`;
      }
      return `冠军双周期 (YAML ec_v1)：5m(0.8%固定 / P≥0.585 / 17因子 / 并发≤1 / 时序校准) + 15m(2.2%固定 / P≥0.605 / 3模型16因子 / 并发≤2 / 时序校准) · 共享日熔断 -${dailyPct}% / 回撤≥${ddPct}%半仓`;
    }
    if (horizonMode === "5m") {
      return `冠军 5m 单周期 (YAML ec_v1)：f17_btc_log_100 (17因子 / L2=100 / 时序校准) · fixed_pct 0.8% · P≥0.585 · 并发≤${risk.max_concurrent_5m ?? 1} · 日熔断 -${dailyPct}%`;
    }
    return `冠军 15m 单周期 (YAML ec_v1)：f16_ens_65_25_10 (16因子 / 0.65+0.25+0.10集成 / 时序校准) · fixed_pct 2.2% · P≥0.605 · 并发≤${risk.max_concurrent_15m ?? 2} · 日熔断 -${dailyPct}%`;
  }, [horizonMode, meta?.champion_preset, presetId]);

  const metaLineText = useMemo(() => {
    if (isRunning && liveStatus) {
      const modeTxt =
        liveStatus.mode === "mainnet"
          ? "GATE-MAINNET"
          : liveStatus.mode === "testnet"
            ? "GATE-TESTNET"
            : "SHADOW";
      const hTxt =
        liveStatus.horizon_mode ||
        (liveStatus.window_minutes ? `${liveStatus.window_minutes}m` : "dual_5m_15m");
      return `模式: ${modeTxt} · 周期: ${hTxt} · 权益: ${liveStatus.equity ?? parsedEquity}U · 写入连续实录库`;
    }
    return `事件合约实时引擎未启动（默认加载 YAML 冠军参数 ${presetId}）`;
  }, [isRunning, liveStatus, parsedEquity, presetId]);

  async function handleStart() {
    const confirmMsg =
      mode === "mainnet"
        ? `⚠️ 警告：即将启动【Gate Mainnet 真实资金实盘】事件合约引擎！\n\n模式: GATE-MAINNET（真实资金下单）\n周期: ${horizonMode}\n参考权益: ${parsedEquity} USDT\n\n确认已核对 Gate 主网账户余额、API 权限与风控限额并继续启动吗？`
        : mode === "testnet"
          ? `确认启动【Gate Testnet 联调】事件合约引擎？\n周期: ${horizonMode} · 参考权益: ${parsedEquity} USDT`
          : `确认启动【Shadow 模拟盘】事件合约引擎？\n周期: ${horizonMode} · 参考权益: ${parsedEquity} USDT`;

    if (!window.confirm(confirmMsg)) return;

    setStarting(true);
    setStartError(null);
    setLogs([]);
    seenLogSigsRef.current = new Set();

    try {
      const st = await apiPost<LiveStatus>("/api/event/live/start", {
        mode,
        live: mode !== "shadow",
        horizon_mode: horizonMode,
        equity: parsedEquity,
      });
      await refreshLiveStatus("ec");
      if (st?.cli_command) setActiveCli(st.cli_command);
      showToast("事件合约实时引擎已启动", "success");
    } catch (err: any) {
      setStartError(err);
      showToast(
        `启动已阻止: ${err?.status === 503 ? "网络与行情体检未通过" : err?.message || "未知错误"}`,
        "error",
      );
    } finally {
      setStarting(false);
    }
  }

  async function handleStop() {
    const pidText = liveStatus?.pid ? ` (PID ${liveStatus.pid})` : "";
    const modeTxt =
      liveStatus?.mode === "mainnet"
        ? "GATE-MAINNET"
        : liveStatus?.mode === "testnet"
          ? "GATE-TESTNET"
          : "SHADOW";
    if (!window.confirm(`确认停止当前运行中的事件合约实时引擎 [${modeTxt}]${pidText}？`)) {
      return;
    }

    setStopping(true);
    try {
      await apiPost("/api/event/live/stop", {});
      await refreshLiveStatus("ec");
      showToast("事件合约实时引擎已停止", "info");
    } catch (err: any) {
      showToast(`停止失败: ${err?.message || "未知错误"}`, "error");
    } finally {
      setStopping(false);
    }
  }

  function handleJumpToReview() {
    const envMode = mode === "mainnet" ? "MAINNET" : "DEMO";
    useUiStore.getState().requestReviewJump({ runId: "", envMode });
    navigate("/ec/review");
  }

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">
          <span>📡 事件合约实时引擎控制台 (ec_v1)</span>
          <span className={`badge ${isRunning ? "APPROVED" : "ARCHIVED"}`}>
            {isRunning ? `RUNNING (PID ${liveStatus?.pid ?? "-"})` : "STOPPED"}
          </span>
        </div>
        <button type="button" className="btn btn-sm" onClick={handleJumpToReview}>
          📊 查看连续实录
        </button>
      </div>
      <div className="card-body">
        <div className="form-row-2" style={{ marginBottom: 8 }}>
          <select
            aria-label="运行模式"
            value={mode}
            onChange={(e) => setMode(e.target.value as EcLiveMode)}
          >
            <option value="shadow">
              🏆 Shadow 模拟盘 (零资金 + 到期自动结算 → event_demo.db)
            </option>
            <option value="testnet">
              Gate Testnet 联调 (注: Gate 测试网暂无事件合约路由)
            </option>
            <option value="mainnet">
              Gate Mainnet 实盘 (api.gateio.ws → event_mainnet.db)
            </option>
          </select>

          <select
            aria-label="事件周期"
            value={horizonMode}
            onChange={(e) => setHorizonMode(e.target.value as EcHorizonMode)}
          >
            <option value="dual_5m_15m">🏆 5m+15m 双周期 (冠军 {presetId})</option>
            <option value="5m">仅 5m 事件合约 (冠军 f17_btc_log_100)</option>
            <option value="15m">仅 15m 事件合约 (冠军 f16_ens_65_25_10)</option>
          </select>
        </div>

        <div className="risk-preview-card" style={{ marginBottom: 8 }}>
          <div className="risk-preview-desc">{horizonDesc}</div>
          <div className="mono muted ecops-cli-line">{cliPreview}</div>
        </div>

        <div className="form-row-2" style={{ marginBottom: 8 }}>
          <input
            type="number"
            min={100}
            step={100}
            value={equityInput}
            onChange={(e) => setEquityInput(e.target.value)}
            placeholder="参考权益 (USDT)"
            aria-label="参考权益 (USDT)"
          />
          <div className="ecops-live-actions">
            <button
              type="button"
              className="btn btn-success"
              disabled={isRunning || starting}
              onClick={() => void handleStart()}
            >
              {starting ? "⏳ 启动中..." : "▶ 启动事件引擎"}
            </button>
            <button
              type="button"
              className="btn btn-danger"
              disabled={!isRunning || stopping}
              onClick={() => void handleStop()}
            >
              {stopping ? "⏳ 停止中..." : "■ 停止引擎"}
            </button>
          </div>
        </div>

        <PreflightBanner error={startError} />

        <div className="muted mono" style={{ fontSize: 11, marginBottom: 6 }}>
          {metaLineText}
        </div>

        <div className="live-log-box" ref={logBoxRef}>
          {logs.map((entry, idx) => (
            <div key={idx} className="log-line">
              <span className="log-ts">[{fmtClock(entry.ts)}]</span>
              <span className={`log-${entry.level || "INFO"}`}>{entry.message ?? ""}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
