/** PA 自动演进视图（Evolution Studio）类型定义与纯辅助函数。 */

export interface PaStrategyMeta {
  label?: string;
  single_tf?: boolean;
  default_exec_tf?: string;
  default_ctx_tf?: string | null;
  default_evo_tfs?: string[];
  has_strategy_level?: boolean;
  summary?: string;
}

export interface PaSymbolMeta {
  symbol: string;
  asset_class?: string;
  correlation_group?: string;
  tick_size?: string;
  step_size?: string;
  min_notional?: string;
}

export interface PaWorkbenchMeta {
  app_name?: string;
  default_strategy?: string;
  single_tf_strategies?: string[];
  strategies?: string[];
  pa_strategy_meta?: Record<string, PaStrategyMeta>;
  symbols?: PaSymbolMeta[];
  exec_timeframes?: string[];
  ctx_timeframes?: string[];
  slice_modes?: string[];
}

export interface EvolutionFormState {
  symbols: string[];
  strategy: string;
  slice_mode: string;
  days: number;
  tf_pairs: string[];
  n_trials: number;
  n_folds: number;
  top_k: number;
  workers: number;
  min_oos_trades: number;
  save_db: boolean;
}

export interface AblationRow {
  timeframe_pair: string;
  preset_name: string;
  trades: number;
  win_rate: number;
  expectancy_r: number;
  max_drawdown_r: number;
  net_pnl: number;
}

export interface GateCheck {
  name: string;
  passed: boolean;
  detail: string;
}

export interface EvolutionCandidate {
  experiment_id: string;
  timeframe_pair: string;
  params?: Record<string, unknown>;
  is_expectancy_r: number;
  oos_expectancy_r: number;
  oos_trades_count: number;
  oos_win_rate: number;
  oos_max_dd_r?: number | null;
  objective_score?: number | null;
  gate_passed: boolean;
  gate_checks?: GateCheck[];
  param_version_id?: string | null;
}

export interface EvolutionSymbolBlock {
  symbol: string;
  strategy_id: string;
  slice_mode: string;
  total_cached_bars?: number;
  curated_bars_count?: number;
  regime_distribution?: Record<string, number>;
  ablation_results?: AblationRow[];
  top_candidates?: EvolutionCandidate[];
  persisted_run_ids?: string[];
}

export interface EvolutionResult {
  symbols?: EvolutionSymbolBlock[];
  save_db?: boolean;
}

export type ParamVersionStatus = "SHADOW" | "ACTIVE" | "ARCHIVED";

export interface ParamVersionItem {
  env_mode?: string;
  version_id: string;
  strategy_id: string;
  symbol: string;
  timeframe_pair: string;
  created_at: number;
  params: Record<string, unknown>;
  source_experiment_id?: string | null;
  status: ParamVersionStatus | string;
  notes?: string | null;
}

export interface ExperimentItem {
  env_mode?: string;
  experiment_id: string;
  strategy_id: string;
  symbol: string;
  timeframe_pair: string;
  slice_mode: string;
  created_at: number;
  params?: Record<string, unknown>;
  is_metrics?: Record<string, unknown>;
  oos_metrics?: Record<string, unknown>;
  gate_passed: boolean;
  gate_report?: Record<string, unknown>;
  status: string;
}

export const SLICE_MODE_LABELS: Record<string, string> = {
  RECENT_ADAPTIVE: "近期自适应",
  REGIME_BALANCED: "跨行情均衡",
  CUSTOM_SLICE: "自定义切片",
};

export const REGIME_COLORS: Record<string, string> = {
  TREND_UP: "#089981",
  TREND_DOWN: "#f23645",
  HIGH_VOL_RANGE: "#f59e0b",
  LOW_VOL_CHOP: "#64748b",
};

const MULTI_TF_POOL_OPTIONS = ["5m+1h", "15m+1h", "15m+4h", "30m+4h"];

/** 判断指定策略是否为纯单周期轨道策略（如 pa_v2.1）。 */
export function isSingleTfStrategy(meta: PaWorkbenchMeta | undefined, strategyId: string): boolean {
  const sMeta = meta?.pa_strategy_meta?.[strategyId];
  if (typeof sMeta?.single_tf === "boolean") return sMeta.single_tf;
  const singleList = meta?.single_tf_strategies ?? ["pa_v2.1"];
  return singleList.includes(strategyId);
}

/** 根据策略类型返回 Stage 1 消融周期池可选列表，单周期优先读取后端 exec_timeframes。 */
export function getTfPoolOptions(meta: PaWorkbenchMeta | undefined, strategyId: string): string[] {
  if (isSingleTfStrategy(meta, strategyId)) {
    const execTfs = meta?.exec_timeframes;
    return execTfs && execTfs.length > 0 ? execTfs : ["5m", "15m", "30m", "1h", "4h", "1d"];
  }
  return MULTI_TF_POOL_OPTIONS;
}

/** 根据后端 pa_strategy_meta 返回策略默认的演进周期集合。 */
export function getDefaultEvoTfs(meta: PaWorkbenchMeta | undefined, strategyId: string): string[] {
  const fromMeta = meta?.pa_strategy_meta?.[strategyId]?.default_evo_tfs;
  if (fromMeta && fromMeta.length > 0) return [...fromMeta];
  return isSingleTfStrategy(meta, strategyId)
    ? ["15m", "1h", "4h", "1d"]
    : ["5m+1h", "15m+1h", "15m+4h"];
}

/** 生成与 scripts/run_evolution.py 等效的 CLI 预览命令。 */
export function computeEvolutionCli(form: EvolutionFormState): string {
  const parts = [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/run_evolution.py",
    "--symbols",
    ...form.symbols,
    "--strategy",
    form.strategy,
    "--slice-mode",
    form.slice_mode,
    "--days",
    String(form.days),
    "--tf-pairs",
    ...form.tf_pairs,
    "--n-trials",
    String(form.n_trials),
    "--n-folds",
    String(form.n_folds),
    "--top-k",
    String(form.top_k),
    "--workers",
    String(form.workers),
    "--min-oos-trades",
    String(form.min_oos_trades),
  ];
  if (!form.save_db) parts.push("--no-save-db");
  return parts.join(" ");
}

/** 安全格式化浮点数，避免后端缺省字段触发 toFixed 运行时异常。 */
export function fmtFixed(v: unknown, digits: number, signed = false): string {
  const n = typeof v === "number" && Number.isFinite(v) ? v : Number(v);
  if (!Number.isFinite(n)) return "-";
  const sign = signed && n >= 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}`;
}
