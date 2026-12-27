/** 事件合约双周期回测实验台（EventBacktestView）类型定义 */

export type EventHorizonMode = "dual_5m_15m" | "5m" | "15m";
export type EventSettlementTrack = "SPOT_INDEX" | "TWAP_60S";
export type EventExecutionMode =
  | "anchor_5050_hold"
  | "dynamic_edge_hold"
  | "intra_window_swing"
  | "hybrid_ensemble";
export type EventSizingMode = "fixed_pct" | "fractional_kelly" | "controlled_ladder";
export type EventFeeMode = "taker_stress" | "taker_live" | "maker";

export interface EventChampionSharedRisk {
  daily_loss_limit_pct?: number;
  dd_half_size_pct?: number;
  max_global_open_risk_pct?: number;
  max_concurrent_5m?: number;
  max_concurrent_15m?: number;
}

export interface EventChampionMeta {
  preset_id?: string;
  label?: string;
  description?: string;
  shared_risk?: EventChampionSharedRisk;
}

export interface EventMetaResponse {
  strategy_id?: string;
  symbols?: string[];
  champion_preset?: EventChampionMeta;
}

/** 提交至 POST /api/event/jobs/backtest 的完整请求体（对齐 EventBacktestJobRequest） */
export interface EventBacktestFormState {
  horizon_mode: EventHorizonMode;
  symbols: string[];
  settlement_track: EventSettlementTrack;
  execution_mode: EventExecutionMode;
  sizing_mode: EventSizingMode;
  use_maker_entry: boolean;
  taker_half_spread: number;
  days: number;
  initial_equity: number;
  min_prob_5m: number;
  min_prob_15m: number;
  min_ev: number;
  stake_pct_5m: number;
  stake_pct_15m: number;
  max_concurrent_5m: number;
  max_concurrent_15m: number;
  chronological_cal_split: boolean;
  center_prior_bias: boolean;
  min_window_sigma_bps: number;
  daily_loss_limit_pct: number;
  dd_half_size_pct: number;
  use_champion_preset: boolean;
  save_db: boolean;
}

export interface EventRedlineItem {
  name: string;
  passed: boolean;
  detail: string;
}

export interface EventHorizonStat {
  horizon: string;
  trades: number;
  win_rate_pct: number;
  bare_ev_pct: number;
  net_pnl_usdt: number;
}

export interface EventSymbolStat {
  symbol: string;
  trades: number;
  win_rate_pct: number;
  bare_ev_pct: number;
  net_pnl_usdt: number;
}

export interface EventBacktestReportPayload {
  run_id?: string | null;
  save_db?: boolean;
  horizon_mode: string;
  span_days: number;
  initial_equity?: number;
  ending_equity: number;
  total_return_pct?: number;
  return_30d_equiv_pct: number;
  max_drawdown_pct: number;
  mc95_max_drawdown_pct: number;
  total_trades: number;
  wins?: number;
  losses?: number;
  ties?: number;
  win_rate_pct: number;
  bare_ev_pct: number;
  bare_total_roi_pct?: number;
  avg_entry_price?: number;
  avg_predicted_prob?: number;
  brier_score: number;
  ece_calibration: number;
  maker_fill_rate_pct?: number;
  total_fees_usdt?: number;
  redlines?: EventRedlineItem[];
  all_redlines_passed: boolean;
  by_horizon?: EventHorizonStat[];
  by_symbol?: EventSymbolStat[];
}
