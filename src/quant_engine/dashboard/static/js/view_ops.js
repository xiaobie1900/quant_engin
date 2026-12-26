/**
 * View 4: Live & Ops Center (模拟盘与运维中心 — 2x2 实用运维矩阵)
 * 1. Local Parquet cache manager
 * 2. Binance Futures Demo 5-step smoke test
 * 3. Managed live/demo engine daemon controller + SSE log stream
 * 4. Strictly masked environment & 6-gate portfolio risk inspector
 */

import { apiGet, apiPost, escHtml, fmtClock, fmtTs, setActiveCli, showToast, trackJob } from "./jobs.js";
import { clearPreflightBanner, openNetworkCheckModal, renderPreflightFailureBanner } from "./network_check.js";

let jumpToChartFn = null;
let liveEventSource = null;
let latestLiveStatus = null;

function formatLag(lagMin) {
  if (lagMin === null || lagMin === undefined) return "-";
  if (lagMin < 60) return `${lagMin.toFixed(0)} 分钟`;
  const hrs = lagMin / 60;
  if (hrs < 48) return `${hrs.toFixed(1)} 小时`;
  return `${(hrs / 24).toFixed(1)} 天`;
}

function updateTopbarLivePill(st) {
  const pill = document.getElementById("topbar-live-pill");
  if (!pill) return;
  if (st && st.running) {
    const modeLabel = st.dry_run ? "DRY-RUN" : "DEMO";
    pill.className = "status-pill live-online";
    pill.innerHTML = `<span class="pulse-dot green"></span><span>模拟盘: 运行中 (${modeLabel})</span>`;
  } else {
    pill.className = "status-pill";
    pill.innerHTML = `<span class="pulse-dot"></span><span>模拟盘: 离线</span>`;
  }
}

function renderParquetCard(parquetList) {
  const host = document.getElementById("ops-parquet-body");
  if (!host) return;

  const rows = (parquetList || [])
    .map(
      (item) => `<tr>
        <td class="mono" style="font-weight:600;">${escHtml(item.symbol)}</td>
        <td class="num">${item.exists ? item.bar_count.toLocaleString() : "0 (未缓存)"}</td>
        <td class="mono" style="font-size:11px;">${item.first_ts ? fmtTs(item.first_ts) : "-"}</td>
        <td class="mono" style="font-size:11px;">${item.last_ts ? fmtTs(item.last_ts) : "-"}</td>
        <td class="num">${formatLag(item.lag_minutes)}</td>
        <td>
          <div style="display:flex;gap:5px;">
            <button class="btn btn-sm ops-sync-btn" data-symbol="${escHtml(item.symbol)}" data-mode="update">增量同步</button>
            <button class="btn btn-sm ops-sync-btn" data-symbol="${escHtml(item.symbol)}" data-mode="refresh">重拉</button>
          </div>
        </td>
      </tr>`
    )
    .join("");

  host.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
      <div style="display:flex;align-items:center;gap:6px;">
        <span class="muted" style="font-size:12px;">重拉回溯天数:</span>
        <input type="number" id="ops-sync-days" value="90" min="1" max="365" style="width:74px;" />
      </div>
      <div style="display:flex;gap:6px;">
        <button class="btn btn-sm btn-primary" id="ops-sync-all-update">↻ 全量增量同步 (--update)</button>
        <button class="btn btn-sm" id="ops-sync-all-refresh">⬇ 全量重拉 (--refresh)</button>
      </div>
    </div>
    <div class="table-wrap" style="border:1px solid var(--border-subtle);border-radius:6px;">
      <table>
        <thead><tr><th>交易对</th><th>5m K 线数</th><th>起始时间 (北京时间)</th><th>最新时间 (北京时间)</th><th>滞后</th><th>操作</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="6" class="muted">无配置标的</td></tr>'}</tbody>
      </table>
    </div>
  `;

  const triggerSync = async (symbols, mode) => {
    const days = Math.max(1, Math.min(365, Number(document.getElementById("ops-sync-days")?.value) || 90));
    try {
      const snap = await apiPost("/api/jobs/data-sync", { symbols, mode, days });
      trackJob(snap, {
        onDone: () => refreshOpsMeta(),
      });
    } catch (err) {
      showToast(`数据同步提交失败: ${err.message}`, "error");
    }
  };

  const allSyms = (parquetList || []).map((i) => i.symbol);
  document.getElementById("ops-sync-all-update")?.addEventListener("click", () => triggerSync(allSyms, "update"));
  document.getElementById("ops-sync-all-refresh")?.addEventListener("click", () => triggerSync(allSyms, "refresh"));
  host.querySelectorAll(".ops-sync-btn").forEach((btn) => {
    btn.addEventListener("click", () => triggerSync([btn.dataset.symbol], btn.dataset.mode));
  });
}

function renderSmokeSteps(steps = null, errorMsg = null) {
  const el = document.getElementById("ops-smoke-steps");
  if (!el) return;

  const defaultSteps = [
    { step: 1, name: "鉴权与账户权益查询", status: "PENDING", detail: "等待执行", duration_ms: null },
    { step: 2, name: "持仓与挂单查询", status: "PENDING", detail: "等待执行", duration_ms: null },
    { step: 3, name: "挂 90% 现价安全限价单", status: "PENDING", detail: "等待执行", duration_ms: null },
    { step: 4, name: "openOrders 挂单核验", status: "PENDING", detail: "等待执行", duration_ms: null },
    { step: 5, name: "自动撤单清理", status: "PENDING", detail: "等待执行", duration_ms: null },
  ];

  const list = steps || defaultSteps;
  const rows = list
    .map(
      (s) => `
      <div class="smoke-step">
        <div style="display:flex;align-items:center;gap:8px;min-width:0;">
          <span class="badge ${escHtml(s.status)}">${s.step}. ${escHtml(s.status)}</span>
          <div style="min-width:0;">
            <div style="font-weight:600;font-size:12px;">${escHtml(s.name)}</div>
            <div class="muted mono" style="font-size:11px;overflow:hidden;text-overflow:ellipsis;">${escHtml(s.detail)}</div>
          </div>
        </div>
        <span class="mono muted" style="font-size:11px;flex-shrink:0;">${s.duration_ms !== null && s.duration_ms !== undefined ? `${s.duration_ms}ms` : ""}</span>
      </div>`
    )
    .join("");

  const errHtml = errorMsg ? `<div class="rationale-box exit" style="margin-top:8px;color:var(--bear-red);">${escHtml(errorMsg)}</div>` : "";
  el.innerHTML = rows + errHtml;
}

function renderLiveStatus(st) {
  latestLiveStatus = st;
  updateTopbarLivePill(st);

  const badge = document.getElementById("ops-live-badge");
  const startBtn = document.getElementById("ops-live-start");
  const stopBtn = document.getElementById("ops-live-stop");
  const jumpBtn = document.getElementById("ops-live-jump");
  const metaLine = document.getElementById("ops-live-meta");

  if (badge) {
    badge.className = `badge ${st.running ? "APPROVED" : "ARCHIVED"}`;
    badge.textContent = st.running ? `RUNNING (PID ${st.pid})` : "STOPPED";
  }
  if (startBtn) startBtn.disabled = !!st.running;
  if (stopBtn) stopBtn.disabled = !st.running;
  if (jumpBtn) {
    jumpBtn.disabled = !st.run_id;
    jumpBtn.dataset.runId = st.run_id || "";
  }
  if (metaLine) {
    if (st.running) {
      const execLabel = st.exec_tf || "分品种多周期(YAML)";
      const tfLabel = st.ctx_tf ? `${execLabel}+${st.ctx_tf}` : `${execLabel}`;
      const riskLabel = st.risk_level || "冠军默认";
      const stratLvlPart = st.strategy === "pa_v2.1" ? ` · 参数: ${st.strategy_level || "V2冠军快照"}` : "";
      metaLine.textContent = `模式: ${st.dry_run ? "DRY-RUN" : "DEMO"} · 策略: ${st.strategy} (${tfLabel}) · 风控: ${riskLabel}${stratLvlPart} · run_id: ${st.run_id || "初始化中..."}`;
    } else {
      metaLine.textContent = "实时引擎未启动";
    }
  }
}

function appendLiveLogLine(entry) {
  const box = document.getElementById("ops-live-log-box");
  if (!box) return;
  const div = document.createElement("div");
  div.className = "log-line";
  div.innerHTML = `<span class="log-ts">[${fmtClock(entry.ts)}]</span><span class="log-${escHtml(entry.level || "INFO")}">${escHtml(entry.message)}</span>`;
  box.appendChild(div);
  while (box.childNodes.length > 250) {
    box.removeChild(box.firstChild);
  }
  box.scrollTop = box.scrollHeight;
}

function connectLiveLogStream() {
  if (liveEventSource) {
    liveEventSource.close();
  }
  liveEventSource = new EventSource("/api/live/logs/stream");
  liveEventSource.addEventListener("log", (ev) => {
    const entry = JSON.parse(ev.data);
    appendLiveLogLine(entry);
    if (entry.message && entry.message.includes("run_id=")) {
      refreshLiveStatus();
    }
  });
  liveEventSource.onerror = () => {
    // Reconnect gently if closed
    if (liveEventSource) {
      liveEventSource.close();
      liveEventSource = null;
    }
  };
}

export async function refreshLiveStatus() {
  try {
    const st = await apiGet("/api/live/status");
    renderLiveStatus(st);
    const box = document.getElementById("ops-live-log-box");
    if (box && st.recent_logs?.length && box.childNodes.length === 0) {
      for (const entry of st.recent_logs) {
        appendLiveLogLine(entry);
      }
    }
  } catch (_) {}
}

function renderEnvRiskCard(meta) {
  const host = document.getElementById("ops-env-risk-body");
  if (!host || !meta) return;
  const env = meta.environment || {};
  const defStrat = meta.default_strategy || "pa_v2.1";
  const risk = meta.strategy_risks?.[defStrat] || meta.risk || {};
  const isKelly = risk.sizing_mode && risk.sizing_mode !== "fixed";
  const fmtCap = (v) => (Number(v) <= 0 ? "不限 (0)" : `${v} 单`);
  const sizingDesc = isKelly
    ? `分数凯利 f=${risk.kelly_fraction} (${(Number(risk.kelly_min_risk_pct) * 100).toFixed(1)}~${(Number(risk.kelly_max_risk_pct) * 100).toFixed(1)}%)`
    : `固定比例 ${(Number(risk.risk_per_trade_pct) * 100).toFixed(2)}%`;
  const ddThrottle =
    Number(risk.drawdown_reduce_threshold_pct) > 0
      ? `≥${(Number(risk.drawdown_reduce_threshold_pct) * 100).toFixed(0)}% 自动降仓`
      : "关闭";

  const badgeFor = (val) => {
    const ok = val && !String(val).startsWith("未配置");
    return `<span class="badge ${ok ? "APPROVED" : "ARCHIVED"}">${escHtml(val || "未配置")}</span>`;
  };

  const renderProxyStatus = () => {
    if (env.proxy_mode === "explicit" || env.proxy_enabled) {
      return `<span class="badge APPROVED">已显式启用</span> ${escHtml(env.effective_proxy || env.socks5_proxy || env.http_proxy || "-")}`;
    }
    if (env.proxy_mode === "system" && env.effective_proxy) {
      return `<span class="badge APPROVED">跟随系统代理</span> ${escHtml(env.effective_proxy)}`;
    }
    return `<span class="badge ARCHIVED">直连（无代理）</span>`;
  };

  host.innerHTML = `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:12px;">
      <div class="metric-box">
        <div class="k">代理状态 (QE_PROXY)</div>
        <div style="margin-top:4px;font-size:12px;" class="mono">
          ${renderProxyStatus()}
        </div>
      </div>
      <div class="metric-box">
        <div class="k">币安合约模式</div>
        <div style="margin-top:4px;font-size:12px;" class="mono">
          <span class="badge ${env.binance_use_demo ? "DEMO" : "MAINNET"}">${env.binance_use_demo ? "DEMO 模拟盘" : "MAINNET 实盘"}</span>
        </div>
      </div>
      <div class="metric-box">
        <div class="k">API Key / Secret (严格脱敏)</div>
        <div style="margin-top:4px;display:flex;gap:6px;flex-wrap:wrap;">
          ${badgeFor(env.binance_api_key_status)}
          ${badgeFor(env.binance_api_secret_status)}
        </div>
      </div>
      <div class="metric-box">
        <div class="k">通知渠道就绪状态</div>
        <div style="margin-top:4px;display:flex;gap:6px;flex-wrap:wrap;">
          <span style="font-size:11px;" class="muted">飞书:</span> ${badgeFor(env.feishu_status)}
          <span style="font-size:11px;" class="muted">TG:</span> ${badgeFor(env.telegram_status)}
        </div>
      </div>
    </div>

    <div class="form-label" style="margin-bottom:5px;">组合风控 6 道闸门生效参数 (${escHtml(defStrat)} 冠军风控 · 只读)</div>
    <div class="table-wrap" style="border:1px solid var(--border-subtle);border-radius:6px;">
      <table>
        <thead><tr><th>风控项</th><th>生效值</th><th>风控项</th><th>生效值</th></tr></thead>
        <tbody>
          <tr><td>仓位计算模型</td><td class="num">${escHtml(sizingDesc)}</td><td>总在途风险上限</td><td class="num">${(Number(risk.max_portfolio_risk_pct) * 100).toFixed(2)}%</td></tr>
          <tr><td>同向相关性上限</td><td class="num">${(Number(risk.max_correlated_risk_pct) * 100).toFixed(2)}%</td><td>回撤自适应降仓</td><td class="num">${escHtml(ddThrottle)}</td></tr>
          <tr><td>单品种 / 单周期并发</td><td class="num">${escHtml(fmtCap(risk.max_positions_per_symbol))} / ${escHtml(fmtCap(risk.max_positions_per_tf))}</td><td>同品种双向对冲</td><td class="num">${risk.allow_hedge ? "允许" : "禁止"}</td></tr>
          <tr><td>单日亏损熔断</td><td class="num">-${(Number(risk.daily_loss_limit_pct) * 100).toFixed(1)}% / ${escHtml(risk.max_consecutive_losses)}连亏</td><td>最大杠杆 / 费损上限</td><td class="num">${escHtml(risk.max_leverage)}x / ≤${(Number(risk.max_fee_to_risk_ratio) * 100).toFixed(0)}%</td></tr>
        </tbody>
      </table>
    </div>
  `;
}

export async function refreshOpsMeta() {
  try {
    const meta = await apiGet("/api/workbench/meta");
    renderParquetCard(meta.parquet_cache);
    renderEnvRiskCard(meta);
  } catch (err) {
    console.error("Failed to refresh ops meta:", err);
  }
}

export function initOpsView(meta, { onJumpToChart } = {}) {
  jumpToChartFn = onJumpToChart;
  const container = document.getElementById("view-ops");
  if (!container) return;

  const symbols = (meta?.symbols || []).map((s) => s.symbol);

  container.innerHTML = `
    <div class="ops-grid">
      <!-- Card 1: Local Parquet Cache -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">📦 本地 Parquet 行情缓存管理</div>
          <button class="btn btn-sm" id="ops-refresh-pq">↻ 刷新状态</button>
        </div>
        <div class="card-body" id="ops-parquet-body"></div>
      </div>

      <!-- Card 2: Smoke Test -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">🩺 模拟盘 API 5 步冒烟测试</div>
          <div style="display:flex;gap:6px;align-items:center;">
            <select id="ops-smoke-symbol" style="padding:4px 8px;">
              ${symbols.map((s) => `<option value="${escHtml(s)}">${escHtml(s)}</option>`).join("")}
            </select>
            <button class="btn btn-sm btn-primary" id="ops-smoke-run">▶ 运行 5 步测试</button>
          </div>
        </div>
        <div class="card-body" id="ops-smoke-steps"></div>
      </div>

      <!-- Card 3: Live / Demo Daemon Controller -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">
            <span>📡 模拟盘实时引擎控制台</span>
            <span class="badge ARCHIVED" id="ops-live-badge">STOPPED</span>
          </div>
          <div style="display:flex;gap:6px;align-items:center;">
            <button type="button" class="btn btn-sm" id="ops-live-load-champ" title="一键恢复 PA_V2.1 V2 无限多单并发通用冠军 (20261225_2305) 启动参数">🏆 冠军预设</button>
            <button class="btn btn-sm" id="ops-live-jump" disabled>📈 查看实时 K 线</button>
          </div>
        </div>
        <div class="card-body">
          <div class="form-row-2" style="margin-bottom:8px;">
            <select id="ops-live-mode">
              <option value="dry" selected>Dry-Run (仅监听主网行情不发单)</option>
              <option value="demo">正式连接模拟盘发单 (DEMO)</option>
            </select>
            <input type="number" id="ops-live-warmup" value="${meta?.pa_champion?.recommended_warmup_bars ?? 28800}" min="0" max="50000" title="预热 5m K 线根数（0 = 按周期×慢均线自动计算，当前 1d EMA100 建议 28800）" placeholder="预热 5m K 线根数 (0=自动)" />
          </div>
          <div id="ops-live-tf-grid" style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:8px;">
            <select id="ops-live-strategy">
              ${(meta?.strategies || ["pa_v1_mvp", "pa_v2", "pa_v2.1"])
                .map((s) => `<option value="${escHtml(s)}" ${s === (meta?.default_strategy || "pa_v2.1") ? "selected" : ""}>${escHtml(meta?.pa_strategy_meta?.[s]?.label || s)}</option>`)
                .join("")}
            </select>
            <select id="ops-live-exec-tf">
              <option value="" selected>🏆 执行: 配置默认 (分品种多周期)</option>
              <option value="4h,1d">多周期并发: 4h,1d</option>
              <option value="5m,15m">多周期并发: 5m,15m</option>
              <option value="15m,1h">多周期并发: 15m,1h</option>
              ${["5m", "15m", "30m", "1h", "4h", "1d"].map((t) => `<option value="${t}">单周期: ${t}</option>`).join("")}
            </select>
            <select id="ops-live-ctx-tf">
              ${["1h", "4h", "1d"].map((t) => `<option value="${t}">背景: ${t}</option>`).join("")}
            </select>
          </div>
          <div class="risk-preview-card" id="ops-live-strategy-hint" style="margin-bottom:8px;"></div>
          <div id="ops-live-level-grid" class="form-row-2" style="margin-bottom:10px;">
            <select id="ops-live-risk-level" title="组合风控等级">
              <option value="" selected>🏆 风控: YAML 冠军策略默认 (分数凯利+无限多单)</option>
              <option value="conservative">风控: 保守 (0.5% / 3x / 多单不限)</option>
              <option value="moderate">风控: 稳健 (1.0% / 5x / 多单不限)</option>
              <option value="aggressive">风控: 激进 (2.0% / 8x / 多单不限)</option>
            </select>
            <select id="ops-live-strategy-level" title="PA_V2.1 底层策略参数档位">
              <option value="" selected>🏆 底层参数: V2 无限多单冠军快照 (20261225_2305)</option>
              <option value="conservative">底层参数: 保守 (严选信号)</option>
              <option value="moderate">底层参数: 稳健 (均衡)</option>
              <option value="aggressive">底层参数: 激进 (高频)</option>
            </select>
          </div>
          <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;flex-wrap:wrap;">
            <button class="btn btn-success" id="ops-live-start">▶ 启动实时引擎</button>
            <button class="btn btn-danger" id="ops-live-stop" disabled>■ 停止引擎</button>
            <button class="btn btn-sm" id="ops-live-net-check" type="button">🌐 网络体检</button>
            <span class="muted mono" style="font-size:11px;overflow:hidden;text-overflow:ellipsis;" id="ops-live-meta">实时引擎未启动</span>
          </div>
          <div id="ops-live-preflight-alert" style="display:none;"></div>
          <div class="live-log-box" id="ops-live-log-box"></div>
        </div>
      </div>

      <!-- Card 4: Read-Only Masked Env & Risk Config -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">🛡️ 环境与风控配置检视（只读脱敏）</div>
          <span class="badge OK">零明文密钥</span>
        </div>
        <div class="card-body" id="ops-env-risk-body"></div>
      </div>
    </div>
  `;

  renderParquetCard(meta?.parquet_cache || []);
  renderSmokeSteps();
  renderEnvRiskCard(meta);

  document.getElementById("ops-refresh-pq")?.addEventListener("click", () => refreshOpsMeta());

  // Smoke test button
  const smokeBtn = document.getElementById("ops-smoke-run");
  smokeBtn?.addEventListener("click", async () => {
    const symbol = document.getElementById("ops-smoke-symbol")?.value || "BTCUSDT";
    smokeBtn.disabled = true;
    smokeBtn.textContent = "⏳ 测试中...";
    renderSmokeSteps();
    try {
      const snap = await apiPost("/api/jobs/smoke-test", { symbol });
      trackJob(snap, {
        onDone: (finalSnap) => {
          smokeBtn.disabled = false;
          smokeBtn.textContent = "▶ 运行 5 步测试";
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result?.steps) {
            renderSmokeSteps(finalSnap.result.steps);
          } else {
            renderSmokeSteps(finalSnap.result?.steps || null, finalSnap.error || "冒烟测试失败");
          }
        },
      });
    } catch (err) {
      smokeBtn.disabled = false;
      smokeBtn.textContent = "▶ 运行 5 步测试";
      showToast(`冒烟测试提交失败: ${err.message}`, "error");
    }
  });

  // Live daemon start/stop
  const singleTfList = meta?.single_tf_strategies || ["pa_v2.1"];
  function buildLiveCliPreview() {
    const strat = document.getElementById("ops-live-strategy")?.value || "pa_v2.1";
    const isSingle = singleTfList.includes(strat);
    const execTf = document.getElementById("ops-live-exec-tf")?.value || "";
    const ctxTf = document.getElementById("ops-live-ctx-tf")?.value || "1h";
    const riskLvl = document.getElementById("ops-live-risk-level")?.value || "";
    const stratLvl = strat === "pa_v2.1" ? (document.getElementById("ops-live-strategy-level")?.value || "") : "";
    const warmup = Number(document.getElementById("ops-live-warmup")?.value) || 300;
    const isDry = document.getElementById("ops-live-mode")?.value === "dry";
    const parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_live_demo.py", "--strategy", strat];
    if (execTf) parts.push("--exec-tf", execTf);
    if (!isSingle && ctxTf) parts.push("--ctx-tf", ctxTf);
    if (riskLvl) parts.push("--risk-level", riskLvl);
    if (stratLvl) parts.push("--strategy-level", stratLvl);
    parts.push("--warmup-bars", String(warmup));
    if (isDry) parts.push("--dry-run");
    return parts.join(" ");
  }
  function syncLiveCtxVisibility(fromStrategyChange = false) {
    const strat = document.getElementById("ops-live-strategy")?.value || "pa_v2.1";
    const isSingle = singleTfList.includes(strat);
    const isPaV21 = strat === "pa_v2.1";
    const execSel = document.getElementById("ops-live-exec-tf");
    const ctxSel = document.getElementById("ops-live-ctx-tf");
    const grid = document.getElementById("ops-live-tf-grid");
    const stratLvlSel = document.getElementById("ops-live-strategy-level");
    const lvlGrid = document.getElementById("ops-live-level-grid");
    const hintEl = document.getElementById("ops-live-strategy-hint");
    if (fromStrategyChange && execSel) {
      const sMeta = meta?.pa_strategy_meta?.[strat];
      execSel.value = isSingle ? "" : (sMeta?.default_exec_tf || (strat === "pa_v1_mvp" ? "5m" : "15m"));
    }
    if (ctxSel) ctxSel.style.display = isSingle ? "none" : "";
    if (grid) grid.style.gridTemplateColumns = isSingle ? "1fr 1fr" : "1fr 1fr 1fr";
    if (stratLvlSel) stratLvlSel.style.display = isPaV21 ? "" : "none";
    if (lvlGrid) lvlGrid.style.gridTemplateColumns = isPaV21 ? "1fr 1fr" : "1fr";
    if (hintEl) {
      const sMeta = meta?.pa_strategy_meta?.[strat];
      const execVal = execSel?.value || "";
      const riskLvl = document.getElementById("ops-live-risk-level")?.value || "";
      const stratLvl = isPaV21 ? (document.getElementById("ops-live-strategy-level")?.value || "") : "";
      const effRisk = riskLvl
        ? meta?.risk_presets?.[riskLvl]?.params
        : (meta?.strategy_risks?.[strat] || meta?.risk);
      const fmtCap = (v) => (Number(v) <= 0 ? "不限" : `${v}单`);
      let detailLine = "";
      if (isPaV21) {
        const tfMap = meta?.pa_champion?.exec_tfs_by_symbol || {};
        const tfSummary = execVal
          ? `全部标的覆盖 [${execVal}]`
          : Object.entries(tfMap).map(([sym, tfs]) => `${sym}:[${tfs.join(",")}]`).join(" / ");
        const cp = meta?.pa_champion?.params || {};
        const paramSummary = stratLvl
          ? `底层档位: ${stratLvl}`
          : `🏆 V2冠军: ${cp.entry_order_mode || "limit_pullback"}(${cp.limit_entry_retrace || "0.35"}) · EMA${cp.slow_ema_period ?? 100} · ${cp.swing_target_r || "3.80"}R · 棘轮${cp.profit_lock_trigger_r || "1.60"}→+${cp.profit_lock_sl_r || "0.80"}R`;
        const riskSummary = effRisk
          ? (effRisk.sizing_mode && effRisk.sizing_mode !== "fixed"
              ? `分数凯利 f=${effRisk.kelly_fraction} · 并发 ${fmtCap(effRisk.max_positions_per_symbol)}/${fmtCap(effRisk.max_positions_per_tf)} · 组合 ${(Number(effRisk.max_portfolio_risk_pct) * 100).toFixed(1)}%`
              : `固定 ${(Number(effRisk.risk_per_trade_pct) * 100).toFixed(2)}% · 并发 ${fmtCap(effRisk.max_positions_per_symbol)}/${fmtCap(effRisk.max_positions_per_tf)}`)
          : "";
        detailLine = `<div class="mono" style="font-size:11px;margin-top:4px;color:var(--text-primary);">${escHtml(paramSummary)}</div><div class="mono muted" style="font-size:10.5px;margin-top:2px;">周期: ${escHtml(tfSummary)} · 风控: ${escHtml(riskSummary)}</div>`;
      }
      hintEl.innerHTML = `<div class="risk-preview-desc">${escHtml(sMeta?.summary || strat)}</div>${detailLine}<div class="mono muted" style="font-size:10.5px;margin-top:4px;word-break:break-all;">${escHtml(buildLiveCliPreview())}</div>`;
    }
    if (!latestLiveStatus?.running) setActiveCli(buildLiveCliPreview());
  }
  document.getElementById("ops-live-strategy")?.addEventListener("change", () => syncLiveCtxVisibility(true));
  [
    "ops-live-exec-tf",
    "ops-live-ctx-tf",
    "ops-live-risk-level",
    "ops-live-strategy-level",
    "ops-live-mode",
    "ops-live-warmup",
  ].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => syncLiveCtxVisibility(false));
  });
  document.getElementById("ops-live-load-champ")?.addEventListener("click", () => {
    const stratEl = document.getElementById("ops-live-strategy");
    const execEl = document.getElementById("ops-live-exec-tf");
    const riskEl = document.getElementById("ops-live-risk-level");
    const stratLvlEl = document.getElementById("ops-live-strategy-level");
    const warmupEl = document.getElementById("ops-live-warmup");
    if (stratEl) stratEl.value = "pa_v2.1";
    if (execEl) execEl.value = "";
    if (riskEl) riskEl.value = "";
    if (stratLvlEl) stratLvlEl.value = "";
    if (warmupEl) warmupEl.value = String(meta?.pa_champion?.recommended_warmup_bars || 3000);
    syncLiveCtxVisibility(false);
    showToast("已一键恢复 PA_V2.1 V2 无限多单并发通用冠军 (20261225_2305) 启动参数（分品种多周期 + 分数凯利 + V2冠军快照）", "success");
  });
  syncLiveCtxVisibility(true);

  document.getElementById("ops-live-start")?.addEventListener("click", async () => {
    const strat = document.getElementById("ops-live-strategy")?.value || "pa_v2.1";
    const isSingle = singleTfList.includes(strat);
    const riskLvl = document.getElementById("ops-live-risk-level")?.value || "";
    const stratLvl = strat === "pa_v2.1" ? (document.getElementById("ops-live-strategy-level")?.value || "") : "";
    const execVal = document.getElementById("ops-live-exec-tf")?.value || "";
    const rawWarmup = document.getElementById("ops-live-warmup")?.value;
    const warmupVal = rawWarmup !== undefined && rawWarmup !== "" ? Number(rawWarmup) : (meta?.pa_champion?.recommended_warmup_bars ?? 28800);
    const payload = {
      dry_run: document.getElementById("ops-live-mode")?.value === "dry",
      warmup_bars: Number.isFinite(warmupVal) ? warmupVal : 28800,
      strategy: strat,
      exec_tf: execVal || (isSingle ? null : (strat === "pa_v1_mvp" ? "5m" : "15m")),
      ctx_tf: isSingle ? null : (document.getElementById("ops-live-ctx-tf")?.value || "1h"),
      risk_level: riskLvl || null,
      strategy_level: stratLvl || null,
    };
    const alertEl = document.getElementById("ops-live-preflight-alert");
    try {
      clearPreflightBanner(alertEl);
      const box = document.getElementById("ops-live-log-box");
      if (box) box.innerHTML = "";
      const st = await apiPost("/api/live/start", payload);
      renderLiveStatus(st);
      if (st.cli_command) setActiveCli(st.cli_command);
      connectLiveLogStream();
      showToast("模拟盘实时引擎已启动", "success");
    } catch (err) {
      renderPreflightFailureBanner(alertEl, err);
      showToast(`启动已阻止: ${err.status === 503 ? "网络与行情体检未通过" : err.message}`, "error");
    }
  });

  document.getElementById("ops-live-net-check")?.addEventListener("click", () => openNetworkCheckModal(true));

  document.getElementById("ops-live-stop")?.addEventListener("click", async () => {
    try {
      const st = await apiPost("/api/live/stop");
      renderLiveStatus(st);
      showToast("模拟盘实时引擎已停止", "info");
    } catch (err) {
      showToast(`停止失败: ${err.message}`, "error");
    }
  });

  document.getElementById("ops-live-jump")?.addEventListener("click", (e) => {
    const runId = e.currentTarget.dataset.runId;
    if (runId && jumpToChartFn) {
      jumpToChartFn(runId, null);
    }
  });

  refreshLiveStatus();
}

export function onOpsViewActivated() {
  refreshOpsMeta();
  refreshLiveStatus();
  if (latestLiveStatus?.cli_command) {
    setActiveCli(latestLiveStatus.cli_command);
  } else {
    setActiveCli(".\\.venv\\Scripts\\python.exe scripts/run_live_demo.py --dry-run");
  }
}
