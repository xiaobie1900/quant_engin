import { useMemo } from "react";
import { DataTable, type Column } from "@/components/DataTable";
import { fmtTs } from "@/lib/format";
import type {
  AuditTab,
  ExperimentItem,
  OrderItem,
  RunDetail,
  SignalItem,
  TradeItem,
} from "./types";

interface Props {
  tab: AuditTab;
  onTabChange: (tab: AuditTab) => void;
  searchQuery: string;
  onSearchChange: (q: string) => void;
  detail: RunDetail | null;
  experiments: ExperimentItem[];
  selectedKey: string | null;
  onSelectTrade: (trade: TradeItem, rowKey: string) => void;
  onSelectSignal: (signal: SignalItem, rowKey: string) => void;
  onSelectOrder: (order: OrderItem, rowKey: string) => void;
  onSelectExperiment: (exp: ExperimentItem, rowKey: string) => void;
  bottomHeight?: number;
}

function matchesQuery(item: unknown, q: string): boolean {
  if (!q) return true;
  return JSON.stringify(item).toLowerCase().includes(q);
}

/** 底部多 Tab 审计表(已平仓交易 / 信号审计 / 委托单 / 演进实验)，桌面表格 + 手机卡片自适应。 */
export function AuditTables({
  tab,
  onTabChange,
  searchQuery,
  onSearchChange,
  detail,
  experiments,
  selectedKey,
  onSelectTrade,
  onSelectSignal,
  onSelectOrder,
  onSelectExperiment,
  bottomHeight,
}: Props) {
  const q = searchQuery.trim().toLowerCase();

  const trades = useMemo(
    () => (detail?.trades ?? []).filter((t) => matchesQuery(t, q)),
    [detail?.trades, q],
  );
  const signals = useMemo(
    () => (detail?.signals ?? []).filter((s) => matchesQuery(s, q)),
    [detail?.signals, q],
  );
  const orders = useMemo(
    () => (detail?.orders ?? []).filter((o) => matchesQuery(o, q)),
    [detail?.orders, q],
  );
  const filteredExperiments = useMemo(
    () => experiments.filter((e) => matchesQuery(e, q)),
    [experiments, q],
  );

  const tradeColumns = useMemo<Column<TradeItem>[]>(
    () => [
      {
        key: "position_id",
        header: "ID",
        className: "mono",
        cardTitle: true,
        sortValue: (t) => t.position_id,
        render: (t) => t.position_id,
      },
      {
        key: "strategy_id",
        header: "策略/周期",
        className: "mono",
        sortValue: (t) => `${t.strategy_id || "pa_v1_mvp"} (${t.timeframe_pair || "5m+1h"})`,
        render: (t) => `${t.strategy_id || "pa_v1_mvp"} (${t.timeframe_pair || "5m+1h"})`,
      },
      {
        key: "side",
        header: "方向",
        cardBadge: true,
        sortValue: (t) => t.side,
        render: (t) => <span className={`badge ${t.side}`}>{t.side}</span>,
      },
      {
        key: "open_scenario",
        header: "场景",
        sortValue: (t) => t.open_scenario,
        render: (t) => t.open_scenario,
      },
      {
        key: "open_ts",
        header: "开仓时间",
        className: "mono",
        sortValue: (t) => t.open_ts,
        render: (t) => fmtTs(t.open_ts),
      },
      {
        key: "close_ts",
        header: "平仓时间",
        className: "mono",
        hideOnMobile: true,
        sortValue: (t) => t.close_ts,
        render: (t) => fmtTs(t.close_ts),
      },
      {
        key: "close_reason",
        header: "平仓原因",
        className: "mono",
        sortValue: (t) => t.close_reason,
        render: (t) => t.close_reason,
      },
      {
        key: "net_pnl",
        header: "净盈亏",
        className: "num",
        sortValue: (t) => Number(t.net_pnl),
        render: (t) => {
          const pnl = Number(t.net_pnl);
          return (
            <span className={pnl >= 0 ? "pos" : "neg"}>
              {pnl >= 0 ? "+" : ""}
              {pnl.toFixed(2)}
            </span>
          );
        },
      },
      {
        key: "margin_roi_pct",
        header: "保证金收益率",
        className: "num",
        sortValue: (t) =>
          t.margin_roi_pct !== null && t.margin_roi_pct !== undefined ? Number(t.margin_roi_pct) : null,
        render: (t) => {
          const hasRoi =
            t.margin_roi_pct !== null &&
            t.margin_roi_pct !== undefined &&
            !Number.isNaN(Number(t.margin_roi_pct));
          const roiVal = hasRoi ? Number(t.margin_roi_pct) : null;
          const roiCls = roiVal !== null ? (roiVal >= 0 ? "pos" : "neg") : "muted";
          const roiText = roiVal !== null ? `${roiVal >= 0 ? "+" : ""}${roiVal.toFixed(2)}%` : "-";
          const roiTitle = t.margin_used
            ? `占用保证金 ${t.margin_used} U (${t.leverage || "5"}x)`
            : "无开仓成交记录";
          return (
            <span className={roiCls} title={roiTitle}>
              {roiText}
            </span>
          );
        },
      },
      {
        key: "realized_r",
        header: "实现 R",
        className: "num",
        sortValue: (t) => Number(t.realized_r),
        render: (t) => {
          const pnl = Number(t.net_pnl);
          const r = Number(t.realized_r);
          return (
            <span className={pnl >= 0 ? "pos" : "neg"}>
              {r >= 0 ? "+" : ""}
              {r.toFixed(2)}R
            </span>
          );
        },
      },
      {
        key: "mfe_r",
        header: "MFE",
        className: "num",
        hideOnMobile: true,
        sortValue: (t) => Number(t.mfe_r),
        render: (t) => `+${Number(t.mfe_r).toFixed(2)}R`,
      },
      {
        key: "mae_r",
        header: "MAE",
        className: "num",
        hideOnMobile: true,
        sortValue: (t) => Number(t.mae_r),
        render: (t) => `${Number(t.mae_r).toFixed(2)}R`,
      },
      {
        key: "rationale",
        header: "开仓理由摘要",
        hideOnMobile: true,
        sortValue: (t) => t.entry_rationale?.signal?.summary || "",
        render: (t) => {
          const ratSummary = t.entry_rationale?.signal?.summary || "-";
          return (
            <span title={ratSummary}>
              {ratSummary.slice(0, 40)}
              {ratSummary.length > 40 ? "..." : ""}
            </span>
          );
        },
      },
    ],
    [],
  );

  const signalColumns = useMemo<Column<SignalItem>[]>(
    () => [
      {
        key: "ts_event",
        header: "时间",
        className: "mono",
        cardTitle: true,
        sortValue: (s) => s.ts_event,
        render: (s) => fmtTs(s.ts_event),
      },
      {
        key: "strategy_id",
        header: "策略",
        className: "mono",
        sortValue: (s) => s.strategy_id || "pa_v1_mvp",
        render: (s) => s.strategy_id || "pa_v1_mvp",
      },
      {
        key: "scenario_tag",
        header: "场景",
        sortValue: (s) => s.scenario_tag,
        render: (s) => s.scenario_tag,
      },
      {
        key: "side",
        header: "方向",
        sortValue: (s) => s.plan?.side || "",
        render: (s) => <span className={`badge ${s.plan?.side || ""}`}>{s.plan?.side || "-"}</span>,
      },
      {
        key: "entry_plan",
        header: "入场计划",
        className: "mono",
        sortValue: (s) =>
          s.plan?.entry_spec ? `${s.plan.entry_spec.order_type} @ ${s.plan.entry_spec.entry_price}` : "",
        render: (s) =>
          s.plan?.entry_spec ? `${s.plan.entry_spec.order_type} @ ${s.plan.entry_spec.entry_price}` : "-",
      },
      {
        key: "initial_stop_loss",
        header: "初始止损",
        className: "num",
        hideOnMobile: true,
        sortValue: (s) => (s.plan?.initial_stop_loss != null ? Number(s.plan.initial_stop_loss) : null),
        render: (s) => s.plan?.initial_stop_loss ?? "-",
      },
      {
        key: "risk_decision",
        header: "风控审批",
        cardBadge: true,
        sortValue: (s) => s.risk_decision,
        render: (s) => <span className={`badge ${s.risk_decision}`}>{s.risk_decision}</span>,
      },
      {
        key: "reject_reason",
        header: "拒绝原因",
        sortValue: (s) => s.reject_reason || "",
        render: (s) => s.reject_reason || "-",
      },
      {
        key: "rationale",
        header: "决策理由",
        hideOnMobile: true,
        sortValue: (s) => s.signal_rationale?.signal?.summary || s.plan?.notes || "",
        render: (s) => {
          const ratSummary = s.signal_rationale?.signal?.summary || s.plan?.notes || "-";
          return (
            <span title={ratSummary}>
              {ratSummary.slice(0, 42)}
              {ratSummary.length > 42 ? "..." : ""}
            </span>
          );
        },
      },
    ],
    [],
  );

  const orderColumns = useMemo<Column<OrderItem>[]>(
    () => [
      {
        key: "ts_event",
        header: "时间",
        className: "mono",
        cardTitle: true,
        sortValue: (o) => o.ts_event,
        render: (o) => fmtTs(o.ts_event),
      },
      {
        key: "client_order_id",
        header: "ClientOrderId",
        className: "mono",
        hideOnMobile: true,
        sortValue: (o) => o.client_order_id,
        render: (o) => o.client_order_id,
      },
      {
        key: "position_id",
        header: "PositionId",
        className: "mono",
        hideOnMobile: true,
        sortValue: (o) => o.position_id,
        render: (o) => o.position_id,
      },
      {
        key: "side",
        header: "方向",
        cardBadge: true,
        sortValue: (o) => o.side,
        render: (o) => <span className={`badge ${o.side}`}>{o.side}</span>,
      },
      {
        key: "purpose",
        header: "用途",
        className: "mono",
        sortValue: (o) => o.purpose,
        render: (o) => o.purpose,
      },
      {
        key: "order_type",
        header: "类型",
        className: "mono",
        sortValue: (o) => o.order_type,
        render: (o) => o.order_type,
      },
      {
        key: "notional_usdt",
        header: "数量 (U)",
        className: "num",
        sortValue: (o) =>
          o.notional_usdt !== null && o.notional_usdt !== undefined ? Number(o.notional_usdt) : null,
        render: (o) => {
          const hasUsdt =
            o.notional_usdt !== null &&
            o.notional_usdt !== undefined &&
            !Number.isNaN(Number(o.notional_usdt));
          const usdtText = hasUsdt ? `${Number(o.notional_usdt).toFixed(2)} U` : "-";
          const qtyTitle = `币本位数量: ${o.quantity}${o.ref_price ? ` · 参考价 ${o.ref_price}` : ""}`;
          return <span title={qtyTitle}>{usdtText}</span>;
        },
      },
      {
        key: "price",
        header: "价格/触发价",
        className: "num",
        sortValue: (o) => (o.price || o.stop_price ? Number(o.price || o.stop_price) : null),
        render: (o) => o.price || o.stop_price || "MARKET",
      },
      {
        key: "reason_code",
        header: "触发码",
        className: "mono",
        sortValue: (o) => o.reason_code || "",
        render: (o) => o.reason_code || "-",
      },
      {
        key: "reason_detail",
        header: "订单理由",
        hideOnMobile: true,
        sortValue: (o) => o.reason_detail || "",
        render: (o) => (
          <span title={o.reason_detail || ""}>{(o.reason_detail || "-").slice(0, 38)}</span>
        ),
      },
    ],
    [],
  );

  const experimentColumns = useMemo<Column<ExperimentItem>[]>(
    () => [
      {
        key: "created_at",
        header: "时间",
        className: "mono",
        sortValue: (e) => e.created_at,
        render: (e) => fmtTs(e.created_at),
      },
      {
        key: "experiment_id",
        header: "实验 ID",
        className: "mono",
        cardTitle: true,
        sortValue: (e) => e.experiment_id,
        render: (e) => e.experiment_id,
      },
      {
        key: "strategy_id",
        header: "策略",
        className: "mono",
        sortValue: (e) => e.strategy_id,
        render: (e) => e.strategy_id,
      },
      {
        key: "symbol",
        header: "标的",
        className: "mono",
        sortValue: (e) => e.symbol,
        render: (e) => e.symbol,
      },
      {
        key: "timeframe_pair",
        header: "周期对",
        className: "mono",
        sortValue: (e) => e.timeframe_pair,
        render: (e) => e.timeframe_pair,
      },
      {
        key: "slice_mode",
        header: "背景模式",
        className: "mono",
        hideOnMobile: true,
        sortValue: (e) => e.slice_mode,
        render: (e) => e.slice_mode,
      },
      {
        key: "is_exp",
        header: "IS Exp(R)",
        className: "num",
        sortValue: (e) => Number(e.is_metrics?.expectancy_r ?? 0),
        render: (e) => {
          const isExp = Number(e.is_metrics?.expectancy_r ?? 0);
          return (
            <span className={isExp >= 0 ? "pos" : "neg"}>
              {isExp >= 0 ? "+" : ""}
              {isExp.toFixed(3)}R
            </span>
          );
        },
      },
      {
        key: "oos_exp",
        header: "OOS Exp(R)",
        className: "num",
        sortValue: (e) => Number(e.oos_metrics?.expectancy_r ?? 0),
        render: (e) => {
          const oosExp = Number(e.oos_metrics?.expectancy_r ?? 0);
          return (
            <span className={oosExp >= 0 ? "pos" : "neg"}>
              {oosExp >= 0 ? "+" : ""}
              {oosExp.toFixed(3)}R
            </span>
          );
        },
      },
      {
        key: "oos_trades",
        header: "OOS 笔数",
        className: "num",
        sortValue: (e) => Number(e.oos_metrics?.trades ?? 0),
        render: (e) => e.oos_metrics?.trades ?? 0,
      },
      {
        key: "status",
        header: "闸门状态",
        cardBadge: true,
        sortValue: (e) => e.status,
        render: (e) => (
          <span className={`badge ${e.gate_passed ? "APPROVED" : "REJECTED"}`}>{e.status}</span>
        ),
      },
    ],
    [],
  );

  const tradeCount = detail?.trades.length ?? 0;
  const signalCount = detail?.signals.length ?? 0;
  const orderCount = detail?.orders.length ?? 0;
  const expCount = experiments.length;

  return (
    <div
      className="audit-bottom"
      id="audit-bottom"
      style={bottomHeight ? { flex: `0 0 ${bottomHeight}px` } : undefined}
    >
      <div className="audit-header">
        <div className="segmented" id="chart-audit-tabs">
          <button
            type="button"
            className={tab === "trades" ? "active" : ""}
            onClick={() => onTabChange("trades")}
          >
            已平仓交易 (<span>{tradeCount}</span>)
          </button>
          <button
            type="button"
            className={tab === "signals" ? "active" : ""}
            onClick={() => onTabChange("signals")}
          >
            信号审计 (<span>{signalCount}</span>)
          </button>
          <button
            type="button"
            className={tab === "orders" ? "active" : ""}
            onClick={() => onTabChange("orders")}
          >
            委托单 (<span>{orderCount}</span>)
          </button>
          <button
            type="button"
            className={tab === "experiments" ? "active" : ""}
            onClick={() => onTabChange("experiments")}
          >
            演进实验 (<span>{expCount}</span>)
          </button>
        </div>

        <input
          type="text"
          id="audit-search-input"
          className="audit-search"
          placeholder="过滤关键字 (场景/原因/ID)..."
          value={searchQuery}
          onChange={(e) => onSearchChange(e.target.value)}
        />
      </div>

      {!detail && tab !== "experiments" ? (
        <div className="empty-state">暂无运行记录，请先在「回测实验台」运行回测。</div>
      ) : tab === "trades" ? (
        <DataTable
          key="trades"
          rows={trades}
          columns={tradeColumns}
          rowKey={(t, i) => `trade:${t.position_id}:${t.open_ts}:${i}`}
          selectedKey={selectedKey}
          onRowClick={(t, i) => onSelectTrade(t, `trade:${t.position_id}:${t.open_ts}:${i}`)}
          empty="暂无匹配的平仓交易记录"
        />
      ) : tab === "signals" ? (
        <DataTable
          key="signals"
          rows={signals}
          columns={signalColumns}
          rowKey={(s, i) => `signal:${s.signal_id}:${s.ts_event}:${i}`}
          selectedKey={selectedKey}
          onRowClick={(s, i) => onSelectSignal(s, `signal:${s.signal_id}:${s.ts_event}:${i}`)}
          empty="暂无匹配的信号记录"
        />
      ) : tab === "orders" ? (
        <DataTable
          key="orders"
          rows={orders}
          columns={orderColumns}
          rowKey={(o, i) => `order:${o.client_order_id}:${o.ts_event}:${i}`}
          selectedKey={selectedKey}
          onRowClick={(o, i) => onSelectOrder(o, `order:${o.client_order_id}:${o.ts_event}:${i}`)}
          empty="暂无匹配的委托记录"
        />
      ) : (
        <DataTable
          key="experiments"
          rows={filteredExperiments}
          columns={experimentColumns}
          rowKey={(e, i) => `experiment:${e.experiment_id}:${i}`}
          selectedKey={selectedKey}
          onRowClick={(e, i) => onSelectExperiment(e, `experiment:${e.experiment_id}:${i}`)}
          empty="暂无演进实验记录（可在「自动演进」中心运行生成）"
        />
      )}
    </div>
  );
}
