import { useMemo } from "react";
import { DataTable, type Column } from "@/components/DataTable";
import {
  toNum,
  type EventHorizonBreakdown,
  type EventSummary,
  type EventSymbolBreakdown,
} from "./types";

interface Props {
  summary: EventSummary;
}

/**
 * 分层拆解卡片：按周期 (5m / 15m) 与按 6 币种拆分事件表现。
 */
export function EcBreakdownCard({ summary }: Props) {
  const byHorizon = summary.by_horizon ?? [];
  const bySymbol = summary.by_symbol ?? [];

  const horizonCols = useMemo<Column<EventHorizonBreakdown>[]>(
    () => [
      {
        key: "horizon",
        header: "周期",
        sortValue: (h) => h.horizon,
        render: (h) => <span className="badge BACKTEST">{h.horizon}</span>,
      },
      {
        key: "trades",
        header: "笔数",
        className: "num",
        sortValue: (h) => toNum(h.trades),
        render: (h) => toNum(h.trades),
      },
      {
        key: "win_rate",
        header: "胜率",
        className: "num",
        sortValue: (h) => toNum(h.win_rate_pct),
        render: (h) => `${toNum(h.win_rate_pct).toFixed(1)}%`,
      },
      {
        key: "bare_ev",
        header: "裸EV",
        className: "num",
        sortValue: (h) => toNum(h.bare_ev_pct),
        render: (h) => {
          const ev = toNum(h.bare_ev_pct);
          return (
            <span className={ev >= 0 ? "pos" : "neg"}>
              {ev >= 0 ? "+" : ""}
              {ev.toFixed(2)}%
            </span>
          );
        },
      },
      {
        key: "net_pnl",
        header: "净盈亏",
        className: "num",
        sortValue: (h) => toNum(h.net_pnl_usdt),
        render: (h) => {
          const pnl = toNum(h.net_pnl_usdt);
          return (
            <span className={pnl >= 0 ? "pos" : "neg"}>
              {pnl >= 0 ? "+" : ""}
              {pnl.toFixed(2)}
            </span>
          );
        },
      },
    ],
    [],
  );

  const symbolCols = useMemo<Column<EventSymbolBreakdown>[]>(
    () => [
      {
        key: "symbol",
        header: "币种",
        className: "mono",
        sortValue: (b) => b.symbol,
        render: (b) => <span style={{ fontWeight: 600 }}>{b.symbol}</span>,
      },
      {
        key: "trades",
        header: "笔数",
        className: "num",
        sortValue: (b) => toNum(b.trades),
        render: (b) => toNum(b.trades),
      },
      {
        key: "win_rate",
        header: "胜率",
        className: "num",
        sortValue: (b) => toNum(b.win_rate_pct),
        render: (b) => `${toNum(b.win_rate_pct).toFixed(1)}%`,
      },
      {
        key: "bare_ev",
        header: "裸EV",
        className: "num",
        sortValue: (b) => toNum(b.bare_ev_pct),
        render: (b) => {
          const ev = toNum(b.bare_ev_pct);
          return (
            <span className={ev >= 0 ? "pos" : "neg"}>
              {ev >= 0 ? "+" : ""}
              {ev.toFixed(2)}%
            </span>
          );
        },
      },
      {
        key: "net_pnl",
        header: "净盈亏",
        className: "num",
        sortValue: (b) => toNum(b.net_pnl_usdt),
        render: (b) => {
          const pnl = toNum(b.net_pnl_usdt);
          return (
            <span className={pnl >= 0 ? "pos" : "neg"}>
              {pnl >= 0 ? "+" : ""}
              {pnl.toFixed(2)}
            </span>
          );
        },
      },
    ],
    [],
  );

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🧩 分层拆解 (5m/15m × 6币种)</div>
      </div>
      <div className="card-body ec-breakdown-body" id="ec-rev-breakdown">
        <div className="form-label" style={{ marginBottom: 4 }}>
          按周期拆分 (5m / 15m)
        </div>
        <div className="ec-breakdown-table-box" style={{ marginBottom: 10 }}>
          <DataTable
            rows={byHorizon}
            columns={horizonCols}
            rowKey={(h) => h.horizon}
            mobileCards={false}
            empty="-"
          />
        </div>

        <div className="form-label" style={{ marginBottom: 4 }}>
          按 6 币种拆分
        </div>
        <div className="ec-breakdown-table-box">
          <DataTable
            rows={bySymbol}
            columns={symbolCols}
            rowKey={(b) => b.symbol}
            mobileCards={false}
            empty="-"
          />
        </div>
      </div>
    </div>
  );
}
