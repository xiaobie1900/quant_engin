import { useMemo } from "react";
import { Column, DataTable } from "@/components/DataTable";
import { fmtTs } from "@/lib/format";
import { EventExperimentItem, fmtPct, fmtSignedPct, isFiniteNum } from "./types";

interface Props {
  experiments: EventExperimentItem[];
  selectedId: string | null;
  isLoading: boolean;
  error: Error | null;
  onRefresh: () => void;
  onSelect: (exp: EventExperimentItem) => void;
}

/**
 * 历史演进实验记录表 (GET /api/event/experiments)。
 * 点击任意实验行可在上方验收结果面板查看对应 DEV / Holdout 指标与 4 项红线。
 */
export function EventExperimentsCard({
  experiments,
  selectedId,
  isLoading,
  error,
  onRefresh,
  onSelect,
}: Props) {
  const columns = useMemo<Column<EventExperimentItem>[]>(
    () => [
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
        key: "horizon_track",
        header: "周期 / 轨道",
        sortValue: (e) => `${e.horizon_mode}_${e.settlement_track}`,
        render: (e) => (
          <span>
            <span className="badge BACKTEST">{e.horizon_mode}</span>{" "}
            <span className="muted mono" style={{ fontSize: 11 }}>
              {e.settlement_track}
            </span>
          </span>
        ),
      },
      {
        key: "dev_ret",
        header: "DEV 30日",
        className: "mono",
        hideOnMobile: true,
        sortValue: (e) =>
          isFiniteNum(e.dev_metrics?.return_30d_equiv_pct)
            ? e.dev_metrics!.return_30d_equiv_pct
            : null,
        render: (e) => {
          const v = e.dev_metrics?.return_30d_equiv_pct;
          const cls = isFiniteNum(v) ? (v >= 0 ? "pos" : "neg") : "";
          return <span className={cls}>{fmtSignedPct(v)}</span>;
        },
      },
      {
        key: "holdout_ret",
        header: "Holdout 30日",
        className: "mono",
        sortValue: (e) =>
          isFiniteNum(e.holdout_metrics?.return_30d_equiv_pct)
            ? e.holdout_metrics!.return_30d_equiv_pct
            : null,
        render: (e) => {
          const v = e.holdout_metrics?.return_30d_equiv_pct;
          const cls = isFiniteNum(v) ? (v >= 0 ? "pos" : "neg") : "";
          return <span className={cls}>{fmtSignedPct(v)}</span>;
        },
      },
      {
        key: "holdout_ev_dd",
        header: "Holdout 裸EV / MaxDD",
        className: "mono",
        render: (e) => {
          const ev = e.holdout_metrics?.bare_ev_pct;
          const dd = e.holdout_metrics?.max_drawdown_pct;
          if (!isFiniteNum(ev) && !isFiniteNum(dd)) return "-";
          return (
            <span>
              <span className={isFiniteNum(ev) ? (ev >= 0 ? "pos" : "neg") : ""}>
                {fmtSignedPct(ev)}
              </span>
              {" / "}
              <span className="neg">{fmtPct(dd)}</span>
            </span>
          );
        },
      },
      {
        key: "gate_passed",
        header: "盲测红线",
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
    ],
    [],
  );

  return (
    <div className="card">
      <div className="card-header ec-evo-card-header">
        <div className="card-title">🧪 历史演进实验记录 (event_experiments)</div>
        <button
          type="button"
          className="btn btn-sm"
          id="ec-evo-refresh-exp"
          disabled={isLoading}
          onClick={onRefresh}
        >
          ↻ 刷新
        </button>
      </div>
      <div className="card-body" style={{ padding: 0 }}>
        {error ? (
          <div className="empty-state neg" style={{ padding: 16 }}>
            加载失败: {error.message}
          </div>
        ) : (
          <DataTable
            rows={experiments}
            columns={columns}
            rowKey={(e) => e.experiment_id}
            selectedKey={selectedId}
            onRowClick={onSelect}
            defaultSort={{ key: "created_at", dir: "desc" }}
            empty={
              isLoading
                ? "加载中..."
                : "暂无事件合约演进实验记录（运行 WFO 演进并勾选写入数据库后自动归档）"
            }
          />
        )}
      </div>
    </div>
  );
}
