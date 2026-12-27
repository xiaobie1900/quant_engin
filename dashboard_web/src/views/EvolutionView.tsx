import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useOnActivated, useViewActive } from "@/components/viewActive";
import { apiGet, apiPost } from "@/lib/api";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { usePaMeta } from "@/lib/queries";
import { copyCliToClipboard, setActiveCli, showToast, useUiStore } from "@/lib/stores";
import { EvolutionResults } from "./evolution/EvolutionResults";
import { ExperimentsCard } from "./evolution/ExperimentsCard";
import { ParamVersionsCard } from "./evolution/ParamVersionsCard";
import {
  EvolutionFormState,
  EvolutionResult,
  ExperimentItem,
  PaWorkbenchMeta,
  ParamVersionItem,
  SLICE_MODE_LABELS,
  computeEvolutionCli,
  getDefaultEvoTfs,
  getTfPoolOptions,
  isSingleTfStrategy,
} from "./evolution/types";
import "./evolution/evolution.css";

const FALLBACK_STRATEGIES = ["pa_v1_mvp", "pa_v2", "pa_v2.1"];
const FALLBACK_SLICE_MODES = ["RECENT_ADAPTIVE", "REGIME_BALANCED", "CUSTOM_SLICE"];

function buildInitialForm(meta: PaWorkbenchMeta | undefined): EvolutionFormState {
  const strategies = meta?.strategies?.length ? meta.strategies : FALLBACK_STRATEGIES;
  const strategy =
    meta?.default_strategy && strategies.includes(meta.default_strategy)
      ? meta.default_strategy
      : strategies.includes("pa_v2.1")
        ? "pa_v2.1"
        : strategies[0];
  const configuredSymbols = (meta?.symbols ?? []).map((s) => s.symbol);
  const symbols = configuredSymbols.length > 0 ? [configuredSymbols[0]] : ["BTCUSDT"];
  const sliceModes = meta?.slice_modes?.length ? meta.slice_modes : FALLBACK_SLICE_MODES;
  const slice_mode = sliceModes.includes("RECENT_ADAPTIVE") ? "RECENT_ADAPTIVE" : sliceModes[0];
  const tf_pairs = getDefaultEvoTfs(meta, strategy);

  return {
    symbols,
    strategy,
    slice_mode,
    days: 90,
    tf_pairs,
    n_trials: 20,
    n_folds: 3,
    top_k: 2,
    workers: 2,
    min_oos_trades: 25,
    save_db: true,
  };
}

function validateEvolutionForm(form: EvolutionFormState, singleTf: boolean): string | null {
  if (!form.symbols.length || !form.tf_pairs.length) {
    return singleTf ? "请至少选择一个交易对和一个执行周期" : "请至少选择一个交易对和一个周期对";
  }
  if (!Number.isInteger(form.days) || form.days < 7 || form.days > 365) {
    return "回溯天数须为 7 ~ 365 之间的整数";
  }
  if (!Number.isInteger(form.n_trials) || form.n_trials < 1 || form.n_trials > 200) {
    return "Optuna 试验轮数须为 1 ~ 200 之间的整数";
  }
  if (!Number.isInteger(form.n_folds) || form.n_folds < 1 || form.n_folds > 10) {
    return "WFO 折数须为 1 ~ 10 之间的整数";
  }
  if (!Number.isInteger(form.workers) || form.workers < 1 || form.workers > 16) {
    return "并行进程数须为 1 ~ 16 之间的整数";
  }
  if (!Number.isInteger(form.min_oos_trades) || form.min_oos_trades < 1 || form.min_oos_trades > 500) {
    return "闸门最小 OOS 笔数须为 1 ~ 500 之间的整数";
  }
  if (!Number.isInteger(form.top_k) || form.top_k < 1 || form.top_k > 10) {
    return "落盘 Top-K 数量须为 1 ~ 10 之间的整数";
  }
  return null;
}

/** PA 自动演进中心（scripts/run_evolution.py 可视化工作台 + param_versions 审批台）。 */
export default function EvolutionView() {
  const navigate = useNavigate();
  const isActive = useViewActive();
  const { data: metaData } = usePaMeta();
  const meta = metaData as PaWorkbenchMeta | undefined;

  const [form, setForm] = useState<EvolutionFormState>(() => buildInitialForm(meta));
  const metaHydratedRef = useRef(Boolean(meta));

  // 首次拿到 /api/workbench/meta 时按后端配置同步默认策略、标的、切片与周期池，不覆盖用户后续修改
  useEffect(() => {
    if (meta && !metaHydratedRef.current) {
      metaHydratedRef.current = true;
      setForm(buildInitialForm(meta));
    }
  }, [meta]);

  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<EvolutionResult | null>(null);

  const paramVersionsQuery = useQuery<ParamVersionItem[]>({
    queryKey: ["pa-param-versions"],
    queryFn: () => apiGet<ParamVersionItem[]>("/api/param-versions"),
  });

  const experimentsQuery = useQuery<ExperimentItem[]>({
    queryKey: ["pa-experiments"],
    queryFn: () => apiGet<ExperimentItem[]>("/api/experiments"),
  });

  const cli = useMemo(() => computeEvolutionCli(form), [form]);

  // 仅当本视图激活时同步顶栏「复制 CLI」，避免保活视图在后台覆盖其他视图的 CLI
  useEffect(() => {
    if (isActive) setActiveCli(cli);
  }, [cli, isActive]);

  useOnActivated(() => {
    setActiveCli(cli);
    void paramVersionsQuery.refetch();
    void experimentsQuery.refetch();
  });

  const strategies = meta?.strategies?.length ? meta.strategies : FALLBACK_STRATEGIES;
  const configuredSymbols = (meta?.symbols ?? []).map((s) => s.symbol);
  const sliceModes = meta?.slice_modes?.length ? meta.slice_modes : FALLBACK_SLICE_MODES;
  const singleTf = isSingleTfStrategy(meta, form.strategy);
  const tfPoolOptions = getTfPoolOptions(meta, form.strategy);
  const strategyMeta = meta?.pa_strategy_meta?.[form.strategy];

  function toggleSymbol(sym: string, checked: boolean) {
    setForm((prev) => {
      const next = checked
        ? prev.symbols.includes(sym)
          ? prev.symbols
          : [...prev.symbols, sym]
        : prev.symbols.filter((s) => s !== sym);
      return { ...prev, symbols: next };
    });
  }

  function toggleTf(tf: string, checked: boolean) {
    setForm((prev) => {
      const next = checked
        ? prev.tf_pairs.includes(tf)
          ? prev.tf_pairs
          : [...prev.tf_pairs, tf]
        : prev.tf_pairs.filter((t) => t !== tf);
      return { ...prev, tf_pairs: next };
    });
  }

  function handleStrategyChange(nextStrategy: string) {
    setForm((prev) => ({
      ...prev,
      strategy: nextStrategy,
      tf_pairs: getDefaultEvoTfs(meta, nextStrategy),
    }));
  }

  function handleNumChange(
    key: "days" | "n_trials" | "n_folds" | "workers" | "min_oos_trades" | "top_k",
    raw: string,
  ) {
    const parsed = raw === "" ? NaN : Number(raw);
    setForm((prev) => ({ ...prev, [key]: parsed }));
  }

  async function handleSubmit() {
    const errMsg = validateEvolutionForm(form, singleTf);
    if (errMsg) {
      showToast(errMsg, "error");
      return;
    }

    setSubmitting(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/jobs/evolution", form);
      trackJob(snap, {
        onDone: async (finalSnap) => {
          setSubmitting(false);
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            setResult(finalSnap.result as EvolutionResult);
            await Promise.all([paramVersionsQuery.refetch(), experimentsQuery.refetch()]);
          }
        },
      });
    } catch (err: any) {
      setSubmitting(false);
      showToast(`启动演进失败: ${err?.message ?? String(err)}`, "error");
    }
  }

  function handleJumpToChart(runId: string, symbol: string) {
    useUiStore.getState().requestChartJump({ runId, symbol });
    navigate("/pa/chart");
  }

  return (
    <div className="lab-grid">
      {/* 左侧：自动演进流水线配置 */}
      <div className="card">
        <div className="card-header">
          <div className="card-title">🧬 自动演进流水线配置</div>
          <span className="badge BACKTEST">run_evolution.py</span>
        </div>
        <div className="card-body">
          <div className="form-group">
            <span className="form-label">目标交易对</span>
            <div className="chip-group">
              {configuredSymbols.length > 0 ? (
                configuredSymbols.map((sym) => (
                  <label key={sym} className="check-chip">
                    <input
                      type="checkbox"
                      className="evo-sym-chk"
                      value={sym}
                      checked={form.symbols.includes(sym)}
                      onChange={(e) => toggleSymbol(sym, e.target.checked)}
                    />{" "}
                    {sym}
                  </label>
                ))
              ) : (
                <span className="muted" style={{ fontSize: 12 }}>
                  正在加载交易对配置…
                </span>
              )}
            </div>
          </div>

          <div className="form-row-2">
            <div className="form-group">
              <label className="form-label" htmlFor="evo-strategy">
                目标策略
              </label>
              <select
                id="evo-strategy"
                value={form.strategy}
                onChange={(e) => handleStrategyChange(e.target.value)}
              >
                {strategies.map((s) => (
                  <option key={s} value={s}>
                    {meta?.pa_strategy_meta?.[s]?.label ?? s}
                  </option>
                ))}
              </select>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="evo-slice-mode">
                背景切片模式
              </label>
              <select
                id="evo-slice-mode"
                value={form.slice_mode}
                onChange={(e) => setForm((prev) => ({ ...prev, slice_mode: e.target.value }))}
              >
                {sliceModes.map((m) => (
                  <option key={m} value={m}>
                    {SLICE_MODE_LABELS[m] ?? m}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="risk-preview-card" id="evo-strategy-summary" style={{ marginBottom: 10 }}>
            <div className="risk-preview-desc">
              {strategyMeta?.summary ?? `策略 ${form.strategy} 演进搜索`}
            </div>
          </div>

          <div className="form-group">
            <span className="form-label" id="evo-tf-pool-label">
              {singleTf
                ? "Stage 1 单周期消融池 (纯单周期，无大周期)"
                : "Stage 1 周期对消融池 (exec_tf+ctx_tf)"}
            </span>
            <div className="chip-group" id="evo-tf-pool-group">
              {tfPoolOptions.map((tf) => (
                <label key={tf} className="check-chip">
                  <input
                    type="checkbox"
                    className="evo-tf-chk"
                    value={tf}
                    checked={form.tf_pairs.includes(tf)}
                    onChange={(e) => toggleTf(tf, e.target.checked)}
                  />{" "}
                  {tf}
                </label>
              ))}
            </div>
          </div>

          <div className="form-row-2">
            <div className="form-group">
              <label className="form-label" htmlFor="evo-days">
                回溯天数
              </label>
              <input
                type="number"
                id="evo-days"
                min={7}
                max={365}
                value={Number.isNaN(form.days) ? "" : form.days}
                onChange={(e) => handleNumChange("days", e.target.value)}
              />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="evo-trials">
                Optuna 试验轮数
              </label>
              <input
                type="number"
                id="evo-trials"
                min={1}
                max={200}
                value={Number.isNaN(form.n_trials) ? "" : form.n_trials}
                onChange={(e) => handleNumChange("n_trials", e.target.value)}
              />
            </div>
          </div>

          <div className="form-row-2">
            <div className="form-group">
              <label className="form-label" htmlFor="evo-folds">
                WFO 折数
              </label>
              <input
                type="number"
                id="evo-folds"
                min={1}
                max={10}
                value={Number.isNaN(form.n_folds) ? "" : form.n_folds}
                onChange={(e) => handleNumChange("n_folds", e.target.value)}
              />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="evo-workers">
                并行进程数
              </label>
              <input
                type="number"
                id="evo-workers"
                min={1}
                max={16}
                value={Number.isNaN(form.workers) ? "" : form.workers}
                onChange={(e) => handleNumChange("workers", e.target.value)}
              />
            </div>
          </div>

          <div className="form-row-2">
            <div className="form-group">
              <label className="form-label" htmlFor="evo-min-trades">
                闸门最小 OOS 笔数
              </label>
              <input
                type="number"
                id="evo-min-trades"
                min={1}
                max={500}
                value={Number.isNaN(form.min_oos_trades) ? "" : form.min_oos_trades}
                onChange={(e) => handleNumChange("min_oos_trades", e.target.value)}
              />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="evo-topk">
                落盘 Top-K 数量
              </label>
              <input
                type="number"
                id="evo-topk"
                min={1}
                max={10}
                value={Number.isNaN(form.top_k) ? "" : form.top_k}
                onChange={(e) => handleNumChange("top_k", e.target.value)}
              />
            </div>
          </div>

          <div className="form-group">
            <label className="check-chip" style={{ width: "fit-content" }}>
              <input
                type="checkbox"
                id="evo-save-db"
                checked={form.save_db}
                onChange={(e) => setForm((prev) => ({ ...prev, save_db: e.target.checked }))}
              />{" "}
              实验与 Top-K 落盘至 backtest.db
            </label>
          </div>

          <div className="form-group">
            <div className="form-label">
              <span>等效 CLI 命令预览</span>
              <button
                type="button"
                className="btn btn-sm"
                id="evo-copy-cli"
                style={{ padding: "1px 6px" }}
                onClick={() => void copyCliToClipboard(cli)}
              >
                复制
              </button>
            </div>
            <div className="cli-preview" id="evo-cli-preview">
              {cli}
            </div>
          </div>

          <div className="evo-submit-bar">
            <button
              type="button"
              className="btn btn-primary"
              id="evo-submit-btn"
              disabled={submitting}
              onClick={() => void handleSubmit()}
            >
              {submitting ? "⏳ 自动演进运行中..." : "🧬 启动自动演进流水线"}
            </button>
          </div>
        </div>
      </div>

      {/* 右侧：演进结果 + 参数版本审批台 + 历史演进实验记录 */}
      <div className="report-stack">
        <EvolutionResults result={result} meta={meta} onJumpToChart={handleJumpToChart} />

        <ParamVersionsCard
          items={paramVersionsQuery.data ?? []}
          isLoading={paramVersionsQuery.isFetching}
          error={(paramVersionsQuery.error as Error | null) ?? null}
          onRefresh={() => paramVersionsQuery.refetch()}
        />

        <ExperimentsCard
          items={experimentsQuery.data ?? []}
          isLoading={experimentsQuery.isFetching}
          error={(experimentsQuery.error as Error | null) ?? null}
          onRefresh={() => experimentsQuery.refetch()}
        />
      </div>
    </div>
  );
}
