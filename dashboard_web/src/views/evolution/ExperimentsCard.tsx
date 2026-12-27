import { Column, DataTable } from "@/components/DataTable";
import { fmtTs } from "@/lib/format";
import { ExperimentItem, fmtFixed } from "./types";

interface Props {
  items: ExperimentItem[];
  isLoading: boolean;
  error: Error | null;
  onRefresh: () => void | Promise<unknown>;
}

function readExpR(metrics: Record<string, unknown> | undefined): number | null {
  if (!metrics) return null;
  const raw = metrics.expectancy_r;
  if (raw === null || raw === undefined || raw === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

/** 历史演进实验记录 (/api/experiments)，便于在演进工作台内直接回顾历次 WFO 试验与闸门状态。 */
export function ExperimentsCard({ items, isLoading, error, onRefresh }: Props) {
  const columns: Column<ExperimentItem>[] = [
    {
      key: "created_at",
      header: "创建时间",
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
      header: "周期",
      className: "mono",
      sortValue: (e) => e.timeframe_pair,
      render: (e) => e.timeframe_pair,
    },
    {
      key: "slice_mode",
      header: "切片模式",
      className: "mono",
      hideOnMobile: true,
      sortValue: (e) => e.slice_mode,
      render: (e) => e.slice_mode,
    },
    {
      key: "is_exp",
      header: "IS Exp(R)",
      className: "num",
      sortValue: (e) => readExpR(e.is_metrics),
      render: (e) => {
        const v = readExpR(e.is_metrics);
        if (v === null) return "-";
        return <span className={v >= 0 ? "pos" : "neg"}>{fmtFixed(v, 3, true)}R</span>;
      },
    },
    {
      key: "oos_exp",
      header: "OOS Exp(R)",
      className: "num",
      sortValue: (e) => readExpR(e.oos_metrics),
      render: (e) => {
        const v = readExpR(e.oos_metrics);
        if (v === null) return "-";
        return <span className={v >= 0 ? "pos" : "neg"}>{fmtFixed(v, 3, true)}R</span>;
      },
    },
    {
      key: "gate_passed",
      header: "闸门",
      cardBadge: true,
      sortValue: (e) => (e.gate_passed ? 1 : 0),
      render: (e) => (
        <span className={`badge ${e.gate_passed ? "PASS" : "FAIL"}`}>
          {e.gate_passed ? "PASS" : "FAIL"}
        </span>
      ),
    },
    {
      key: "status",
      header: "状态",
      hideOnMobile: true,
      sortValue: (e) => e.status,
      render: (e) => <span className={`badge ${e.status}`}>{e.status}</span>,
    },
  ];

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🧪 历史演进实验记录 (experiments)</div>
        <button
          type="button"
          className="btn btn-sm"
          id="evo-refresh-exp"
          onClick={() => onRefresh()}
          disabled={isLoading}
        >
          ↻ 刷新实验
        </button>
      </div>
      <div className="card-body" style={{ padding: 0 }}>
        {error ? (
          <div className="empty-state neg">加载实验记录失败: {error.message}</div>
        ) : isLoading && items.length === 0 ? (
          <div className="empty-state" style={{ padding: 20 }}>
            加载实验记录中…
          </div>
        ) : (
          <DataTable
            rows={items}
            columns={columns}
            rowKey={(e) => `${e.env_mode ?? "bt"}-${e.experiment_id}`}
            empty="暂无历史演进实验记录"
            maxHeight={260}
          />
        )}
      </div>
    </div>
  );
}
