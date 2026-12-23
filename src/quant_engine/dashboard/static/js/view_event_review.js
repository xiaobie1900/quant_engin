/**
 * Event View 1: Event Review & Calibration (事件合约复盘与校准)
 * - BACKTEST: session-isolated by run_id (`event_backtest.db`)
 * - DEMO / MAINNET: continuous monotonic timeline (`event_demo.db` / `event_mainnet.db`), NO session split
 */

import { apiGet, escHtml, fmtTs, fmtTsUtc, makeCstChartTimeOptions, showToast } from "./jobs.js";

let currentEnv = "BACKTEST";
let currentRunId = "";
let currentSymbol = "";
let currentHorizon = "";
let currentTab = "trades";
let cachedRuns = [];
let cachedDetail = null;
let equityChart = null;
let equitySeries = null;
let windowChart = null;
let windowCandleSeries = null;

function getThemeColors() {
  const dark = document.documentElement.dataset.theme !== "light";
  return {
    bg: dark ? "#0f141c" : "#ffffff",
    text: dark ? "#94a3b8" : "#475569",
    grid: dark ? "rgba(148,163,184,0.08)" : "rgba(15,23,42,0.06)",
    border: dark ? "#1f2937" : "#e2e8f0",
  };
}

function renderEquityChart(points) {
  const host = document.getElementById("ec-rev-equity-chart");
  if (!host || !window.LightweightCharts) return;
  if (equityChart) {
    equityChart.remove();
    equityChart = null;
    equitySeries = null;
  }
  if (!points || points.length === 0) {
    host.innerHTML = `<div class="empty-state" style="padding:36px;">暂无资金曲线数据</div>`;
    return;
  }
  host.innerHTML = "";
  const c = getThemeColors();
  equityChart = window.LightweightCharts.createChart(host, {
    width: host.clientWidth || 640,
    height: 230,
    layout: { background: { color: c.bg }, textColor: c.text },
    grid: { vertLines: { color: c.grid }, horzLines: { color: c.grid } },
    rightPriceScale: { borderColor: c.border },
    ...makeCstChartTimeOptions({ borderColor: c.border, timeVisible: true, secondsVisible: false }),
  });
  equitySeries = equityChart.addAreaSeries({
    lineColor: "#3b82f6",
    topColor: "rgba(59,130,246,0.28)",
    bottomColor: "rgba(59,130,246,0.02)",
    lineWidth: 2,
  });
  equitySeries.setData(points);
  equityChart.timeScale().fitContent();
}

async function inspectTradeWindow(trade) {
  const titleEl = document.getElementById("ec-rev-inspector-title");
  const detailEl = document.getElementById("ec-rev-inspector-detail");
  const chartHost = document.getElementById("ec-rev-window-chart");
  if (!detailEl || !chartHost) return;

  if (titleEl) {
    titleEl.textContent = `${trade.symbol} · ${trade.horizon_tag} · ${trade.outcome} (${trade.close_reason})`;
  }
  const pnlNum = Number(trade.net_pnl_usdt);
  detailEl.innerHTML = `
    <div class="metric-grid" style="grid-template-columns:repeat(3,1fr);margin-bottom:8px;">
      <div class="metric-box"><div class="k">预测胜率 / 预期EV</div><div class="v mono">${trade.model_prob_win}% / ${trade.net_ev_predicted >= 0 ? "+" : ""}${trade.net_ev_predicted}%</div></div>
      <div class="metric-box"><div class="k">买入价 / 结算价</div><div class="v mono">${escHtml(trade.entry_price)} → ${escHtml(trade.exit_price)}</div></div>
      <div class="metric-box"><div class="k">净盈亏 / ROI</div><div class="v ${pnlNum >= 0 ? "pos" : "neg"}">${pnlNum >= 0 ? "+" : ""}${pnlNum.toFixed(2)} U (${trade.roi_on_stake >= 0 ? "+" : ""}${trade.roi_on_stake}%)</div></div>
    </div>
    <div class="muted mono" style="font-size:11px;margin-bottom:6px;">
      窗口: ${fmtTs(trade.window_start_ts)} ~ ${fmtTs(trade.window_end_ts)} · 投入 ${escHtml(trade.stake_usdt)}U (${escHtml(trade.shares)}张) · 手续费 ${escHtml(trade.fee_usdt)}U · ${trade.is_maker_entry ? "Maker 0%" : "Taker"}
    </div>
  `;

  try {
    const padMs = 15 * 60_000;
    const res = await apiGet(
      `/api/event/bars?symbol=${encodeURIComponent(trade.symbol)}&start_ts=${trade.window_start_ts - padMs}&end_ts=${trade.window_end_ts + padMs}`
    );
    if (windowChart) {
      windowChart.remove();
      windowChart = null;
      windowCandleSeries = null;
    }
    if (!res.bars || res.bars.length === 0) {
      chartHost.innerHTML = `<div class="empty-state" style="padding:28px;">本地 event_1m 无该时间段 1m 现货 K 线缓存</div>`;
      return;
    }
    chartHost.innerHTML = "";
    const c = getThemeColors();
    windowChart = window.LightweightCharts.createChart(chartHost, {
      width: chartHost.clientWidth || 420,
      height: 195,
      layout: { background: { color: c.bg }, textColor: c.text },
      grid: { vertLines: { color: c.grid }, horzLines: { color: c.grid } },
      rightPriceScale: { borderColor: c.border },
      ...makeCstChartTimeOptions({ borderColor: c.border, timeVisible: true, secondsVisible: false }),
    });
    windowCandleSeries = windowChart.addCandlestickSeries({
      upColor: "#089981",
      downColor: "#f23645",
      borderVisible: false,
      wickUpColor: "#089981",
      wickDownColor: "#f23645",
    });
    windowCandleSeries.setData(res.bars);
    windowCandleSeries.setMarkers([
      {
        time: Math.floor(trade.window_start_ts / 1000),
        position: trade.outcome === "UP" ? "belowBar" : "aboveBar",
        color: trade.outcome === "UP" ? "#089981" : "#f23645",
        shape: trade.outcome === "UP" ? "arrowUp" : "arrowDown",
        text: `${trade.outcome} @${trade.entry_price}`,
      },
      {
        time: Math.floor(trade.window_end_ts / 1000),
        position: "aboveBar",
        color: pnlNum >= 0 ? "#089981" : "#f23645",
        shape: "circle",
        text: `${trade.close_reason}`,
      },
    ]);
    windowChart.timeScale().fitContent();
  } catch (err) {
    chartHost.innerHTML = `<div class="empty-state neg" style="padding:20px;">加载 1m K 线失败: ${escHtml(err.message)}</div>`;
  }
}

function renderAuditTable() {
  const host = document.getElementById("ec-rev-table-wrap");
  if (!host || !cachedDetail) return;
  const q = (document.getElementById("ec-rev-search")?.value || "").trim().toLowerCase();

  if (currentTab === "trades") {
    const rows = (cachedDetail.trades || [])
      .filter((t) => !q || `${t.symbol} ${t.horizon_tag} ${t.outcome} ${t.close_reason} ${t.trade_id}`.toLowerCase().includes(q))
      .slice()
      .reverse();
    host.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>窗口开始 (北京时间)</th><th>币种</th><th>周期</th><th>方向</th>
            <th>预测胜率</th><th>买入价</th><th>结算价</th><th>投入 (U)</th>
            <th>手续费</th><th>净盈亏</th><th>ROI</th><th>结算原因</th><th>权益</th>
          </tr>
        </thead>
        <tbody>
          ${
            rows.length
              ? rows
                  .map((t, idx) => {
                    const pnl = Number(t.net_pnl_usdt);
                    return `<tr class="ec-trade-row" data-idx="${idx}" style="cursor:pointer;">
                      <td class="mono" title="${escHtml(fmtTsUtc(t.window_start_ts))}">${fmtTs(t.window_start_ts)}</td>
                      <td class="mono" style="font-weight:600;">${escHtml(t.symbol)}</td>
                      <td><span class="badge BACKTEST">${escHtml(t.horizon_tag)}</span></td>
                      <td><span class="badge ${t.outcome === "UP" ? "APPROVED" : "FAIL"}">${escHtml(t.outcome)}</span></td>
                      <td class="num">${t.model_prob_win.toFixed(1)}%</td>
                      <td class="num mono">${escHtml(t.entry_price)}</td>
                      <td class="num mono">${escHtml(t.exit_price)}</td>
                      <td class="num">${Number(t.stake_usdt).toFixed(2)}</td>
                      <td class="num muted">${Number(t.fee_usdt).toFixed(2)}</td>
                      <td class="num ${pnl >= 0 ? "pos" : "neg"}">${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}</td>
                      <td class="num ${t.roi_on_stake >= 0 ? "pos" : "neg"}">${t.roi_on_stake >= 0 ? "+" : ""}${t.roi_on_stake.toFixed(1)}%</td>
                      <td class="mono">${escHtml(t.close_reason)}</td>
                      <td class="num mono">${Number(t.equity_after).toFixed(2)}</td>
                    </tr>`;
                  })
                  .join("")
              : `<tr><td colspan="13" class="muted" style="text-align:center;padding:18px;">当前条件下暂无事件合约交易记录</td></tr>`
          }
        </tbody>
      </table>
    `;
    host.querySelectorAll(".ec-trade-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        host.querySelectorAll(".ec-trade-row").forEach((r) => r.classList.remove("selected"));
        tr.classList.add("selected");
        inspectTradeWindow(rows[Number(tr.dataset.idx)]);
      });
    });
  } else {
    const rows = (cachedDetail.signals || []).filter(
      (s) => !q || `${s.symbol} ${s.horizon_tag} ${s.outcome} ${s.decision} ${s.reject_reason}`.toLowerCase().includes(q)
    );
    host.innerHTML = `
      <table>
        <thead>
          <tr><th>时间 (北京时间)</th><th>币种</th><th>周期</th><th>方向</th><th>模型胜率</th><th>盘口隐含</th><th>净EV</th><th>决策</th><th>原因 / 摘要</th></tr>
        </thead>
        <tbody>
          ${
            rows.length
              ? rows
                  .map(
                    (s) => `<tr>
                      <td class="mono" title="${escHtml(fmtTsUtc(s.ts_event))}">${fmtTs(s.ts_event)}</td>
                      <td class="mono" style="font-weight:600;">${escHtml(s.symbol)}</td>
                      <td><span class="badge BACKTEST">${escHtml(s.horizon_tag)}</span></td>
                      <td><span class="badge ${s.outcome === "UP" ? "APPROVED" : "FAIL"}">${escHtml(s.outcome)}</span></td>
                      <td class="num">${s.model_prob_win.toFixed(1)}%</td>
                      <td class="num">${s.market_implied_prob.toFixed(1)}%</td>
                      <td class="num ${s.net_ev_per_share >= 0 ? "pos" : "neg"}">${s.net_ev_per_share >= 0 ? "+" : ""}${s.net_ev_per_share.toFixed(2)}%</td>
                      <td><span class="badge ${s.decision === "APPROVED" ? "APPROVED" : "FAIL"}">${escHtml(s.decision)}</span></td>
                      <td class="muted">${escHtml(s.reject_reason || s.rationale_summary || "-")}</td>
                    </tr>`
                  )
                  .join("")
              : `<tr><td colspan="9" class="muted" style="text-align:center;padding:18px;">暂无信号审计记录（Shadow/Live 实时运行时自动记录每次窗口评估）</td></tr>`
          }
        </tbody>
      </table>
    `;
  }
}

function renderDetail(detail) {
  cachedDetail = detail;
  const s = detail.summary || {};

  // Populate symbol filter
  const symSel = document.getElementById("ec-rev-symbol");
  if (symSel) {
    const syms = detail.available_symbols || [];
    symSel.innerHTML = `<option value="">全部币种 (${syms.length})</option>` +
      syms.map((sym) => `<option value="${escHtml(sym)}" ${sym === currentSymbol ? "selected" : ""}>${escHtml(sym)}</option>`).join("");
  }

  // KPI strip
  const setTxt = (id, txt, cls = null) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = txt;
    if (cls !== null) el.className = `kpi-value ${cls}`;
  };
  const pnl = Number(s.net_pnl_usdt || 0);
  setTxt("ec-kpi-pnl", `${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)} U`, pnl >= 0 ? "pos" : "neg");
  setTxt("ec-kpi-eq", `期末 ${Number(s.ending_equity || 0).toFixed(2)} U`);
  setTxt("ec-kpi-ret30", `${s.return_30d_equiv_pct >= 0 ? "+" : ""}${Number(s.return_30d_equiv_pct || 0).toFixed(1)}%`, (s.return_30d_equiv_pct || 0) >= 0 ? "pos" : "neg");
  setTxt("ec-kpi-ret-sub", `区间 ${Number(s.total_return_pct || 0).toFixed(1)}%`);
  setTxt("ec-kpi-wr", `${Number(s.win_rate_pct || 0).toFixed(2)}%`);
  setTxt("ec-kpi-wl", `${s.wins || 0} 胜 / ${s.losses || 0} 负 (${s.total_trades || 0} 笔)`);
  setTxt("ec-kpi-ev", `${(s.bare_ev_pct || 0) >= 0 ? "+" : ""}${Number(s.bare_ev_pct || 0).toFixed(2)}%`, (s.bare_ev_pct || 0) >= 0 ? "pos" : "neg");
  setTxt("ec-kpi-fee", `手续费 ${Number(s.total_fees_usdt || 0).toFixed(2)} U`);
  setTxt("ec-kpi-dd", `${Number(s.max_drawdown_pct || 0).toFixed(2)}%`, "neg");
  setTxt("ec-kpi-mc95", `MC95: ${Number(s.mc95_max_drawdown_pct || 0).toFixed(2)}%`);
  setTxt("ec-kpi-brier", `${Number(s.brier_score || 0).toFixed(4)}`);
  setTxt("ec-kpi-ece", `ECE: ${Number(s.ece_calibration || 0).toFixed(4)}`);

  renderEquityChart(detail.equity_curve || []);

  // Horizon & Symbol breakdown
  const bdHost = document.getElementById("ec-rev-breakdown");
  if (bdHost) {
    const hRows = (s.by_horizon || [])
      .map(
        (h) => `<tr>
          <td><span class="badge BACKTEST">${escHtml(h.horizon)}</span></td>
          <td class="num">${h.trades}</td>
          <td class="num">${h.win_rate_pct.toFixed(1)}%</td>
          <td class="num ${h.bare_ev_pct >= 0 ? "pos" : "neg"}">${h.bare_ev_pct >= 0 ? "+" : ""}${h.bare_ev_pct.toFixed(2)}%</td>
          <td class="num ${h.net_pnl_usdt >= 0 ? "pos" : "neg"}">${h.net_pnl_usdt >= 0 ? "+" : ""}${h.net_pnl_usdt.toFixed(2)}</td>
        </tr>`
      )
      .join("");
    const sRows = (s.by_symbol || [])
      .map(
        (b) => `<tr>
          <td class="mono" style="font-weight:600;">${escHtml(b.symbol)}</td>
          <td class="num">${b.trades}</td>
          <td class="num">${b.win_rate_pct.toFixed(1)}%</td>
          <td class="num ${b.bare_ev_pct >= 0 ? "pos" : "neg"}">${b.bare_ev_pct >= 0 ? "+" : ""}${b.bare_ev_pct.toFixed(2)}%</td>
          <td class="num ${b.net_pnl_usdt >= 0 ? "pos" : "neg"}">${b.net_pnl_usdt >= 0 ? "+" : ""}${b.net_pnl_usdt.toFixed(2)}</td>
        </tr>`
      )
      .join("");
    bdHost.innerHTML = `
      <div class="form-label" style="margin-bottom:4px;">按周期拆分 (5m / 15m)</div>
      <div class="table-wrap" style="margin-bottom:10px;border:1px solid var(--border-subtle);border-radius:6px;">
        <table><thead><tr><th>周期</th><th>笔数</th><th>胜率</th><th>裸EV</th><th>净盈亏</th></tr></thead><tbody>${hRows || '<tr><td colspan="5" class="muted">-</td></tr>'}</tbody></table>
      </div>
      <div class="form-label" style="margin-bottom:4px;">按 6 币种拆分</div>
      <div class="table-wrap" style="border:1px solid var(--border-subtle);border-radius:6px;">
        <table><thead><tr><th>币种</th><th>笔数</th><th>胜率</th><th>裸EV</th><th>净盈亏</th></tr></thead><tbody>${sRows || '<tr><td colspan="5" class="muted">-</td></tr>'}</tbody></table>
      </div>
    `;
  }

  document.getElementById("ec-cnt-trades").textContent = String((detail.trades || []).length);
  document.getElementById("ec-cnt-signals").textContent = String((detail.signals || []).length);
  renderAuditTable();
}

async function loadCurrentView() {
  const runSel = document.getElementById("ec-rev-run-select");
  const contBadge = document.getElementById("ec-rev-cont-badge");
  const qs = new URLSearchParams();
  if (currentSymbol) qs.set("symbol", currentSymbol);
  if (currentHorizon) qs.set("horizon", currentHorizon);
  const qStr = qs.toString() ? `?${qs.toString()}` : "";

  try {
    if (currentEnv === "BACKTEST") {
      if (runSel) runSel.style.display = "";
      if (contBadge) contBadge.style.display = "none";
      cachedRuns = await apiGet("/api/event/runs");
      if (runSel) {
        runSel.innerHTML = cachedRuns.length
          ? cachedRuns
              .map(
                (r) =>
                  `<option value="${escHtml(r.run_id)}" ${r.run_id === currentRunId ? "selected" : ""}>[${escHtml(r.horizon_mode)}] ${escHtml(r.name)} · ${r.trade_count}笔 · WR ${r.win_rate_pct}%</option>`
              )
              .join("")
          : `<option value="">暂无事件回测记录（请先在双周期回测页运行）</option>`;
      }
      if (!cachedRuns.length) {
        renderDetail({ summary: {}, equity_curve: [], trades: [], signals: [], available_symbols: [] });
        return;
      }
      if (!currentRunId || !cachedRuns.some((r) => r.run_id === currentRunId)) {
        currentRunId = cachedRuns[0].run_id;
        if (runSel) runSel.value = currentRunId;
      }
      const detail = await apiGet(`/api/event/runs/${encodeURIComponent(currentRunId)}/detail${qStr}`);
      renderDetail(detail);
    } else {
      // DEMO & MAINNET: continuous monotonic timeline, NO session isolation
      if (runSel) runSel.style.display = "none";
      if (contBadge) {
        contBadge.style.display = "inline-flex";
        contBadge.textContent =
          currentEnv === "DEMO"
            ? "Shadow 模拟盘 · 连续实录 (不按会话隔离)"
            : "Gate 实盘 · 连续实录 (不按会话隔离)";
      }
      const detail = await apiGet(`/api/event/env/${currentEnv}/detail${qStr}`);
      renderDetail(detail);
    }
  } catch (err) {
    showToast(`加载事件合约复盘数据失败: ${err.message}`, "error");
  }
}

export function initEventReviewView() {
  const container = document.getElementById("view-ec-review");
  if (!container) return;

  container.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;height:100%;">
      <div class="chart-toolbar">
        <div class="segmented" id="ec-rev-env-seg">
          <button class="active" data-env="BACKTEST">回测 (按会话)</button>
          <button data-env="DEMO">Shadow 模拟盘 (连续)</button>
          <button data-env="MAINNET">Gate 实盘 (连续)</button>
        </div>
        <select id="ec-rev-run-select" style="min-width:300px;max-width:440px;"></select>
        <span class="badge APPROVED" id="ec-rev-cont-badge" style="display:none;padding:5px 10px;">连续实录</span>
        <select id="ec-rev-symbol" style="min-width:120px;"><option value="">全部币种</option></select>
        <div class="segmented" id="ec-rev-horizon-seg">
          <button class="active" data-h="">全周期</button>
          <button data-h="5m">5m</button>
          <button data-h="15m">15m</button>
        </div>
        <div style="flex:1;"></div>
        <button class="btn btn-sm" id="ec-rev-refresh">↻ 刷新</button>
      </div>

      <div class="kpi-strip">
        <div class="kpi-card"><span class="kpi-label">净盈亏 / 期末权益</span><span class="kpi-value" id="ec-kpi-pnl">0.00 U</span><span class="kpi-sub" id="ec-kpi-eq">期末 0.00 U</span></div>
        <div class="kpi-card"><span class="kpi-label">30日等效收益</span><span class="kpi-value" id="ec-kpi-ret30">+0.0%</span><span class="kpi-sub" id="ec-kpi-ret-sub">区间 0.0%</span></div>
        <div class="kpi-card"><span class="kpi-label">事件胜率</span><span class="kpi-value" id="ec-kpi-wr">0.00%</span><span class="kpi-sub" id="ec-kpi-wl">0 胜 / 0 负</span></div>
        <div class="kpi-card"><span class="kpi-label">裸等额 EV</span><span class="kpi-value" id="ec-kpi-ev">+0.00%</span><span class="kpi-sub" id="ec-kpi-fee">手续费 0.00 U</span></div>
        <div class="kpi-card"><span class="kpi-label">最大回撤 MaxDD</span><span class="kpi-value neg" id="ec-kpi-dd">0.00%</span><span class="kpi-sub" id="ec-kpi-mc95">MC95: 0.00%</span></div>
        <div class="kpi-card"><span class="kpi-label">概率校准 Brier</span><span class="kpi-value" id="ec-kpi-brier">0.0000</span><span class="kpi-sub" id="ec-kpi-ece">ECE: 0.0000</span></div>
      </div>

      <div style="display:grid;grid-template-columns:1.45fr 1fr;gap:12px;">
        <div class="card">
          <div class="card-header">
            <div class="card-title">📈 账户权益曲线 (Equity Curve)</div>
            <span class="muted" style="font-size:11px;">北京时间 (UTC+8)</span>
          </div>
          <div class="card-body" style="padding:8px;"><div id="ec-rev-equity-chart" style="height:230px;"></div></div>
        </div>
        <div class="card">
          <div class="card-header"><div class="card-title" id="ec-rev-inspector-title">🔍 单窗 1m 现货 K 线定位（点击下方交易行）</div></div>
          <div class="card-body" style="padding:10px;">
            <div id="ec-rev-inspector-detail"><div class="muted" style="font-size:12px;margin-bottom:6px;">点击下方任意事件交易行，自动加载该 5m/15m 窗口的 1m 现货 K 线与开盘/结算标记。</div></div>
            <div id="ec-rev-window-chart" style="height:195px;"></div>
          </div>
        </div>
      </div>

      <div style="display:grid;grid-template-columns:340px 1fr;gap:12px;flex:1;min-height:260px;">
        <div class="card">
          <div class="card-header"><div class="card-title">🧩 分层拆解 (5m/15m × 6币种)</div></div>
          <div class="card-body" id="ec-rev-breakdown" style="overflow:auto;"></div>
        </div>
        <div class="card" style="display:flex;flex-direction:column;min-height:0;">
          <div class="card-header">
            <div class="segmented" id="ec-rev-tab-seg">
              <button class="active" data-tab="trades">已结算事件 (<span id="ec-cnt-trades">0</span>)</button>
              <button data-tab="signals">信号审计 (<span id="ec-cnt-signals">0</span>)</button>
            </div>
            <input type="text" id="ec-rev-search" class="audit-search" placeholder="过滤币种/周期/方向/原因..." />
          </div>
          <div class="table-wrap" id="ec-rev-table-wrap" style="flex:1;max-height:320px;"></div>
        </div>
      </div>
    </div>
  `;

  container.querySelectorAll("#ec-rev-env-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#ec-rev-env-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentEnv = btn.dataset.env;
      currentSymbol = "";
      loadCurrentView();
    });
  });

  document.getElementById("ec-rev-run-select")?.addEventListener("change", (e) => {
    currentRunId = e.target.value;
    loadCurrentView();
  });

  document.getElementById("ec-rev-symbol")?.addEventListener("change", (e) => {
    currentSymbol = e.target.value;
    loadCurrentView();
  });

  container.querySelectorAll("#ec-rev-horizon-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#ec-rev-horizon-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentHorizon = btn.dataset.h;
      loadCurrentView();
    });
  });

  container.querySelectorAll("#ec-rev-tab-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#ec-rev-tab-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentTab = btn.dataset.tab;
      renderAuditTable();
    });
  });

  document.getElementById("ec-rev-search")?.addEventListener("input", () => renderAuditTable());
  document.getElementById("ec-rev-refresh")?.addEventListener("click", () => loadCurrentView());
}

export async function openEventRunInReview(runId, envMode = "BACKTEST") {
  currentEnv = envMode;
  if (runId) currentRunId = runId;
  document.querySelectorAll("#ec-rev-env-seg button").forEach((b) => {
    b.classList.toggle("active", b.dataset.env === currentEnv);
  });
  await loadCurrentView();
}

export function onEventReviewActivated() {
  loadCurrentView();
}
