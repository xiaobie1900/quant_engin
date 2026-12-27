import { useEffect } from "react";
import { cancelJob, isJobActive, sortedJobs, useJobsStore } from "@/lib/jobs";
import { fmtClock } from "@/lib/format";

/** 后台任务与实时日志抽屉：桌面为底部折叠栏，手机为全屏 Sheet(CSS 切换)。 */
export function JobsDrawer() {
  const jobsMap = useJobsStore((s) => s.jobs);
  const selectedId = useJobsStore((s) => s.selectedJobId);
  const open = useJobsStore((s) => s.drawerOpen);
  const setOpen = useJobsStore((s) => s.setDrawerOpen);
  const select = useJobsStore((s) => s.select);
  const refresh = useJobsStore((s) => s.refresh);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const jobs = sortedJobs(jobsMap);
  const effectiveId = selectedId ?? jobs[0]?.job_id ?? null;
  const sel = effectiveId ? jobsMap[effectiveId] : undefined;
  const runningCount = jobs.filter(isJobActive).length;

  // 日志自动滚动到底部
  useEffect(() => {
    const el = document.getElementById("drawer-log-pane");
    if (el) el.scrollTop = el.scrollHeight;
  }, [sel?.logs?.length, effectiveId, open]);

  return (
    <footer className={`task-drawer ${open ? "open" : ""}`} id="task-drawer">
      <div
        className="drawer-header"
        id="drawer-header"
        onClick={(e) => {
          if ((e.target as HTMLElement).closest("button")) return;
          setOpen(!open);
        }}
      >
        <div className="drawer-header-left">
          <span style={{ fontWeight: 600, fontSize: 12 }}>🖥️ 后台任务与实时日志终端</span>
          <span className="muted" style={{ fontSize: "11.5px" }}>
            {runningCount > 0 ? `${runningCount} 个任务运行中 · 共 ${jobs.length} 条记录` : `共 ${jobs.length} 条任务记录`}
          </span>
        </div>
        <div className="drawer-header-right">
          <button
            className="btn btn-sm btn-danger"
            disabled={!(sel && isJobActive(sel))}
            onClick={(e) => {
              e.stopPropagation();
              if (effectiveId) void cancelJob(effectiveId);
            }}
          >
            终止选中任务
          </button>
          <button className="btn btn-sm mobile-only" onClick={(e) => { e.stopPropagation(); setOpen(false); }}>✕ 关闭</button>
          <span className="muted desktop-only" style={{ fontSize: 11 }}>{open ? "▼" : "▲"}</span>
        </div>
      </div>
      <div className="drawer-body">
        <div className="drawer-job-list" id="drawer-job-list">
          {jobs.length === 0 ? (
            <div className="empty-state" style={{ padding: "20px 10px" }}>暂无后台任务</div>
          ) : (
            jobs.map((j) => (
              <div
                key={j.job_id}
                className={`drawer-job-item ${j.job_id === effectiveId ? "active" : ""}`}
                onClick={() => select(j.job_id)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                  <span style={{ fontWeight: 600, fontSize: 12, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {j.title}
                  </span>
                  <span className={`badge ${j.status}`}>{j.status}</span>
                </div>
                <div className="muted mono" style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
                  <span>{fmtClock(j.created_at)}</span>
                  <span>{j.progress ?? 0}%</span>
                </div>
              </div>
            ))
          )}
        </div>
        <div className="drawer-log-pane" id="drawer-log-pane">
          {!sel ? (
            <div className="muted">提交回测、演进、数据同步或冒烟测试后，实时日志将在此处流式输出。</div>
          ) : (
            <>
              {sel.cli_command && (
                <div className="muted" style={{ marginBottom: 6, paddingBottom: 6, borderBottom: "1px solid var(--border-subtle)", wordBreak: "break-all" }}>
                  $ {sel.cli_command}
                </div>
              )}
              {(sel.logs || []).length === 0 && <div className="muted">等待输出...</div>}
              {(sel.logs || []).map((l, i) => (
                <div key={i} className="log-line">
                  <span className="log-ts">[{fmtClock(l.ts)}]</span>
                  <span className={`log-${l.level || "INFO"}`}>{l.message}</span>
                </div>
              ))}
              {sel.error && (
                <div className="log-line"><span className="log-ERROR">ERROR: {sel.error}</span></div>
              )}
            </>
          )}
        </div>
      </div>
    </footer>
  );
}
