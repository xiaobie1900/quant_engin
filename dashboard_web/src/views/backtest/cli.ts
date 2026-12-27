import type { BacktestFormState, WorkbenchMeta } from "./types";

export const RISK_LEVEL_BADGE: Record<string, { short: string; icon: string; cls: string }> = {
  conservative: { short: "保守", icon: "🛡️", cls: "conservative" },
  moderate: { short: "中等", icon: "⚖️", cls: "moderate" },
  aggressive: { short: "激进", icon: "🔥", cls: "aggressive" },
};

export const PA_V21_SETUP_KEYS = [
  "enable_h2_l2_ema",
  "enable_h1_l1_tight",
  "enable_first_ema_gap",
  "enable_breakout_pullback",
  "enable_failed_breakout",
  "enable_tr_fade",
  "enable_wedge_reversal",
  "enable_double_top_bottom",
  "enable_mtr",
  "enable_bo_follow_through",
  "enable_tr_breakout",
  "enable_compression_breakout",
] as const;

export const REJECT_BAR_COLORS = [
  "#3b82f6",
  "#f59e0b",
  "#f23645",
  "#8b5cf6",
  "#089981",
  "#64748b",
] as const;

export function isSingleTfStrategy(stratId: string, meta?: WorkbenchMeta | null): boolean {
  const singleList = meta?.single_tf_strategies ?? ["pa_v2.1"];
  return singleList.includes(stratId);
}

export function needsCtxTf(state: BacktestFormState, meta?: WorkbenchMeta | null): boolean {
  if (state.mode === "compare") {
    return state.compareStrategies.some((s) => !isSingleTfStrategy(s, meta));
  }
  return !isSingleTfStrategy(state.strategy, meta);
}

export function hasPaV21(state: BacktestFormState): boolean {
  if (state.mode === "compare") {
    return state.compareStrategies.includes("pa_v2.1");
  }
  return state.strategy === "pa_v2.1";
}

/** 根据当前表单状态构造与后端 build_backtest_cli 一致的等效 CLI 命令。 */
export function computeBacktestCli(state: BacktestFormState, meta?: WorkbenchMeta | null): string {
  const parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_backtest.py"];
  parts.push("--symbols", ...state.symbols);
  if (state.mode === "compare") {
    parts.push("--compare", ...state.compareStrategies);
  } else {
    parts.push("--strategy", state.strategy);
  }
  if (state.exec_tf) {
    parts.push("--exec-tf", state.exec_tf);
  }
  if (needsCtxTf(state, meta)) {
    parts.push("--ctx-tf", state.ctx_tf);
  }
  if (state.data_mode === "update") {
    parts.push("--update");
    if (state.days) parts.push("--days", String(state.days));
  } else if (state.data_mode === "refresh") {
    parts.push("--refresh", "--days", String(state.days || 90));
  } else if (state.days) {
    parts.push("--days", String(state.days));
  }
  if (state.risk_level) parts.push("--risk-level", state.risk_level);
  if (hasPaV21(state) && state.strategy_level) parts.push("--strategy-level", state.strategy_level);
  if (!state.save_db) parts.push("--no-save-db");
  return parts.join(" ");
}

export function formatCap(v: unknown): string {
  return Number(v) <= 0 ? "不限" : `${v}单`;
}

export function formatPct(v: unknown, digits = 1): string {
  return `${(Number(v) * 100).toFixed(digits)}%`;
}
