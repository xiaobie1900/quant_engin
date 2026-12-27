import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { openNetworkModal, PreflightBanner } from "@/components/Network";
import { apiPost, ApiError } from "@/lib/api";
import { fmtClock } from "@/lib/format";
import { LiveStatus, useEventSource, useRefreshLiveStatus } from "@/lib/queries";
import { setActiveCli, showToast, useUiStore } from "@/lib/stores";

const MAX_LOG_LINES = 250;

export interface LiveLogEntry {
  ts?: number;
  level?: string;
  message?: string;
}

interface Props {
  meta: any;
  liveStatus: LiveStatus | undefined;
  /** 将最新等效 CLI 同步给父视图（用于 onActivated 恢复顶栏复制 CLI） */
  onCliChange: (cli: string) => void;
}

function fmtCap(v: unknown): string {
  return Number(v) <= 0 ? "不限" : `${v}单`;
}

/** Card 3: 模拟盘实时引擎控制台 + SSE 日志流 */
export function LiveDaemonCard({ meta, liveStatus, onCliChange }: Props) {
  const navigate = useNavigate();
  const refreshLiveStatus = useRefreshLiveStatus();

  const singleTfList: string[] = useMemo(
    () => meta?.single_tf_strategies || ["pa_v2.1"],
    [meta?.single_tf_strategies],
  );
  const strategies: string[] = useMemo(
    () => meta?.strategies || ["pa_v1_mvp", "pa_v2", "pa_v2.1"],
    [meta?.strategies],
  );
  const execTimeframes: string[] = useMemo(
    () => meta?.exec_timeframes || ["5m", "15m", "30m", "1h", "4h", "1d"],
    [meta?.exec_timeframes],
  );
  const ctxTimeframes: string[] = useMemo(
    () => meta?.ctx_timeframes || ["1h", "4h", "1d"],
    [meta?.ctx_timeframes],
  );
  const defaultStrategy: string = meta?.default_strategy || "pa_v2.1";
  const recommendedWarmup: number = meta?.pa_champion?.recommended_warmup_bars ?? 33120;
  const championLabel: string = meta?.pa_champion?.label || "V3 分层多周期均线栈对齐冠军 (20261227_V3)";

  const [mode, setMode] = useState<"dry" | "demo">("dry");
  const [warmupInput, setWarmupInput] = useState<string>(String(recommendedWarmup));
  const [strategy, setStrategy] = useState<string>(defaultStrategy);
  const [execTf, setExecTf] = useState<string>("");
  const [ctxTf, setCtxTf] = useState<string>("1h");
  const [riskLevel, setRiskLevel] = useState<string>("");
  const [strategyLevel, setStrategyLevel] = useState<string>("");

  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [startError, setStartError] = useState<Error | ApiError | null>(null);

  const [logs, setLogs] = useState<LiveLogEntry[]>([]);
  const [streamNonce, setStreamNonce] = useState(0);
  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const metaInitializedRef = useRef(false);

  // 首次拿到 /api/workbench/meta 时同步默认策略与推荐预热 K 线根数，避免硬编码漂移
  useEffect(() => {
    if (!meta || metaInitializedRef.current) return;
    metaInitializedRef.current = true;
    const defStrat = meta.default_strategy || "pa_v2.1";
    const isSingleInit = (meta.single_tf_strategies || ["pa_v2.1"]).includes(defStrat);
    setStrategy(defStrat);
    setWarmupInput(String(meta.pa_champion?.recommended_warmup_bars ?? 33120));
    if (!isSingleInit) {
      const sMeta = meta.pa_strategy_meta?.[defStrat];
      setExecTf(sMeta?.default_exec_tf || (defStrat === "pa_v1_mvp" ? "5m" : "15m"));
    }
  }, [meta]);

  const isSingle = singleTfList.includes(strategy);
  const isPaV21 = strategy === "pa_v2.1";
  const isRunning = Boolean(liveStatus?.running);

  // 解析预热根数（支持 0 表示自动计算，修复旧版 Number("0") || 300 误改写为 300 的问题）
  const parsedWarmup = useMemo(() => {
    const trimmed = warmupInput.trim();
    if (trimmed === "") return recommendedWarmup;
    const n = Number(trimmed);
    return Number.isFinite(n) ? Math.max(0, Math.min(50000, Math.trunc(n))) : recommendedWarmup;
  }, [warmupInput, recommendedWarmup]);

  const cliPreview = useMemo(() => {
    const parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_live_demo.py", "--strategy", strategy];
    if (execTf) parts.push("--exec-tf", execTf);
    if (!isSingle && ctxTf) parts.push("--ctx-tf", ctxTf);
    if (riskLevel) parts.push("--risk-level", riskLevel);
    if (isPaV21 && strategyLevel) parts.push("--strategy-level", strategyLevel);
    parts.push("--warmup-bars", String(parsedWarmup));
    if (mode === "dry") parts.push("--dry-run");
    return parts.join(" ");
  }, [strategy, execTf, isSingle, ctxTf, riskLevel, isPaV21, strategyLevel, parsedWarmup, mode]);

  useEffect(() => {
    const effectiveCli = isRunning && liveStatus?.cli_command ? liveStatus.cli_command : cliPreview;
    onCliChange(effectiveCli);
    if (!isRunning) {
      setActiveCli(cliPreview);
    }
  }, [cliPreview, isRunning, liveStatus?.cli_command, onCliChange]);

  // 预加载 /api/live/status 返回的 recent_logs（仅当本地日志缓冲为空时）
  useEffect(() => {
    if (liveStatus?.recent_logs?.length) {
      setLogs((prev) => (prev.length === 0 ? liveStatus.recent_logs!.slice(-MAX_LOG_LINES) : prev));
    }
  }, [liveStatus?.recent_logs]);

  // 自动滚动至最新日志底部
  useEffect(() => {
    const el = logBoxRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [logs]);

  const appendLog = useCallback((entry: LiveLogEntry) => {
    setLogs((prev) => {
      // 去重：SSE 重连/初次连接时会回放最近 100 条历史，与 recent_logs 衔接时避免重复行
      const tail = prev.slice(-120);
      const dup = tail.some(
        (x) => x.ts === entry.ts && x.level === entry.level && x.message === entry.message,
      );
      if (dup) return prev;
      const next = [...prev, entry];
      return next.length > MAX_LOG_LINES ? next.slice(-MAX_LOG_LINES) : next;
    });
  }, []);

  // 运行中自动订阅 /api/live/logs/stream（修复旧版刷新页面后未连接 SSE 的问题）
  const sseUrl = isRunning ? `/api/live/logs/stream?s=${streamNonce}` : null;
  useEventSource(sseUrl, {
    log: (entry: LiveLogEntry) => {
      appendLog(entry);
      if (entry?.message && entry.message.includes("run_id=")) {
        void refreshLiveStatus("pa");
      }
    },
  });

  const handleStrategyChange = (nextStrat: string) => {
    setStrategy(nextStrat);
    const nextIsSingle = singleTfList.includes(nextStrat);
    const sMeta = meta?.pa_strategy_meta?.[nextStrat];
    setExecTf(nextIsSingle ? "" : sMeta?.default_exec_tf || (nextStrat === "pa_v1_mvp" ? "5m" : "15m"));
  };

  const handleLoadChampion = () => {
    setStrategy("pa_v2.1");
    setExecTf("");
    setRiskLevel("");
    setStrategyLevel("");
    setWarmupInput(String(meta?.pa_champion?.recommended_warmup_bars ?? 33120));
    showToast(
      `已一键恢复 PA_V2.1 ${championLabel} 启动参数（分层多周期 + 跨周期凯利 + V3冠军快照）`,
      "success",
    );
  };

  const handleStart = async () => {
    const modeDesc = mode === "dry" ? "Dry-Run（仅监听主网行情不发单）" : "DEMO 模拟盘正式发单";
    const tfDesc = execTf || (isSingle ? "配置默认(分品种多周期)" : `${strategy === "pa_v1_mvp" ? "5m" : "15m"}+${ctxTf}`);
    const confirmed = window.confirm(
      `确认启动 PA 模拟盘实时引擎守护进程？\n\n运行模式: ${modeDesc}\n策略: ${strategy} (${tfDesc})\n预热 5m K 线: ${parsedWarmup} 根`,
    );
    if (!confirmed) return;

    const payload = {
      dry_run: mode === "dry",
      warmup_bars: parsedWarmup,
      strategy,
      exec_tf: execTf || (isSingle ? null : strategy === "pa_v1_mvp" ? "5m" : "15m"),
      ctx_tf: isSingle ? null : ctxTf || "1h",
      risk_level: riskLevel || null,
      strategy_level: isPaV21 ? strategyLevel || null : null,
    };

    setStarting(true);
    setStartError(null);
    try {
      setLogs([]);
      const st = await apiPost<LiveStatus>("/api/live/start", payload);
      if (st?.cli_command) setActiveCli(st.cli_command);
      setStreamNonce((n) => n + 1);
      await refreshLiveStatus("pa");
      showToast("模拟盘实时引擎已启动", "success");
    } catch (err: any) {
      setStartError(err);
      showToast(
        `启动已阻止: ${err?.status === 503 ? "网络与行情体检未通过" : err.message}`,
        "error",
      );
    } finally {
      setStarting(false);
    }
  };

  const handleStop = async () => {
    const confirmed = window.confirm(
      `确认停止模拟盘实时引擎守护进程${liveStatus?.pid ? ` (PID ${liveStatus.pid})` : ""} 吗？`,
    );
    if (!confirmed) return;

    setStopping(true);
    try {
      await apiPost<LiveStatus>("/api/live/stop", {});
      await refreshLiveStatus("pa");
      showToast("模拟盘实时引擎已停止", "info");
    } catch (err: any) {
      showToast(`停止失败: ${err.message}`, "error");
    } finally {
      setStopping(false);
    }
  };

  const handleJumpToChart = () => {
    if (!liveStatus?.run_id) return;
    useUiStore.getState().requestChartJump({ runId: liveStatus.run_id, symbol: null });
    navigate("/pa/chart");
  };

  // 策略提示卡内容（与旧版 syncLiveCtxVisibility 100% 对齐）
  const strategyHint = useMemo(() => {
    const sMeta = meta?.pa_strategy_meta?.[strategy];
    const effRisk = riskLevel
      ? meta?.risk_presets?.[riskLevel]?.params
      : meta?.strategy_risks?.[strategy] || meta?.risk;

    let paramSummary = "";
    let tfSummary = "";
    let riskSummary = "";

    if (isPaV21) {
      const tfMap: Record<string, string[]> = meta?.pa_champion?.exec_tfs_by_symbol || {};
      tfSummary = execTf
        ? `全部标的覆盖 [${execTf}]`
        : Object.entries(tfMap)
            .map(([sym, tfs]) => `${sym}:[${tfs.join(",")}]`)
            .join(" / ");
      const cp = meta?.pa_champion?.params || {};
      paramSummary = strategyLevel
        ? `底层档位: ${strategyLevel}`
        : `🏆 V3冠军: ${cp.entry_order_mode || "limit_pullback"}(${cp.limit_entry_retrace || "0.18"}) · 4h EMA${cp.slow_ema_period ?? 100}+1h EMA200 · ${cp.swing_target_r || "3.20"}R · 棘轮${cp.profit_lock_trigger_r || "1.40"}→+${cp.profit_lock_sl_r || "0.75"}R`;
      if (effRisk) {
        riskSummary =
          effRisk.sizing_mode && effRisk.sizing_mode !== "fixed"
            ? `分数凯利 f=${effRisk.kelly_fraction} · 并发 ${fmtCap(effRisk.max_positions_per_symbol)}/${fmtCap(effRisk.max_positions_per_tf)} · 组合 ${(Number(effRisk.max_portfolio_risk_pct) * 100).toFixed(1)}%`
            : `固定 ${(Number(effRisk.risk_per_trade_pct) * 100).toFixed(2)}% · 并发 ${fmtCap(effRisk.max_positions_per_symbol)}/${fmtCap(effRisk.max_positions_per_tf)}`;
      }
    }

    return {
      summary: sMeta?.summary || strategy,
      paramSummary,
      tfSummary,
      riskSummary,
    };
  }, [meta, strategy, riskLevel, isPaV21, execTf, strategyLevel]);

  const metaLineText = useMemo(() => {
    if (!isRunning || !liveStatus) return "实时引擎未启动";
    const execLabel = liveStatus.exec_tf || "分品种多周期(YAML)";
    const tfLabel = liveStatus.ctx_tf ? `${execLabel}+${liveStatus.ctx_tf}` : `${execLabel}`;
    const riskLabel = liveStatus.risk_level || "冠军默认";
    const stratLvlPart =
      liveStatus.strategy === "pa_v2.1"
        ? ` · 参数: ${liveStatus.strategy_level || "V3冠军快照"}`
        : "";
    return `模式: ${liveStatus.dry_run ? "DRY-RUN" : "DEMO"} · 策略: ${liveStatus.strategy} (${tfLabel}) · 风控: ${riskLabel}${stratLvlPart} · run_id: ${liveStatus.run_id || "初始化中..."}`;
  }, [isRunning, liveStatus]);

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">
          <span>📡 模拟盘实时引擎控制台</span>
          <span className={`badge ${isRunning ? "APPROVED" : "ARCHIVED"}`}>
            {isRunning ? `RUNNING (PID ${liveStatus?.pid})` : "STOPPED"}
          </span>
        </div>
        <div className="ops-header-actions">
          <button
            type="button"
            className="btn btn-sm"
            title={`一键恢复 PA_V2.1 ${championLabel} 启动参数`}
            onClick={handleLoadChampion}
          >
            🏆 冠军预设
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={!liveStatus?.run_id}
            onClick={handleJumpToChart}
          >
            📈 查看实时 K 线
          </button>
        </div>
      </div>

      <div className="card-body">
        <div className="form-row-2" style={{ marginBottom: 8 }}>
          <select
            aria-label="运行模式"
            value={mode}
            onChange={(e) => setMode(e.target.value as "dry" | "demo")}
          >
            <option value="dry">Dry-Run (仅监听主网行情不发单)</option>
            <option value="demo">正式连接模拟盘发单 (DEMO)</option>
          </select>
          <input
            type="number"
            aria-label="预热 5m K 线根数"
            value={warmupInput}
            min={0}
            max={50000}
            title={`预热 5m K 线根数（0 = 按周期×慢均线自动计算，当前 1d EMA100 建议 ${recommendedWarmup}）`}
            placeholder="预热 5m K 线根数 (0=自动)"
            onChange={(e) => setWarmupInput(e.target.value)}
          />
        </div>

        <div className={`ops-tf-grid ${isSingle ? "single-tf" : ""}`}>
          <select
            aria-label="策略选择"
            value={strategy}
            onChange={(e) => handleStrategyChange(e.target.value)}
          >
            {strategies.map((s) => (
              <option key={s} value={s}>
                {meta?.pa_strategy_meta?.[s]?.label || s}
              </option>
            ))}
          </select>

          <select
            aria-label="执行周期"
            value={execTf}
            onChange={(e) => setExecTf(e.target.value)}
          >
            <option value="">🏆 执行: 配置默认 (分品种多周期)</option>
            <option value="1h,4h">多周期并发: 1h,4h</option>
            <option value="4h,1d">多周期并发: 4h,1d</option>
            <option value="5m,15m">多周期并发: 5m,15m</option>
            <option value="15m,1h">多周期并发: 15m,1h</option>
            {execTimeframes.map((t) => (
              <option key={t} value={t}>
                单周期: {t}
              </option>
            ))}
          </select>

          {!isSingle && (
            <select
              aria-label="背景周期"
              value={ctxTf}
              onChange={(e) => setCtxTf(e.target.value)}
            >
              {ctxTimeframes.map((t) => (
                <option key={t} value={t}>
                  背景: {t}
                </option>
              ))}
            </select>
          )}
        </div>

        <div className="risk-preview-card" style={{ marginBottom: 8 }}>
          <div className="risk-preview-desc">{strategyHint.summary}</div>
          {isPaV21 && (
            <>
              <div className="mono" style={{ fontSize: 11, marginTop: 4, color: "var(--text-primary)" }}>
                {strategyHint.paramSummary}
              </div>
              <div className="mono muted" style={{ fontSize: "10.5px", marginTop: 2 }}>
                周期: {strategyHint.tfSummary} · 风控: {strategyHint.riskSummary}
              </div>
            </>
          )}
          <div className="mono muted" style={{ fontSize: "10.5px", marginTop: 4, wordBreak: "break-all" }}>
            {cliPreview}
          </div>
        </div>

        <div className={`ops-level-grid ${isPaV21 ? "" : "single-col"}`}>
          <select
            aria-label="组合风控等级"
            title="组合风控等级"
            value={riskLevel}
            onChange={(e) => setRiskLevel(e.target.value)}
          >
            <option value="">🏆 风控: YAML 冠军策略默认 (跨周期凯利+多单并发)</option>
            <option value="conservative">风控: 保守 (0.5% / 3x / 多单不限)</option>
            <option value="moderate">风控: 稳健 (1.0% / 5x / 多单不限)</option>
            <option value="aggressive">风控: 激进 (2.0% / 8x / 多单不限)</option>
          </select>

          {isPaV21 && (
            <select
              aria-label="PA_V2.1 底层策略参数档位"
              title="PA_V2.1 底层策略参数档位"
              value={strategyLevel}
              onChange={(e) => setStrategyLevel(e.target.value)}
            >
              <option value="">🏆 底层参数: {championLabel}</option>
              <option value="conservative">底层参数: 保守 (严选信号)</option>
              <option value="moderate">底层参数: 稳健 (均衡)</option>
              <option value="aggressive">底层参数: 激进 (高频)</option>
            </select>
          )}
        </div>

        <div className="ops-live-actions">
          <button
            type="button"
            className="btn btn-success"
            disabled={isRunning || starting}
            onClick={() => void handleStart()}
          >
            {starting ? "⏳ 启动中..." : "▶ 启动实时引擎"}
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={!isRunning || stopping}
            onClick={() => void handleStop()}
          >
            {stopping ? "⏳ 停止中..." : "■ 停止引擎"}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => openNetworkModal(true)}
          >
            🌐 网络体检
          </button>
          <span className="muted mono ops-live-meta">{metaLineText}</span>
        </div>

        <PreflightBanner error={startError} />

        <div className="live-log-box" ref={logBoxRef}>
          {logs.map((entry, idx) => (
            <div key={`${entry.ts ?? 0}-${idx}`} className="log-line">
              <span className="log-ts">[{fmtClock(entry.ts)}]</span>
              <span className={`log-${entry.level || "INFO"}`}>{entry.message}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
