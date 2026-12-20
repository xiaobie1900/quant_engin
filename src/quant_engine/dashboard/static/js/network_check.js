/**
 * Shared PA + EC Network & Market-Data Connectivity Diagnostics UI & Preflight Failure Banner.
 */

import { apiPost, escHtml, showToast } from "./jobs.js";

const SCOPE_LABELS = {
  common: "共用",
  pa: "永续 PA",
  ec: "事件 EC",
};

const PROXY_MODE_LABELS = {
  explicit: "显式代理",
  system: "跟随系统代理",
  direct: "直连无代理",
};

const READINESS_LABELS = [
  { key: "pa_dry_run", label: "PA Dry-Run" },
  { key: "pa_demo", label: "PA 模拟盘" },
  { key: "ec_shadow", label: "EC Shadow" },
  { key: "ec_testnet", label: "EC Testnet" },
  { key: "ec_mainnet", label: "EC Mainnet" },
];

let lastReport = null;

function updateTopbarNetPill(report) {
  const pill = document.getElementById("topbar-net-pill");
  if (!pill) return;
  if (!report) {
    pill.className = "status-pill";
    pill.innerHTML = `<span class="pulse-dot"></span><span>网络体检</span>`;
    return;
  }
  if (report.overall_status === "OK") {
    pill.className = "status-pill live-online";
    pill.innerHTML = `<span class="pulse-dot green"></span><span>网络: 正常</span>`;
  } else if (report.overall_status === "WARN") {
    pill.className = "status-pill";
    pill.innerHTML = `<span class="pulse-dot amber"></span><span>网络: 有警告</span>`;
  } else {
    pill.className = "status-pill net-fail";
    pill.innerHTML = `<span class="pulse-dot red"></span><span>网络: 异常</span>`;
  }
}

export function renderNetworkReport(containerEl, report) {
  if (!containerEl || !report) return;
  const rdy = report.readiness || {};
  const modeLabel = PROXY_MODE_LABELS[report.proxy_mode] || report.proxy_mode || "-";
  const badges = READINESS_LABELS.map(
    (x) => `<span class="badge ${rdy[x.key] ? "OK" : "FAIL"}">${escHtml(x.label)}: ${rdy[x.key] ? "就绪" : "受阻"}</span>`
  ).join("");

  const rows = (report.items || [])
    .map((it) => {
      const scopeCls = it.scope === "pa" ? "DEMO" : it.scope === "ec" ? "BACKTEST" : "INFO";
      const scopeTxt = SCOPE_LABELS[it.scope] || it.scope || "-";
      const reasonBlock = it.error_reason
        ? `<div class="net-diag-reason">原因：${escHtml(it.error_reason)}</div>`
        : "";
      const suggestBlock = it.suggestion
        ? `<div class="net-diag-suggest">建议：${escHtml(it.suggestion)}</div>`
        : "";
      return `<div class="smoke-step" style="align-items:flex-start;">
        <div style="display:flex;align-items:flex-start;gap:8px;min-width:0;flex:1;">
          <span class="badge ${escHtml(it.status)}" style="flex-shrink:0;">${escHtml(it.status)}</span>
          <div style="min-width:0;flex:1;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <span style="font-weight:600;font-size:12px;">${escHtml(it.name)}</span>
              <span class="badge ${scopeCls}" style="font-size:10px;padding:1px 5px;">${escHtml(scopeTxt)}</span>
              ${it.http_status ? `<span class="mono muted" style="font-size:10.5px;">HTTP ${it.http_status}</span>` : ""}
            </div>
            <div class="muted mono" style="font-size:11px;word-break:break-all;margin-top:2px;">${escHtml(it.detail)}</div>
            ${reasonBlock}
            ${suggestBlock}
          </div>
        </div>
        <span class="mono muted" style="font-size:11px;flex-shrink:0;">${it.duration_ms != null ? `${it.duration_ms}ms` : ""}</span>
      </div>`;
    })
    .join("");

  containerEl.innerHTML = `
    <div class="net-summary-bar">
      <div style="display:flex;gap:12px;flex-wrap:wrap;font-size:11.5px;" class="mono">
        <span>代理: <strong>${escHtml(modeLabel)}</strong>${report.proxy_url ? ` (${escHtml(report.proxy_url)})` : ""}</span>
        <span>出口 IP: <strong>${escHtml(report.exit_ip || "未知")}</strong></span>
        <span class="muted">检测时间: ${escHtml(report.checked_at_cst || "-")}</span>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;">${badges}</div>
    </div>
    <div style="max-height:360px;overflow-y:auto;padding-right:2px;">${rows}</div>
  `;
}

export function renderPreflightFailureBanner(containerEl, err) {
  if (!containerEl) return;
  const detailObj = err?.data?.detail;
  if (!detailObj || typeof detailObj !== "object" || detailObj.code !== "PREFLIGHT_FAILED") {
    containerEl.style.display = "block";
    containerEl.innerHTML = `<div class="preflight-banner"><strong>启动失败</strong><div style="margin-top:4px;">${escHtml(err?.message || "未知错误")}</div></div>`;
    return;
  }
  const blockers = detailObj.blockers || [];
  const itemsHtml = blockers
    .map(
      (b) => `<div class="preflight-item">
        <div><span class="badge ${escHtml(b.status || "FAIL")}">${escHtml(b.status || "FAIL")}</span> <strong>${escHtml(b.name)}</strong> ${b.http_status ? `<span class="mono muted">(HTTP ${b.http_status})</span>` : ""}</div>
        ${b.error_reason ? `<div class="net-diag-reason">原因：${escHtml(b.error_reason)}</div>` : ""}
        ${b.suggestion ? `<div class="net-diag-suggest">建议：${escHtml(b.suggestion)}</div>` : ""}
      </div>`
    )
    .join("");
  if (detailObj.preflight) {
    updateTopbarNetPill(detailObj.preflight);
  }
  containerEl.style.display = "block";
  containerEl.innerHTML = `
    <div class="preflight-banner">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <strong>⛔ 启动前网络与行情体检未通过，已阻止启动</strong>
        <button class="btn btn-sm" type="button" data-open-net-modal="1">查看全链路体检</button>
      </div>
      <div style="margin-top:6px;">${itemsHtml}</div>
    </div>
  `;
  containerEl.querySelector("[data-open-net-modal]")?.addEventListener("click", () => openNetworkCheckModal(true));
}

export function clearPreflightBanner(containerEl) {
  if (!containerEl) return;
  containerEl.style.display = "none";
  containerEl.innerHTML = "";
}

export async function runNetworkCheck() {
  const report = await apiPost("/api/network/check", {});
  lastReport = report;
  updateTopbarNetPill(report);
  return report;
}

export async function openNetworkCheckModal(autoRun = true) {
  const modal = document.getElementById("network-check-modal");
  const body = document.getElementById("net-modal-body");
  const rerunBtn = document.getElementById("net-modal-rerun");
  if (!modal || !body) return;
  modal.classList.add("open");
  if (!autoRun && lastReport) {
    renderNetworkReport(body, lastReport);
    return;
  }
  body.innerHTML = `<div class="empty-state" style="padding:36px;">⏳ 正在检测出口 IP、币安现货/永续/WS/模拟合约、Gate 测试网/主网及鉴权...</div>`;
  if (rerunBtn) {
    rerunBtn.disabled = true;
    rerunBtn.textContent = "⏳ 检测中...";
  }
  try {
    const report = await runNetworkCheck();
    renderNetworkReport(body, report);
  } catch (err) {
    body.innerHTML = `<div class="preflight-banner"><strong>网络体检失败</strong><div style="margin-top:4px;">${escHtml(err.message)}</div></div>`;
    showToast(`网络体检失败: ${err.message}`, "error");
  } finally {
    if (rerunBtn) {
      rerunBtn.disabled = false;
      rerunBtn.textContent = "↻ 重新检测";
    }
  }
}

export function initNetworkCheckModal() {
  const modal = document.getElementById("network-check-modal");
  document.getElementById("topbar-net-pill")?.addEventListener("click", () => openNetworkCheckModal(true));
  document.getElementById("net-modal-close")?.addEventListener("click", () => modal?.classList.remove("open"));
  document.getElementById("net-modal-rerun")?.addEventListener("click", () => openNetworkCheckModal(true));
  modal?.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.remove("open");
  });
}
