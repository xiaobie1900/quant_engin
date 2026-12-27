import { useCallback, useRef } from "react";
import { useOnActivated } from "@/components/viewActive";
import { useEcMeta, useLiveStatus, useRefreshLiveStatus } from "@/lib/queries";
import { setActiveCli } from "@/lib/stores";
import { ConnectivityCard } from "./ecops/ConnectivityCard";
import { EventEnvCard } from "./ecops/EventEnvCard";
import { EventLiveDaemonCard } from "./ecops/EventLiveDaemonCard";
import { EventParquetCard } from "./ecops/EventParquetCard";
import "./ecops/ecops.css";

/**
 * EC Gate 运维与实盘视图（ec-ops）
 * 独立于永续合约 PA 守护进程，两者可并行运行。
 */
export default function EventOpsView() {
  const ecMetaQuery = useEcMeta();
  const liveStatusQuery = useLiveStatus("ec");
  const refreshLiveStatus = useRefreshLiveStatus();

  const formCliRef = useRef<string>(
    ".\\.venv\\Scripts\\python.exe scripts/run_event_live.py --horizon dual_5m_15m --equity 1000",
  );

  const handleFormCliChange = useCallback((cli: string) => {
    formCliRef.current = cli;
  }, []);

  // 每次切入视图时刷新事件元数据与实时引擎状态，并同步顶栏等效 CLI
  useOnActivated(() => {
    void ecMetaQuery.refetch();
    void refreshLiveStatus("ec");
    const st = liveStatusQuery.data;
    if (st?.running && st.cli_command) {
      setActiveCli(st.cli_command);
    } else if (formCliRef.current) {
      setActiveCli(formCliRef.current);
    }
  });

  const meta = ecMetaQuery.data;

  return (
    <div className="ops-grid">
      <EventParquetCard
        items={meta?.parquet_cache ?? []}
        defaultSymbols={meta?.symbols}
        refreshing={ecMetaQuery.isFetching}
        onRefresh={() => void ecMetaQuery.refetch()}
      />
      <ConnectivityCard />
      <EventLiveDaemonCard
        meta={meta}
        liveStatus={liveStatusQuery.data}
        onCliChange={handleFormCliChange}
      />
      <EventEnvCard meta={meta} />
    </div>
  );
}
