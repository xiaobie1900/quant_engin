import { useMemo, useState } from "react";
import { Column, DataTable } from "@/components/DataTable";
import { apiPost } from "@/lib/api";
import { fmtTs } from "@/lib/format";
import { showToast } from "@/lib/stores";
import { EventParamVersionItem } from "./types";

interface Props {
  versions: EventParamVersionItem[];
  isLoading: boolean;
  error: Error | null;
  onRefresh: () => void;
}

/**
 * 事件合约参数版本审批台 (event_param_versions)。
 * 桌面为可排序表格，手机自动切换为卡片；支持批准 ACTIVE 与归档操作。
 */
export function EventParamVersionsCard({ versions, isLoading, error, onRefresh }: Props) {
  const [pendingId, setPendingId] = useState<string | null>(null);

  async function handleStatusChange(versionId: string, nextStatus: "ACTIVE" | "ARCHIVED") {
    const actionLabel = nextStatus === "ACTIVE" ? "批准晋升为 ACTIVE" : "归档 (ARCHIVED)";
    if (!window.confirm(`确认将事件合约参数版本 ${versionId} ${actionLabel}？`)) return;

    setPendingId(versionId);
    try {
      await apiPost(`/api/event/param-versions/${encodeURIComponent(versionId)}/status`, {
        status: nextStatus,
        notes: `Event Studio updated to ${nextStatus}`,
      });
      showToast(`事件参数版本已更新为 ${nextStatus}`, "success");
      onRefresh();
    } catch (err: any) {
      showToast(`更新失败: ${err?.message || "未知错误"}`, "error");
    } finally {
      setPendingId(null);
    }
  }

  const columns = useMemo<Column<EventParamVersionItem>[]>(
    () => [
      {
        key: "created_at",
        header: "保存时间",
        className: "mono",
        sortValue: (pv) => pv.created_at,
        render: (pv) => pv.saved_at_iso || fmtTs(pv.created_at),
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
        hideOnMobile: true,
        render: (pv) => pv.strategy_id || "ec_v1",
      },
      {
        key: "horizon_mode",
        header: "周期模式",
        sortValue: (pv) => pv.horizon_mode,
        render: (pv) => <span className="badge BACKTEST">{pv.horizon_mode}</span>,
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
        header: "备注",
        className: "muted",
        render: (pv) => pv.notes || "-",
      },
      {
        key: "actions",
        header: "审批",
        render: (pv) => {
          const busy = pendingId === pv.version_id;
          return (
            <div className="ec-evo-actions">
              {pv.status !== "ACTIVE" && (
                <button
                  type="button"
                  className="btn btn-sm btn-success"
                  disabled={busy}
                  onClick={() => handleStatusChange(pv.version_id, "ACTIVE")}
                >
                  批准 ACTIVE
                </button>
              )}
              {pv.status !== "ARCHIVED" && (
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={busy}
                  onClick={() => handleStatusChange(pv.version_id, "ARCHIVED")}
                >
                  归档
                </button>
              )}
            </div>
          );
        },
      },
    ],
    [pendingId],
  );

  return (
    <div className="card">
      <div className="card-header ec-evo-card-header">
        <div className="card-title">📋 事件合约参数版本审批台 (event_param_versions)</div>
        <button
          type="button"
          className="btn btn-sm"
          id="ec-evo-refresh-pv"
          disabled={isLoading}
          onClick={onRefresh}
        >
          ↻ 刷新
        </button>
      </div>
      <div className="card-body" id="ec-evo-pv-body" style={{ padding: 0 }}>
        {error ? (
          <div className="empty-state neg" style={{ padding: 16 }}>
            加载失败: {error.message}
          </div>
        ) : (
          <DataTable
            rows={versions}
            columns={columns}
            rowKey={(pv) => pv.version_id}
            defaultSort={{ key: "created_at", dir: "desc" }}
            empty={
              isLoading
                ? "加载中..."
                : "暂无事件合约参数版本（通过 4 项封存盲测红线后自动生成 SHADOW 候选）"
            }
          />
        )}
      </div>
    </div>
  );
}
