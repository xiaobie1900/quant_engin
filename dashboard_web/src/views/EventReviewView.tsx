import { useCallback, useEffect, useRef, useState } from "react";
import { Segmented, type SegOption } from "@/components/Segmented";
import { useOnActivated, useViewActive } from "@/components/viewActive";
import { apiGet, qs } from "@/lib/api";
import { setActiveCli, showToast, useUiStore } from "@/lib/stores";
import { EcAuditCard } from "./ecreview/EcAuditCard";
import { EcBreakdownCard } from "./ecreview/EcBreakdownCard";
import { EcEquityChart } from "./ecreview/EcEquityChart";
import { EcKpiStrip } from "./ecreview/EcKpiStrip";
import { EcWindowInspector } from "./ecreview/EcWindowInspector";
import {
  normalizeEnvMode,
  type EcAuditTab,
  type EcEnvMode,
  type EcHorizonFilter,
  type EventDetailResponse,
  type EventRunItem,
  type EventTradeItem,
} from "./ecreview/types";
import "./ecreview/ecreview.css";

const DEFAULT_CLI = ".\\.venv\\Scripts\\python.exe scripts/run_dashboard.py";

const EMPTY_DETAIL: EventDetailResponse = {
  available_symbols: [],
  summary: {},
  equity_curve: [],
  trades: [],
  signals: [],
};

const ENV_OPTIONS: SegOption<EcEnvMode>[] = [
  { value: "BACKTEST", label: "回测 (按会话)" },
  { value: "DEMO", label: "Shadow 模拟盘 (连续)" },
  { value: "MAINNET", label: "Gate 实盘 (连续)" },
];

const HORIZON_OPTIONS: SegOption<EcHorizonFilter>[] = [
  { value: "", label: "全周期" },
  { value: "5m", label: "5m" },
  { value: "15m", label: "15m" },
];

/**
 * Event View 1: EC 事件复盘与校准 (Event Review & Calibration)
 * - BACKTEST: 按会话隔离 (`event_backtest.db`)，通过 `/api/event/runs` 与 `/api/event/runs/{run_id}/detail` 加载
 * - DEMO / MAINNET: 连续单调时间轴 (`event_demo.db` / `event_mainnet.db`)，不按会话隔离，通过 `/api/event/env/{env}/detail` 加载
 * - 支持跨视图跳转 (`useUiStore.reviewJump`)、单窗 1m 现货 K 线定位、分层拆解与双 Tab 审计表
 */
export default function EventReviewView() {
  const isActive = useViewActive();
  const reviewJump = useUiStore((s) => s.reviewJump);

  const [env, setEnv] = useState<EcEnvMode>("BACKTEST");
  const [runs, setRuns] = useState<EventRunItem[]>([]);
  const [runId, setRunId] = useState<string>("");
  const [symbol, setSymbol] = useState<string>("");
  const [horizon, setHorizon] = useState<EcHorizonFilter>("");
  const [tab, setTab] = useState<EcAuditTab>("trades");
  const [searchQuery, setSearchQuery] = useState<string>("");

  const [detail, setDetail] = useState<EventDetailResponse>(EMPTY_DETAIL);
  const [selectedTrade, setSelectedTrade] = useState<EventTradeItem | null>(null);
  const [selectedTradeKey, setSelectedTradeKey] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const stateRef = useRef({ env, runId, symbol, horizon });
  stateRef.current = { env, runId, symbol, horizon };

  const loadCurrentView = useCallback(
    async (opts?: {
      envOverride?: EcEnvMode;
      runIdOverride?: string;
      symbolOverride?: string;
      horizonOverride?: EcHorizonFilter;
    }) => {
      const seq = ++reqSeqRef.current;

      const nextEnv = opts?.envOverride !== undefined ? opts.envOverride : stateRef.current.env;
      const nextSymbol =
        opts?.symbolOverride !== undefined ? opts.symbolOverride : stateRef.current.symbol;
      const nextHorizon =
        opts?.horizonOverride !== undefined ? opts.horizonOverride : stateRef.current.horizon;
      let nextRunId =
        opts?.runIdOverride !== undefined ? opts.runIdOverride : stateRef.current.runId;

      setEnv(nextEnv);
      setSymbol(nextSymbol);
      setHorizon(nextHorizon);
      stateRef.current = {
        env: nextEnv,
        runId: nextRunId,
        symbol: nextSymbol,
        horizon: nextHorizon,
      };

      const qStr = qs({
        symbol: nextSymbol || undefined,
        horizon: nextHorizon || undefined,
      });

      try {
        if (nextEnv === "BACKTEST") {
          const fetchedRuns = await apiGet<EventRunItem[]>("/api/event/runs");
          if (seq !== reqSeqRef.current) return;

          const runList = Array.isArray(fetchedRuns) ? fetchedRuns : [];
          setRuns(runList);

          if (runList.length === 0) {
            setRunId("");
            stateRef.current.runId = "";
            setDetail(EMPTY_DETAIL);
            setSelectedTrade(null);
            setSelectedTradeKey(null);
            return;
          }

          if (!nextRunId || !runList.some((r) => r.run_id === nextRunId)) {
            nextRunId = runList[0].run_id;
          }
          setRunId(nextRunId);
          stateRef.current.runId = nextRunId;

          const data = await apiGet<EventDetailResponse>(
            `/api/event/runs/${encodeURIComponent(nextRunId)}/detail${qStr}`,
          );
          if (seq !== reqSeqRef.current) return;

          setDetail(data || EMPTY_DETAIL);
          setSelectedTrade(null);
          setSelectedTradeKey(null);
        } else {
          // DEMO & MAINNET: 连续时间轴，不按会话隔离
          const data = await apiGet<EventDetailResponse>(
            `/api/event/env/${encodeURIComponent(nextEnv)}/detail${qStr}`,
          );
          if (seq !== reqSeqRef.current) return;

          setDetail(data || EMPTY_DETAIL);
          setSelectedTrade(null);
          setSelectedTradeKey(null);
        }
      } catch (err: any) {
        if (seq !== reqSeqRef.current) return;
        showToast(`加载事件合约复盘数据失败: ${err?.message || "未知错误"}`, "error");
      }
    },
    [],
  );

  // 视图激活时同步顶栏 CLI；若存在跨视图跳转则交由下方 effect 消费，避免重复请求
  useOnActivated(() => {
    setActiveCli(DEFAULT_CLI);
    if (!useUiStore.getState().reviewJump) {
      void loadCurrentView();
    }
  });

  // 消费来自双周期回测 / 演进 / 运维视图的跨视图跳转请求并清空
  useEffect(() => {
    if (!isActive || !reviewJump) return;
    const { runId: jumpRunId, envMode } = reviewJump;
    useUiStore.getState().requestReviewJump(null);
    setActiveCli(DEFAULT_CLI);
    void loadCurrentView({
      envOverride: normalizeEnvMode(envMode),
      runIdOverride: jumpRunId || "",
      symbolOverride: "",
    });
  }, [isActive, reviewJump, loadCurrentView]);

  const handleEnvChange = (nextEnv: EcEnvMode) => {
    void loadCurrentView({ envOverride: nextEnv, symbolOverride: "" });
  };

  const handleRunChange = (nextRunId: string) => {
    void loadCurrentView({ runIdOverride: nextRunId });
  };

  const handleSymbolChange = (nextSymbol: string) => {
    void loadCurrentView({ symbolOverride: nextSymbol });
  };

  const handleHorizonChange = (nextHorizon: EcHorizonFilter) => {
    void loadCurrentView({ horizonOverride: nextHorizon });
  };

  const handleSelectTrade = useCallback((trade: EventTradeItem, rowKey: string) => {
    setSelectedTrade(trade);
    setSelectedTradeKey(rowKey);
  }, []);

  const availableSymbols = detail.available_symbols ?? [];
  const isContinuous = env !== "BACKTEST";

  return (
    <div className="ec-review-root">
      <div className="chart-toolbar">
        <Segmented
          id="ec-rev-env-seg"
          value={env}
          options={ENV_OPTIONS}
          onChange={handleEnvChange}
          ariaLabel="事件合约运行环境"
        />

        {!isContinuous && (
          <select
            id="ec-rev-run-select"
            style={{ minWidth: 300, maxWidth: 440 }}
            value={runId}
            onChange={(e) => handleRunChange(e.target.value)}
          >
            {runs.length === 0 ? (
              <option value="">暂无事件回测记录（请先在双周期回测页运行）</option>
            ) : (
              runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  [{r.horizon_mode}] {r.name} · {r.trade_count}笔 · WR {r.win_rate_pct}%
                </option>
              ))
            )}
          </select>
        )}

        {isContinuous && (
          <span
            className="badge APPROVED"
            id="ec-rev-cont-badge"
            style={{ padding: "5px 10px" }}
          >
            {env === "DEMO"
              ? "Shadow 模拟盘 · 连续实录 (不按会话隔离)"
              : "Gate 实盘 · 连续实录 (不按会话隔离)"}
          </span>
        )}

        <select
          id="ec-rev-symbol"
          style={{ minWidth: 120 }}
          value={symbol}
          onChange={(e) => handleSymbolChange(e.target.value)}
        >
          <option value="">全部币种 ({availableSymbols.length})</option>
          {availableSymbols.map((sym) => (
            <option key={sym} value={sym}>
              {sym}
            </option>
          ))}
        </select>

        <Segmented
          id="ec-rev-horizon-seg"
          value={horizon}
          options={HORIZON_OPTIONS}
          onChange={handleHorizonChange}
          ariaLabel="事件合约周期筛选"
        />

        <div style={{ flex: 1 }} />
        <button
          type="button"
          className="btn btn-sm"
          id="ec-rev-refresh"
          onClick={() => void loadCurrentView()}
        >
          ↻ 刷新
        </button>
      </div>

      <EcKpiStrip summary={detail.summary || {}} />

      <div className="ec-review-charts-grid">
        <EcEquityChart points={detail.equity_curve || []} />
        <EcWindowInspector trade={selectedTrade} />
      </div>

      <div className="ec-review-bottom-grid">
        <EcBreakdownCard summary={detail.summary || {}} />
        <EcAuditCard
          tab={tab}
          onTabChange={setTab}
          searchQuery={searchQuery}
          onSearchChange={setSearchQuery}
          trades={detail.trades || []}
          signals={detail.signals || []}
          selectedTradeKey={selectedTradeKey}
          onSelectTrade={handleSelectTrade}
        />
      </div>
    </div>
  );
}
