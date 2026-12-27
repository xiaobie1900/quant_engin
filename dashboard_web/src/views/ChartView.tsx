import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Segmented } from "@/components/Segmented";
import { useOnActivated, useViewActive } from "@/components/viewActive";
import { apiGet, qs } from "@/lib/api";
import { setActiveCli, showToast, useUiStore } from "@/lib/stores";
import { AuditTables } from "./chart/AuditTables";
import { DecisionInspector } from "./chart/DecisionInspector";
import { KpiStrip } from "./chart/KpiStrip";
import { PaKlineChart } from "./chart/PaKlineChart";
import {
  findClosestSnapshot,
  getSortedRuns,
  isContinuousEnv,
  type AuditTab,
  type EnvFilter,
  type ExperimentItem,
  type ExtraPriceLine,
  type FocusRange,
  type InspectorSelection,
  type OrderItem,
  type RunDetail,
  type RunItem,
  type RunSortMode,
  type SignalItem,
  type SnapshotItem,
  type TimeframeOption,
  type TradeItem,
} from "./chart/types";
import "./chart/chart.css";

const DEFAULT_CLI = ".\\.venv\\Scripts\\python.exe scripts/run_dashboard.py";

const ENV_OPTIONS: Array<{ value: EnvFilter; label: string }> = [
  { value: "", label: "全部" },
  { value: "BACKTEST", label: "回测" },
  { value: "DEMO", label: "模拟盘" },
  { value: "MAINNET", label: "实盘" },
];

const TF_OPTIONS: Array<{ value: TimeframeOption; label: string }> = [
  { value: "5m", label: "5m" },
  { value: "15m", label: "15m" },
  { value: "1h", label: "1H" },
  { value: "4h", label: "4H" },
];

/**
 * View 1: PA 图表复盘 (Chart & Audit)
 * - 完整迁移自旧版 static/js/view_chart.js 与 index.html #view-chart
 * - 支持全屏、桌面双向可拖拽分栏、6 卡片 KPI、1H/单周期关键区与决策检查器、4 Tab 审计表
 * - 手机端(≤768px)自动切换为纵向堆叠布局与卡片化表格
 */
export default function ChartView() {
  const isActive = useViewActive();
  const chartJump = useUiStore((s) => s.chartJump);

  const [env, setEnv] = useState<EnvFilter>("");
  const [runs, setRuns] = useState<RunItem[]>([]);
  const [runSort, setRunSort] = useState<RunSortMode>("created_at");
  const [runId, setRunId] = useState<string>("");
  const [symbol, setSymbol] = useState<string>("");
  const [tf, setTf] = useState<TimeframeOption>("5m");

  const [showZones, setShowZones] = useState(false);
  const [showPlanLines, setShowPlanLines] = useState(true);
  const [showRejects, setShowRejects] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [experiments, setExperiments] = useState<ExperimentItem[]>([]);
  const [tab, setTab] = useState<AuditTab>("trades");
  const [searchQuery, setSearchQuery] = useState("");

  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [selection, setSelection] = useState<InspectorSelection | null>(null);
  const [activeSnapshot, setActiveSnapshot] = useState<SnapshotItem | null>(null);
  const [extraLines, setExtraLines] = useState<ExtraPriceLine[]>([]);
  const [focusRange, setFocusRange] = useState<FocusRange | null>(null);

  const [inspectorWidth, setInspectorWidth] = useState<number | undefined>(undefined);
  const [bottomHeight, setBottomHeight] = useState<number | undefined>(undefined);
  const [draggingX, setDraggingX] = useState(false);
  const [draggingY, setDraggingY] = useState(false);

  const workspaceRef = useRef<HTMLDivElement | null>(null);
  const reqSeqRef = useRef(0);
  const focusSeqRef = useRef(0);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  // 用 ref 持有当前筛选条件，避免异步刷新闭包读取过期值
  const stateRef = useRef({ env, runId, symbol, tf, runSort });
  stateRef.current = { env, runId, symbol, tf, runSort };

  const sortedRuns = useMemo(() => getSortedRuns(runs, runSort), [runs, runSort]);
  const continuous = isContinuousEnv(env);

  const loadExperiments = useCallback(async () => {
    try {
      const list = await apiGet<ExperimentItem[]>("/api/experiments");
      setExperiments(Array.isArray(list) ? list : []);
    } catch {
      // 演进实验表为辅助数据，失败不阻断主图表加载
    }
  }, []);

  const loadDetailInternal = useCallback(
    async (opts: {
      envMode: EnvFilter;
      targetRunId: string | null;
      targetSymbol: string | null;
      targetTf: TimeframeOption;
      seq: number;
    }) => {
      const { envMode, targetRunId, targetSymbol, targetTf, seq } = opts;
      const isCont = isContinuousEnv(envMode);
      if (!isCont && !targetRunId) return;

      const query = qs({ timeframe: targetTf, symbol: targetSymbol || undefined });
      const endpoint = isCont
        ? `/api/env/${encodeURIComponent(envMode)}/detail${query}`
        : `/api/runs/${encodeURIComponent(targetRunId!)}/detail${query}`;

      try {
        const data = await apiGet<RunDetail>(endpoint);
        if (seq !== reqSeqRef.current) return;

        setDetail(data);
        setSymbol(data.symbol || "");
        setSelectedKey(null);
        setSelection(null);
        setExtraLines([]);
        setFocusRange(null);
        setActiveSnapshot(data.snapshots.length ? data.snapshots[data.snapshots.length - 1] : null);
      } catch (err: any) {
        if (seq !== reqSeqRef.current) return;
        showToast(`加载复盘详情失败: ${err?.message || "未知错误"}`, "error");
      }
    },
    [],
  );

  const refreshChartView = useCallback(
    async (opts?: {
      envOverride?: EnvFilter;
      preferredRunId?: string | null;
      preferredSymbol?: string | null;
    }) => {
      const seq = ++reqSeqRef.current;
      void loadExperiments();

      let nextEnv: EnvFilter = opts?.envOverride !== undefined ? opts.envOverride : stateRef.current.env;
      const preferredRunId = opts?.preferredRunId ?? null;
      const preferredSymbol = opts?.preferredSymbol ?? null;

      if (preferredRunId && preferredRunId.startsWith("demo_") && nextEnv !== "DEMO") {
        nextEnv = "DEMO";
      } else if (preferredRunId && preferredRunId.startsWith("mainnet_") && nextEnv !== "MAINNET") {
        nextEnv = "MAINNET";
      }

      setEnv(nextEnv);
      stateRef.current.env = nextEnv;

      if (isContinuousEnv(nextEnv)) {
        const contRunId = `${nextEnv.toLowerCase()}_continuous`;
        setRunId(contRunId);
        stateRef.current.runId = contRunId;
        await loadDetailInternal({
          envMode: nextEnv,
          targetRunId: null,
          targetSymbol: preferredSymbol || stateRef.current.symbol || null,
          targetTf: stateRef.current.tf,
          seq,
        });
        return;
      }

      try {
        const query = qs({ env_mode: nextEnv || undefined });
        const fetchedRuns = await apiGet<RunItem[]>(`/api/runs${query}`);
        if (seq !== reqSeqRef.current) return;

        const list = Array.isArray(fetchedRuns) ? fetchedRuns : [];
        setRuns(list);

        const ordered = getSortedRuns(list, stateRef.current.runSort);
        if (ordered.length === 0) {
          setRunId("");
          setSymbol("");
          setDetail(null);
          setSelectedKey(null);
          setSelection(null);
          setActiveSnapshot(null);
          setExtraLines([]);
          setFocusRange(null);
          return;
        }

        let nextRunId = stateRef.current.runId;
        if (preferredRunId && ordered.some((r) => r.run_id === preferredRunId)) {
          nextRunId = preferredRunId;
        } else if (!nextRunId || !ordered.some((r) => r.run_id === nextRunId)) {
          nextRunId = ordered[0].run_id;
        }

        setRunId(nextRunId);
        stateRef.current.runId = nextRunId;

        await loadDetailInternal({
          envMode: nextEnv,
          targetRunId: nextRunId,
          targetSymbol: preferredSymbol,
          targetTf: stateRef.current.tf,
          seq,
        });
      } catch (err: any) {
        if (seq !== reqSeqRef.current) return;
        showToast(`加载运行记录列表失败: ${err?.message || "未知错误"}`, "error");
      }
    },
    [loadDetailInternal, loadExperiments],
  );

  // 视图激活时同步 CLI 并在无跨视图跳转时刷新数据
  useOnActivated(() => {
    setActiveCli(DEFAULT_CLI);
    if (!useUiStore.getState().chartJump) {
      void refreshChartView();
    }
  });

  // 消费跨视图跳转请求(回测/演进/运维点击「图表复盘」)
  useEffect(() => {
    if (!isActive || !chartJump) return;
    const { runId: jumpRunId, symbol: jumpSymbol } = chartJump;
    useUiStore.getState().requestChartJump(null);
    setActiveCli(DEFAULT_CLI);
    void refreshChartView({
      envOverride: "",
      preferredRunId: jumpRunId,
      preferredSymbol: jumpSymbol ?? null,
    });
  }, [isActive, chartJump, refreshChartView]);

  // 全屏模式支持 Escape 退出
  useEffect(() => {
    if (!isFullscreen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setIsFullscreen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isFullscreen]);

  // 卸载时清理未结束的拖拽监听
  useEffect(() => {
    return () => {
      dragCleanupRef.current?.();
    };
  }, []);

  const handleEnvChange = (nextEnv: EnvFilter) => {
    setRunId("");
    stateRef.current.runId = "";
    void refreshChartView({ envOverride: nextEnv });
  };

  const handleRunChange = (nextRunId: string) => {
    setRunId(nextRunId);
    stateRef.current.runId = nextRunId;
    const seq = ++reqSeqRef.current;
    void loadDetailInternal({
      envMode: env,
      targetRunId: nextRunId,
      targetSymbol: null,
      targetTf: tf,
      seq,
    });
  };

  const handleSymbolChange = (nextSymbol: string) => {
    setSymbol(nextSymbol);
    stateRef.current.symbol = nextSymbol;
    const seq = ++reqSeqRef.current;
    void loadDetailInternal({
      envMode: env,
      targetRunId: runId || null,
      targetSymbol: nextSymbol,
      targetTf: tf,
      seq,
    });
  };

  const handleTfChange = (nextTf: TimeframeOption) => {
    setTf(nextTf);
    stateRef.current.tf = nextTf;
    const seq = ++reqSeqRef.current;
    void loadDetailInternal({
      envMode: env,
      targetRunId: runId || null,
      targetSymbol: symbol || null,
      targetTf: nextTf,
      seq,
    });
  };

  const handleSelectTrade = useCallback(
    (t: TradeItem, rowKey: string) => {
      if (!detail) return;
      const snap = findClosestSnapshot(detail.snapshots, t.open_ts);
      const sig = detail.signals.find((s) => s.ts_event === t.open_ts && s.scenario_tag === t.open_scenario);
      const lines: ExtraPriceLine[] =
        sig && sig.plan
          ? [
              { price: sig.plan.entry_spec?.entry_price, colorKey: "accent", title: "Entry" },
              { price: sig.plan.initial_stop_loss, colorKey: "bear", title: "Init SL" },
              { price: sig.plan.exit_policy?.take_profit_price, colorKey: "bull", title: "TP" },
            ]
          : [];
      setSelectedKey(rowKey);
      setSelection({ type: "trade", trade: t, snapshot: snap });
      setActiveSnapshot(snap);
      setExtraLines(lines);
      setFocusRange({ startMs: t.open_ts, endMs: t.close_ts, seq: ++focusSeqRef.current });
    },
    [detail],
  );

  const handleSelectSignal = useCallback(
    (s: SignalItem, rowKey: string) => {
      if (!detail) return;
      const snap = findClosestSnapshot(detail.snapshots, s.ts_event);
      const lines: ExtraPriceLine[] = s.plan
        ? [
            { price: s.plan.entry_spec?.entry_price, colorKey: "accent", title: "计划入场" },
            { price: s.plan.initial_stop_loss, colorKey: "bear", title: "计划止损" },
          ]
        : [];
      setSelectedKey(rowKey);
      setSelection({ type: "signal", signal: s, snapshot: snap });
      setActiveSnapshot(snap);
      setExtraLines(lines);
      setFocusRange({ startMs: s.ts_event, endMs: s.ts_event, seq: ++focusSeqRef.current });
    },
    [detail],
  );

  const handleSelectOrder = useCallback(
    (o: OrderItem, rowKey: string) => {
      if (!detail) return;
      const snap = findClosestSnapshot(detail.snapshots, o.ts_event);
      setSelectedKey(rowKey);
      setSelection({ type: "order", order: o, snapshot: snap });
      setActiveSnapshot(snap);
      setExtraLines([{ price: o.price || o.stop_price, colorKey: "warn", title: o.purpose }]);
      setFocusRange({ startMs: o.ts_event, endMs: o.ts_event, seq: ++focusSeqRef.current });
    },
    [detail],
  );

  const handleSelectExperiment = useCallback((e: ExperimentItem, rowKey: string) => {
    setSelectedKey(rowKey);
    setSelection({ type: "experiment", experiment: e });
  }, []);

  // 桌面水平分栏拖拽(调节右侧检查器宽度)
  const handleStartResizeX = (e: React.MouseEvent<HTMLDivElement>) => {
    e.preventDefault();
    const inspEl = document.getElementById("inspector-pane");
    if (!inspEl) return;

    dragCleanupRef.current?.();
    setDraggingX(true);
    const startX = e.clientX;
    const startW = inspEl.getBoundingClientRect().width;

    const onMove = (ev: MouseEvent) => {
      const delta = startX - ev.clientX;
      setInspectorWidth(Math.max(250, Math.min(620, startW + delta)));
    };
    const cleanup = () => {
      setDraggingX(false);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", cleanup);
      dragCleanupRef.current = null;
    };
    dragCleanupRef.current = cleanup;
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", cleanup);
  };

  // 桌面垂直分栏拖拽(调节底部审计表高度)
  const handleStartResizeY = (e: React.MouseEvent<HTMLDivElement>) => {
    e.preventDefault();
    const bottomEl = document.getElementById("audit-bottom");
    const wrapEl = workspaceRef.current;
    if (!bottomEl || !wrapEl) return;

    dragCleanupRef.current?.();
    setDraggingY(true);
    const startY = e.clientY;
    const startH = bottomEl.getBoundingClientRect().height;
    const maxH = Math.max(140, wrapEl.getBoundingClientRect().height - 220);

    const onMove = (ev: MouseEvent) => {
      const delta = startY - ev.clientY;
      setBottomHeight(Math.max(140, Math.min(maxH, startH + delta)));
    };
    const cleanup = () => {
      setDraggingY(false);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", cleanup);
      dragCleanupRef.current = null;
    };
    dragCleanupRef.current = cleanup;
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", cleanup);
  };

  const availableSymbols = detail?.available_symbols ?? [];

  return (
    <>
      <div className="chart-toolbar">
        <Segmented
          id="chart-env-seg"
          value={env}
          options={ENV_OPTIONS}
          onChange={handleEnvChange}
          ariaLabel="运行环境筛选"
        />

        {!continuous && (
          <>
            <select
              id="run-select"
              style={{ minWidth: 280, maxWidth: 400 }}
              value={runId}
              onChange={(e) => handleRunChange(e.target.value)}
            >
              {sortedRuns.length === 0 ? (
                <option value="">暂无运行记录 (先在回测实验台或模拟盘运行)</option>
              ) : (
                sortedRuns.map((r) => {
                  const tag = `[${r.env_mode}]`;
                  const stats =
                    r.trade_count > 0
                      ? `${r.trade_count}笔 · ${r.net_pnl}U`
                      : `${r.order_count}单 · ${r.signal_count}信号`;
                  return (
                    <option key={r.run_id} value={r.run_id}>
                      {tag} {r.name} ({stats})
                    </option>
                  );
                })
              )}
            </select>

            <select
              id="run-sort-select"
              title="复盘记录排序方式"
              style={{ minWidth: 108 }}
              value={runSort}
              onChange={(e) => setRunSort((e.target.value as RunSortMode) || "created_at")}
            >
              <option value="created_at">按运行时间</option>
              <option value="started_at">按行情区间</option>
            </select>
          </>
        )}

        {continuous && (
          <span
            className="badge APPROVED"
            id="env-continuous-badge"
            style={{ padding: "5px 10px" }}
          >
            {env === "MAINNET" ? "实盘 · 连续实录" : "模拟盘 · 连续实录"}
          </span>
        )}

        <select
          id="symbol-select"
          style={{ minWidth: 110 }}
          value={symbol}
          onChange={(e) => handleSymbolChange(e.target.value)}
          disabled={availableSymbols.length === 0}
        >
          {availableSymbols.length === 0 ? (
            <option value="">-</option>
          ) : (
            availableSymbols.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))
          )}
        </select>

        <Segmented
          id="chart-tf-seg"
          value={tf}
          options={TF_OPTIONS}
          onChange={handleTfChange}
          ariaLabel="K线周期"
        />

        <span className="toolbar-sep" />

        <label className="toggle-chip">
          <input
            type="checkbox"
            id="toggle-zones"
            checked={showZones}
            onChange={(e) => setShowZones(e.target.checked)}
          />{" "}
          1H 关键区
        </label>
        <label className="toggle-chip">
          <input
            type="checkbox"
            id="toggle-plan-lines"
            checked={showPlanLines}
            onChange={(e) => setShowPlanLines(e.target.checked)}
          />{" "}
          入场/止损线
        </label>
        <label className="toggle-chip">
          <input
            type="checkbox"
            id="toggle-rejects"
            checked={showRejects}
            onChange={(e) => setShowRejects(e.target.checked)}
          />{" "}
          被拒信号
        </label>

        <div style={{ flex: 1 }} />
        <button type="button" className="btn btn-sm" id="refresh-btn" onClick={() => void refreshChartView()}>
          ↻ 刷新
        </button>
        <button
          type="button"
          className="btn btn-sm"
          id="btn-chart-fullscreen"
          onClick={() => setIsFullscreen((prev) => !prev)}
        >
          {isFullscreen ? "✕ 退出全屏" : "⛶ 全屏"}
        </button>
      </div>

      <KpiStrip detail={detail} />

      <div className="chart-workspace" id="chart-workspace" ref={workspaceRef}>
        <div className={`chart-top-split ${isFullscreen ? "fullscreen" : ""}`} id="chart-top-split">
          <PaKlineChart
            bars={detail?.bars ?? []}
            trades={detail?.trades ?? []}
            signals={detail?.signals ?? []}
            orders={detail?.orders ?? []}
            timeframe={detail?.timeframe || tf}
            showRejects={showRejects}
            showZones={showZones}
            showPlanLines={showPlanLines}
            activeSnapshot={activeSnapshot}
            extraLines={extraLines}
            focusRange={focusRange}
            isFullscreen={isFullscreen}
            onExitFullscreen={() => setIsFullscreen(false)}
          />

          <div
            className={`split-handle-x ${draggingX ? "dragging" : ""}`}
            id="split-handle-x"
            title="拖拽调整检查器宽度"
            onMouseDown={handleStartResizeX}
          />

          <DecisionInspector
            selection={selection}
            activeSnapshot={activeSnapshot}
            width={inspectorWidth}
          />
        </div>

        <div
          className={`split-handle-y ${draggingY ? "dragging" : ""}`}
          id="split-handle-y"
          title="拖拽调整审计表高度"
          onMouseDown={handleStartResizeY}
        />

        <AuditTables
          tab={tab}
          onTabChange={setTab}
          searchQuery={searchQuery}
          onSearchChange={setSearchQuery}
          detail={detail}
          experiments={experiments}
          selectedKey={selectedKey}
          onSelectTrade={handleSelectTrade}
          onSelectSignal={handleSelectSignal}
          onSelectOrder={handleSelectOrder}
          onSelectExperiment={handleSelectExperiment}
          bottomHeight={bottomHeight}
        />
      </div>
    </>
  );
}
