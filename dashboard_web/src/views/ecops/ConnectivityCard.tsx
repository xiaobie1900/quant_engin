import { useState } from "react";
import { NetworkReportView, useNetworkStore } from "@/components/Network";
import { apiPost } from "@/lib/api";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { setActiveCli, showToast } from "@/lib/stores";

interface DefaultConnStep {
  step: number;
  name: string;
  status: string;
  detail: string;
  duration_ms: number | null;
}

const DEFAULT_CONN_STEPS: DefaultConnStep[] = [
  { step: 1, name: "代理模式与出口 IP", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 2, name: "币安现货主网 REST (1m 现货源)", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 3, name: "币安永续主网 REST (PA回补 & EC 1m永续源)", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 4, name: "币安永续主网 WebSocket 行情流", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 5, name: "币安模拟合约 REST 与时钟同步", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 6, name: "币安合约私有鉴权", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 7, name: "Gate API v4 测试网 REST", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 8, name: "Gate API v4 主网 REST", status: "PENDING", detail: "等待检测", duration_ms: null },
  { step: 9, name: "Gate API v4 HMAC-SHA512 私有鉴权", status: "PENDING", detail: "等待检测", duration_ms: null },
];

const CHECK_NETWORK_CLI = ".\\.venv\\Scripts\\python.exe scripts/check_network.py";

export function ConnectivityCard() {
  const [report, setReport] = useState<any | null>(null);
  const [runningQuick, setRunningQuick] = useState(false);
  const [runningJob, setRunningJob] = useState(false);

  const busy = runningQuick || runningJob;

  async function handleRunQuickCheck() {
    setRunningQuick(true);
    try {
      const res = await apiPost<any>("/api/network/check", {});
      setReport(res);
      useNetworkStore.getState().setReport(res);
      setActiveCli(CHECK_NETWORK_CLI);
      showToast(
        res?.overall_status === "OK"
          ? "全链路网络检测全部通过"
          : `检测完成：状态 ${res?.overall_status || "UNKNOWN"}，请查看原因与建议`,
        res?.overall_status === "OK" ? "success" : "info",
      );
    } catch (err: any) {
      setReport(null);
      showToast(`检测失败: ${err?.message || "未知错误"}`, "error");
    } finally {
      setRunningQuick(false);
    }
  }

  async function handleRunConnectivityJob() {
    setRunningJob(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/event/jobs/connectivity", {});
      trackJob(snap, {
        onDone: (finalSnap) => {
          setRunningJob(false);
          const rep = finalSnap.result?.report;
          if (rep) {
            setReport(rep);
            useNetworkStore.getState().setReport(rep);
          }
        },
      });
    } catch (err: any) {
      setRunningJob(false);
      showToast(`连通性任务提交失败: ${err?.message || "未知错误"}`, "error");
    }
  }

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🌐 全链路网络与行情连通性检测（PA + EC）</div>
        <div className="ecops-conn-actions">
          <button
            type="button"
            className="btn btn-sm"
            disabled={busy}
            title="提交为后台异步任务并在底部任务抽屉查看完整诊断日志"
            onClick={() => void handleRunConnectivityJob()}
          >
            {runningJob ? "⏳ 任务中..." : "📋 异步任务"}
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={busy}
            onClick={() => void handleRunQuickCheck()}
          >
            {runningQuick ? "⏳ 检测中..." : "▶ 运行全链路检测"}
          </button>
        </div>
      </div>
      <div className="card-body">
        {runningQuick ? (
          <div className="empty-state" style={{ padding: 28 }}>
            ⏳ 正在并行检测 9 项链路（出口 IP / 币安现货+永续+WS+模拟合约 / Gate 测试网+主网+鉴权）...
          </div>
        ) : report ? (
          <NetworkReportView report={report} />
        ) : (
          <div>
            {DEFAULT_CONN_STEPS.map((s) => (
              <div key={s.step} className="smoke-step">
                <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                  <span className={`badge ${s.status}`}>
                    {s.step}. {s.status}
                  </span>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 600, fontSize: 12 }}>{s.name}</div>
                    <div
                      className="muted mono"
                      style={{ fontSize: 11, overflow: "hidden", textOverflow: "ellipsis" }}
                    >
                      {s.detail}
                    </div>
                  </div>
                </div>
                <span className="mono muted" style={{ fontSize: 11 }}>
                  {s.duration_ms != null ? `${s.duration_ms}ms` : ""}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
