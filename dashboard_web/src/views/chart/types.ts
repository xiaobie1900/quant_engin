/** PA 图表复盘视图类型与纯函数工具(移植自旧版 view_chart.js)。 */

export type EnvFilter = "" | "BACKTEST" | "DEMO" | "MAINNET";
export type TimeframeOption = "5m" | "15m" | "1h" | "4h";
export type RunSortMode = "created_at" | "started_at";
export type AuditTab = "trades" | "signals" | "orders" | "experiments";
export type ExtraLineColorKey = "accent" | "bear" | "bull" | "warn";

export interface RunItem {
  run_id: string;
  env_mode: string;
  name: string;
  symbol: string;
  symbols?: string[];
  started_at: number;
  finished_at?: number | null;
  created_at?: number | null;
  params?: Record<string, any>;
  summary?: Record<string, any>;
  trade_count: number;
  signal_count: number;
  order_count: number;
  net_pnl: string;
  win_rate: number;
}

export interface ChartBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
}

export interface TradeItem {
  position_id: string;
  symbol: string;
  side: string;
  open_scenario: string;
  open_ts: number;
  close_ts: number;
  close_reason: string;
  gross_pnl?: string;
  total_fee?: string;
  net_pnl: string;
  entry_notional?: string | null;
  margin_used?: string | null;
  leverage?: string | null;
  margin_roi_pct?: string | null;
  realized_r: string;
  mfe_r: string;
  mae_r: string;
  strategy_id?: string | null;
  strategy_version?: string | null;
  timeframe_pair?: string | null;
  entry_rationale?: {
    signal?: { summary?: string };
    stop_loss?: { summary?: string };
    take_profit?: { summary?: string };
    signal_bar_score?: string | number;
  };
  exit_rationale?: { summary?: string };
  fee_r_cost?: string;
}

export interface SignalItem {
  signal_id: string;
  ts_event: number;
  symbol: string;
  source?: string;
  scenario_tag: string;
  risk_decision: string;
  reject_reason?: string | null;
  strategy_id?: string | null;
  strategy_version?: string | null;
  timeframe_pair?: string | null;
  signal_rationale?: {
    signal?: { summary?: string };
    stop_loss?: { summary?: string };
    take_profit?: { summary?: string };
  };
  plan?: {
    side?: string;
    entry_spec?: { order_type?: string; entry_price?: string | number };
    initial_stop_loss?: string | number;
    exit_policy?: { take_profit_price?: string | number };
    notes?: string;
  };
}

export interface OrderItem {
  client_order_id: string;
  position_id: string;
  symbol: string;
  side: string;
  purpose: string;
  order_type: string;
  quantity: string;
  ref_price?: string | null;
  notional_usdt?: string | null;
  price?: string | null;
  stop_price?: string | null;
  reduce_only?: boolean;
  ts_event: number;
  reason_code?: string | null;
  reason_detail?: string | null;
}

export interface HtfZone {
  role?: string;
  low: number | string;
  high: number | string;
  strength?: number | string;
  flipped?: boolean;
}

export interface SnapshotItem {
  snapshot_id: string;
  symbol: string;
  ts_event: number;
  regime: string;
  htf_zones?: HtfZone[];
  indicators?: Record<string, any>;
}

export interface RunDetail {
  run: {
    run_id: string;
    env_mode: string;
    name: string;
    symbol?: string;
    started_at?: number;
    finished_at?: number | null;
    params?: Record<string, any>;
    summary?: Record<string, any>;
  };
  available_symbols: string[];
  symbol: string;
  timeframe: string;
  bars: ChartBar[];
  trades: TradeItem[];
  signals: SignalItem[];
  orders: OrderItem[];
  fills?: any[];
  snapshots: SnapshotItem[];
}

export interface ExperimentItem {
  env_mode?: string;
  experiment_id: string;
  strategy_id: string;
  symbol: string;
  timeframe_pair: string;
  slice_mode: string;
  created_at: number;
  params?: Record<string, any>;
  is_metrics?: { expectancy_r?: number; trades?: number; [k: string]: any };
  oos_metrics?: { expectancy_r?: number; trades?: number; [k: string]: any };
  gate_passed?: boolean;
  gate_report?: { checks?: Array<{ name: string; passed: boolean; detail: string }> };
  status: string;
}

export interface ExtraPriceLine {
  price: number | string | null | undefined;
  colorKey: ExtraLineColorKey;
  title: string;
}

export type InspectorSelection =
  | { type: "trade"; trade: TradeItem; snapshot: SnapshotItem | null }
  | { type: "signal"; signal: SignalItem; snapshot: SnapshotItem | null }
  | { type: "order"; order: OrderItem; snapshot: SnapshotItem | null }
  | { type: "experiment"; experiment: ExperimentItem };

export interface FocusRange {
  startMs: number;
  endMs: number;
  seq: number;
}

const TF_STEP_MAP: Record<string, number> = {
  "1m": 60,
  "3m": 180,
  "5m": 300,
  "15m": 900,
  "30m": 1800,
  "1h": 3600,
  "4h": 14400,
  "1d": 86400,
};

/** 将毫秒时间戳对齐到指定周期的 K 线开盘秒级时间戳(UTC epoch sec)。 */
export function alignBarTime(tsMs: number, tf: string): number {
  const step = TF_STEP_MAP[tf] || 300;
  const sec = Math.floor(tsMs / 1000);
  return Math.floor(sec / step) * step;
}

/** 查找距离目标时间戳最近的上下文快照。 */
export function findClosestSnapshot(snapshots: SnapshotItem[] | undefined, tsMs: number): SnapshotItem | null {
  if (!snapshots || snapshots.length === 0) return null;
  let best = snapshots[0];
  let bestDiff = Math.abs(best.ts_event - tsMs);
  for (let i = 1; i < snapshots.length; i++) {
    const sn = snapshots[i];
    const diff = Math.abs(sn.ts_event - tsMs);
    if (diff < bestDiff) {
      best = sn;
      bestDiff = diff;
    }
  }
  return best;
}

/** DEMO / MAINNET 使用连续实录端点而非单次 run_id。 */
export function isContinuousEnv(env: EnvFilter): boolean {
  return env === "DEMO" || env === "MAINNET";
}

/** 按运行时间或行情区间排序运行记录(OOS 优先打破同时间戳平局)。 */
export function getSortedRuns(runs: RunItem[], sortMode: RunSortMode): RunItem[] {
  const list = [...runs];
  if (sortMode === "started_at") {
    list.sort((a, b) => (b.started_at || 0) - (a.started_at || 0));
  } else {
    list.sort((a, b) => {
      const diff = (b.created_at || b.started_at || 0) - (a.created_at || a.started_at || 0);
      if (diff !== 0) return diff;
      const aOos = a.params?.split_role === "OOS" ? 1 : 0;
      const bOos = b.params?.split_role === "OOS" ? 1 : 0;
      return bOos - aOos;
    });
  }
  return list;
}
