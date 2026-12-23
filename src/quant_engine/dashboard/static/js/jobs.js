/**
 * Shared API client, SSE task stream subscriber, bottom collapsible terminal drawer, and toasts.
 */

export function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function fmtTsUtc(ms) {
  if (!ms) return "-";
  const d = new Date(ms);
  return d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

// Display Beijing time (UTC+8 / CST) consistently across dashboard tables & tooltips,
// while SQLite & API payloads keep canonical UTC epoch milliseconds for K-line alignment.
export function fmtTs(ms) {
  if (!ms) return "-";
  const cst = new Date(ms + 8 * 3600_000);
  return cst.toISOString().replace("T", " ").slice(0, 16) + " CST";
}

// Lightweight Charts always treats numeric Unix timestamps as UTC.
// Apply these formatters to display Beijing time (UTC+8 / CST) on both crosshair and X-axis
// without shifting underlying epoch seconds (so markers stay aligned with API payloads).
export function makeCstChartTimeOptions(timeScaleExtra = {}) {
  const toCstIso = (time) => {
    if (typeof time === "number") {
      return new Date((time + 8 * 3600) * 1000).toISOString();
    }
    if (time && typeof time === "object" && "year" in time) {
      const mm = String(time.month).padStart(2, "0");
      const dd = String(time.day).padStart(2, "0");
      return `${time.year}-${mm}-${dd}T00:00:00.000Z`;
    }
    return null;
  };
  return {
    localization: {
      timeFormatter: (time) => {
        const iso = toCstIso(time);
        return iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)} CST` : String(time ?? "");
      },
    },
    timeScale: {
      ...timeScaleExtra,
      tickMarkFormatter: (time, tickMarkType) => {
        const iso = toCstIso(time);
        if (!iso) return String(time ?? "");
        if (tickMarkType === 0) return iso.slice(0, 4); // Year
        if (tickMarkType === 1) return iso.slice(0, 7); // Month
        if (tickMarkType === 2) return iso.slice(5, 10); // DayOfMonth
        if (tickMarkType === 4) return iso.slice(11, 19); // TimeWithSeconds
        return iso.slice(11, 16); // Time (HH:mm)
      },
    },
  };
}

export function fmtClock(ms) {
  if (!ms) return "--:--:--";
  const d = new Date(ms);
  return d.toTimeString().slice(0, 8);
}

export function showToast(message, type = "info", durationMs = 3400) {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  const icon = type === "success" ? "✅" : type === "error" ? "❌" : "ℹ️";
  el.innerHTML = `<span>${icon}</span><span>${escHtml(message)}</span>`;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.2s ease";
    setTimeout(() => el.remove(), 220);
  }, durationMs);
}

export async function copyText(text, successMsg = "已复制等效 CLI 命令") {
  if (!text) {
    showToast("暂无可复制的命令", "info");
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    showToast(successMsg, "success");
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(successMsg, "success");
  }
}

export async function apiGet(url) {
  const res = await fetch(url);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

export async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    let data = null;
    try {
      data = await res.json();
      if (Array.isArray(data.detail)) {
        detail = data.detail.map((e) => e.msg || JSON.stringify(e)).join("; ");
      } else if (data.detail && typeof data.detail === "object") {
        detail = data.detail.message || JSON.stringify(data.detail);
      } else {
        detail = data.detail || detail;
      }
    } catch (_) {}
    const err = new Error(detail);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return res.json();
}

// ==================== Global CLI Copy State ====================
let currentCliCommand = ".\\.venv\\Scripts\\python.exe scripts/run_dashboard.py";

export function setActiveCli(cmd) {
  if (cmd) currentCliCommand = cmd;
}

export function getActiveCli() {
  return currentCliCommand;
}

// ==================== Jobs Drawer & SSE Manager ====================
const jobsMap = new Map();
let selectedJobId = null;
const activeStreams = new Map();

function renderTopbarPill() {
  const pill = document.getElementById("topbar-job-pill");
  if (!pill) return;
  const jobs = Array.from(jobsMap.values());
  const running = jobs.filter((j) => j.status === "RUNNING" || j.status === "PENDING");
  if (running.length > 0) {
    const first = running[0];
    pill.className = "status-pill running";
    pill.innerHTML = `<span class="pulse-dot amber"></span><span>任务运行中 (${running.length}) · ${first.progress}%</span>`;
  } else {
    pill.className = "status-pill";
    pill.innerHTML = `<span class="pulse-dot"></span><span>后台任务 (${jobs.length})</span>`;
  }
}

function renderDrawer() {
  renderTopbarPill();
  const listEl = document.getElementById("drawer-job-list");
  const logEl = document.getElementById("drawer-log-pane");
  const summaryEl = document.getElementById("drawer-summary");
  const cancelBtn = document.getElementById("drawer-cancel-btn");
  if (!listEl || !logEl) return;

  const jobs = Array.from(jobsMap.values()).sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
  if (!selectedJobId && jobs.length > 0) {
    selectedJobId = jobs[0].job_id;
  }

  const runningCount = jobs.filter((j) => j.status === "RUNNING" || j.status === "PENDING").length;
  if (summaryEl) {
    summaryEl.textContent = runningCount > 0 ? `${runningCount} 个任务运行中 · 共 ${jobs.length} 条记录` : `共 ${jobs.length} 条任务记录`;
  }

  if (jobs.length === 0) {
    listEl.innerHTML = `<div class="empty-state" style="padding:20px 10px;">暂无后台任务</div>`;
    logEl.innerHTML = `<div class="muted">提交回测、演进、数据同步或冒烟测试后，实时日志将在此处流式输出。</div>`;
    if (cancelBtn) cancelBtn.disabled = true;
    return;
  }

  listEl.innerHTML = jobs
    .map((j) => {
      const active = j.job_id === selectedJobId ? "active" : "";
      return `
        <div class="drawer-job-item ${active}" data-job-id="${escHtml(j.job_id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span style="font-weight:600;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(j.title)}</span>
            <span class="badge ${escHtml(j.status)}">${escHtml(j.status)}</span>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;" class="muted mono">
            <span>${fmtClock(j.created_at)}</span>
            <span>${j.progress ?? 0}%</span>
          </div>
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll(".drawer-job-item").forEach((item) => {
    item.addEventListener("click", () => {
      selectedJobId = item.dataset.jobId;
      renderDrawer();
    });
  });

  const sel = jobsMap.get(selectedJobId);
  if (cancelBtn) {
    cancelBtn.disabled = !(sel && (sel.status === "RUNNING" || sel.status === "PENDING"));
  }
  if (!sel) {
    logEl.innerHTML = "";
    return;
  }

  const cliBanner = sel.cli_command
    ? `<div style="margin-bottom:6px;padding-bottom:6px;border-bottom:1px solid var(--border-subtle);" class="muted">$ ${escHtml(sel.cli_command)}</div>`
    : "";
  const lines = (sel.logs || [])
    .map(
      (l) =>
        `<div class="log-line"><span class="log-ts">[${fmtClock(l.ts)}]</span><span class="log-${escHtml(l.level || "INFO")}">${escHtml(l.message)}</span></div>`
    )
    .join("");
  const errLine = sel.error
    ? `<div class="log-line"><span class="log-ERROR">ERROR: ${escHtml(sel.error)}</span></div>`
    : "";
  logEl.innerHTML = cliBanner + (lines || `<div class="muted">等待输出...</div>`) + errLine;
  logEl.scrollTop = logEl.scrollHeight;
}

export function openJobsDrawer(open = true) {
  const drawer = document.getElementById("task-drawer");
  if (!drawer) return;
  drawer.classList.toggle("open", open);
  const toggleIcon = document.getElementById("drawer-chevron");
  if (toggleIcon) toggleIcon.textContent = drawer.classList.contains("open") ? "▼" : "▲";
}

export async function refreshJobs() {
  try {
    const list = await apiGet("/api/jobs?limit=40");
    for (const j of list) {
      jobsMap.set(j.job_id, j);
    }
    renderDrawer();
  } catch (err) {
    console.error("Failed to load jobs:", err);
  }
}

export function trackJob(initialSnapshot, { onUpdate = null, onDone = null } = {}) {
  jobsMap.set(initialSnapshot.job_id, initialSnapshot);
  selectedJobId = initialSnapshot.job_id;
  if (initialSnapshot.cli_command) {
    setActiveCli(initialSnapshot.cli_command);
  }
  renderDrawer();
  openJobsDrawer(true);

  const jobId = initialSnapshot.job_id;
  if (activeStreams.has(jobId)) {
    activeStreams.get(jobId).close();
  }

  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/stream`);
  activeStreams.set(jobId, es);

  es.addEventListener("snapshot", (ev) => {
    const snap = JSON.parse(ev.data);
    jobsMap.set(jobId, snap);
    renderDrawer();
    if (onUpdate) onUpdate(snap);
  });

  es.addEventListener("status", (ev) => {
    const d = JSON.parse(ev.data);
    const cur = jobsMap.get(jobId);
    if (cur) {
      cur.status = d.status ?? cur.status;
      cur.progress = d.progress ?? cur.progress;
      renderDrawer();
      if (onUpdate) onUpdate(cur);
    }
  });

  es.addEventListener("progress", (ev) => {
    const d = JSON.parse(ev.data);
    const cur = jobsMap.get(jobId);
    if (cur) {
      cur.progress = d.progress ?? cur.progress;
      renderDrawer();
      if (onUpdate) onUpdate(cur);
    }
  });

  es.addEventListener("log", (ev) => {
    const entry = JSON.parse(ev.data);
    const cur = jobsMap.get(jobId);
    if (cur) {
      cur.logs = cur.logs || [];
      cur.logs.push(entry);
      renderDrawer();
      if (onUpdate) onUpdate(cur);
    }
  });

  es.addEventListener("done", (ev) => {
    const snap = JSON.parse(ev.data);
    jobsMap.set(jobId, snap);
    renderDrawer();
    es.close();
    activeStreams.delete(jobId);
    if (snap.status === "SUCCEEDED") {
      showToast(`${snap.title} 已完成`, "success");
    } else if (snap.status === "FAILED") {
      showToast(`${snap.title} 失败: ${snap.error || "未知错误"}`, "error", 5000);
    } else if (snap.status === "CANCELLED") {
      showToast(`${snap.title} 已终止`, "info");
    }
    if (onDone) onDone(snap);
  });

  es.onerror = () => {
    es.close();
    activeStreams.delete(jobId);
    // Fallback fetch once in case SSE closed right after completion
    apiGet(`/api/jobs/${encodeURIComponent(jobId)}`)
      .then((snap) => {
        jobsMap.set(jobId, snap);
        renderDrawer();
        if (["SUCCEEDED", "FAILED", "CANCELLED"].includes(snap.status) && onDone) {
          onDone(snap);
        }
      })
      .catch(() => {});
  };
}

export function initJobsDrawer() {
  const header = document.getElementById("drawer-header");
  const topbarPill = document.getElementById("topbar-job-pill");
  const cancelBtn = document.getElementById("drawer-cancel-btn");
  const cliBtn = document.getElementById("topbar-copy-cli");

  if (header) {
    header.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      const drawer = document.getElementById("task-drawer");
      openJobsDrawer(!drawer.classList.contains("open"));
    });
  }

  if (topbarPill) {
    topbarPill.addEventListener("click", () => {
      const drawer = document.getElementById("task-drawer");
      openJobsDrawer(!drawer.classList.contains("open"));
    });
  }

  if (cancelBtn) {
    cancelBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!selectedJobId) return;
      try {
        await apiPost(`/api/jobs/${encodeURIComponent(selectedJobId)}/cancel`);
        showToast("已发送终止信号", "info");
      } catch (err) {
        showToast(`终止失败: ${err.message}`, "error");
      }
    });
  }

  if (cliBtn) {
    cliBtn.addEventListener("click", () => copyText(getActiveCli()));
  }

  refreshJobs();
}
