import { useMemo, useState } from "react";
import { Column, DataTable } from "@/components/DataTable";
import { apiPost } from "@/lib/api";
import { fmtTs } from "@/lib/format";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { showToast } from "@/lib/stores";

export interface ParquetCacheItem {
  symbol: string;
  exists?: boolean;
  bar_count?: number;
  first_ts?: number | null;
  last_ts?: number | null;
  lag_minutes?: number | null;
}

interface Props {
  parquetList: ParquetCacheItem[];
  onRefresh: () => void;
  refreshing?: boolean;
}

function formatLag(lagMin?: number | null): string {
  if (lagMin === null || lagMin === undefined) return "-";
  if (lagMin < 60) return `${lagMin.toFixed(0)} 分钟`;
  const hrs = lagMin / 60;
  if (hrs < 48) return `${hrs.toFixed(1)} 小时`;
  return `${(hrs / 24).toFixed(1)} 天`;
}

/** Card 1: 本地 Parquet 行情缓存管理 */
export function ParquetCacheCard({ parquetList, onRefresh, refreshing }: Props) {
  const [syncDays, setSyncDays] = useState<string>("90");
  const [submitting, setSubmitting] = useState(false);

  const allSymbols = useMemo(() => parquetList.map((item) => item.symbol), [parquetList]);

  const triggerSync = async (symbols: string[], mode: "update" | "refresh") => {
    if (symbols.length === 0) {
      showToast("无可同步的交易对", "info");
      return;
    }
    const parsed = Number(syncDays);
    const days = Math.max(1, Math.min(365, Number.isFinite(parsed) && parsed > 0 ? Math.trunc(parsed) : 90));
    setSubmitting(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/jobs/data-sync", { symbols, mode, days });
      trackJob(snap, {
        onDone: () => onRefresh(),
      });
    } catch (err: any) {
      showToast(`数据同步提交失败: ${err.message}`, "error");
    } finally {
      setSubmitting(false);
    }
  };

  const columns: Column<ParquetCacheItem>[] = useMemo(
    () => [
      {
        key: "symbol",
        header: "交易对",
        cardTitle: true,
        render: (item) => (
          <span className="mono" style={{ fontWeight: 600 }}>
            {item.symbol}
          </span>
        ),
      },
      {
        key: "bar_count",
        header: "5m K 线数",
        className: "num",
        render: (item) => (item.exists ? (item.bar_count ?? 0).toLocaleString() : "0 (未缓存)"),
      },
      {
        key: "first_ts",
        header: "起始时间 (北京时间)",
        render: (item) => (
          <span className="mono" style={{ fontSize: 11 }}>
            {item.first_ts ? fmtTs(item.first_ts) : "-"}
          </span>
        ),
      },
      {
        key: "last_ts",
        header: "最新时间 (北京时间)",
        render: (item) => (
          <span className="mono" style={{ fontSize: 11 }}>
            {item.last_ts ? fmtTs(item.last_ts) : "-"}
          </span>
        ),
      },
      {
        key: "lag",
        header: "滞后",
        className: "num",
        cardBadge: true,
        render: (item) => formatLag(item.lag_minutes),
      },
      {
        key: "actions",
        header: "操作",
        render: (item) => (
          <div className="ops-row-actions">
            <button
              type="button"
              className="btn btn-sm"
              disabled={submitting}
              onClick={() => void triggerSync([item.symbol], "update")}
            >
              增量同步
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={submitting}
              onClick={() => void triggerSync([item.symbol], "refresh")}
            >
              重拉
            </button>
          </div>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [syncDays, submitting],
  );

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">📦 本地 Parquet 行情缓存管理</div>
        <button type="button" className="btn btn-sm" disabled={refreshing} onClick={onRefresh}>
          ↻ 刷新状态
        </button>
      </div>
      <div className="card-body">
        <div className="ops-pq-toolbar">
          <div className="ops-pq-days">
            <span className="muted" style={{ fontSize: 12 }}>
              重拉回溯天数:
            </span>
            <input
              type="number"
              value={syncDays}
              min={1}
              max={365}
              onChange={(e) => setSyncDays(e.target.value)}
            />
          </div>
          <div className="ops-pq-actions">
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={submitting || allSymbols.length === 0}
              onClick={() => void triggerSync(allSymbols, "update")}
            >
              ↻ 全量增量同步 (--update)
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={submitting || allSymbols.length === 0}
              onClick={() => void triggerSync(allSymbols, "refresh")}
            >
              ⬇ 全量重拉 (--refresh)
            </button>
          </div>
        </div>

        <div className="ops-table-box">
          <DataTable
            rows={parquetList}
            columns={columns}
            rowKey={(item) => item.symbol}
            empty="无配置标的"
          />
        </div>
      </div>
    </div>
  );
}
