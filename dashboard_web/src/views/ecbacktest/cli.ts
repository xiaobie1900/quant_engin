import type { EventBacktestFormState, EventFeeMode, EventMetaResponse } from "./types";

/** 仅在 /api/event/meta 尚未返回时使用的兜底币种列表 */
export const FALLBACK_EC_SYMBOLS: string[] = [
  "ETHUSDT",
  "BTCUSDT",
  "SOLUSDT",
  "BNBUSDT",
  "XRPUSDT",
  "DOGEUSDT",
];

/** 根据 /api/event/meta 构造默认表单状态（优先读取后端 shared_risk 与 symbols） */
export function buildDefaultEventBacktestForm(meta?: EventMetaResponse | null): EventBacktestFormState {
  const shared = meta?.champion_preset?.shared_risk;
  const symbols = meta?.symbols && meta.symbols.length > 0 ? [...meta.symbols] : [...FALLBACK_EC_SYMBOLS];
  return {
    horizon_mode: "dual_5m_15m",
    symbols,
    settlement_track: "SPOT_INDEX",
    execution_mode: "anchor_5050_hold",
    sizing_mode: "fixed_pct",
    use_maker_entry: false,
    taker_half_spread: 0.01,
    days: 30,
    initial_equity: 1000,
    min_prob_5m: 0.585,
    min_prob_15m: 0.605,
    min_ev: 0.01,
    stake_pct_5m: 0.008,
    stake_pct_15m: 0.022,
    max_concurrent_5m: shared?.max_concurrent_5m ?? 1,
    max_concurrent_15m: shared?.max_concurrent_15m ?? 2,
    chronological_cal_split: true,
    center_prior_bias: true,
    min_window_sigma_bps: 0.0,
    daily_loss_limit_pct: shared?.daily_loss_limit_pct ?? 0.05,
    dd_half_size_pct: shared?.dd_half_size_pct ?? 0.09,
    use_champion_preset: true,
    save_db: true,
  };
}

/** 一键恢复双周期冠军预设（保留当前 days / initial_equity / save_db，恢复全部冠军因子与风控参数） */
export function buildChampionEventBacktestForm(
  meta: EventMetaResponse | null | undefined,
  prev: EventBacktestFormState,
): EventBacktestFormState {
  const base = buildDefaultEventBacktestForm(meta);
  return {
    ...base,
    days: prev.days,
    initial_equity: prev.initial_equity,
    save_db: prev.save_db,
  };
}

/** 将 use_maker_entry + taker_half_spread 映射为下拉框的成交费率压力选项 */
export function deriveFeeMode(form: Pick<EventBacktestFormState, "use_maker_entry" | "taker_half_spread">): EventFeeMode {
  if (form.use_maker_entry) return "maker";
  return form.taker_half_spread > 0 ? "taker_stress" : "taker_live";
}

/** 生成等效 CLI 命令预览（与 scripts/run_event_backtest.py 参数完全对齐） */
export function computeEventBacktestCli(form: EventBacktestFormState): string {
  const parts = [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/run_event_backtest.py",
    "--horizon",
    form.horizon_mode,
    "--symbols",
    form.symbols.join(","),
    "--track",
    form.settlement_track,
    "--mode",
    form.execution_mode,
    "--sizing",
    form.sizing_mode,
    "--days",
    String(form.days),
    "--initial-equity",
    String(form.initial_equity),
    "--min-ev",
    String(form.min_ev),
  ];

  if (form.horizon_mode === "dual_5m_15m" || form.horizon_mode === "5m") {
    parts.push("--min-prob-5m", String(form.min_prob_5m), "--stake-pct-5m", String(form.stake_pct_5m));
  }
  if (form.horizon_mode === "dual_5m_15m" || form.horizon_mode === "15m") {
    parts.push("--min-prob-15m", String(form.min_prob_15m), "--stake-pct-15m", String(form.stake_pct_15m));
  }

  if (form.use_maker_entry) {
    parts.push("--maker");
  } else {
    parts.push("--taker", "--taker-half-spread", String(form.taker_half_spread));
  }

  parts.push(form.use_champion_preset ? "--champion-preset" : "--no-champion-preset");
  parts.push(form.chronological_cal_split ? "--chronological-cal-split" : "--no-chronological-cal-split");
  parts.push(form.center_prior_bias ? "--center-prior-bias" : "--no-center-prior-bias");
  if (!form.save_db) {
    parts.push("--no-save-db");
  }
  return parts.join(" ");
}
