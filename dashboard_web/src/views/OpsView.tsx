import { useCallback, useMemo, useRef } from "react";
import { useOnActivated } from "@/components/viewActive";
import { useLiveStatus, usePaMeta, useRefreshLiveStatus } from "@/lib/queries";
import { setActiveCli } from "@/lib/stores";
import { EnvRiskCard } from "./ops/EnvRiskCard";
import { LiveDaemonCard } from "./ops/LiveDaemonCard";
import { ParquetCacheCard } from "./ops/ParquetCacheCard";
import { SmokeTestCard } from "./ops/SmokeTestCard";
import "./ops/ops.css";

/**
 * View 4: PA 模拟盘与运维中心（2x2 实用运维矩阵）
 * 1. 本地 Parquet 行情缓存管理 + 数据同步任务
 * 2. 模拟盘 API 5 步冒烟测试
 * 3. 模拟盘实时引擎守护进程控制台 + SSE 日志流
 * 4. 环境与组合风控 6 道闸门只读脱敏检视
 */
export default function OpsView() {
  const { data: meta, refetch: refetchMeta, isFetching: metaFetching } = usePaMeta();
  const { data: liveStatus } = useLiveStatus("pa");
  const refreshLiveStatus = useRefreshLiveStatus();

  const latestCliRef = useRef<string>(
    ".\\.venv\\Scripts\\python.exe scripts/run_live_demo.py --strategy pa_v2.1 --warmup-bars 28800 --dry-run",
  );

  const handleCliChange = useCallback((cli: string) => {
    latestCliRef.current = cli;
  }, []);

  useOnActivated(() => {
    void refetchMeta();
    void refreshLiveStatus("pa");
    setActiveCli(liveStatus?.running && liveStatus?.cli_command ? liveStatus.cli_command : latestCliRef.current);
  });

  const symbols = useMemo<string[]>(
    () => (meta?.symbols || []).map((s: { symbol: string }) => s.symbol),
    [meta?.symbols],
  );

  return (
    <div className="ops-view">
      <div className="ops-grid">
        <ParquetCacheCard
          parquetList={meta?.parquet_cache || []}
          refreshing={metaFetching}
          onRefresh={() => void refetchMeta()}
        />

        <SmokeTestCard symbols={symbols} />

        <LiveDaemonCard
          meta={meta}
          liveStatus={liveStatus}
          onCliChange={handleCliChange}
        />

        <EnvRiskCard meta={meta} />
      </div>
    </div>
  );
}
