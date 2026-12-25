/**
 * View 3: Evolution Studio (自动演进中心)
 * Visual wrapper around scripts/run_evolution.py + param_versions approval workflow.
 */

import { apiGet, apiPost, copyText, escHtml, fmtTs, setActiveCli, showToast, trackJob } from "./jobs.js";

let appMeta = null;
let jumpToChartFn = null;

const state = {
  symbols: ["BTCUSDT"],
  strategy: "pa_v2.1",
  slice_mode: "RECENT_ADAPTIVE",
  days: 90,
  tf_pairs: ["5m", "15m", "30m", "1h"],
  n_trials: 20,
  n_folds: 3,
  top_k: 2,
  workers: 2,
  min_oos_trades: 25,
  save_db: true,
};

function isSingleTfStrategy(stratId) {
  const singleList = appMeta?.single_tf_strategies || ["pa_v2.1"];
  return singleList.includes(stratId);
}

function computeCli() {
  const parts = [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/run_evolution.py",
    "--symbols",
    ...state.symbols,
    "--strategy",
    state.strategy,
    "--slice-mode",
    state.slice_mode,
    "--days",
    String(state.days),
    "--tf-pairs",
    ...state.tf_pairs,
    "--n-trials",
    String(state.n_trials),
    "--n-folds",
    String(state.n_folds),
    "--top-k",
    String(state.top_k),
    "--workers",
    String(state.workers),
    "--min-oos-trades",
    String(state.min_oos_trades),
  ];
  if (!state.save_db) parts.push("--no-save-db");
  return parts.join(" ");
}

function updateCliPreview() {
  const cli = computeCli();
  const el = document.getElementById("evo-cli-preview");
  if (el) el.textContent = cli;
  setActiveCli(cli);
}

const REGIME_COLORS = {
  TREND_UP: "#089981",
  TREND_DOWN: "#f23645",
  HIGH_VOL_RANGE: "#f59e0b",
  LOW_VOL_CHOP: "#64748b",
};

function renderEvolutionResult(result) {
  const host = document.getElementById("evo-results-panel");
  if (!host) return;
  if (!result || !result.symbols?.length) return;

  let html = "";
  for (const block of result.symbols) {
    const regEntries = Object.entries(block.regime_distribution || {});
    const regBar = regEntries
      .map(
        ([k, pct]) =>
          `<div style="width:${pct}%;background:${REGIME_COLORS[k] || "#3b82f6"};" title="${escHtml(k)}: ${pct}%"></div>`
      )
      .join("");
    const regLegend = regEntries
      .map(
        ([k, pct]) =>
          `<span class="mono"><span class="legend-dot" style="background:${REGIME_COLORS[k] || "#3b82f6"};"></span>${escHtml(k)} ${pct}%</span>`
      )
      .join("");

    const ablationRows = (block.ablation_results || [])
      .map(
        (r, i) => `<tr>
          <td class="num">#${i + 1}</td>
          <td class="mono">${escHtml(r.timeframe_pair)}</td>
          <td class="mono">${escHtml(r.preset_name)}</td>
          <td class="num">${r.trades}</td>
          <td class="num">${r.win_rate.toFixed(1)}%</td>
          <td class="num ${r.expectancy_r >= 0 ? "pos" : "neg"}">${r.expectancy_r >= 0 ? "+" : ""}${r.expectancy_r.toFixed(3)}R</td>
          <td class="num">${r.max_drawdown_r.toFixed(2)}R</td>
          <td class="num ${r.net_pnl >= 0 ? "pos" : "neg"}">${r.net_pnl >= 0 ? "+" : ""}${r.net_pnl.toFixed(2)}</td>
        </tr>`
      )
      .join("");

    const candCards = (block.top_candidates || [])
      .map((c, idx) => {
        const runId = (block.persisted_run_ids || [])[idx] || "";
        const checksHtml = (c.gate_checks || [])
          .map(
            (ch) => `
            <div style="display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px dashed var(--border-subtle);font-size:12px;">
              <span class="badge ${ch.passed ? "OK" : "FAIL"}">${ch.passed ? "OK" : "FAIL"}</span>
              <span class="mono" style="min-width:130px;">${escHtml(ch.name)}</span>
              <span class="muted">${escHtml(ch.detail)}</span>
            </div>`
          )
          .join("");
        return `
          <div class="card" style="margin-bottom:10px;">
            <div class="card-header">
              <div class="card-title">
                <span>候选 #${idx + 1}</span>
                <span class="badge BACKTEST">${escHtml(c.timeframe_pair)}</span>
                <span class="badge ${c.gate_passed ? "PASS" : "FAIL"}">${c.gate_passed ? "PASS -> SHADOW" : "GATE FAIL"}</span>
              </div>
              <div style="display:flex;gap:8px;align-items:center;">
                <span class="mono muted" style="font-size:11px;">${escHtml(c.experiment_id)}</span>
                ${
                  runId
                    ? `<button class="btn btn-sm btn-primary evo-jump-chart" data-run-id="${escHtml(runId)}" data-symbol="${escHtml(block.symbol)}">📈 看图复盘</button>`
                    : ""
                }
              </div>
            </div>
            <div class="card-body">
              <div class="metric-grid" style="margin-bottom:10px;">
                <div class="metric-box"><div class="k">IS Exp(R)</div><div class="v ${c.is_expectancy_r >= 0 ? "pos" : "neg"}">${c.is_expectancy_r >= 0 ? "+" : ""}${c.is_expectancy_r.toFixed(3)}R</div></div>
                <div class="metric-box"><div class="k">OOS Exp(R)</div><div class="v ${c.oos_expectancy_r >= 0 ? "pos" : "neg"}">${c.oos_expectancy_r >= 0 ? "+" : ""}${c.oos_expectancy_r.toFixed(3)}R</div></div>
                <div class="metric-box"><div class="k">OOS 笔数 / 胜率</div><div class="v">${c.oos_trades_count} · ${c.oos_win_rate.toFixed(1)}%</div></div>
              </div>
              <div class="form-label">4 道防过拟合晋升闸门逐项体检</div>
              ${checksHtml}
            </div>
          </div>
        `;
      })
      .join("");

    const tfColLabel = isSingleTfStrategy(block.strategy_id) ? "执行周期" : "周期对";
    const barsBadge =
      block.curated_bars_count && block.total_cached_bars
        ? `<span class="badge BACKTEST">切片 ${block.curated_bars_count} / ${block.total_cached_bars} 根</span>`
        : "";

    html += `
      <div class="card">
        <div class="card-header">
          <div class="card-title">📊 ${escHtml(block.symbol)} 市场背景切片分布 (${escHtml(block.slice_mode)}) ${barsBadge}</div>
        </div>
        <div class="card-body">
          <div class="dist-bar">${regBar}</div>
          <div class="dist-legend">${regLegend}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">🔬 Stage 1 周期与模块消融排行榜 · ${escHtml(block.symbol)}</div>
        </div>
        <div class="card-body" style="padding:0;">
          <div class="table-wrap" style="max-height:240px;">
            <table>
              <thead><tr><th>排名</th><th>${tfColLabel}</th><th>消融预设</th><th>笔数</th><th>胜率</th><th>Exp(R)</th><th>MaxDD</th><th>净盈亏</th></tr></thead>
              <tbody>${ablationRows || '<tr><td colspan="8" class="muted">无消融结果</td></tr>'}</tbody>
            </table>
          </div>
        </div>
      </div>

      <div>
        <div class="form-label" style="margin-bottom:6px;">🧬 Stage 2 Optuna WFO 候选与闸门体检 · ${escHtml(block.symbol)}</div>
        ${candCards || '<div class="card"><div class="empty-state">无候选参数产出</div></div>'}
      </div>
    `;
  }

  host.innerHTML = html;
  host.querySelectorAll(".evo-jump-chart").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (jumpToChartFn) jumpToChartFn(btn.dataset.runId, btn.dataset.symbol);
    });
  });
}

export async function refreshParamVersions() {
  const container = document.getElementById("evo-param-versions-body");
  if (!container) return;
  try {
    const list = await apiGet("/api/param-versions");
    if (!list.length) {
      container.innerHTML = `<div class="empty-state" style="padding:20px;">暂无策略参数版本记录（演进通过 4 道闸门后自动生成 SHADOW 候选）</div>`;
      return;
    }

    const rows = list
      .map(
        (pv) => `<tr>
          <td class="mono">${fmtTs(pv.created_at)}</td>
          <td class="mono">${escHtml(pv.version_id)}</td>
          <td class="mono">${escHtml(pv.strategy_id)}</td>
          <td class="mono">${escHtml(pv.symbol)}</td>
          <td class="mono">${escHtml(pv.timeframe_pair)}</td>
          <td><span class="badge ${escHtml(pv.status)}">${escHtml(pv.status)}</span></td>
          <td style="max-width:260px;overflow:hidden;text-overflow:ellipsis;font-size:11.5px;" title="${escHtml(pv.notes || "")}">${escHtml(pv.notes || "-")}</td>
          <td class="mono" style="max-width:180px;overflow:hidden;text-overflow:ellipsis;" title="${escHtml(JSON.stringify(pv.params))}">${escHtml(JSON.stringify(pv.params))}</td>
          <td>
            <div style="display:flex;gap:6px;">
              ${
                pv.status !== "ACTIVE"
                  ? `<button class="btn btn-sm btn-success pv-action" data-id="${escHtml(pv.version_id)}" data-status="ACTIVE">批准晋升 ACTIVE</button>`
                  : ""
              }
              ${
                pv.status !== "ARCHIVED"
                  ? `<button class="btn btn-sm pv-action" data-id="${escHtml(pv.version_id)}" data-status="ARCHIVED">归档</button>`
                  : ""
              }
            </div>
          </td>
        </tr>`
      )
      .join("");

    container.innerHTML = `
      <div class="table-wrap" style="max-height:300px;">
        <table>
          <thead><tr><th>创建时间</th><th>版本 ID</th><th>策略</th><th>标的</th><th>周期</th><th>状态</th><th>简介 / 归档说明</th><th>参数快照</th><th>人工审批</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;

    container.querySelectorAll(".pv-action").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const versionId = btn.dataset.id;
        const status = btn.dataset.status;
        btn.disabled = true;
        try {
          await apiPost(`/api/param-versions/${encodeURIComponent(versionId)}/status`, {
            status,
            notes: `Studio Web UI updated to ${status}`,
          });
          showToast(`参数版本 ${versionId} 已更新为 ${status}`, "success");
          await refreshParamVersions();
        } catch (err) {
          btn.disabled = false;
          showToast(`审批失败: ${err.message}`, "error");
        }
      });
    });
  } catch (err) {
    container.innerHTML = `<div class="empty-state neg">加载参数版本失败: ${escHtml(err.message)}</div>`;
  }
}

export function initEvolutionView(meta, { onJumpToChart } = {}) {
  appMeta = meta;
  jumpToChartFn = onJumpToChart;
  const container = document.getElementById("view-evolution");
  if (!container) return;

  const strategies = meta?.strategies || ["pa_v1_mvp", "pa_v2", "pa_v2.1"];
  if (meta?.default_strategy && strategies.includes(meta.default_strategy)) {
    state.strategy = meta.default_strategy;
  } else if (strategies.includes("pa_v2.1")) {
    state.strategy = "pa_v2.1";
  }

  const configuredSymbols = (meta?.symbols || []).map((s) => s.symbol);
  if (configuredSymbols.length) {
    state.symbols = [configuredSymbols[0]];
  }

  container.innerHTML = `
    <div class="lab-grid">
      <div class="card">
        <div class="card-header">
          <div class="card-title">🧬 自动演进流水线配置</div>
          <span class="badge BACKTEST">run_evolution.py</span>
        </div>
        <div class="card-body">
          <div class="form-group">
            <span class="form-label">目标交易对</span>
            <div class="chip-group">
              ${configuredSymbols
                .map(
                  (s) =>
                    `<label class="check-chip"><input type="checkbox" class="evo-sym-chk" value="${escHtml(s)}" ${state.symbols.includes(s) ? "checked" : ""} /> ${escHtml(s)}</label>`
                )
                .join("")}
            </div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="evo-strategy">目标策略</label>
              <select id="evo-strategy">
                ${strategies
                  .map(
                    (s) =>
                      `<option value="${escHtml(s)}" ${s === state.strategy ? "selected" : ""}>${escHtml(meta?.pa_strategy_meta?.[s]?.label || s)}</option>`
                  )
                  .join("")}
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="evo-slice-mode">背景切片模式</label>
              <select id="evo-slice-mode">
                <option value="RECENT_ADAPTIVE" selected>近期自适应</option>
                <option value="REGIME_BALANCED">跨行情均衡</option>
                <option value="CUSTOM_SLICE">自定义切片</option>
              </select>
            </div>
          </div>

          <div class="risk-preview-card" id="evo-strategy-summary" style="margin-bottom:10px;"></div>

          <div class="form-group">
            <span class="form-label" id="evo-tf-pool-label">Stage 1 消融周期池</span>
            <div class="chip-group" id="evo-tf-pool-group"></div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="evo-days">回溯天数</label>
              <input type="number" id="evo-days" min="7" max="365" value="90" />
            </div>
            <div class="form-group">
              <label class="form-label" for="evo-trials">Optuna 试验轮数</label>
              <input type="number" id="evo-trials" min="1" max="200" value="20" />
            </div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="evo-folds">WFO 折数</label>
              <input type="number" id="evo-folds" min="1" max="10" value="3" />
            </div>
            <div class="form-group">
              <label class="form-label" for="evo-workers">并行进程数</label>
              <input type="number" id="evo-workers" min="1" max="16" value="2" />
            </div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="evo-min-trades">闸门最小 OOS 笔数</label>
              <input type="number" id="evo-min-trades" min="1" max="500" value="25" />
            </div>
            <div class="form-group">
              <label class="form-label" for="evo-topk">落盘 Top-K 数量</label>
              <input type="number" id="evo-topk" min="1" max="10" value="2" />
            </div>
          </div>

          <div class="form-group">
            <label class="check-chip" style="width:fit-content;">
              <input type="checkbox" id="evo-save-db" checked /> 实验与 Top-K 落盘至 backtest.db
            </label>
          </div>

          <div class="form-group">
            <div class="form-label">
              <span>等效 CLI 命令预览</span>
              <button class="btn btn-sm" id="evo-copy-cli" style="padding:1px 6px;">复制</button>
            </div>
            <div class="cli-preview" id="evo-cli-preview"></div>
          </div>

          <button class="btn btn-primary" id="evo-submit-btn" style="width:100%;padding:9px;">
            🧬 启动自动演进流水线
          </button>
        </div>
      </div>

      <div class="report-stack">
        <div id="evo-results-panel" class="report-stack">
          <div class="card">
            <div class="empty-state">
              配置左侧参数并点击 <strong>「启动自动演进流水线」</strong>，后台将执行 Stage 1 周期/模块消融 → Stage 2 Optuna TPE Rolling WFO → 4 道防过拟合闸门体检。
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title">📋 策略参数版本库 (param_versions) 人工审批台</div>
            <button class="btn btn-sm" id="evo-refresh-pv">↻ 刷新版本</button>
          </div>
          <div class="card-body" id="evo-param-versions-body" style="padding:0;"></div>
        </div>
      </div>
    </div>
  `;

  // Bind inputs
  container.querySelectorAll(".evo-sym-chk").forEach((c) => {
    c.addEventListener("change", () => {
      state.symbols = Array.from(container.querySelectorAll(".evo-sym-chk:checked")).map((el) => el.value);
      updateCliPreview();
    });
  });
  function renderTfPoolChips() {
    const group = document.getElementById("evo-tf-pool-group");
    const label = document.getElementById("evo-tf-pool-label");
    if (!group) return;
    const isSingle = isSingleTfStrategy(state.strategy);
    if (label) {
      label.textContent = isSingle
        ? "Stage 1 单周期消融池 (纯单周期，无大周期)"
        : "Stage 1 周期对消融池 (exec_tf+ctx_tf)";
    }
    const sMeta = appMeta?.pa_strategy_meta?.[state.strategy];
    const sumEl = document.getElementById("evo-strategy-summary");
    if (sumEl) {
      sumEl.innerHTML = sMeta
        ? `<div class="risk-preview-desc">${escHtml(sMeta.summary)}</div>`
        : `<div class="risk-preview-desc">策略 ${escHtml(state.strategy)} 演进搜索</div>`;
    }
    const options = isSingle ? ["5m", "15m", "30m", "1h", "4h", "1d"] : ["5m+1h", "15m+1h", "15m+4h", "30m+4h"];
    state.tf_pairs = sMeta?.default_evo_tfs
      ? [...sMeta.default_evo_tfs]
      : isSingle
        ? ["15m", "1h", "4h", "1d"]
        : ["5m+1h", "15m+1h", "15m+4h"];
    group.innerHTML = options
      .map(
        (p) =>
          `<label class="check-chip"><input type="checkbox" class="evo-tf-chk" value="${p}" ${state.tf_pairs.includes(p) ? "checked" : ""} /> ${p}</label>`
      )
      .join("");
    group.querySelectorAll(".evo-tf-chk").forEach((c) => {
      c.addEventListener("change", () => {
        state.tf_pairs = Array.from(group.querySelectorAll(".evo-tf-chk:checked")).map((el) => el.value);
        updateCliPreview();
      });
    });
  }
  renderTfPoolChips();

  const bindVal = (id, key, isNum = false) => {
    document.getElementById(id).addEventListener("change", (e) => {
      state[key] = isNum ? Number(e.target.value) : e.target.value;
      if (id === "evo-strategy") renderTfPoolChips();
      updateCliPreview();
    });
  };
  bindVal("evo-strategy", "strategy");
  bindVal("evo-slice-mode", "slice_mode");
  bindVal("evo-days", "days", true);
  bindVal("evo-trials", "n_trials", true);
  bindVal("evo-folds", "n_folds", true);
  bindVal("evo-workers", "workers", true);
  bindVal("evo-min-trades", "min_oos_trades", true);
  bindVal("evo-topk", "top_k", true);

  document.getElementById("evo-save-db").addEventListener("change", (e) => {
    state.save_db = e.target.checked;
    updateCliPreview();
  });
  document.getElementById("evo-copy-cli").addEventListener("click", () => copyText(computeCli()));
  document.getElementById("evo-refresh-pv").addEventListener("click", () => refreshParamVersions());

  const submitBtn = document.getElementById("evo-submit-btn");
  submitBtn.addEventListener("click", async () => {
    if (!state.symbols.length || !state.tf_pairs.length) {
      showToast("请至少选择一个交易对和一个周期对", "error");
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = "⏳ 自动演进运行中...";
    try {
      const snap = await apiPost("/api/jobs/evolution", state);
      trackJob(snap, {
        onDone: async (finalSnap) => {
          submitBtn.disabled = false;
          submitBtn.textContent = "🧬 启动自动演进流水线";
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            renderEvolutionResult(finalSnap.result);
            await refreshParamVersions();
          }
        },
      });
    } catch (err) {
      submitBtn.disabled = false;
      submitBtn.textContent = "🧬 启动自动演进流水线";
      showToast(`启动演进失败: ${err.message}`, "error");
    }
  });

  updateCliPreview();
  refreshParamVersions();
}

export function onEvolutionViewActivated() {
  updateCliPreview();
  refreshParamVersions();
}
