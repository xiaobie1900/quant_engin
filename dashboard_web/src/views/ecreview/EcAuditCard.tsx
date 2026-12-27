import { useMemo } from "react";
import { DataTable, type Column } from "@/components/DataTable";
import { Segmented, type SegOption } from "@/components/Segmented";
import { fmtTs, fmtTsUtc } from "@/lib/format";
import {
  toNum,
  type EcAuditTab,
  type EventSignalItem,
  type EventTradeItem,
} from "./types";

interface Props {
  tab: EcAuditTab;
  onTabChange: (tab: EcAuditTab) => void;
  searchQuery: string;
  onSearchChange: (q: string) => void;
  trades: EventTradeItem[];
  signals: EventSignalItem[];
  selectedTradeKey: string | null;
  onSelectTrade: (trade: EventTradeItem, rowKey: string) => void;
}

/**
 * EC 事件审计卡片：
 * - 已结算事件 (13 列，默认按时间倒序展示，点击联动单窗 1m K 线检查器)
 * - 信号审计 (9 列，展示模型胜率 / 盘口隐含 / 净EV / 决策 / 原因摘要)
 * - 基于 DataTable 在手机端(≤768px)自动切换卡片模式
 */
export function EcAuditCard({
  tab,
  onTabChange,
  searchQuery,
  onSearchChange,
  trades,
  signals,
  selectedTradeKey,
  onSelectTrade,
}: Props) {
  const q = searchQuery.trim().toLowerCase();

  const filteredTrades = useMemo(() => {
    const matched = trades.filter(
      (t) =>
        !q ||
        `${t.symbol} ${t.horizon_tag} ${t.outcome} ${t.close_reason} ${t.trade_id}`
          .toLowerCase()
          .includes(q),
    );
    // 与旧版一致：最新结算窗口排在最前
    return matched.slice().reverse();
  }, [trades, q]);

  const filteredSignals = useMemo(
    () =>
      signals.filter(
        (s) =>
          !q ||
          `${s.symbol} ${s.horizon_tag} ${s.outcome} ${s.decision} ${s.reject_reason || ""} ${s.rationale_summary || ""}`
            .toLowerCase()
            .includes(q),
      ),
    [signals, q],
  );

  const tabOptions = useMemo<SegOption<EcAuditTab>[]>(
    () => [
      {
        value: "trades",
        label: (
          <>
            已结算事件 (<span id="ec-cnt-trades">{trades.length}</span>)
          </>
        ),
      },
      {
        value: "signals",
        label: (
          <>
            信号审计 (<span id="ec-cnt-signals">{signals.length}</span>)
          </>
        ),
      },
    ],
    [trades.length, signals.length],
  );

  const tradeColumns = useMemo<Column<EventTradeItem>[]>(
    () => [
      {
        key: "window_start_ts",
        header: "窗口开始 (北京时间)",
        className: "mono",
        sortValue: (t) => t.window_start_ts,
        render: (t) => <span title={fmtTsUtc(t.window_start_ts)}>{fmtTs(t.window_start_ts)}</span>,
      },
      {
        key: "symbol",
        header: "币种",
        className: "mono",
        cardTitle: true,
        sortValue: (t) => t.symbol,
        render: (t) => <span style={{ fontWeight: 600 }}>{t.symbol}</span>,
      },
      {
        key: "horizon_tag",
        header: "周期",
        sortValue: (t) => t.horizon_tag,
        render: (t) => <span className="badge BACKTEST">{t.horizon_tag}</span>,
      },
      {
        key: "outcome",
        header: "方向",
        cardBadge: true,
        sortValue: (t) => t.outcome,
        render: (t) => (
          <span className={`badge ${t.outcome === "UP" ? "APPROVED" : "FAIL"}`}>{t.outcome}</span>
        ),
      },
      {
        key: "model_prob_win",
        header: "预测胜率",
        className: "num",
        sortValue: (t) => toNum(t.model_prob_win),
        render: (t) => `${toNum(t.model_prob_win).toFixed(1)}%`,
      },
      {
        key: "entry_price",
        header: "买入价",
        className: "num mono",
        sortValue: (t) => toNum(t.entry_price),
        render: (t) => t.entry_price,
      },
      {
        key: "exit_price",
        header: "结算价",
        className: "num mono",
        sortValue: (t) => toNum(t.exit_price),
        render: (t) => t.exit_price,
      },
      {
        key: "stake_usdt",
        header: "投入 (U)",
        className: "num",
        sortValue: (t) => toNum(t.stake_usdt),
        render: (t) => toNum(t.stake_usdt).toFixed(2),
      },
      {
        key: "fee_usdt",
        header: "手续费",
        className: "num muted",
        hideOnMobile: true,
        sortValue: (t) => toNum(t.fee_usdt),
        render: (t) => toNum(t.fee_usdt).toFixed(2),
      },
      {
        key: "net_pnl_usdt",
        header: "净盈亏",
        className: "num",
        sortValue: (t) => toNum(t.net_pnl_usdt),
        render: (t) => {
          const pnl = toNum(t.net_pnl_usdt);
          return (
            <span className={pnl >= 0 ? "pos" : "neg"}>
              {pnl >= 0 ? "+" : ""}
              {pnl.toFixed(2)}
            </span>
          );
        },
      },
      {
        key: "roi_on_stake",
        header: "ROI",
        className: "num",
        sortValue: (t) => toNum(t.roi_on_stake),
        render: (t) => {
          const roi = toNum(t.roi_on_stake);
          return (
            <span className={roi >= 0 ? "pos" : "neg"}>
              {roi >= 0 ? "+" : ""}
              {roi.toFixed(1)}%
            </span>
          );
        },
      },
      {
        key: "close_reason",
        header: "结算原因",
        className: "mono",
        sortValue: (t) => t.close_reason,
        render: (t) => t.close_reason,
      },
      {
        key: "equity_after",
        header: "权益",
        className: "num mono",
        hideOnMobile: true,
        sortValue: (t) => toNum(t.equity_after),
        render: (t) => toNum(t.equity_after).toFixed(2),
      },
    ],
    [],
  );

  const signalColumns = useMemo<Column<EventSignalItem>[]>(
    () => [
      {
        key: "ts_event",
        header: "时间 (北京时间)",
        className: "mono",
        sortValue: (s) => s.ts_event,
        render: (s) => <span title={fmtTsUtc(s.ts_event)}>{fmtTs(s.ts_event)}</span>,
      },
      {
        key: "symbol",
        header: "币种",
        className: "mono",
        cardTitle: true,
        sortValue: (s) => s.symbol,
        render: (s) => <span style={{ fontWeight: 600 }}>{s.symbol}</span>,
      },
      {
        key: "horizon_tag",
        header: "周期",
        sortValue: (s) => s.horizon_tag,
        render: (s) => <span className="badge BACKTEST">{s.horizon_tag}</span>,
      },
      {
        key: "outcome",
        header: "方向",
        sortValue: (s) => s.outcome,
        render: (s) => (
          <span className={`badge ${s.outcome === "UP" ? "APPROVED" : "FAIL"}`}>{s.outcome}</span>
        ),
      },
      {
        key: "model_prob_win",
        header: "模型胜率",
        className: "num",
        sortValue: (s) => toNum(s.model_prob_win),
        render: (s) => `${toNum(s.model_prob_win).toFixed(1)}%`,
      },
      {
        key: "market_implied_prob",
        header: "盘口隐含",
        className: "num",
        sortValue: (s) => toNum(s.market_implied_prob),
        render: (s) => `${toNum(s.market_implied_prob).toFixed(1)}%`,
      },
      {
        key: "net_ev_per_share",
        header: "净EV",
        className: "num",
        sortValue: (s) => toNum(s.net_ev_per_share),
        render: (s) => {
          const ev = toNum(s.net_ev_per_share);
          return (
            <span className={ev >= 0 ? "pos" : "neg"}>
              {ev >= 0 ? "+" : ""}
              {ev.toFixed(2)}%
            </span>
          );
        },
      },
      {
        key: "decision",
        header: "决策",
        cardBadge: true,
        sortValue: (s) => s.decision,
        render: (s) => (
          <span className={`badge ${s.decision === "APPROVED" ? "APPROVED" : "FAIL"}`}>
            {s.decision}
          </span>
        ),
      },
      {
        key: "reason",
        header: "原因 / 摘要",
        className: "muted",
        render: (s) => s.reject_reason || s.rationale_summary || "-",
      },
    ],
    [],
  );

  const tradeRowKey = (t: EventTradeItem, idx: number) =>
    t.trade_id || `${t.symbol}_${t.window_start_ts}_${idx}`;

  return (
    <div className="card">
      <div className="card-header ec-audit-header">
        <Segmented
          id="ec-rev-tab-seg"
          value={tab}
          options={tabOptions}
          onChange={onTabChange}
          ariaLabel="事件审计表切换"
        />
        <input
          type="text"
          id="ec-rev-search"
          className="audit-search"
          placeholder="过滤币种/周期/方向/原因..."
          value={searchQuery}
          onChange={(e) => onSearchChange(e.target.value)}
        />
      </div>

      <div className="ec-audit-card-body" id="ec-rev-table-wrap">
        {tab === "trades" ? (
          <DataTable
            rows={filteredTrades}
            columns={tradeColumns}
            rowKey={tradeRowKey}
            selectedKey={selectedTradeKey}
            onRowClick={(t, idx) => onSelectTrade(t, tradeRowKey(t, idx))}
            empty="当前条件下暂无事件合约交易记录"
          />
        ) : (
          <DataTable
            rows={filteredSignals}
            columns={signalColumns}
            rowKey={(s, idx) => s.signal_id || `${s.symbol}_${s.ts_event}_${idx}`}
            empty="暂无信号审计记录（Shadow/Live 实时运行时自动记录每次窗口评估）"
          />
        )}
      </div>
    </div>
  );
}
