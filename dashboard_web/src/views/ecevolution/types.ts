/**
 * 事件合约 WFO 演进视图的类型定义、CLI 构造与参数校验。
 */

export type EventEvolutionMode = "dual_horizon" | "single_horizon";
export type EventSettlementTrack = "SPOT_INDEX" | "TWAP_60S";

export interface EventEvolutionFormState {
  mode: EventEvolutionMode;
  window_minutes: 5 | 15;
  settlement_track: EventSettlementTrack;
  /** 保留字符串输入态以便受控编辑与边界校验，提交时转为整数 */
  trials: string;
  holdout_days: string;
  save_db: boolean;
}

export interface EventRedlineItem {
  name: string;
  passed: boolean;
  detail: string;
}

export interface EventMetricsSummary {
  return_30d_equiv_pct?: number;
  bare_ev_pct?: number;
  win_rate_pct?: number;
  max_drawdown_pct?: number;
  mc95_max_drawdown_pct?: number;
  total_trades?: number;
  [k: string]: unknown;
}

export interface EventEvolutionResult {
  experiment_id?: string;
  mode?: string;
  gate_passed?: boolean;
  redlines?: EventRedlineItem[];
  dev_metrics?: EventMetricsSummary;
  holdout_metrics?: EventMetricsSummary;
  raw_report_path?: string | null;
}

export interface EventExperimentItem {
  experiment_id: string;
  horizon_mode: string;
  settlement_track: string;
  created_at: number;
  params?: Record<string, unknown>;
  dev_metrics?: EventMetricsSummary;
  holdout_metrics?: EventMetricsSummary;
  gate_passed: boolean;
  gate_report?: { redlines?: EventRedlineItem[]; [k: string]: unknown };
  status: string;
}

export interface EventParamVersionItem {
  version_id: string;
  strategy_id?: string;
  horizon_mode: string;
  created_at: number;
  saved_at_iso?: string | null;
  params?: Record<string, unknown>;
  source_experiment_id?: string | null;
  status: string;
  notes?: string | null;
}

export const DEFAULT_EC_EVO_FORM: EventEvolutionFormState = {
  mode: "dual_horizon",
  window_minutes: 5,
  settlement_track: "SPOT_INDEX",
  trials: "60",
  holdout_days: "30",
  save_db: true,
};

export function parseIntStrict(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed || !/^-?\d+$/.test(trimmed)) return null;
  const n = Number(trimmed);
  return Number.isSafeInteger(n) ? n : null;
}

/**
 * 按后端 `build_event_evolution_cli` 规则实时构造等效 CLI 命令。
 */
export function computeEventEvolutionCli(form: EventEvolutionFormState): string {
  if (form.mode === "dual_horizon") {
    return ".\\.venv\\Scripts\\python.exe scripts/evolve_dual_horizon.py";
  }
  const trials = parseIntStrict(form.trials) ?? 60;
  const holdoutDays = parseIntStrict(form.holdout_days) ?? 30;
  return [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/evolve_event_strategy.py",
    "--window-minutes",
    String(form.window_minutes),
    "--track",
    form.settlement_track,
    "--trials",
    String(trials),
    "--holdout-days",
    String(holdoutDays),
  ].join(" ");
}

/**
 * 对齐后端 `EventEvolutionJobRequest` 的字段校验边界。
 */
export function validateEventEvolutionForm(form: EventEvolutionFormState): string | null {
  const trials = parseIntStrict(form.trials);
  if (trials === null || trials < 5 || trials > 200) {
    return "Optuna 试验轮数必须为 5 ~ 200 之间的整数";
  }
  const holdoutDays = parseIntStrict(form.holdout_days);
  if (holdoutDays === null || holdoutDays < 7 || holdoutDays > 90) {
    return "封存盲测天数必须为 7 ~ 90 之间的整数";
  }
  return null;
}

export function isFiniteNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/** 带正负号的百分比格式化，修复旧版负数拼接出 `+-X%` 的问题。 */
export function fmtSignedPct(v: unknown): string {
  if (!isFiniteNum(v)) return "-";
  return `${v >= 0 ? "+" : ""}${v}%`;
}

export function fmtPct(v: unknown): string {
  if (!isFiniteNum(v)) return "-";
  return `${v}%`;
}

export function experimentToResult(exp: EventExperimentItem): EventEvolutionResult {
  const redlines = Array.isArray(exp.gate_report?.redlines) ? exp.gate_report.redlines : [];
  return {
    experiment_id: exp.experiment_id,
    mode: exp.horizon_mode === "dual_5m_15m" ? "dual_horizon" : "single_horizon",
    gate_passed: exp.gate_passed,
    redlines,
    dev_metrics: exp.dev_metrics ?? {},
    holdout_metrics: exp.holdout_metrics ?? {},
    raw_report_path: null,
  };
}
