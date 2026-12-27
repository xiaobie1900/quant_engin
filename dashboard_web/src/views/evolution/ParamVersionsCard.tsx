import { useState } from "react";
import { Column, DataTable } from "@/components/DataTable";
import { apiPost } from "@/lib/api";
import { fmtTs } from "@/lib/format";
import { showToast } from "@/lib/stores";
import { ParamVersionItem, ParamVersionStatus } from "./types";

interface Props {
  items: ParamVersionItem[];
  isLoading: boolean;
  error: Error | null;
  onRefresh: () => void | Promise<unknown>;
}

/** 策略参数版本库 (param_versions) 人工审批台，支持批准晋升 ACTIVE 与归档 ARCHIVED。 */
export function ParamVersionsCard({ items, isLoading, error, onRefresh }: Props) {
  const [updatingId, setUpdatingId] = useState<string | null>(null);

  async function handleStatusChange(pv: ParamVersionItem, status: ParamVersionStatus) {
    const actionLabel = status === "ACTIVE" ? "批准晋升为 ACTIVE" : "归档 (ARCHIVED)";
    const ok = window.confirm(
      `确认将参数版本 ${pv.version_id}（${pv.strategy_id} · ${pv.symbol} · ${pv.timeframe_pair}）${actionLabel}？`,
    );
    if (!ok) return;

    setUpdatingId(pv.version_id);
    try {
      await apiPost(`/api/param-versions/${encodeURIComponent(pv.version_id)}/status`, {
        status,
        notes: `Studio Web UI updated to ${status}`,
      });
      showToast(`参数版本 ${pv.version_id} 已更新为 ${status}`, "success");
      await onRefresh();
    } catch (err: any) {
      showToast(`审批失败: ${err?.message ?? String(err)}`, "error");
    } finally {
      setUpdatingId(null);
    }
  }

  const columns: Column<ParamVersionItem>[] = [
    {
      key: "created_at",
      header: "创建时间",
      className: "mono",
      sortValue: (pv) => pv.created_at,
      render: (pv) => fmtTs(pv.created_at),
    },
    {
      key: "version_id",
      header: "版本 ID",
      className: "mono",
      cardTitle: true,
      sortValue: (pv) => pv.version_id,
      render: (pv) => pv.version_id,
    },
    {
      key: "strategy_id",
      header: "策略",
      className: "mono",
      sortValue: (pv) => pv.strategy_id,
      render: (pv) => pv.strategy_id,
    },
    {
      key: "symbol",
      header: "标的",
      className: "mono",
      sortValue: (pv) => pv.symbol,
      render: (pv) => pv.symbol,
    },
    {
      key: "timeframe_pair",
      header: "周期",
      className: "mono",
      sortValue: (pv) => pv.timeframe_pair,
      render: (pv) => pv.timeframe_pair,
    },
    {
      key: "status",
      header: "状态",
      cardBadge: true,
      sortValue: (pv) => pv.status,
      render: (pv) => <span className={`badge ${pv.status}`}>{pv.status}</span>,
    },
    {
      key: "notes",
      header: "简介 / 归档说明",
      className: "evo-cell-notes",
      render: (pv) => <span title={pv.notes || ""}>{pv.notes || "-"}</span>,
    },
    {
      key: "params",
      header: "参数快照",
      className: "mono evo-cell-params",
      hideOnMobile: true,
      render: (pv) => {
        const text = JSON.stringify(pv.params ?? {});
        return <span title={text}>{text}</span>;
      },
    },
    {
      key: "actions",
      header: "人工审批",
      render: (pv) => {
        const busy = updatingId === pv.version_id;
        return (
          <div className="evo-pv-actions">
            {pv.status !== "ACTIVE" && (
              <button
                type="button"
                className="btn btn-sm btn-success"
                disabled={busy}
                onClick={() => handleStatusChange(pv, "ACTIVE")}
              >
                批准晋升 ACTIVE
              </button>
            )}
            {pv.status !== "ARCHIVED" && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy}
                onClick={() => handleStatusChange(pv, "ARCHIVED")}
              >
                归档
              </button>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">📋 策略参数版本库 (param_versions) 人工审批台</div>
        <button
          type="button"
          className="btn btn-sm"
          id="evo-refresh-pv"
          onClick={() => onRefresh()}
          disabled={isLoading}
        >
          ↻ 刷新版本
        </button>
      </div>
      <div className="card-body" id="evo-param-versions-body" style={{ padding: 0 }}>
        {error ? (
          <div className="empty-state neg">加载参数版本失败: {error.message}</div>
        ) : isLoading && items.length === 0 ? (
          <div className="empty-state" style={{ padding: 20 }}>
            加载参数版本中…
          </div>
        ) : (
          <DataTable
            rows={items}
            columns={columns}
            rowKey={(pv) => `${pv.env_mode ?? "bt"}-${pv.version_id}`}
            empty="暂无策略参数版本记录（演进通过 4 道闸门后自动生成 SHADOW 候选）"
            maxHeight={300}
          />
        )}
      </div>
    </div>
  );
}
