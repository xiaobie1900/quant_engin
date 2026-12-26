/**
 * Event View 4: Gate Ops & Shadow/Live Center (事件合约 1m 数据、Gate 连通性与独立守护进程)
 * Completely independent from Perpetual Contract LiveDaemonController — both can run concurrently.
 */

import { apiGet, apiPost, escHtml, fmtClock, fmtTs, setActiveCli, showToast, trackJob } from "./jobs.js";
import { clearPreflightBanner, renderNetworkReport, renderPreflightFailureBanner, runNetworkCheck } from "./network_check.js";

let jumpToReviewFn = null;
let ecLiveES = null;
let latestEcStatus = null;

function formatLag(lagMin) {
  if (lagMin === null || lagMin === undefined) return "-";
  if (lagMin < 60) return `${lagMin.toFixed(0)} 分钟`;
  const hrs = lagMin / 60;
  if (hrs < 48) return `${hrs.toFixed(1)} 小时`;
  return `${(hrs / 24).toFixed(1)} 天`;
}

function updateTopbarEcPill(st) {
  const pill = document.getElementById("topbar-ec-live-pill");
  if (!pill) return;
  if (st && st.running) {
    const modeLabel = st.mode === "mainnet" ? "GATE-MAINNET" : st.mode === "testnet" ? "GATE-TESTNET" : "SHADOW";
    pill.className = "status-pill live-online";
    pill.innerHTML = `<span class="pulse-dot green"></span><span>EC事件盘: 运行中 (${modeLabel})</span>`;
  } else {
    pill.className = "status-pill";
    pill.innerHTML = `<span class="pulse-dot"></span><span>EC事件盘: 离线</span>`;
  }
}

function formatLagClass(lagMin) {
  if (lagMin === null || lagMin === undefined) return "muted";
  if (lagMin <= 10) return "pos";
  if (lagMin > 60) return "muted";
  return "";
}

function buildCacheTooltip(info) {
  if (!info || !info.exists) return "无缓存";
  const parts = [];
  if (info.main_exists) {
    parts.push(`主库(event_1m): ${info.main_bar_count.toLocaleString()} 根 · 最新 ${fmtTs(info.main_last_ts)} (滞后 ${formatLag(info.main_lag_minutes)})`);
  }
  if (info.live_exists) {
    parts.push(`实时缓存(.live_cache): ${info.live_bar_count.toLocaleString()} 根 · 最新 ${fmtTs(info.live_last_ts)} (滞后 ${formatLag(info.live_lag_minutes)})`);
  }
  return parts.join("\n");
}

function renderEventParquetCard(list) {
  const host = document.getElementById("ec-ops-pq-body");
  if (!host) return;
  const anyLiveNewer = (list || []).some((i) => i.spot?.source === "live_cache" || i.perp?.source === "live_cache");
  const rows = (list || [])
    .map((item) => {
      const sp = item.spot || {};
      const pp = item.perp || {};
      const tip = escHtml(buildCacheTooltip(sp));
      const srcBadge =
        sp.source === "live_cache"
          ? ` <span class="badge APPROVED" style="font-size:9px;padding:1px 4px;vertical-align:middle;" title="${tip}">LIVE</span>`
          : "";
      return `<tr>
        <td class="mono" style="font-weight:600;">${escHtml(item.symbol)}</td>
        <td class="num" title="${tip}">${sp.exists ? sp.bar_count.toLocaleString() : "0"}</td>
        <td class="num" title="${escHtml(buildCacheTooltip(pp))}">${pp.exists ? pp.bar_count.toLocaleString() : "0"}</td>
        <td class="mono" style="font-size:11px;" title="${tip}">${sp.last_ts ? fmtTs(sp.last_ts) : "-"}${srcBadge}</td>
        <td class="num ${formatLagClass(sp.lag_minutes)}" title="${tip}">${formatLag(sp.lag_minutes)}</td>
      </tr>`;
    })
    .join("");

  const noteHtml = anyLiveNewer
    ? `<div class="muted" style="font-size:11px;margin-top:8px;">ℹ️ 实时引擎将最新 1m K 线滚动保存至 <span class="mono">.live_cache/</span>（10d 窗口，免重写大文件）；上表已合并显示最新进度，点「增量同步」可归并至主库。</div>`
    : "";

  host.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
      <div style="display:flex;align-items:center;gap:6px;">
        <span class="muted" style="font-size:12px;">回溯天数:</span>
        <input type="number" id="ec-ops-sync-days" value="150" min="1" max="365" style="width:74px;" />
      </div>
      <button class="btn btn-sm btn-primary" id="ec-ops-sync-all">↻ 增量同步 6 币种 1m 现货+永续</button>
    </div>
    <div class="table-wrap" style="border:1px solid var(--border-subtle);border-radius:6px;">
      <table>
        <thead><tr><th>币种</th><th>1m 现货</th><th>1m 永续</th><th>最新时间 (北京时间)</th><th>滞后</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="5" class="muted">暂无 1m 缓存</td></tr>'}</tbody>
      </table>
    </div>
    ${noteHtml}
  `;

  document.getElementById("ec-ops-sync-all")?.addEventListener("click", async () => {
    const days = Math.max(1, Math.min(365, Number(document.getElementById("ec-ops-sync-days")?.value) || 150));
    const syms = (list || []).map((i) => i.symbol);
    try {
      const snap = await apiPost("/api/event/jobs/data-sync", { symbols: syms, days, markets: ["spot", "perp"], concurrency: 4 });
      trackJob(snap, { onDone: () => refreshEventOpsMeta() });
    } catch (err) {
      showToast(`1m 数据同步提交失败: ${err.message}`, "error");
    }
  });
}

function renderConnSteps(steps = null) {
  const host = document.getElementById("ec-ops-conn-steps");
  if (!host) return;
  const list = steps || [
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
  host.innerHTML = list
    .map(
      (s) => `<div class="smoke-step">
        <div style="display:flex;align-items:center;gap:8px;min-width:0;">
          <span class="badge ${escHtml(s.status)}">${s.step}. ${escHtml(s.status)}</span>
          <div style="min-width:0;">
            <div style="font-weight:600;font-size:12px;">${escHtml(s.name)}</div>
            <div class="muted mono" style="font-size:11px;overflow:hidden;text-overflow:ellipsis;">${escHtml(s.detail)}</div>
          </div>
        </div>
        <span class="mono muted" style="font-size:11px;">${s.duration_ms != null ? `${s.duration_ms}ms` : ""}</span>
      </div>`
    )
    .join("");
}

function renderEcLiveStatus(st) {
  latestEcStatus = st;
  updateTopbarEcPill(st);

  const badge = document.getElementById("ec-ops-live-badge");
  const startBtn = document.getElementById("ec-ops-live-start");
  const stopBtn = document.getElementById("ec-ops-live-stop");
  const metaLine = document.getElementById("ec-ops-live-meta");

  if (badge) {
    badge.className = `badge ${st.running ? "APPROVED" : "ARCHIVED"}`;
    badge.textContent = st.running ? `RUNNING (PID ${st.pid})` : "STOPPED";
  }
  if (startBtn) startBtn.disabled = !!st.running;
  if (stopBtn) stopBtn.disabled = !st.running;
  if (metaLine) {
    const modeTxt = st.mode === "mainnet" ? "GATE-MAINNET" : st.mode === "testnet" ? "GATE-TESTNET" : "SHADOW";
    const hTxt = st.horizon_mode || (st.window_minutes ? `${st.window_minutes}m` : "dual_5m_15m");
    metaLine.textContent = st.running
      ? `模式: ${modeTxt} · 周期: ${hTxt} · 权益: ${st.equity}U · 写入连续实录库`
      : "事件合约实时引擎未启动（默认加载 YAML 冠军参数 DUAL_V3_CHR_C1_BAL_20261226_2158）";
  }
}

function appendEcLogLine(entry) {
  const box = document.getElementById("ec-ops-live-log-box");
  if (!box) return;
  const div = document.createElement("div");
  div.className = "log-line";
  div.innerHTML = `<span class="log-ts">[${fmtClock(entry.ts)}]</span><span class="log-${escHtml(entry.level || "INFO")}">${escHtml(entry.message)}</span>`;
  box.appendChild(div);
  while (box.childNodes.length > 250) box.removeChild(box.firstChild);
  box.scrollTop = box.scrollHeight;
}

function connectEcLiveStream() {
  if (ecLiveES) ecLiveES.close();
  ecLiveES = new EventSource("/api/event/live/logs/stream");
  ecLiveES.addEventListener("log", (ev) => {
    appendEcLogLine(JSON.parse(ev.data));
  });
  ecLiveES.onerror = () => {
    if (ecLiveES) {
      ecLiveES.close();
      ecLiveES = null;
    }
  };
}

export async function refreshEventLiveStatus() {
  try {
    const st = await apiGet("/api/event/live/status");
    renderEcLiveStatus(st);
    const box = document.getElementById("ec-ops-live-log-box");
    if (box && st.recent_logs?.length && box.childNodes.length === 0) {
      for (const entry of st.recent_logs) appendEcLogLine(entry);
    }
  } catch (_) {}
}

function renderEventEnvCard(meta) {
  const host = document.getElementById("ec-ops-env-body");
  if (!host || !meta) return;
  const env = meta.environment || {};
  const risk = meta.champion_preset?.shared_risk || {};
  const dbs = meta.db_paths || {};
  const gateEnvBadge = env.gate_use_testnet
    ? `<span class="badge APPROVED">TESTNET 模拟盘</span>`
    : `<span class="badge FAIL">MAINNET 实盘</span>`;

  host.innerHTML = `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px;">
      <div class="metric-box"><div class="k">Gate 目标环境 (QE_GATE__USE_TESTNET)</div><div class="mono" style="font-size:11.5px;margin-top:4px;">${gateEnvBadge}<div class="muted" style="font-size:10.5px;margin-top:3px;">${escHtml(env.gate_endpoint || "-")}</div></div></div>
      <div class="metric-box"><div class="k">Gate API Key / Secret</div><div class="mono" style="font-size:11.5px;margin-top:4px;">${escHtml(env.gate_api_key_status || "未配置")}<div class="muted" style="font-size:10.5px;margin-top:2px;">${escHtml(env.gate_api_secret_status || "未配置")}</div></div></div>
      <div class="metric-box"><div class="k">飞书 / Telegram 推送</div><div class="mono" style="font-size:12px;margin-top:4px;">${escHtml(env.feishu_status || "未配置")} / ${escHtml(env.telegram_status || "未配置")}</div></div>
      <div class="metric-box"><div class="k">事件独立数据库（物理隔离）</div><div class="mono muted" style="font-size:10.5px;margin-top:4px;">BT: ${escHtml(dbs.BACKTEST || "-")}<br/>DEMO/LIVE: 连续实录无会话割裂</div></div>
    </div>
    <div class="form-label" style="margin-bottom:4px;">事件合约共享风控护栏（零马丁 / 零倍投）</div>
    <div class="risk-preview-grid">
      <div class="risk-kv"><span class="rk">日内硬熔断</span><span class="rv">-${((risk.daily_loss_limit_pct || 0.05) * 100).toFixed(1)}%</span></div>
      <div class="risk-kv"><span class="rk">回撤自动半仓</span><span class="rv">≥ ${((risk.dd_half_size_pct || 0.09) * 100).toFixed(1)}%</span></div>
      <div class="risk-kv"><span class="rk">全局在途风险上限</span><span class="rv">${((risk.max_global_open_risk_pct || 0.048) * 100).toFixed(1)}%</span></div>
      <div class="risk-kv"><span class="rk">同窗并发 (5m / 15m)</span><span class="rv">${risk.max_concurrent_5m ?? 1} / ${risk.max_concurrent_15m ?? 2}</span></div>
    </div>
  `;
}

export async function refreshEventOpsMeta() {
  try {
    const meta = await apiGet("/api/event/meta");
    renderEventParquetCard(meta.parquet_cache || []);
    renderEventEnvCard(meta);
  } catch (_) {}
}

export function initEventOpsView(eventMeta, { onJumpToReview } = {}) {
  jumpToReviewFn = onJumpToReview;
  const container = document.getElementById("view-ec-ops");
  if (!container) return;

  container.innerHTML = `
    <div class="ops-grid">
      <!-- Card 1: 1m Spot+Perp Parquet Cache -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">📦 1m 现货+永续双源数据缓存 (event_1m)</div>
          <button class="btn btn-sm" id="ec-ops-refresh-pq">↻ 刷新状态</button>
        </div>
        <div class="card-body" id="ec-ops-pq-body"></div>
      </div>

      <!-- Card 2: Full PA + EC Network & Market Data Connectivity -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">🌐 全链路网络与行情连通性检测（PA + EC）</div>
          <button class="btn btn-sm btn-primary" id="ec-ops-run-conn">▶ 运行全链路检测</button>
        </div>
        <div class="card-body" id="ec-ops-conn-steps"></div>
      </div>

      <!-- Card 3: Independent Event Live / Shadow Daemon -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">
            <span>📡 事件合约实时引擎控制台 (ec_v1)</span>
            <span class="badge ARCHIVED" id="ec-ops-live-badge">STOPPED</span>
          </div>
          <button class="btn btn-sm" id="ec-ops-jump-cont">📊 查看连续实录</button>
        </div>
        <div class="card-body">
          <div class="form-row-2" style="margin-bottom:8px;">
            <select id="ec-ops-live-mode">
              <option value="shadow" selected>🏆 Shadow 模拟盘 (零资金 + 到期自动结算 → event_demo.db)</option>
              <option value="testnet">Gate Testnet 联调 (注: Gate 测试网暂无事件合约路由)</option>
              <option value="mainnet">Gate Mainnet 实盘 (api.gateio.ws → event_mainnet.db)</option>
            </select>
            <select id="ec-ops-live-win">
              <option value="dual_5m_15m" selected>🏆 5m+15m 双周期 (冠军 DUAL_V3_CHR_C1_BAL_20261226_2158)</option>
              <option value="5m">仅 5m 事件合约 (冠军 f17_btc_log_100)</option>
              <option value="15m">仅 15m 事件合约 (冠军 f16_ens_65_25_10)</option>
            </select>
          </div>
          <div class="risk-preview-card" id="ec-ops-param-hint" style="margin-bottom:8px;"></div>
          <div class="form-row-2" style="margin-bottom:8px;">
            <input type="number" id="ec-ops-live-equity" value="1000" min="100" step="100" placeholder="参考权益 (USDT)" />
            <div style="display:flex;gap:8px;align-items:center;">
              <button class="btn btn-success" id="ec-ops-live-start" style="flex:1;">▶ 启动事件引擎</button>
              <button class="btn btn-danger" id="ec-ops-live-stop" disabled style="flex:1;">■ 停止引擎</button>
            </div>
          </div>
          <div id="ec-ops-live-preflight-alert" style="display:none;"></div>
          <div class="muted mono" style="font-size:11px;margin-bottom:6px;" id="ec-ops-live-meta">事件合约实时引擎未启动</div>
          <div class="live-log-box" id="ec-ops-live-log-box"></div>
        </div>
      </div>

      <!-- Card 4: Env & Shared Risk Guardrails -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">🛡️ Gate 环境、独立三库与风控护栏</div>
          <span class="badge OK">零明文密钥</span>
        </div>
        <div class="card-body" id="ec-ops-env-body"></div>
      </div>
    </div>
  `;

  renderEventParquetCard(eventMeta?.parquet_cache || []);
  renderConnSteps();
  renderEventEnvCard(eventMeta);

  document.getElementById("ec-ops-refresh-pq")?.addEventListener("click", () => refreshEventOpsMeta());

  const connBtn = document.getElementById("ec-ops-run-conn");
  connBtn?.addEventListener("click", async () => {
    const stepsHost = document.getElementById("ec-ops-conn-steps");
    connBtn.disabled = true;
    connBtn.textContent = "⏳ 检测中...";
    if (stepsHost) {
      stepsHost.innerHTML = `<div class="empty-state" style="padding:28px;">⏳ 正在并行检测 9 项链路（出口 IP / 币安现货+永续+WS+模拟合约 / Gate 测试网+主网+鉴权）...</div>`;
    }
    try {
      const report = await runNetworkCheck();
      renderNetworkReport(stepsHost, report);
      setActiveCli(".\\.venv\\Scripts\\python.exe scripts/check_network.py");
      showToast(
        report.overall_status === "OK"
          ? "全链路网络检测全部通过"
          : `检测完成：状态 ${report.overall_status}，请查看原因与建议`,
        report.overall_status === "OK" ? "success" : "info"
      );
    } catch (err) {
      renderConnSteps();
      showToast(`检测失败: ${err.message}`, "error");
    } finally {
      connBtn.disabled = false;
      connBtn.textContent = "▶ 运行全链路检测";
    }
  });

  function syncEcLiveHint() {
    const mode = document.getElementById("ec-ops-live-mode")?.value || "shadow";
    const hm = document.getElementById("ec-ops-live-win")?.value || "dual_5m_15m";
    const eq = Number(document.getElementById("ec-ops-live-equity")?.value) || 1000;
    const hintEl = document.getElementById("ec-ops-param-hint");
    const descMap = {
      dual_5m_15m: "冠军双周期 (YAML ec_v1 V3)：5m(0.8%固定 / P≥0.585 / 17因子 / 并发≤1 / 时序校准) + 15m(2.2%固定 / P≥0.605 / 3模型16因子 / 并发≤2 / 时序校准) · 共享日熔断 -5% / 回撤≥9%半仓",
      "5m": "冠军 5m 单周期 (YAML ec_v1 V3)：f17_btc_log_100 (17因子 / L2=100 / 时序校准) · fixed_pct 0.8% · P≥0.585 · 并发≤1 · 日熔断 -5%",
      "15m": "冠军 15m 单周期 (YAML ec_v1 V3)：f16_ens_65_25_10 (16因子 / 0.65+0.25+0.10集成 / 时序校准) · fixed_pct 2.2% · P≥0.605 · 并发≤2 · 日熔断 -5%",
    };
    const parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_event_live.py", "--horizon", hm, "--equity", String(eq)];
    if (mode === "testnet") parts.push("--live", "--testnet");
    else if (mode === "mainnet") parts.push("--live", "--mainnet");
    const cli = parts.join(" ");
    if (hintEl) {
      hintEl.innerHTML = `<div class="risk-preview-desc">${escHtml(descMap[hm] || "")}</div><div class="mono muted" style="font-size:10.5px;margin-top:4px;word-break:break-all;">${escHtml(cli)}</div>`;
    }
    if (!latestEcStatus?.running) setActiveCli(cli);
  }
  ["ec-ops-live-mode", "ec-ops-live-win", "ec-ops-live-equity"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", syncEcLiveHint);
  });
  syncEcLiveHint();

  document.getElementById("ec-ops-live-start")?.addEventListener("click", async () => {
    const mode = document.getElementById("ec-ops-live-mode")?.value || "shadow";
    const hm = document.getElementById("ec-ops-live-win")?.value || "dual_5m_15m";
    const eq = Number(document.getElementById("ec-ops-live-equity")?.value) || 1000;
    const alertEl = document.getElementById("ec-ops-live-preflight-alert");
    try {
      clearPreflightBanner(alertEl);
      const box = document.getElementById("ec-ops-live-log-box");
      if (box) box.innerHTML = "";
      const st = await apiPost("/api/event/live/start", { mode, live: mode !== "shadow", horizon_mode: hm, equity: eq });
      renderEcLiveStatus(st);
      if (st.cli_command) setActiveCli(st.cli_command);
      connectEcLiveStream();
      showToast("事件合约实时引擎已启动", "success");
    } catch (err) {
      renderPreflightFailureBanner(alertEl, err);
      showToast(`启动已阻止: ${err.status === 503 ? "网络与行情体检未通过" : err.message}`, "error");
    }
  });

  document.getElementById("ec-ops-live-stop")?.addEventListener("click", async () => {
    try {
      const st = await apiPost("/api/event/live/stop", {});
      renderEcLiveStatus(st);
      showToast("事件合约实时引擎已停止", "info");
    } catch (err) {
      showToast(`停止失败: ${err.message}`, "error");
    }
  });

  document.getElementById("ec-ops-jump-cont")?.addEventListener("click", () => {
    const mode = document.getElementById("ec-ops-live-mode")?.value || "shadow";
    if (jumpToReviewFn) jumpToReviewFn(null, mode === "mainnet" ? "MAINNET" : "DEMO");
  });

  refreshEventLiveStatus();
}

export function onEventOpsActivated() {
  refreshEventOpsMeta();
  refreshEventLiveStatus();
  if (latestEcStatus?.cli_command) {
    setActiveCli(latestEcStatus.cli_command);
  } else {
    setActiveCli(".\\.venv\\Scripts\\python.exe scripts/run_event_live.py --once");
  }
}
