import { create } from "zustand";
import { apiGet, apiPost } from "./api";
import { setActiveCli, showToast } from "./stores";

export type JobStatus = "PENDING" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
export interface JobLog {
  ts: number;
  level?: string;
  message: string;
}
export interface JobSnapshot {
  job_id: string;
  title: string;
  status: JobStatus;
  progress?: number;
  created_at?: number;
  cli_command?: string | null;
  logs?: JobLog[];
  error?: string | null;
  [k: string]: any;
}

interface JobsState {
  jobs: Record<string, JobSnapshot>;
  selectedJobId: string | null;
  drawerOpen: boolean;
  setDrawerOpen: (v: boolean) => void;
  select: (id: string | null) => void;
  upsert: (snap: JobSnapshot) => void;
  patch: (id: string, fn: (j: JobSnapshot) => JobSnapshot) => void;
  refresh: () => Promise<void>;
}

export const useJobsStore = create<JobsState>((set, get) => ({
  jobs: {},
  selectedJobId: null,
  drawerOpen: false,
  setDrawerOpen: (drawerOpen) => set({ drawerOpen }),
  select: (selectedJobId) => set({ selectedJobId }),
  upsert: (snap) => set((s) => ({ jobs: { ...s.jobs, [snap.job_id]: snap } })),
  patch: (id, fn) =>
    set((s) => (s.jobs[id] ? { jobs: { ...s.jobs, [id]: fn(s.jobs[id]) } } : s)),
  refresh: async () => {
    try {
      const list = await apiGet<JobSnapshot[]>("/api/jobs?limit=40");
      const next = { ...get().jobs };
      for (const j of list) next[j.job_id] = j;
      set({ jobs: next });
    } catch (err) {
      console.error("Failed to load jobs:", err);
    }
  },
}));

export function sortedJobs(jobs: Record<string, JobSnapshot>): JobSnapshot[] {
  return Object.values(jobs).sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
}
export const isJobActive = (j: JobSnapshot) => j.status === "RUNNING" || j.status === "PENDING";

const activeStreams = new Map<string, EventSource>();

export interface TrackOptions {
  onUpdate?: (snap: JobSnapshot) => void;
  onDone?: (snap: JobSnapshot) => void;
}

/**
 * 订阅任务 SSE(snapshot/status/progress/log/done)，并把状态写入全局 store；
 * 移植自旧版 jobs.js trackJob：断流时回退一次 GET，防止 SSE 在完成瞬间关闭而漏掉终态。
 */
export function trackJob(initial: JobSnapshot, { onUpdate, onDone }: TrackOptions = {}) {
  const st = useJobsStore.getState();
  st.upsert(initial);
  st.select(initial.job_id);
  st.setDrawerOpen(true);
  if (initial.cli_command) setActiveCli(initial.cli_command);

  const jobId = initial.job_id;
  activeStreams.get(jobId)?.close();
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/stream`);
  activeStreams.set(jobId, es);
  const get = () => useJobsStore.getState().jobs[jobId];

  es.addEventListener("snapshot", (ev) => {
    const snap = JSON.parse((ev as MessageEvent).data);
    useJobsStore.getState().upsert(snap);
    onUpdate?.(snap);
  });
  es.addEventListener("status", (ev) => {
    const d = JSON.parse((ev as MessageEvent).data);
    useJobsStore.getState().patch(jobId, (j) => ({ ...j, status: d.status ?? j.status, progress: d.progress ?? j.progress }));
    const cur = get();
    if (cur) onUpdate?.(cur);
  });
  es.addEventListener("progress", (ev) => {
    const d = JSON.parse((ev as MessageEvent).data);
    useJobsStore.getState().patch(jobId, (j) => ({ ...j, progress: d.progress ?? j.progress }));
    const cur = get();
    if (cur) onUpdate?.(cur);
  });
  es.addEventListener("log", (ev) => {
    const entry = JSON.parse((ev as MessageEvent).data);
    useJobsStore.getState().patch(jobId, (j) => ({ ...j, logs: [...(j.logs || []), entry] }));
    const cur = get();
    if (cur) onUpdate?.(cur);
  });
  es.addEventListener("done", (ev) => {
    const snap: JobSnapshot = JSON.parse((ev as MessageEvent).data);
    useJobsStore.getState().upsert(snap);
    es.close();
    activeStreams.delete(jobId);
    if (snap.status === "SUCCEEDED") showToast(`${snap.title} 已完成`, "success");
    else if (snap.status === "FAILED") showToast(`${snap.title} 失败: ${snap.error || "未知错误"}`, "error", 5000);
    else if (snap.status === "CANCELLED") showToast(`${snap.title} 已终止`, "info");
    onDone?.(snap);
  });
  es.onerror = () => {
    es.close();
    activeStreams.delete(jobId);
    apiGet<JobSnapshot>(`/api/jobs/${encodeURIComponent(jobId)}`)
      .then((snap) => {
        useJobsStore.getState().upsert(snap);
        if (["SUCCEEDED", "FAILED", "CANCELLED"].includes(snap.status)) onDone?.(snap);
      })
      .catch(() => {});
  };
}

export async function cancelJob(jobId: string) {
  try {
    await apiPost(`/api/jobs/${encodeURIComponent(jobId)}/cancel`);
    showToast("已发送终止信号", "info");
  } catch (err: any) {
    showToast(`终止失败: ${err.message}`, "error");
  }
}
