/**
 * EC 事件复盘视图领域类型定义，对齐后端 `/api/event/*` 响应结构。
 */

export type EcEnvMode = "BACKTEST" | "DEMO" | "MAINNET";
export type EcHorizonFilter = "" | "5m" | "15m";
export type EcAuditTab = "trades" | "signals";

export interface EventRunItem {
  run_id: string;
  env_mode: string;
  name: string;
  horizon_mode: string;
  symbols: string[];
  settlement_track: string;
  execution_mode: string;
  sizing_mode: string;
  started_at: number;
  finished_at: number | null;
  created_at: number;
  trade_count: number;
  return_30d_equiv_pct: number;
  win_rate_pct: number;
  bare_ev_pct: number;
  max_drawdown_pct: number;
}

export interface EventBreakdownRow {
  trades: number;
  win_rate_pct: number;
  bare_ev_pct: number;
  net_pnl_usdt: number;
}

export interface EventHorizonBreakdown extends EventBreakdownRow {
  horizon: string;
}

export interface EventSymbolBreakdown extends EventBreakdownRow {
  symbol: string;
}

export interface EventSummary {
  total_trades?: number;
  wins?: number;
  losses?: number;
  ties?: number;
  win_rate_pct?: number;
  bare_ev_pct?: number;
  net_pnl_usdt?: number;
  total_fees_usdt?: number;
  ending_equity?: number;
  initial_equity?: number;
  total_return_pct?: number;
  return_30d_equiv_pct?: number;
  max_drawdown_pct?: number;
  mc95_max_drawdown_pct?: number;
  brier_score?: number;
  ece_calibration?: number;
  by_horizon?: EventHorizonBreakdown[];
  by_symbol?: EventSymbolBreakdown[];
}

export interface EquityPoint {
  time: number;
  value: number;
}

export interface EventTradeItem {
  trade_id: string;
  symbol: string;
  horizon_tag: string;
  window_start_ts: number;
  window_end_ts: number;
  entry_ts: number;
  exit_ts: number;
  outcome: string;
  execution_mode: string;
  settlement_track: string;
  is_maker_entry: boolean;
  entry_price: string;
  exit_price: string;
  shares: string;
  stake_usdt: string;
  fee_usdt: string;
  net_pnl_usdt: string;
  roi_on_stake: number;
  model_prob_win: number;
  net_ev_predicted: number;
  close_reason: string;
  equity_after: string;
  metadata?: Record<string, unknown>;
}

export interface EventSignalItem {
  signal_id: string;
  symbol: string;
  horizon_tag: string;
  window_start_ts: number;
  ts_event: number;
  outcome: string;
  model_prob_win: number;
  market_implied_prob: number;
  net_ev_per_share: number;
  decision: string;
  reject_reason: string | null;
  top_factors?: Record<string, unknown>;
  rationale_summary?: string | null;
}

export interface EventDetailResponse {
  run?: Record<string, unknown>;
  is_continuous?: boolean;
  available_symbols: string[];
  summary: EventSummary;
  equity_curve: EquityPoint[];
  trades: EventTradeItem[];
  signals: EventSignalItem[];
}

export interface EventBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
}

export interface EventBarsResponse {
  symbol: string;
  bars: EventBar[];
}

export function toNum(val: unknown, fallback = 0): number {
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

export function normalizeEnvMode(raw?: string | null): EcEnvMode {
  const up = (raw || "").toUpperCase();
  if (up === "DEMO") return "DEMO";
  if (up === "MAINNET") return "MAINNET";
  return "BACKTEST";
}
