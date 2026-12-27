import { useMemo, useState } from "react";
import { Column, DataTable } from "@/components/DataTable";
import { apiPost } from "@/lib/api";
import { fmtTs } from "@/lib/format";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { showToast } from "@/lib/stores";

export interface EventMarketCacheInfo {
  exists?: boolean;
  bar_count?: number;
  first_ts?: number | null;
  last_ts?: number | null;
  lag_minutes?: number | null;
  source?: "main" | "live_cache" | "none" | string;
  main_exists?: boolean;
  main_bar_count?: number;
  main_last_ts?: number | null;
  main_lag_minutes?: number | null;
  live_exists?: boolean;
  live_bar_count?: number;
  live_last_ts?: number | null;
  live_lag_minutes?: number | null;
}

export interface EventParquetItem {
  symbol: string;
  spot?: EventMarketCacheInfo;
  perp?: EventMarketCacheInfo;
}

interface Props {
  items: EventParquetItem[];
  defaultSymbols?: string[];
  refreshing?: boolean;
  onRefresh: () => void;
}

function formatLag(lagMin?: number | null): string {
  if (lagMin === null || lagMin === undefined) return "-";
  if (lagMin < 60) return `${lagMin.toFixed(0)} 分钟`;
  const hrs = lagMin / 60;
  if (hrs < 48) return `${hrs.toFixed(1)} 小时`;
  return `${(hrs / 24).toFixed(1)} 天`;
}

function formatLagClass(lagMin?: number | null): string {
  if (lagMin === null || lagMin === undefined) return "muted";
  if (lagMin <= 10) return "pos";
  if (lagMin > 60) return "muted";
  return "";
}

function buildCacheTooltip(info?: EventMarketCacheInfo): string {
  if (!info || !info.exists) return "无缓存";
  const parts: string[] = [];
  if (info.main_exists) {
    parts.push(
      `主库(event_1m): ${(info.main_bar_count ?? 0).toLocaleString()} 根 · 最新 ${fmtTs(info.main_last_ts)} (滞后 ${formatLag(info.main_lag_minutes)})`,
    );
  }
  if (info.live_exists) {
    parts.push(
      `实时缓存(.live_cache): ${(info.live_bar_count ?? 0).toLocaleString()} 根 · 最新 ${fmtTs(info.live_last_ts)} (滞后 ${formatLag(info.live_lag_minutes)})`,
    );
  }
  return parts.join("\n") || "无缓存";
}

export function EventParquetCard({ items, defaultSymbols, refreshing, onRefresh }: Props) {
  const [syncDays, setSyncDays] = useState("150");
  const [submitting, setSubmitting] = useState(false);

  const anyLiveNewer = useMemo(
    () => items.some((i) => i.spot?.source === "live_cache" || i.perp?.source === "live_cache"),
    [items],
  );

  // 优先使用缓存表标的；首次空库时回退 meta.symbols，避免提交空列表触发 422
  const syncSymbols = useMemo(() => {
    const fromItems = items.map((i) => i.symbol).filter(Boolean);
    if (fromItems.length > 0) return fromItems;
    return (defaultSymbols ?? []).filter(Boolean);
  }, [items, defaultSymbols]);

  const columns: Column<EventParquetItem>[] = useMemo(
    () => [
      {
        key: "symbol",
        header: "币种",
        cardTitle: true,
        className: "mono",
        sortValue: (r) => r.symbol,
        render: (r) => <span style={{ fontWeight: 600 }}>{r.symbol}</span>,
      },
      {
        key: "spot",
        header: "1m 现货",
        className: "num",
        sortValue: (r) => r.spot?.bar_count ?? 0,
        render: (r) => {
          const sp = r.spot;
          return (
            <span title={buildCacheTooltip(sp)}>
              {sp?.exists ? (sp.bar_count ?? 0).toLocaleString() : "0"}
            </span>
          );
        },
      },
      {
        key: "perp",
        header: "1m 永续",
        className: "num",
        sortValue: (r) => r.perp?.bar_count ?? 0,
        render: (r) => {
          const pp = r.perp;
          return (
            <span title={buildCacheTooltip(pp)}>
              {pp?.exists ? (pp.bar_count ?? 0).toLocaleString() : "0"}
            </span>
          );
        },
      },
      {
        key: "last_ts",
        header: "最新时间 (北京时间)",
        className: "mono",
        sortValue: (r) => r.spot?.last_ts ?? 0,
        render: (r) => {
          const sp = r.spot;
          const tip = buildCacheTooltip(sp);
          return (
            <span style={{ fontSize: 11 }} title={tip}>
              {sp?.last_ts ? fmtTs(sp.last_ts) : "-"}
              {sp?.source === "live_cache" && (
                <span className="badge APPROVED ecops-live-badge-inline" title={tip}>
                  LIVE
                </span>
              )}
            </span>
          );
        },
      },
      {
        key: "lag",
        header: "滞后",
        cardBadge: true,
        className: "num",
        sortValue: (r) => r.spot?.lag_minutes ?? Number.MAX_SAFE_INTEGER,
        render: (r) => {
          const sp = r.spot;
          return (
            <span className={formatLagClass(sp?.lag_minutes)} title={buildCacheTooltip(sp)}>
              {formatLag(sp?.lag_minutes)}
            </span>
          );
        },
      },
    ],
    [],
  );

  async function handleSyncAll() {
    if (syncSymbols.length === 0) {
      showToast("暂无可同步的交易对", "error");
      return;
    }
    const parsed = Number(syncDays);
    const days = Math.max(1, Math.min(365, Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : 150));
    setSubmitting(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/event/jobs/data-sync", {
        symbols: syncSymbols,
        days,
        markets: ["spot", "perp"],
        concurrency: 4,
      });
      trackJob(snap, { onDone: () => onRefresh() });
    } catch (err: any) {
      showToast(`1m 数据同步提交失败: ${err?.message || "未知错误"}`, "error");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">📦 1m 现货+永续双源数据缓存 (event_1m)</div>
        <button
          type="button"
          className="btn btn-sm"
          disabled={refreshing}
          onClick={onRefresh}
        >
          {refreshing ? "⏳ 刷新中..." : "↻ 刷新状态"}
        </button>
      </div>
      <div className="card-body">
        <div className="ecops-sync-bar">
          <div className="ecops-sync-days">
            <span className="muted" style={{ fontSize: 12 }}>回溯天数:</span>
            <input
              type="number"
              min={1}
              max={365}
              value={syncDays}
              onChange={(e) => setSyncDays(e.target.value)}
              aria-label="回溯天数"
            />
          </div>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={submitting || syncSymbols.length === 0}
            onClick={() => void handleSyncAll()}
          >
            {submitting
              ? "⏳ 提交中..."
              : `↻ 增量同步 ${syncSymbols.length || 6} 币种 1m 现货+永续`}
          </button>
        </div>

        <div style={{ border: "1px solid var(--border-subtle)", borderRadius: 6, overflow: "hidden" }}>
          <DataTable
            rows={items}
            columns={columns}
            rowKey={(r) => r.symbol}
            empty="暂无 1m 缓存"
          />
        </div>

        {anyLiveNewer && (
          <div className="muted ecops-note">
            ℹ️ 实时引擎将最新 1m K 线滚动保存至 <span className="mono">.live_cache/</span>
            （10d 窗口，免重写大文件）；上表已合并显示最新进度，点「增量同步」可归并至主库。
          </div>
        )}
      </div>
    </div>
  );
}
