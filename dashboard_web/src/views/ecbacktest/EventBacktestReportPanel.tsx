import { DataTable, type Column } from "@/components/DataTable";
import type { EventBacktestReportPayload, EventHorizonStat, EventSymbolStat } from "./types";

function fmtNum(v: number | null | undefined, digits = 2, suffix = ""): string {
  if (v == null || !Number.isFinite(v)) return "-";
  return `${v.toFixed(digits)}${suffix}`;
}

function fmtSigned(v: number | null | undefined, digits = 2, suffix = ""): string {
  if (v == null || !Number.isFinite(v)) return "-";
  return `${v >= 0 ? "+" : ""}${v.toFixed(digits)}${suffix}`;
}

function signClass(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "";
  return v >= 0 ? "pos" : "neg";
}

const HORIZON_COLUMNS: Column<EventHorizonStat>[] = [
  {
    key: "horizon",
    header: "周期",
    cardTitle: true,
    sortValue: (h) => h.horizon,
    render: (h) => <span className="badge BACKTEST">{h.horizon}</span>,
  },
  {
    key: "trades",
    header: "笔数",
    className: "num",
    sortValue: (h) => h.trades,
    render: (h) => h.trades,
  },
  {
    key: "win_rate_pct",
    header: "胜率",
    className: "num",
    sortValue: (h) => h.win_rate_pct,
    render: (h) => fmtNum(h.win_rate_pct, 2, "%"),
  },
  {
    key: "bare_ev_pct",
    header: "裸EV",
    className: "num",
    sortValue: (h) => h.bare_ev_pct,
    render: (h) => <span className={signClass(h.bare_ev_pct)}>{fmtSigned(h.bare_ev_pct, 2, "%")}</span>,
  },
  {
    key: "net_pnl_usdt",
    header: "净盈亏",
    className: "num",
    cardBadge: true,
    sortValue: (h) => h.net_pnl_usdt,
    render: (h) => <span className={signClass(h.net_pnl_usdt)}>{fmtSigned(h.net_pnl_usdt, 2, " U")}</span>,
  },
];

const SYMBOL_COLUMNS: Column<EventSymbolStat>[] = [
  {
    key: "symbol",
    header: "币种",
    className: "mono",
    cardTitle: true,
    sortValue: (b) => b.symbol,
    render: (b) => <span style={{ fontWeight: 600 }}>{b.symbol}</span>,
  },
  {
    key: "trades",
    header: "笔数",
    className: "num",
    sortValue: (b) => b.trades,
    render: (b) => b.trades,
  },
  {
    key: "win_rate_pct",
    header: "胜率",
    className: "num",
    sortValue: (b) => b.win_rate_pct,
    render: (b) => fmtNum(b.win_rate_pct, 2, "%"),
  },
  {
    key: "bare_ev_pct",
    header: "裸EV",
    className: "num",
    sortValue: (b) => b.bare_ev_pct,
    render: (b) => <span className={signClass(b.bare_ev_pct)}>{fmtSigned(b.bare_ev_pct, 2, "%")}</span>,
  },
  {
    key: "net_pnl_usdt",
    header: "净盈亏",
    className: "num",
    cardBadge: true,
    sortValue: (b) => b.net_pnl_usdt,
    render: (b) => <span className={signClass(b.net_pnl_usdt)}>{fmtSigned(b.net_pnl_usdt, 2, " U")}</span>,
  },
];

interface Props {
  report: EventBacktestReportPayload | null;
  onJumpToReview: (runId: string) => void;
}

export function EventBacktestReportPanel({ report, onJumpToReview }: Props) {
  if (!report) {
    return (
      <div className="report-stack" id="ec-bt-report-panel">
        <div className="card">
          <div className="empty-state">
            配置左侧事件合约参数并点击 <strong>「开始运行事件合约回测」</strong>，后台将在独立{" "}
            <code>event_backtest.db</code> 中以会话隔离方式记录回测结果，并输出 4 项实盘验收红线与 6
            币种绩效明细。
          </div>
        </div>
      </div>
    );
  }

  const redlines = report.redlines ?? [];
  const byHorizon = report.by_horizon ?? [];
  const bySymbol = report.by_symbol ?? [];

  return (
    <div className="report-stack" id="ec-bt-report-panel">
      <div className="card">
        <div className="card-header">
          <div className="card-title">
            <span>🎯 事件合约回测报告</span>
            <span className="badge BACKTEST">
              {report.horizon_mode} · {report.span_days}d
            </span>
            <span className={`badge ${report.all_redlines_passed ? "PASS" : "FAIL"}`}>
              {report.all_redlines_passed ? "4/4 红线通过" : "未全部通过"}
            </span>
          </div>
          {report.save_db && report.run_id ? (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              id="ec-bt-jump-review"
              onClick={() => onJumpToReview(report.run_id!)}
            >
              📊 打开事件深度复盘
            </button>
          ) : (
            <span className="muted mono" style={{ fontSize: 11 }}>
              未落盘
            </span>
          )}
        </div>

        <div className="card-body">
          <div className="metric-grid">
            <div className="metric-box">
              <div className="k">期末权益</div>
              <div className="v">{fmtNum(report.ending_equity, 2, " U")}</div>
            </div>
            <div className="metric-box">
              <div className="k">30日等效收益</div>
              <div className={`v ${signClass(report.return_30d_equiv_pct)}`}>
                {fmtSigned(report.return_30d_equiv_pct, 2, "%")}
              </div>
            </div>
            <div className="metric-box">
              <div className="k">交易笔数 / 胜率</div>
              <div className="v">
                {report.total_trades ?? 0} 笔 · {fmtNum(report.win_rate_pct, 2, "%")}
              </div>
            </div>
            <div className="metric-box">
              <div className="k">裸等额 EV</div>
              <div className={`v ${signClass(report.bare_ev_pct)}`}>
                {fmtSigned(report.bare_ev_pct, 2, "%")}
              </div>
            </div>
            <div className="metric-box">
              <div className="k">MaxDD / MC95</div>
              <div className="v neg">
                {fmtNum(report.max_drawdown_pct, 2, "%")} / {fmtNum(report.mc95_max_drawdown_pct, 2, "%")}
              </div>
            </div>
            <div className="metric-box">
              <div className="k">Brier / ECE</div>
              <div className="v mono">
                {fmtNum(report.brier_score, 4)} / {fmtNum(report.ece_calibration, 4)}
              </div>
            </div>
          </div>

          <div className="ec-bt-redline-section">
            <div className="form-label">4 项实盘验收红线体检</div>
            {redlines.length === 0 ? (
              <div className="muted" style={{ fontSize: 12, padding: "6px 0" }}>
                暂无红线评估项
              </div>
            ) : (
              redlines.map((r, idx) => (
                <div key={`${r.name}-${idx}`} className="ec-bt-redline-row">
                  <div className="ec-bt-redline-left">
                    <span className={`badge ${r.passed ? "OK" : "FAIL"}`}>
                      {r.passed ? "PASS" : "FAIL"}
                    </span>
                    <span>{r.name}</span>
                  </div>
                  <span className="mono ec-bt-redline-detail">{r.detail}</span>
                </div>
              ))
            )}
          </div>

          <div className="ec-bt-tables-grid">
            <div className="ec-bt-table-section">
              <div className="form-label">分周期统计 (5m / 15m)</div>
              <div className="ec-bt-table-box">
                <DataTable
                  rows={byHorizon}
                  columns={HORIZON_COLUMNS}
                  rowKey={(h) => h.horizon}
                  empty="暂无分周期交易统计"
                />
              </div>
            </div>

            <div className="ec-bt-table-section">
              <div className="form-label">
                {bySymbol.length > 0 ? `${bySymbol.length} 币种绩效明细` : "币种绩效明细"}
              </div>
              <div className="ec-bt-table-box">
                <DataTable
                  rows={bySymbol}
                  columns={SYMBOL_COLUMNS}
                  rowKey={(b) => b.symbol}
                  empty="暂无分币种交易明细"
                />
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
