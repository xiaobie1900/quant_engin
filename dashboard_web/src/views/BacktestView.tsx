import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useOnActivated, useViewActive } from "@/components/viewActive";
import { apiPost } from "@/lib/api";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { usePaMeta } from "@/lib/queries";
import { setActiveCli, showToast, useUiStore } from "@/lib/stores";
import { BacktestConfigForm } from "./backtest/BacktestConfigForm";
import { BacktestReportPanel } from "./backtest/BacktestReportPanel";
import { computeBacktestCli, hasPaV21, isSingleTfStrategy, needsCtxTf } from "./backtest/cli";
import type { BacktestFormState, BacktestResult, WorkbenchMeta } from "./backtest/types";
import "./backtest/backtest.css";

const INITIAL_STATE: BacktestFormState = {
  mode: "single",
  strategy: "pa_v2.1",
  compareStrategies: ["pa_v2", "pa_v2.1"],
  symbols: ["BTCUSDT", "ETHUSDT", "XAUUSDT", "XAGUSDT"],
  exec_tf: "",
  ctx_tf: "1h",
  risk_level: "",
  strategy_level: "",
  data_mode: "cache",
  days: null,
  initial_equity: 10000,
  save_db: true,
};

export default function BacktestView() {
  const navigate = useNavigate();
  const isActive = useViewActive();
  const { data: rawMeta, isLoading: metaLoading } = usePaMeta();
  const meta = rawMeta as WorkbenchMeta | undefined;

  const [state, setState] = useState<BacktestFormState>(INITIAL_STATE);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<BacktestResult | null>(null);
  const initializedFromMeta = useRef(false);

  // 首次拿到 /api/workbench/meta 后同步默认策略、执行周期与配置标的（避免硬编码漂移）
  useEffect(() => {
    if (!meta || initializedFromMeta.current) return;
    initializedFromMeta.current = true;

    const strategies = meta.strategies ?? ["pa_v1_mvp", "pa_v2", "pa_v2.1"];
    let nextStrategy = INITIAL_STATE.strategy;
    if (meta.default_strategy && strategies.includes(meta.default_strategy)) {
      nextStrategy = meta.default_strategy;
    } else if (strategies.includes("pa_v2.1")) {
      nextStrategy = "pa_v2.1";
    } else if (strategies[0]) {
      nextStrategy = strategies[0];
    }

    const nextExecTf = isSingleTfStrategy(nextStrategy, meta)
      ? ""
      : meta.pa_strategy_meta?.[nextStrategy]?.default_exec_tf || "15m";
    const nextCtxTf = meta.pa_strategy_meta?.[nextStrategy]?.default_ctx_tf || "1h";

    const configuredSymbols = (meta.symbols ?? []).map((s) => s.symbol);
    const defaultCompare =
      strategies.includes("pa_v2") && strategies.includes("pa_v2.1")
        ? ["pa_v2", "pa_v2.1"]
        : strategies.slice(0, 2);

    setState((prev) => ({
      ...prev,
      strategy: nextStrategy,
      compareStrategies: defaultCompare,
      symbols: configuredSymbols.length ? configuredSymbols : prev.symbols,
      exec_tf: nextExecTf,
      ctx_tf: nextCtxTf,
    }));
  }, [meta]);

  const cli = useMemo(() => computeBacktestCli(state, meta), [state, meta]);

  // 当前视图激活且 CLI 变更时同步顶栏「复制 CLI」
  useEffect(() => {
    if (isActive) setActiveCli(cli);
  }, [isActive, cli]);

  useOnActivated(() => {
    setActiveCli(cli);
  });

  const handleLoadChampion = () => {
    const configuredSymbols = (meta?.symbols ?? []).map((s) => s.symbol);
    const champSyms = meta?.pa_champion?.symbols?.length
      ? [...meta.pa_champion.symbols]
      : configuredSymbols.length
        ? configuredSymbols
        : state.symbols;
    const champStrategy = meta?.pa_champion?.strategy_id || "pa_v2.1";
    const champLabel = meta?.pa_champion?.label || "V3 冠军快照";

    setState((prev) => ({
      ...prev,
      mode: "single",
      strategy: champStrategy,
      symbols: champSyms,
      exec_tf: "",
      risk_level: "",
      strategy_level: "",
      data_mode: "cache",
      days: null,
      save_db: true,
    }));

    showToast(
      `已一键加载 PA_V2.1 ${champLabel} 参数（${champSyms.length}标的 + 分品种多周期 + 分数凯利）`,
      "success",
    );
  };

  const handleSubmit = async () => {
    if (!state.symbols.length) {
      showToast("请至少选择一个交易对", "error");
      return;
    }
    if (state.mode === "compare" && state.compareStrategies.length < 2) {
      showToast("A/B 对比模式请至少选择 2 个策略", "error");
      return;
    }
    if (
      !Number.isFinite(state.initial_equity) ||
      state.initial_equity <= 0 ||
      state.initial_equity > 10_000_000
    ) {
      showToast("初始资金必须在 1 ~ 10,000,000 USDT 之间", "error");
      return;
    }
    const effectiveDays = state.data_mode === "refresh" ? state.days || 90 : state.days;
    if (effectiveDays !== null && (effectiveDays < 1 || effectiveDays > 3650)) {
      showToast("回测天数必须在 1 ~ 3650 天之间", "error");
      return;
    }

    setSubmitting(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/jobs/backtest", {
        symbols: state.symbols,
        mode: state.mode,
        strategy: state.strategy,
        compare_strategies: state.compareStrategies,
        exec_tf: state.exec_tf || null,
        ctx_tf: needsCtxTf(state, meta) ? state.ctx_tf : null,
        risk_level: state.risk_level || null,
        strategy_level: hasPaV21(state) && state.strategy_level ? state.strategy_level : null,
        data_mode: state.data_mode,
        days: effectiveDays,
        initial_equity: state.initial_equity,
        save_db: state.save_db,
      });

      trackJob(snap, {
        onDone: (finalSnap) => {
          setSubmitting(false);
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            setResult(finalSnap.result as BacktestResult);
          }
        },
      });
    } catch (err: any) {
      setSubmitting(false);
      showToast(`提交回测失败: ${err?.message || "未知错误"}`, "error");
    }
  };

  const handleJumpToChart = (runId: string, symbol: string) => {
    useUiStore.getState().requestChartJump({ runId, symbol });
    navigate("/pa/chart");
  };

  return (
    <div className="lab-grid bt-view">
      <BacktestConfigForm
        meta={meta}
        metaLoading={metaLoading}
        state={state}
        cli={cli}
        submitting={submitting}
        onChange={setState}
        onLoadChampion={handleLoadChampion}
        onSubmit={handleSubmit}
      />
      <BacktestReportPanel
        result={result}
        meta={meta}
        onJumpToChart={handleJumpToChart}
      />
    </div>
  );
}
