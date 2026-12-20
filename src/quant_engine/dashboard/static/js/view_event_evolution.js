/**
 * Event View 3: Event WFO Evolution Studio (事件合约 Purged WFO 演进与版本审批)
 * Visual wrapper around evolve_dual_horizon.py / evolve_event_strategy.py + event_param_versions.
 */

import { apiGet, apiPost, copyText, escHtml, fmtTs, setActiveCli, showToast, trackJob } from "./jobs.js";

const state = {
  mode: "dual_horizon",
  window_minutes: 5,
  settlement_track: "SPOT_INDEX",
  trials: 60,
  holdout_days: 30,
  save_db: true,
};

function computeCli() {
  if (state.mode === "dual_horizon") {
    return ".\\.venv\\Scripts\\python.exe scripts/evolve_dual_horizon.py";
  }
  return [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/evolve_event_strategy.py",
    "--window-minutes",
    String(state.window_minutes),
    "--track",
    state.settlement_track,
    "--trials",
    String(state.trials),
    "--holdout-days",
    String(state.holdout_days),
  ].join(" ");
}

function updateCli() {
  const cli = computeCli();
  const el = document.getElementById("ec-evo-cli-preview");
  if (el) el.textContent = cli;
  setActiveCli(cli);
}

function renderEvoResult(res) {
  const host = document.getElementById("ec-evo-result-panel");
  if (!host || !res) return;
  const h = res.holdout_metrics || {};
  const d = res.dev_metrics || {};
  const checks = (res.redlines || [])
    .map(
      (r) => `<div style="display:flex;align-items:center;justify-content:space-between;padding:5px 0;border-bottom:1px dashed var(--border-subtle);font-size:12px;">
        <div><span class="badge ${r.passed ? "OK" : "FAIL"}">${r.passed ? "PASS" : "FAIL"}</span> ${escHtml(r.name)}</div>
        <span class="mono" style="font-weight:600;">${escHtml(r.detail)}</span>
      </div>`
    )
    .join("");

  host.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>🧬 事件合约演进验收结果</span>
          <span class="badge ${res.gate_passed ? "PASS" : "FAIL"}">${res.gate_passed ? "PASS -> SHADOW" : "CHECK REPORT"}</span>
        </div>
        <span class="mono muted" style="font-size:11px;">${escHtml(res.experiment_id || "")}</span>
      </div>
      <div class="card-body">
        <div class="metric-grid" style="margin-bottom:10px;">
          <div class="metric-box"><div class="k">DEV 30日收益</div><div class="v">${d.return_30d_equiv_pct !== undefined ? `${d.return_30d_equiv_pct}%` : "-"}</div></div>
          <div class="metric-box"><div class="k">Holdout 30日收益</div><div class="v pos">${h.return_30d_equiv_pct !== undefined ? `+${h.return_30d_equiv_pct}%` : "-"}</div></div>
          <div class="metric-box"><div class="k">Holdout 裸EV / 胜率</div><div class="v">${h.bare_ev_pct !== undefined ? `+${h.bare_ev_pct}% / ${h.win_rate_pct}%` : "-"}</div></div>
          <div class="metric-box"><div class="k">Holdout MaxDD / MC95</div><div class="v neg">${h.max_drawdown_pct !== undefined ? `${h.max_drawdown_pct}% / ${h.mc95_max_drawdown_pct}%` : "-"}</div></div>
        </div>
        ${checks ? `<div class="form-label">封存盲测 4 项验收红线</div>${checks}` : `<div class="muted" style="font-size:12px;">完整详情请查看后台任务日志与报告文件：${escHtml(res.raw_report_path || "-")}</div>`}
      </div>
    </div>
  `;
}

async function refreshEventParamVersions() {
  const host = document.getElementById("ec-evo-pv-body");
  if (!host) return;
  try {
    const list = await apiGet("/api/event/param-versions");
    if (!list.length) {
      host.innerHTML = `<div class="empty-state" style="padding:20px;">暂无事件合约参数版本（通过 4 项封存盲测红线后自动生成 SHADOW 候选）</div>`;
      return;
    }
    const rows = list
      .map(
        (pv) => `<tr>
          <td class="mono">${escHtml(pv.saved_at_iso || fmtTs(pv.created_at))}</td>
          <td class="mono">${escHtml(pv.version_id)}</td>
          <td class="mono">${escHtml(pv.strategy_id || "ec_v1")}</td>
          <td><span class="badge BACKTEST">${escHtml(pv.horizon_mode)}</span></td>
          <td><span class="badge ${escHtml(pv.status)}">${escHtml(pv.status)}</span></td>
          <td class="muted">${escHtml(pv.notes || "-")}</td>
          <td>
            <div style="display:flex;gap:6px;">
              ${pv.status !== "ACTIVE" ? `<button class="btn btn-sm btn-success ec-pv-act" data-id="${escHtml(pv.version_id)}" data-st="ACTIVE">批准 ACTIVE</button>` : ""}
              ${pv.status !== "ARCHIVED" ? `<button class="btn btn-sm ec-pv-act" data-id="${escHtml(pv.version_id)}" data-st="ARCHIVED">归档</button>` : ""}
            </div>
          </td>
        </tr>`
      )
      .join("");
    host.innerHTML = `<table><thead><tr><th>保存时间</th><th>版本 ID</th><th>策略</th><th>周期模式</th><th>状态</th><th>备注</th><th>审批</th></tr></thead><tbody>${rows}</tbody></table>`;
    host.querySelectorAll(".ec-pv-act").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await apiPost(`/api/event/param-versions/${encodeURIComponent(btn.dataset.id)}/status`, {
            status: btn.dataset.st,
            notes: `Event Studio updated to ${btn.dataset.st}`,
          });
          showToast(`事件参数版本已更新为 ${btn.dataset.st}`, "success");
          await refreshEventParamVersions();
        } catch (err) {
          btn.disabled = false;
          showToast(`更新失败: ${err.message}`, "error");
        }
      });
    });
  } catch (err) {
    host.innerHTML = `<div class="empty-state neg" style="padding:16px;">加载失败: ${escHtml(err.message)}</div>`;
  }
}

export function initEventEvolutionView() {
  const container = document.getElementById("view-ec-evolution");
  if (!container) return;

  container.innerHTML = `
    <div class="lab-grid">
      <div class="card">
        <div class="card-header">
          <div class="card-title">🧬 事件合约 Purged WFO 演进</div>
          <span class="badge BACKTEST">ec_v1</span>
        </div>
        <div class="card-body">
          <div class="form-group">
            <span class="form-label">演进流水线模式</span>
            <div class="segmented" id="ec-evo-mode-seg" style="width:100%;">
              <button type="button" class="active" data-mode="dual_horizon" style="flex:1;">5m+15m 双周期联合验收</button>
              <button type="button" data-mode="single_horizon" style="flex:1;">单周期 Optuna WFO</button>
            </div>
          </div>

          <div id="ec-evo-single-opts" style="display:none;">
            <div class="form-row-2">
              <div class="form-group">
                <label class="form-label" for="ec-evo-win">事件窗口</label>
                <select id="ec-evo-win">
                  <option value="5" selected>5m 事件合约</option>
                  <option value="15">15m 事件合约</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label" for="ec-evo-track">结算轨道</label>
                <select id="ec-evo-track">
                  <option value="SPOT_INDEX" selected>SPOT_INDEX</option>
                  <option value="TWAP_60S">TWAP_60S</option>
                </select>
              </div>
            </div>
            <div class="form-row-2">
              <div class="form-group">
                <label class="form-label" for="ec-evo-trials">Optuna 试验轮数</label>
                <input type="number" id="ec-evo-trials" min="5" max="200" value="60" />
              </div>
              <div class="form-group">
                <label class="form-label" for="ec-evo-holdout">封存盲测天数</label>
                <input type="number" id="ec-evo-holdout" min="7" max="90" value="30" />
              </div>
            </div>
          </div>

          <div class="form-group">
            <label class="check-chip" style="width:fit-content;">
              <input type="checkbox" id="ec-evo-save-db" checked /> 实验与通过版本写入 event_backtest.db
            </label>
          </div>

          <div class="form-group">
            <div class="form-label">
              <span>等效 CLI 命令预览</span>
              <button class="btn btn-sm" id="ec-evo-copy-cli" style="padding:1px 6px;">复制</button>
            </div>
            <div class="cli-preview" id="ec-evo-cli-preview"></div>
          </div>

          <button class="btn btn-primary" id="ec-evo-submit" style="width:100%;padding:9px;">
            🧬 启动事件合约 WFO 演进
          </button>
        </div>
      </div>

      <div class="report-stack">
        <div id="ec-evo-result-panel">
          <div class="card">
            <div class="empty-state">
              严格隔离前 120 天 DEV 滚动 Purged WFO 与最后 30 天封存盲测，100% 保证成交 Taker 费率压测，结果实时流式输出至底部任务终端。
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-header">
            <div class="card-title">📋 事件合约参数版本审批台 (event_param_versions)</div>
            <button class="btn btn-sm" id="ec-evo-refresh-pv">↻ 刷新</button>
          </div>
          <div class="card-body" id="ec-evo-pv-body" style="padding:0;"></div>
        </div>
      </div>
    </div>
  `;

  container.querySelectorAll("#ec-evo-mode-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#ec-evo-mode-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.mode = btn.dataset.mode;
      document.getElementById("ec-evo-single-opts").style.display = state.mode === "single_horizon" ? "" : "none";
      updateCli();
    });
  });

  document.getElementById("ec-evo-win")?.addEventListener("change", (e) => { state.window_minutes = Number(e.target.value); updateCli(); });
  document.getElementById("ec-evo-track")?.addEventListener("change", (e) => { state.settlement_track = e.target.value; updateCli(); });
  document.getElementById("ec-evo-trials")?.addEventListener("change", (e) => { state.trials = Number(e.target.value) || 60; updateCli(); });
  document.getElementById("ec-evo-holdout")?.addEventListener("change", (e) => { state.holdout_days = Number(e.target.value) || 30; updateCli(); });
  document.getElementById("ec-evo-save-db")?.addEventListener("change", (e) => { state.save_db = e.target.checked; });
  document.getElementById("ec-evo-copy-cli")?.addEventListener("click", () => copyText(computeCli()));
  document.getElementById("ec-evo-refresh-pv")?.addEventListener("click", () => refreshEventParamVersions());

  const submitBtn = document.getElementById("ec-evo-submit");
  submitBtn?.addEventListener("click", async () => {
    submitBtn.disabled = true;
    submitBtn.textContent = "⏳ WFO 演进运行中...";
    try {
      const snap = await apiPost("/api/event/jobs/evolution", state);
      trackJob(snap, {
        onDone: async (finalSnap) => {
          submitBtn.disabled = false;
          submitBtn.textContent = "🧬 启动事件合约 WFO 演进";
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            renderEvoResult(finalSnap.result);
            await refreshEventParamVersions();
          }
        },
      });
    } catch (err) {
      submitBtn.disabled = false;
      submitBtn.textContent = "🧬 启动事件合约 WFO 演进";
      showToast(`启动演进失败: ${err.message}`, "error");
    }
  });

  updateCli();
  refreshEventParamVersions();
}

export function onEventEvolutionActivated() {
  updateCli();
  refreshEventParamVersions();
}
