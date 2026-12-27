import { useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiGet } from "./api";

/** PA / EC 守护进程状态(顶栏胶囊与运维视图共享同一 query，10s 心跳)。 */
export interface LiveStatus {
  running?: boolean;
  recent_logs?: Array<{ ts?: number; level?: string; message?: string; [k: string]: any }>;
  [k: string]: any;
}

export const LIVE_STATUS_KEY = {
  pa: ["live-status", "pa"] as const,
  ec: ["live-status", "ec"] as const,
};

export function useLiveStatus(product: "pa" | "ec") {
  return useQuery<LiveStatus>({
    queryKey: LIVE_STATUS_KEY[product],
    queryFn: () => apiGet(product === "pa" ? "/api/live/status" : "/api/event/live/status"),
    refetchInterval: 10_000,
    retry: false,
  });
}

/** 供运维视图在启停后立即刷新胶囊。 */
export function useRefreshLiveStatus() {
  const qc = useQueryClient();
  return (product: "pa" | "ec") => qc.invalidateQueries({ queryKey: LIVE_STATUS_KEY[product] });
}

/** 元数据(workbench/meta、event/meta)只需加载一次，视图共用。 */
export function usePaMeta() {
  return useQuery<any>({ queryKey: ["pa-meta"], queryFn: () => apiGet("/api/workbench/meta"), staleTime: 60_000 });
}
export function useEcMeta() {
  return useQuery<any>({ queryKey: ["ec-meta"], queryFn: () => apiGet("/api/event/meta"), staleTime: 60_000 });
}

/**
 * 通用 SSE 订阅 hook：url 为空则不连接；组件卸载/ url 变化自动关闭。
 * handlers 通过 ref 持有，避免因闭包变化导致重连。
 */
export function useEventSource(
  url: string | null,
  handlers: Record<string, (data: any, raw: MessageEvent) => void>,
  opts: { onError?: () => void } = {},
) {
  const ref = useRef({ handlers, opts });
  ref.current = { handlers, opts };
  useEffect(() => {
    if (!url) return;
    const es = new EventSource(url);
    for (const name of Object.keys(ref.current.handlers)) {
      es.addEventListener(name, (ev) => {
        const raw = ev as MessageEvent;
        let data: any = raw.data;
        try {
          data = JSON.parse(raw.data);
        } catch {
          /* 保留原始文本 */
        }
        ref.current.handlers[name]?.(data, raw);
      });
    }
    es.onerror = () => {
      es.close();
      ref.current.opts.onError?.();
    };
    return () => es.close();
  }, [url]);
}
