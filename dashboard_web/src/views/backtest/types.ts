/**
 * PA 回测实验台 (BacktestView) 类型定义，与后端 /api/workbench/meta 及 /api/jobs/backtest 契约对齐。
 */

export type BacktestMode = "single" | "compare";
export type DataMode = "cache" | "update" | "refresh";
export type RiskLevel = "" | "conservative" | "moderate" | "aggressive";

export interface SymbolMeta {
  symbol: string;
  asset_class: string;
  correlation_group?: string;
  tick_size?: string;
  step_size?: string;
  min_notional?: string;
}

export interface StrategyMetaInfo {
  label: string;
  single_tf: boolean;
  default_exec_tf: string;
  default_ctx_tf: string | null;
  default_evo_tfs?: string[];
  has_strategy_level: boolean;
  summary: string;
}

export interface RiskSummary {
  sizing_mode?: string;
  kelly_fraction?: number | string;
  kelly_min_risk_pct?: number | string;
  kelly_max_risk_pct?: number | string;
  risk_per_trade_pct?: number | string;
  max_leverage?: number | string;
  max_portfolio_risk_pct?: number | string;
  max_correlated_risk_pct?: number | string;
  max_positions_per_symbol?: number | string;
  max_positions_per_tf?: number | string;
  allow_hedge?: boolean;
  drawdown_reduce_threshold_pct?: number | string;
  daily_loss_limit_pct?: number | string;
  max_fee_to_risk_ratio?: number | string;
  [k: string]: unknown;
}

export interface RiskPresetMeta {
  key: string;
  label: string;
  short_label?: string;
  description?: string;
  params: RiskSummary;
}

export interface StrategyProfileMeta {
  key: string;
  label: string;
  short_label?: string;
  description?: string;
  params: Record<string, any>;
}

export interface PaChampionMeta {
  strategy_id: string;
  label: string;
  symbols: string[];
  exec_tfs_by_symbol?: Record<string, string[]>;
  risk?: RiskSummary;
  enabled_setups?: string[];
  enabled_setup_count?: number;
  total_setup_count?: number;
  params?: Record<string, any>;
  recommended_warmup_bars?: number;
  active_version?: {
    version_id?: string;
    created_at?: number;
    source_experiment_id?: string;
    notes?: string;
  } | null;
  archived_version_count?: number;
}

export interface WorkbenchMeta {
  app_name?: string;
  default_strategy?: string;
  single_tf_strategies?: string[];
  strategy_exec_tfs?: Record<string, string>;
  strategy_exec_tfs_multi?: Record<string, string[]>;
  strategies?: string[];
  pa_strategy_meta?: Record<string, StrategyMetaInfo>;
  strategy_risks?: Record<string, RiskSummary>;
  pa_champion?: PaChampionMeta;
  symbols?: SymbolMeta[];
  exec_timeframes?: string[];
  ctx_timeframes?: string[];
  risk?: RiskSummary;
  risk_presets?: Record<string, RiskPresetMeta>;
  risk_preset_order?: string[];
  strategy_profiles?: Record<string, Record<string, StrategyProfileMeta>>;
  strategy_profile_order?: string[];
}

export interface BacktestFormState {
  mode: BacktestMode;
  strategy: string;
  compareStrategies: string[];
  symbols: string[];
  exec_tf: string;
  ctx_tf: string;
  risk_level: RiskLevel;
  strategy_level: RiskLevel;
  data_mode: DataMode;
  days: number | null;
  initial_equity: number;
  save_db: boolean;
}

export interface ScenarioStats {
  scenario: string;
  trades: number;
  win_rate: number;
  expectancy_r: number;
  net_pnl: number;
  max_drawdown_r: number;
  avg_mfe_r: number;
  avg_mae_r: number;
}

export interface BacktestReport {
  run_id: string;
  strategy_id: string;
  timeframe_pair: string;
  total_bars: number;
  total_signals: number;
  approved_signals: number;
  rejected_signals: number;
  total_trades: number;
  win_rate: number;
  expectancy_r: number;
  profit_factor?: number | null;
  payoff_ratio?: number | null;
  max_drawdown_r: number;
  mfe_capture_ratio: number;
  ending_equity: number;
  return_pct: number;
  reject_reasons?: Record<string, number>;
  by_scenario?: ScenarioStats[];
  by_close_reason?: ScenarioStats[];
}

export interface StrategySplitEntry {
  strategy_id: string;
  timeframe_pair: string;
  in_sample: BacktestReport;
  out_of_sample: BacktestReport;
}

export interface SymbolBacktestBlock {
  symbol: string;
  bar_count: number;
  strategies: StrategySplitEntry[];
}

export interface BacktestResult {
  mode: BacktestMode;
  initial_equity: number;
  save_db: boolean;
  risk_level?: string | null;
  risk_config?: RiskSummary | null;
  strategy_level?: string | null;
  strategy_profile_params?: Record<string, any> | null;
  run_ids?: string[];
  symbols: SymbolBacktestBlock[];
}
