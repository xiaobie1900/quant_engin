/**
 * Event View 2: Dual-Horizon Backtest Lab (事件合约双周期回测实验台)
 * Supports 5m+15m dual-horizon champion preset, 5m/15m single horizon,
 * Gate Maker/Taker fee + spread stress test, 4 redline checks, and jump to Event Review.
 */

import { apiPost, copyText, escHtml, setActiveCli, showToast, trackJob } from "./jobs.js";

let jumpToEventReviewFn = null;

const state = {
  horizon_mode: "dual_5m_15m",
  symbols: ["ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"],
  settlement_track: "SPOT_INDEX",
  execution_mode: "anchor_5050_hold",
  sizing_mode: "fixed_pct",
  use_maker_entry: false,
  taker_half_spread: 0.01,
  days: 30,
  initial_equity: 1000,
  min_prob_5m: 0.585,
  min_prob_15m: 0.605,
  min_ev: 0.01,
  stake_pct_5m: 0.008,
  stake_pct_15m: 0.022,
  max_concurrent_5m: 1,
  max_concurrent_15m: 2,
  chronological_cal_split: true,
  center_prior_bias: true,
  min_window_sigma_bps: 0.0,
  daily_loss_limit_pct: 0.05,
  dd_half_size_pct: 0.09,
  use_champion_preset: true,
  save_db: true,
};

function computeCli() {
  const parts = [
    ".\\.venv\\Scripts\\python.exe",
    "scripts/run_event_backtest.py",
    "--horizon",
    state.horizon_mode,
    "--symbols",
    state.symbols.join(","),
    "--track",
    state.settlement_track,
    "--mode",
    state.execution_mode,
    "--sizing",
    state.sizing_mode,
    "--days",
    String(state.days),
    "--initial-equity",
    String(state.initial_equity),
    "--min-ev",
    String(state.min_ev),
  ];
  if (state.horizon_mode === "dual_5m_15m" || state.horizon_mode === "5m") {
    parts.push("--min-prob-5m", String(state.min_prob_5m), "--stake-pct-5m", String(state.stake_pct_5m));
  }
  if (state.horizon_mode === "dual_5m_15m" || state.horizon_mode === "15m") {
    parts.push("--min-prob-15m", String(state.min_prob_15m), "--stake-pct-15m", String(state.stake_pct_15m));
  }
  if (state.use_maker_entry) {
    parts.push("--maker");
  } else {
    parts.push("--taker", "--taker-half-spread", String(state.taker_half_spread));
  }
  parts.push(state.use_champion_preset ? "--champion-preset" : "--no-champion-preset");
  parts.push(state.chronological_cal_split ? "--chronological-cal-split" : "--no-chronological-cal-split");
  parts.push(state.center_prior_bias ? "--center-prior-bias" : "--no-center-prior-bias");
  if (!state.save_db) parts.push("--no-save-db");
  return parts.join(" ");
}

function updateCli() {
  const cli = computeCli();
  const el = document.getElementById("ec-bt-cli-preview");
  if (el) el.textContent = cli;
  setActiveCli(cli);
}

function renderReport(res) {
  const host = document.getElementById("ec-bt-report-panel");
  if (!host) return;

  const redlinesHtml = (res.redlines || [])
    .map(
      (r) => `
      <div style="display:flex;align-items:center;justify-content:space-between;padding:5px 0;border-bottom:1px dashed var(--border-subtle);font-size:12px;">
        <div style="display:flex;align-items:center;gap:8px;">
          <span class="badge ${r.passed ? "OK" : "FAIL"}">${r.passed ? "PASS" : "FAIL"}</span>
          <span>${escHtml(r.name)}</span>
        </div>
        <span class="mono" style="font-weight:600;">${escHtml(r.detail)}</span>
      </div>`
    )
    .join("");

  const hRows = (res.by_horizon || [])
    .map(
      (h) => `<tr>
        <td><span class="badge BACKTEST">${escHtml(h.horizon)}</span></td>
        <td class="num">${h.trades}</td>
        <td class="num">${h.win_rate_pct.toFixed(2)}%</td>
        <td class="num ${h.bare_ev_pct >= 0 ? "pos" : "neg"}">${h.bare_ev_pct >= 0 ? "+" : ""}${h.bare_ev_pct.toFixed(2)}%</td>
        <td class="num ${h.net_pnl_usdt >= 0 ? "pos" : "neg"}">${h.net_pnl_usdt >= 0 ? "+" : ""}${h.net_pnl_usdt.toFixed(2)} U</td>
      </tr>`
    )
    .join("");

  const sRows = (res.by_symbol || [])
    .map(
      (b) => `<tr>
        <td class="mono" style="font-weight:600;">${escHtml(b.symbol)}</td>
        <td class="num">${b.trades}</td>
        <td class="num">${b.win_rate_pct.toFixed(2)}%</td>
        <td class="num ${b.bare_ev_pct >= 0 ? "pos" : "neg"}">${b.bare_ev_pct >= 0 ? "+" : ""}${b.bare_ev_pct.toFixed(2)}%</td>
        <td class="num ${b.net_pnl_usdt >= 0 ? "pos" : "neg"}">${b.net_pnl_usdt >= 0 ? "+" : ""}${b.net_pnl_usdt.toFixed(2)} U</td>
      </tr>`
    )
    .join("");

  const jumpBtn =
    res.save_db && res.run_id
      ? `<button class="btn btn-sm btn-primary" id="ec-bt-jump-review" data-run-id="${escHtml(res.run_id)}">📊 打开事件深度复盘</button>`
      : `<span class="muted mono" style="font-size:11px;">未落盘</span>`;

  host.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>🎯 事件合约回测报告</span>
          <span class="badge BACKTEST">${escHtml(res.horizon_mode)} · ${res.span_days}d</span>
          <span class="badge ${res.all_redlines_passed ? "PASS" : "FAIL"}">${res.all_redlines_passed ? "4/4 红线通过" : "未全部通过"}</span>
        </div>
        ${jumpBtn}
      </div>
      <div class="card-body">
        <div class="metric-grid">
          <div class="metric-box"><div class="k">期末权益</div><div class="v">${res.ending_equity.toFixed(2)} U</div></div>
          <div class="metric-box"><div class="k">30日等效收益</div><div class="v ${res.return_30d_equiv_pct >= 0 ? "pos" : "neg"}">${res.return_30d_equiv_pct >= 0 ? "+" : ""}${res.return_30d_equiv_pct.toFixed(2)}%</div></div>
          <div class="metric-box"><div class="k">交易笔数 / 胜率</div><div class="v">${res.total_trades} 笔 · ${res.win_rate_pct.toFixed(2)}%</div></div>
          <div class="metric-box"><div class="k">裸等额 EV</div><div class="v ${res.bare_ev_pct >= 0 ? "pos" : "neg"}">${res.bare_ev_pct >= 0 ? "+" : ""}${res.bare_ev_pct.toFixed(2)}%</div></div>
          <div class="metric-box"><div class="k">MaxDD / MC95</div><div class="v neg">${res.max_drawdown_pct.toFixed(2)}% / ${res.mc95_max_drawdown_pct.toFixed(2)}%</div></div>
          <div class="metric-box"><div class="k">Brier / ECE</div><div class="v mono">${res.brier_score.toFixed(4)} / ${res.ece_calibration.toFixed(4)}</div></div>
        </div>

        <div style="margin-top:12px;">
          <div class="form-label">4 项实盘验收红线体检</div>
          ${redlinesHtml}
        </div>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:12px;">
          <div>
            <div class="form-label" style="margin-bottom:4px;">分周期统计 (5m / 15m)</div>
            <div class="table-wrap" style="border:1px solid var(--border-subtle);border-radius:6px;">
              <table><thead><tr><th>周期</th><th>笔数</th><th>胜率</th><th>裸EV</th><th>净盈亏</th></tr></thead><tbody>${hRows}</tbody></table>
            </div>
          </div>
          <div>
            <div class="form-label" style="margin-bottom:4px;">6 币种绩效明细</div>
            <div class="table-wrap" style="border:1px solid var(--border-subtle);border-radius:6px;">
              <table><thead><tr><th>币种</th><th>笔数</th><th>胜率</th><th>裸EV</th><th>净盈亏</th></tr></thead><tbody>${sRows}</tbody></table>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;

  document.getElementById("ec-bt-jump-review")?.addEventListener("click", (e) => {
    if (jumpToEventReviewFn) jumpToEventReviewFn(e.currentTarget.dataset.runId, "BACKTEST");
  });
}

export function initEventBacktestView(eventMeta, { onJumpToReview } = {}) {
  jumpToEventReviewFn = onJumpToReview;
  const container = document.getElementById("view-ec-backtest");
  if (!container) return;

  const syms = eventMeta?.symbols || state.symbols;
  const champ = eventMeta?.champion_preset || {};

  container.innerHTML = `
    <div class="lab-grid">
      <div class="card">
        <div class="card-header">
          <div class="card-title">🧪 事件合约因果回测配置</div>
          <button class="btn btn-sm" id="ec-bt-load-champ" title="一键恢复 DUAL_V4_CHR_CTR_W7_20261227_1250 冠军参数">🏆 冠军预设</button>
        </div>
        <div class="card-body">
          <div class="risk-preview-card" style="margin-bottom:10px;">
            <div class="risk-preview-desc">${escHtml(champ.description || "5m+15m 双周期同账户因果回测，精确模拟 Gate 0% Maker / 0.07·p·(1-p) Taker 费率")}</div>
          </div>

          <div class="form-group">
            <span class="form-label">事件周期模式</span>
            <div class="segmented" id="ec-bt-horizon-seg" style="width:100%;">
              <button type="button" class="active" data-hm="dual_5m_15m" style="flex:1;">5m + 15m 双周期</button>
              <button type="button" data-hm="5m" style="flex:1;">仅 5m</button>
              <button type="button" data-hm="15m" style="flex:1;">仅 15m</button>
            </div>
          </div>

          <div class="form-group">
            <span class="form-label">交易币种（6 币种跨品种池化）</span>
            <div class="chip-group">
              ${syms
                .map(
                  (s) =>
                    `<label class="check-chip"><input type="checkbox" class="ec-bt-sym" value="${escHtml(s)}" checked /> ${escHtml(s)}</label>`
                )
                .join("")}
            </div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="ec-bt-track">结算轨道</label>
              <select id="ec-bt-track">
                <option value="SPOT_INDEX" selected>SPOT_INDEX (现货中间价)</option>
                <option value="TWAP_60S">TWAP_60S (60s TWAP)</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="ec-bt-mode">执行模式</label>
              <select id="ec-bt-mode">
                <option value="anchor_5050_hold" selected>anchor_5050_hold (冠军)</option>
                <option value="dynamic_edge_hold">dynamic_edge_hold</option>
                <option value="intra_window_swing">intra_window_swing</option>
                <option value="hybrid_ensemble">hybrid_ensemble</option>
              </select>
            </div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="ec-bt-sizing">仓位模式</label>
              <select id="ec-bt-sizing">
                <option value="fixed_pct" selected>fixed_pct (固定比例·零马丁)</option>
                <option value="fractional_kelly">fractional_kelly (分数凯利)</option>
                <option value="controlled_ladder">controlled_ladder (≤2阶受控)</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="ec-bt-fee-mode">成交费率压力</label>
              <select id="ec-bt-fee-mode">
                <option value="taker_stress" selected>Taker + 1tick 滑点 ($0.5275)</option>
                <option value="taker_live">Gate 实时 Taker ($0.5175)</option>
                <option value="maker">Maker 挂单 (0% 费率)</option>
              </select>
            </div>
          </div>

          <div class="form-row-2">
            <div class="form-group">
              <label class="form-label" for="ec-bt-days">评估窗口天数</label>
              <input type="number" id="ec-bt-days" min="3" max="365" value="30" />
            </div>
            <div class="form-group">
              <label class="form-label" for="ec-bt-equity">初始资金 (USDT)</label>
              <input type="number" id="ec-bt-equity" min="100" max="10000000" step="100" value="1000" />
            </div>
          </div>

          <div class="form-row-2" id="ec-bt-5m-row">
            <div class="form-group">
              <label class="form-label" for="ec-bt-p5">5m 胜率门槛</label>
              <input type="number" id="ec-bt-p5" step="0.005" min="0.50" max="0.85" value="0.585" />
            </div>
            <div class="form-group">
              <label class="form-label" for="ec-bt-s5">5m 单笔仓位比例</label>
              <input type="number" id="ec-bt-s5" step="0.001" min="0.002" max="0.10" value="0.008" />
            </div>
          </div>

          <div class="form-row-2" id="ec-bt-15m-row">
            <div class="form-group">
              <label class="form-label" for="ec-bt-p15">15m 胜率门槛</label>
              <input type="number" id="ec-bt-p15" step="0.005" min="0.50" max="0.85" value="0.605" />
            </div>
            <div class="form-group">
              <label class="form-label" for="ec-bt-s15">15m 单笔仓位比例</label>
              <input type="number" id="ec-bt-s15" step="0.001" min="0.002" max="0.10" value="0.022" />
            </div>
          </div>

          <div class="form-group" style="display:flex;gap:12px;flex-wrap:wrap;">
            <label class="check-chip"><input type="checkbox" id="ec-bt-champ-factors" checked /> 使用冠军因子簇与权重</label>
            <label class="check-chip"><input type="checkbox" id="ec-bt-save-db" checked /> 写入 event_backtest.db</label>
          </div>

          <div class="form-group">
            <div class="form-label">
              <span>等效 CLI 命令预览</span>
              <button class="btn btn-sm" id="ec-bt-copy-cli" style="padding:1px 6px;">复制</button>
            </div>
            <div class="cli-preview" id="ec-bt-cli-preview"></div>
          </div>

          <button class="btn btn-primary" id="ec-bt-submit" style="width:100%;padding:9px;">
            ▶ 开始运行事件合约回测
          </button>
        </div>
      </div>

      <div class="report-stack" id="ec-bt-report-panel">
        <div class="card">
          <div class="empty-state">
            配置左侧事件合约参数并点击 <strong>「开始运行事件合约回测」</strong>，后台将在独立 <code>event_backtest.db</code> 中以会话隔离方式记录回测结果，并输出 4 项实盘验收红线与 6 币种绩效明细。
          </div>
        </div>
      </div>
    </div>
  `;

  function syncHorizonRows() {
    const r5 = document.getElementById("ec-bt-5m-row");
    const r15 = document.getElementById("ec-bt-15m-row");
    if (r5) r5.style.display = state.horizon_mode === "15m" ? "none" : "";
    if (r15) r15.style.display = state.horizon_mode === "5m" ? "none" : "";
  }

  container.querySelectorAll("#ec-bt-horizon-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#ec-bt-horizon-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.horizon_mode = btn.dataset.hm;
      syncHorizonRows();
      updateCli();
    });
  });

  container.querySelectorAll(".ec-bt-sym").forEach((chk) => {
    chk.addEventListener("change", () => {
      state.symbols = Array.from(container.querySelectorAll(".ec-bt-sym:checked")).map((el) => el.value);
      updateCli();
    });
  });

  document.getElementById("ec-bt-track")?.addEventListener("change", (e) => { state.settlement_track = e.target.value; updateCli(); });
  document.getElementById("ec-bt-mode")?.addEventListener("change", (e) => { state.execution_mode = e.target.value; updateCli(); });
  document.getElementById("ec-bt-sizing")?.addEventListener("change", (e) => { state.sizing_mode = e.target.value; updateCli(); });
  document.getElementById("ec-bt-fee-mode")?.addEventListener("change", (e) => {
    const v = e.target.value;
    state.use_maker_entry = v === "maker";
    state.taker_half_spread = v === "taker_stress" ? 0.01 : 0.0;
    updateCli();
  });
  const bindNum = (id, key, fallback) => {
    const el = document.getElementById(id);
    if (!el) return;
    const handler = (e) => {
      const v = Number(e.target.value);
      state[key] = Number.isFinite(v) && e.target.value !== "" ? v : fallback;
      updateCli();
    };
    el.addEventListener("input", handler);
    el.addEventListener("change", handler);
  };
  bindNum("ec-bt-days", "days", 30);
  bindNum("ec-bt-equity", "initial_equity", 1000);
  bindNum("ec-bt-p5", "min_prob_5m", 0.585);
  bindNum("ec-bt-s5", "stake_pct_5m", 0.008);
  bindNum("ec-bt-p15", "min_prob_15m", 0.605);
  bindNum("ec-bt-s15", "stake_pct_15m", 0.022);
  document.getElementById("ec-bt-champ-factors")?.addEventListener("change", (e) => { state.use_champion_preset = e.target.checked; updateCli(); });
  document.getElementById("ec-bt-save-db")?.addEventListener("change", (e) => { state.save_db = e.target.checked; updateCli(); });
  document.getElementById("ec-bt-copy-cli")?.addEventListener("click", () => copyText(computeCli()));

  document.getElementById("ec-bt-load-champ")?.addEventListener("click", () => {
    state.horizon_mode = "dual_5m_15m";
    state.settlement_track = "SPOT_INDEX";
    state.execution_mode = "anchor_5050_hold";
    state.sizing_mode = "fixed_pct";
    state.use_maker_entry = false;
    state.taker_half_spread = 0.01;
    state.min_prob_5m = 0.585;
    state.min_prob_15m = 0.605;
    state.stake_pct_5m = 0.008;
    state.stake_pct_15m = 0.022;
    state.min_ev = 0.01;
    state.max_concurrent_5m = 1;
    state.max_concurrent_15m = 2;
    state.chronological_cal_split = true;
    state.center_prior_bias = true;
    state.min_window_sigma_bps = 0.0;
    state.use_champion_preset = true;
    container.querySelectorAll("#ec-bt-horizon-seg button").forEach((b) => b.classList.toggle("active", b.dataset.hm === "dual_5m_15m"));
    document.getElementById("ec-bt-track").value = "SPOT_INDEX";
    document.getElementById("ec-bt-mode").value = "anchor_5050_hold";
    document.getElementById("ec-bt-sizing").value = "fixed_pct";
    document.getElementById("ec-bt-fee-mode").value = "taker_stress";
    document.getElementById("ec-bt-p5").value = "0.585";
    document.getElementById("ec-bt-s5").value = "0.008";
    document.getElementById("ec-bt-p15").value = "0.605";
    document.getElementById("ec-bt-s15").value = "0.022";
    document.getElementById("ec-bt-champ-factors").checked = true;
    syncHorizonRows();
    updateCli();
    showToast("已加载双周期冠军预设 DUAL_V4_CHR_CTR_W7_20261227_1250", "success");
  });

  const submitBtn = document.getElementById("ec-bt-submit");
  submitBtn?.addEventListener("click", async () => {
    if (!state.symbols.length) {
      showToast("请至少选择一个交易币种", "error");
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = "⏳ 事件合约回测运行中...";
    try {
      const snap = await apiPost("/api/event/jobs/backtest", state);
      trackJob(snap, {
        onDone: (finalSnap) => {
          submitBtn.disabled = false;
          submitBtn.textContent = "▶ 开始运行事件合约回测";
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            renderReport(finalSnap.result);
          }
        },
      });
    } catch (err) {
      submitBtn.disabled = false;
      submitBtn.textContent = "▶ 开始运行事件合约回测";
      showToast(`提交事件合约回测失败: ${err.message}`, "error");
    }
  });

  syncHorizonRows();
  updateCli();
}

export function onEventBacktestActivated() {
  updateCli();
}
