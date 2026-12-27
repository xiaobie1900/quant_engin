import { useCallback } from "react";
import { create } from "zustand";
import { apiPost, ApiError } from "@/lib/api";
import { showToast, useUiStore } from "@/lib/stores";
import { Modal } from "./Modal";

const SCOPE_LABELS: Record<string, string> = { common: "共用", pa: "永续 PA", ec: "事件 EC" };
const PROXY_MODE_LABELS: Record<string, string> = {
  explicit: "显式代理", system: "跟随系统代理", direct: "直连无代理",
};
const READINESS_LABELS = [
  { key: "pa_dry_run", label: "PA Dry-Run" },
  { key: "pa_demo", label: "PA 模拟盘" },
  { key: "ec_shadow", label: "EC Shadow" },
  { key: "ec_testnet", label: "EC Testnet" },
  { key: "ec_mainnet", label: "EC Mainnet" },
];

interface NetState {
  report: any | null;
  running: boolean;
  error: string | null;
  setReport: (r: any | null) => void;
  run: () => Promise<void>;
}

export const useNetworkStore = create<NetState>((set) => ({
  report: null,
  running: false,
  error: null,
  setReport: (report) => set({ report }),
  run: async () => {
    set({ running: true, error: null });
    try {
      const report = await apiPost("/api/network/check", {});
      set({ report });
    } catch (err: any) {
      set({ error: err.message });
      showToast(`网络体检失败: ${err.message}`, "error");
    } finally {
      set({ running: false });
    }
  },
}));

export function openNetworkModal(autoRun = true) {
  useUiStore.getState().setNetworkModalOpen(true);
  const st = useNetworkStore.getState();
  if (autoRun || !st.report) void st.run();
}

export function NetworkReportView({ report }: { report: any }) {
  const rdy = report.readiness || {};
  const modeLabel = PROXY_MODE_LABELS[report.proxy_mode] || report.proxy_mode || "-";
  return (
    <>
      <div className="net-summary-bar">
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: "11.5px" }} className="mono">
          <span>代理: <strong>{modeLabel}</strong>{report.proxy_url ? ` (${report.proxy_url})` : ""}</span>
          <span>出口 IP: <strong>{report.exit_ip || "未知"}</strong></span>
          <span className="muted">检测时间: {report.checked_at_cst || "-"}</span>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
          {READINESS_LABELS.map((x) => (
            <span key={x.key} className={`badge ${rdy[x.key] ? "OK" : "FAIL"}`}>
              {x.label}: {rdy[x.key] ? "就绪" : "受阻"}
            </span>
          ))}
        </div>
      </div>
      <div style={{ maxHeight: 360, overflowY: "auto", paddingRight: 2 }}>
        {(report.items || []).map((it: any, i: number) => {
          const scopeCls = it.scope === "pa" ? "DEMO" : it.scope === "ec" ? "BACKTEST" : "INFO";
          return (
            <div key={i} className="smoke-step" style={{ alignItems: "flex-start" }}>
              <div style={{ display: "flex", alignItems: "flex-start", gap: 8, minWidth: 0, flex: 1 }}>
                <span className={`badge ${it.status}`} style={{ flexShrink: 0 }}>{it.status}</span>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <span style={{ fontWeight: 600, fontSize: 12 }}>{it.name}</span>
                    <span className={`badge ${scopeCls}`} style={{ fontSize: 10, padding: "1px 5px" }}>
                      {SCOPE_LABELS[it.scope] || it.scope || "-"}
                    </span>
                    {it.http_status ? <span className="mono muted" style={{ fontSize: "10.5px" }}>HTTP {it.http_status}</span> : null}
                  </div>
                  <div className="muted mono" style={{ fontSize: 11, wordBreak: "break-all", marginTop: 2 }}>{it.detail}</div>
                  {it.error_reason && <div className="net-diag-reason">原因：{it.error_reason}</div>}
                  {it.suggestion && <div className="net-diag-suggest">建议：{it.suggestion}</div>}
                </div>
              </div>
              <span className="mono muted" style={{ fontSize: 11, flexShrink: 0 }}>
                {it.duration_ms != null ? `${it.duration_ms}ms` : ""}
              </span>
            </div>
          );
        })}
      </div>
    </>
  );
}

/** 全局网络体检弹窗(PA + EC 共用)；手机端自动呈现为底部 Sheet。 */
export function NetworkModal() {
  const open = useUiStore((s) => s.networkModalOpen);
  const setOpen = useUiStore((s) => s.setNetworkModalOpen);
  const { report, running, error, run } = useNetworkStore();
  const close = useCallback(() => setOpen(false), [setOpen]);

  return (
    <Modal
      open={open}
      onClose={close}
      title="🌐 全链路网络与行情连通性体检（永续 PA + 事件 EC）"
      actions={
        <button className="btn btn-sm btn-primary" disabled={running} onClick={() => void run()}>
          {running ? "⏳ 检测中..." : "↻ 重新检测"}
        </button>
      }
    >
      {running && !report ? (
        <div className="empty-state" style={{ padding: 36 }}>
          ⏳ 正在检测出口 IP、币安现货/永续/WS/模拟合约、Gate 测试网/主网及鉴权...
        </div>
      ) : error && !report ? (
        <div className="preflight-banner"><strong>网络体检失败</strong><div style={{ marginTop: 4 }}>{error}</div></div>
      ) : report ? (
        <NetworkReportView report={report} />
      ) : (
        <div className="empty-state" style={{ padding: 32 }}>点击“重新检测”开始体检</div>
      )}
    </Modal>
  );
}

/** 启动失败横幅：PREFLIGHT_FAILED 展示阻塞项并可跳转全链路体检。 */
export function PreflightBanner({ error }: { error: Error | ApiError | null | undefined }) {
  if (!error) return null;
  const detailObj = (error as ApiError).data?.detail;
  if (!detailObj || typeof detailObj !== "object" || detailObj.code !== "PREFLIGHT_FAILED") {
    return (
      <div className="preflight-banner" style={{ display: "block" }}>
        <strong>启动失败</strong>
        <div style={{ marginTop: 4 }}>{error.message || "未知错误"}</div>
      </div>
    );
  }
  const blockers: any[] = detailObj.blockers || [];
  return (
    <div className="preflight-banner" style={{ display: "block" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <strong>⛔ 启动前网络与行情体检未通过，已阻止启动</strong>
        <button className="btn btn-sm" type="button" onClick={() => {
          if (detailObj.preflight) useNetworkStore.getState().setReport(detailObj.preflight);
          openNetworkModal(true);
        }}>查看全链路体检</button>
      </div>
      <div style={{ marginTop: 6 }}>
        {blockers.map((b, i) => (
          <div key={i} className="preflight-item">
            <div>
              <span className={`badge ${b.status || "FAIL"}`}>{b.status || "FAIL"}</span> <strong>{b.name}</strong>{" "}
              {b.http_status ? <span className="mono muted">(HTTP {b.http_status})</span> : null}
            </div>
            {b.error_reason && <div className="net-diag-reason">原因：{b.error_reason}</div>}
            {b.suggestion && <div className="net-diag-suggest">建议：{b.suggestion}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}
