/**
 * View 2: Backtest Lab (回测实验台)
 * Visual wrapper around scripts/run_backtest.py with IS/OOS report, A/B comparison,
 * scenario & close_reason attribution, reject reasons bar, and one-click jump to Chart view.
 */

import { apiPost, copyText, escHtml, setActiveCli, showToast, trackJob } from "./jobs.js";

let appMeta = null;
let jumpToChartFn = null;
let lastResult = null;

const state = {
  mode: "single",
  strategy: "pa_v2.1",
  compareStrategies: ["pa_v2", "pa_v2.1"],
  symbols: ["BTCUSDT", "ETHUSDT", "XAUUSDT", "XAGUSDT"],
  exec_tf: "",
  ctx_tf: "1h",
  risk_level: "",
  strategy_level: "",
  data_mode: "cache",
  days: null,
  initial_equity: 10000,
  save_db: true,
};

const RISK_LEVEL_BADGE = {
  conservative: { short: "保守", icon: "🛡️", cls: "conservative" },
  moderate: { short: "中等", icon: "⚖️", cls: "moderate" },
  aggressive: { short: "激进", icon: "🔥", cls: "aggressive" },
};

function isSingleTfStrategy(stratId) {
  const singleList = appMeta?.single_tf_strategies || ["pa_v2.1"];
  return singleList.includes(stratId);
}

function needsCtxTf() {
  if (state.mode === "compare") {
    return state.compareStrategies.some((s) => !isSingleTfStrategy(s));
  }
  return !isSingleTfStrategy(state.strategy);
}

function hasPaV21() {
  if (state.mode === "compare") {
    return state.compareStrategies.includes("pa_v2.1");
  }
  return state.strategy === "pa_v2.1";
}

function computeCli() {
  const parts = [".\\.venv\\Scripts\\python.exe", "scripts/run_backtest.py"];
  parts.push("--symbols", ...state.symbols);
  if (state.mode === "compare") {
    parts.push("--compare", ...state.compareStrategies);
  } else {
    parts.push("--strategy", state.strategy);
  }
  if (state.exec_tf) {
    parts.push("--exec-tf", state.exec_tf);
  }
  if (needsCtxTf()) {
    parts.push("--ctx-tf", state.ctx_tf);
  }
  if (state.data_mode === "update") {
    parts.push("--update");
    if (state.days) parts.push("--days", String(state.days));
  } else if (state.data_mode === "refresh") {
    parts.push("--refresh", "--days", String(state.days || 90));
  } else if (state.days) {
    parts.push("--days", String(state.days));
  }
  if (state.risk_level) parts.push("--risk-level", state.risk_level);
  if (hasPaV21() && state.strategy_level) parts.push("--strategy-level", state.strategy_level);
  if (!state.save_db) parts.push("--no-save-db");
  return parts.join(" ");
}

function updateCliPreview() {
  const cli = computeCli();
  const el = document.getElementById("bt-cli-preview");
  if (el) el.textContent = cli;
  setActiveCli(cli);
}

function renderReportCard(label, rep, symbol) {
  const retCls = rep.return_pct >= 0 ? "pos" : "neg";
  const expCls = rep.expectancy_r >= 0 ? "pos" : "neg";
  const jumpBtn =
    lastResult?.save_db && rep.run_id
      ? `<button class="btn btn-sm btn-primary bt-jump-chart" data-run-id="${escHtml(rep.run_id)}" data-symbol="${escHtml(symbol)}">📈 打开图表深度复盘</button>`
      : `<span class="muted mono" style="font-size:11px;">未落盘</span>`;

  const scenRows = (rep.by_scenario || [])
    .map(
      (s) => `<tr>
        <td>${escHtml(s.scenario)}</td>
        <td class="num">${s.trades}</td>
        <td class="num">${s.win_rate.toFixed(1)}%</td>
        <td class="num ${s.expectancy_r >= 0 ? "pos" : "neg"}">${s.expectancy_r >= 0 ? "+" : ""}${s.expectancy_r.toFixed(3)}R</td>
        <td class="num ${s.net_pnl >= 0 ? "pos" : "neg"}">${s.net_pnl >= 0 ? "+" : ""}${s.net_pnl.toFixed(2)}</td>
        <td class="num">${s.max_drawdown_r.toFixed(2)}R</td>
        <td class="num">+${s.avg_mfe_r.toFixed(2)}R / ${s.avg_mae_r.toFixed(2)}R</td>
      </tr>`
    )
    .join("");

  const reasonRows = (rep.by_close_reason || [])
    .map(
      (s) => `<tr>
        <td class="mono">${escHtml(s.scenario)}</td>
        <td class="num">${s.trades}</td>
        <td class="num">${s.win_rate.toFixed(1)}%</td>
        <td class="num ${s.expectancy_r >= 0 ? "pos" : "neg"}">${s.expectancy_r >= 0 ? "+" : ""}${s.expectancy_r.toFixed(3)}R</td>
        <td class="num ${s.net_pnl >= 0 ? "pos" : "neg"}">${s.net_pnl >= 0 ? "+" : ""}${s.net_pnl.toFixed(2)}</td>
      </tr>`
    )
    .join("");

  const rejects = Object.entries(rep.reject_reasons || {});
  const totalRej = rejects.reduce((a, [, c]) => a + c, 0);
  const rejColors = ["#3b82f6", "#f59e0b", "#f23645", "#8b5cf6", "#089981", "#64748b"];
  const rejBar =
    totalRej > 0
      ? `
      <div style="margin-top:10px;">
        <div class="form-label"><span>风控拒单原因分布 (共 ${totalRej} 次)</span></div>
        <div class="dist-bar">
          ${rejects
            .map(([k, v], i) => {
              const pct = ((v / totalRej) * 100).toFixed(1);
              return `<div style="width:${pct}%;background:${rejColors[i % rejColors.length]};" title="${escHtml(k)}: ${v} (${pct}%)"></div>`;
            })
            .join("")}
        </div>
        <div class="dist-legend">
          ${rejects
            .map(
              ([k, v], i) =>
                `<span class="mono"><span class="legend-dot" style="background:${rejColors[i % rejColors.length]};"></span>${escHtml(k)}: ${v}</span>`
            )
            .join("")}
        </div>
      </div>`
      : "";

  return `
    <div class="card">
      <div class="card-header">
        <div class="card-title">
          <span>${escHtml(label)}</span>
          <span class="badge BACKTEST">${escHtml(rep.strategy_id)} · ${escHtml(rep.timeframe_pair)}</span>
        </div>
        ${jumpBtn}
      </div>
      <div class="card-body">
        <div class="metric-grid">
          <div class="metric-box"><div class="k">期末权益</div><div class="v">${rep.ending_equity.toFixed(2)} U</div></div>
          <div class="metric-box"><div class="k">收益率</div><div class="v ${retCls}">${rep.return_pct >= 0 ? "+" : ""}${rep.return_pct.toFixed(2)}%</div></div>
          <div class="metric-box"><div class="k">闭环交易 / 胜率</div><div class="v">${rep.total_trades} 笔 · ${rep.win_rate.toFixed(1)}%</div></div>
          <div class="metric-box"><div class="k">期望收益 / 盈亏比</div><div class="v ${expCls}">${rep.expectancy_r >= 0 ? "+" : ""}${rep.expectancy_r.toFixed(3)}R · ${rep.payoff_ratio !== undefined ? rep.payoff_ratio.toFixed(2) : "-"}</div></div>
          <div class="metric-box"><div class="k">利润因子 PF / 回撤</div><div class="v">${rep.profit_factor !== undefined ? rep.profit_factor.toFixed(2) : "-"} · <span class="neg">${rep.max_drawdown_r.toFixed(2)}R</span></div></div>
          <div class="metric-box"><div class="k">MFE 捕获率</div><div class="v">${rep.mfe_capture_ratio.toFixed(1)}%</div></div>
        </div>
        ${rejBar}
        ${
          scenRows
            ? `<div style="margin-top:12px;">
                <div class="form-label" style="margin-bottom:4px;">分场景 (Scenario) 绩效明细</div>
                <div class="table-wrap" style="max-height:190px;border:1px solid var(--border-subtle);border-radius:6px;">
                  <table>
                    <thead><tr><th>场景</th><th>笔数</th><th>胜率</th><th>Exp(R)</th><th>净盈亏</th><th>MaxDD</th><th>MFE / MAE</th></tr></thead>
                    <tbody>${scenRows}</tbody>
                  </table>
                </div>
              </div>`
            : `<div class="muted" style="margin-top:10px;font-size:12px;">该区间无已平仓交易 (信号: ${rep.total_signals}, 通过: ${rep.approved_signals}, 拒绝: ${rep.rejected_signals})</div>`
        }
        ${
          reasonRows
            ? `<div style="margin-top:10px;">
                <div class="form-label" style="margin-bottom:4px;">平仓原因 (close_reason) 归因</div>
                <div class="table-wrap" style="max-height:170px;border:1px solid var(--border-subtle);border-radius:6px;">
                  <table>
                    <thead><tr><th>平仓原因</th><th>笔数</th><th>胜率</th><th>Exp(R)</th><th>净盈亏</th></tr></thead>
                    <tbody>${reasonRows}</tbody>
                  </table>
                </div>
              </div>`
            : ""
        }
      </div>
    </div>
  `;
}

function renderResults(result) {
  lastResult = result;
  const panel = document.getElementById("bt-report-panel");
  if (!panel) return;

  if (!result || !result.symbols?.length) {
    panel.innerHTML = `<div class="card"><div class="empty-state">在左侧配置参数并点击「开始运行回测」，结果将在此处以 IS/OOS 双栏与归因表呈现。</div></div>`;
    return;
  }

  let html = "";
  if (result.risk_config || result.strategy_profile_params) {
    const rCfg = result.risk_config;
    const rLvl = result.risk_level || "default";
    const metaPreset = appMeta?.risk_presets?.[rLvl];
    const badgeInfo = RISK_LEVEL_BADGE[rLvl] || { short: "YAML 冠军默认", icon: "🏆", cls: "moderate" };
    const rLabel = metaPreset?.label || badgeInfo.short;

    const sLvl = result.strategy_level || "";
    const sProf = result.strategy_profile_params;
    const sMeta = appMeta?.strategy_profiles?.["pa_v2.1"]?.[sLvl];
    const sBadge = RISK_LEVEL_BADGE[sLvl] || { short: "V2 冠军快照", icon: "🏆", cls: "moderate" };
    const sRow = sLvl
      ? `<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding-top:6px;border-top:1px dashed var(--border-subtle);">
           <div style="display:flex;align-items:center;gap:8px;">
             <span class="risk-tier-pill ${escHtml(sBadge.cls)}">${sBadge.icon} PA_V2.1 底层参数: ${escHtml(sMeta?.label || sBadge.short)}</span>
             <span class="muted" style="font-size:12px;">${escHtml(sMeta?.description || "")}</span>
           </div>
           ${
             sProf
               ? `<div class="mono muted" style="font-size:11.5px;">实体≥${escHtml(sProf.trend_bar_body_ratio)} · CLV≥${escHtml(sProf.signal_bar_clv_min)} · SL缓冲 ${escHtml(sProf.sl_buffer_atr)}ATR · 目标 ${escHtml(sProf.scalp_target_r)}/${escHtml(sProf.swing_target_r)}R · 分批 ${(Number(sProf.partial_close_pct) * 100).toFixed(0)}% · 保本 ${escHtml(sProf.be_trigger_r)}R · 时间停 ${escHtml(sProf.time_stop_bars)}K</div>`
               : ""
           }
         </div>`
      : "";

    const fmtCap = (v) => (Number(v) <= 0 ? "不限" : `${v}单`);
    const sizingTag =
      rCfg && rCfg.sizing_mode && rCfg.sizing_mode !== "fixed"
        ? `分数凯利 f=${rCfg.kelly_fraction} (${(Number(rCfg.kelly_min_risk_pct) * 100).toFixed(1)}~${(Number(rCfg.kelly_max_risk_pct) * 100).toFixed(1)}%)`
        : rCfg
          ? `单笔 ${(Number(rCfg.risk_per_trade_pct) * 100).toFixed(2)}%`
          : "";

    html += `
      <div class="card">
        <div class="card-body" style="padding:10px 14px;display:flex;flex-direction:column;gap:8px;">
          ${
            rCfg
              ? `<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;">
                  <div style="display:flex;align-items:center;gap:8px;">
                    <span class="risk-tier-pill ${escHtml(badgeInfo.cls)}">${badgeInfo.icon} 账户风控: ${escHtml(rLabel)}</span>
                    <span class="muted" style="font-size:12px;">${escHtml(metaPreset?.description || "使用 YAML 策略级冠军风控（含凯利仓位与多单并发）")}</span>
                  </div>
                  <div class="mono muted" style="font-size:11.5px;">
                    ${escHtml(sizingTag)} · ${escHtml(rCfg.max_leverage)}x · 组合 ${(Number(rCfg.max_portfolio_risk_pct) * 100).toFixed(1)}% · 同向 ${(Number(rCfg.max_correlated_risk_pct) * 100).toFixed(1)}% · 并发(品种/周期) ${fmtCap(rCfg.max_positions_per_symbol)}/${fmtCap(rCfg.max_positions_per_tf)} · ${rCfg.allow_hedge ? "允许对冲" : "禁对冲"} · 日熔断 -${(Number(rCfg.daily_loss_limit_pct) * 100).toFixed(1)}%
                  </div>
                </div>`
              : ""
          }
          ${sRow}
        </div>
      </div>
    `;
  }
  for (const symBlock of result.symbols) {
    // Compare mode summary table on top
    if (result.mode === "compare" && symBlock.strategies.length > 1) {
      const bestExp = Math.max(...symBlock.strategies.map((s) => s.out_of_sample.expectancy_r));
      const bestRet = Math.max(...symBlock.strategies.map((s) => s.out_of_sample.return_pct));
      const rows = symBlock.strategies
        .map((s) => {
          const isR = s.in_sample;
          const oosR = s.out_of_sample;
          const expHighlight = oosR.expectancy_r === bestExp ? "font-weight:700;" : "";
          const retHighlight = oosR.return_pct === bestRet ? "font-weight:700;" : "";
          return `<tr>
            <td class="mono" style="font-weight:600;">${escHtml(s.strategy_id)}</td>
            <td class="mono">${escHtml(s.timeframe_pair)}</td>
            <td class="num">${isR.total_trades}</td>
            <td class="num ${isR.expectancy_r >= 0 ? "pos" : "neg"}">${isR.expectancy_r >= 0 ? "+" : ""}${isR.expectancy_r.toFixed(3)}R</td>
            <td class="num">${oosR.total_trades}</td>
            <td class="num">${oosR.win_rate.toFixed(1)}%</td>
            <td class="num ${oosR.expectancy_r >= 0 ? "pos" : "neg"}" style="${expHighlight}">${oosR.expectancy_r >= 0 ? "+" : ""}${oosR.expectancy_r.toFixed(3)}R</td>
            <td class="num">${oosR.max_drawdown_r.toFixed(2)}R</td>
            <td class="num">${oosR.mfe_capture_ratio.toFixed(1)}%</td>
            <td class="num ${oosR.return_pct >= 0 ? "pos" : "neg"}" style="${retHighlight}">${oosR.return_pct >= 0 ? "+" : ""}${oosR.return_pct.toFixed(2)}%</td>
          </tr>`;
        })
        .join("");

      html += `
        <div class="card">
          <div class="card-header">
            <div class="card-title">🏆 同场 A/B 对比汇总 · ${escHtml(symBlock.symbol)} (${symBlock.bar_count} 根 5m K 线)</div>
          </div>
          <div class="card-body" style="padding:0;">
            <div class="table-wrap">
              <table>
                <thead><tr><th>策略</th><th>周期对</th><th>IS 笔数</th><th>IS Exp(R)</th><th>OOS 笔数</th><th>OOS 胜率</th><th>OOS Exp(R)</th><th>OOS MaxDD</th><th>MFE 捕获</th><th>OOS 收益%</th></tr></thead>
                <tbody>${rows}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;
    }

    for (const s of symBlock.strategies) {
      html += `
        <div class="is-oos-grid">
          ${renderReportCard(`${symBlock.symbol} · 样本内 IS (70%)`, s.in_sample, symBlock.symbol)}
          ${renderReportCard(`${symBlock.symbol} · 样本外 OOS (30%)`, s.out_of_sample, symBlock.symbol)}
        </div>
      `;
    }
  }

  panel.innerHTML = html;
  panel.querySelectorAll(".bt-jump-chart").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (jumpToChartFn) jumpToChartFn(btn.dataset.runId, btn.dataset.symbol);
    });
  });
}

export function initBacktestView(meta, { onJumpToChart } = {}) {
  appMeta = meta;
  jumpToChartFn = onJumpToChart;
  const container = document.getElementById("view-backtest");
  if (!container) return;

  const strategies = meta?.strategies || ["pa_v1_mvp", "pa_v2", "pa_v2.1"];
  if (meta?.default_strategy && strategies.includes(meta.default_strategy)) {
    state.strategy = meta.default_strategy;
  } else if (strategies.includes("pa_v2.1")) {
    state.strategy = "pa_v2.1";
  }
  state.exec_tf = isSingleTfStrategy(state.strategy) ? "" : "15m";

  const configuredSymbols = (meta?.symbols || []).map((s) => s.symbol);
  if (configuredSymbols.length) {
    state.symbols = [...configuredSymbols];
  }

  const allExecTfs = meta?.exec_timeframes || ["5m", "15m", "30m", "1h", "4h", "1d"];

  container.innerHTML = `
    <div class="lab-grid">
      <div class="card">
        <div class="card-header">
          <div class="card-title">🧪 回测实验参数配置</div>
          <button type="button" class="btn btn-sm" id="bt-load-champ" title="一键选中 PA_V2.1 V2 无限多单并发冠军参数（4标的 + 分品种多周期 + 分数凯利无限多单 + 冠军快照）">🏆 冠军预设</button>
        </div>
        <div class="card-body">
          <div class="form-group">
            <span class="form-label">运行模式</span>
            <div class="segmented" id="bt-mode-seg" style="width:100%;">
              <button class="active" data-mode="single" style="flex:1;">单策略回测</button>
              <button data-mode="compare" style="flex:1;">同场 A/B 对比</button>
            </div>
          </div>

          <div class="form-group" id="bt-single-strategy-group">
            <label class="form-label" for="bt-strategy-sel">策略选择</label>
            <select id="bt-strategy-sel">
              ${strategies
                .map(
                  (s) =>
                    `<option value="${escHtml(s)}" ${s === state.strategy ? "selected" : ""}>${escHtml(meta?.pa_strategy_meta?.[s]?.label || s)}</option>`
                )
                .join("")}
            </select>
            <div class="risk-preview-card" id="bt-strategy-summary" style="margin-top:6px;"></div>
          </div>

          <div class="form-group" id="bt-compare-strategy-group" style="display:none;">
            <span class="form-label">A/B 对比策略（多选）</span>
            <div class="chip-group">
              ${strategies
                .map(
                  (s) =>
                    `<label class="check-chip"><input type="checkbox" class="bt-cmp-strat" value="${escHtml(s)}" ${state.compareStrategies.includes(s) ? "checked" : ""} /> ${escHtml(s)}</label>`
                )
                .join("")}
            </div>
          </div>

          <div class="form-group">
            <div class="form-label">
              <span>交易对多选（含加密 + 贵金属）</span>
              <button type="button" class="btn btn-sm" id="bt-sym-all" style="padding:1px 6px;">全选 4 标的</button>
            </div>
            <div class="chip-group">
              ${configuredSymbols
                .map(
                  (s) =>
                    `<label class="check-chip"><input type="checkbox" class="bt-sym-chk" value="${escHtml(s)}" ${state.symbols.includes(s) ? "checked" : ""} /> ${escHtml(s)}</label>`
                )
                .join("")}
            </div>
          </div>

          <div class="form-group">
            <span class="form-label" id="bt-tf-label">周期对配置 (exec_tf × ctx_tf)</span>
            <div class="form-row-2" id="bt-tf-row">
              <select id="bt-exec-tf">
                <option value="" ${state.exec_tf === "" ? "selected" : ""}>🏆 执行: 配置默认 (分品种多周期)</option>
                ${allExecTfs.map((t) => `<option value="${t}" ${t === state.exec_tf ? "selected" : ""}>执行: ${t}</option>`).join("")}
              </select>
              <select id="bt-ctx-tf">
                ${["1h", "4h", "1d"].map((t) => `<option value="${t}" ${t === state.ctx_tf ? "selected" : ""}>背景: ${t}</option>`).join("")}
              </select>
            </div>
            <div class="chip-group" id="bt-multi-tf-chips" style="margin-top:6px;display:none;">
              ${allExecTfs
                .map(
                  (t) =>
                    `<label class="check-chip"><input type="checkbox" class="bt-tf-chk" value="${t}" /> ${t}</label>`
                )
                .join("")}
            </div>
            <div class="muted mono" id="bt-tf-hint" style="font-size:11px;margin-top:4px;display:none;"></div>
            <div class="preset-row" id="bt-preset-row"></div>
          </div>

          <div class="form-group">
            <div class="form-label">
              <span>账户风控等级 (RiskConfig)</span>
              <span class="muted mono" id="bt-risk-badge" style="font-weight:500;"></span>
            </div>
            <div class="segmented" id="bt-risk-seg" style="width:100%;">
              <button type="button" class="active" data-risk="" style="flex:1;" title="不传 --risk-level，使用 YAML 策略级冠军风控（分数凯利 + 单品种无限多单并发）">🏆 冠军风控</button>
              <button type="button" data-risk="conservative" style="flex:1;">🛡️ 保守</button>
              <button type="button" data-risk="moderate" style="flex:1;">⚖️ 中等</button>
              <button type="button" data-risk="aggressive" style="flex:1;">🔥 激进</button>
            </div>
            <div class="risk-preview-card" id="bt-risk-preview"></div>
          </div>

          <div class="form-group">
            <label class="form-label" for="bt-initial-equity">初始资金 (USDT)</label>
            <input type="number" id="bt-initial-equity" min="100" max="10000000" step="100" value="${state.initial_equity}" />
          </div>

          <div class="form-group" id="bt-pa-profile-group">
            <div class="form-label">
              <span>PA_V2.1 底层参数等级 (PaV21Config)</span>
              <span class="muted mono" id="bt-pa-badge" style="font-weight:500;"></span>
            </div>
            <div class="segmented" id="bt-pa-seg" style="width:100%;">
              <button type="button" class="active" data-pa-level="" style="flex:1;" title="使用 YAML active_snapshots V2 无限多单并发冠军快照">🏆 V2冠军快照</button>
              <button type="button" data-pa-level="conservative" style="flex:1;">🛡️ 保守</button>
              <button type="button" data-pa-level="moderate" style="flex:1;">⚖️ 中等</button>
              <button type="button" data-pa-level="aggressive" style="flex:1;">🔥 激进</button>
            </div>
            <div class="risk-preview-card" id="bt-pa-preview"></div>
          </div>

          <div class="form-group">
            <label class="form-label" for="bt-data-mode">行情数据策略</label>
            <select id="bt-data-mode">
              <option value="cache" selected>使用本地缓存（离线秒跑）</option>
              <option value="update">增量补齐最新 K 线 (--update)</option>
              <option value="refresh">全量重拉最近 N 天 (--refresh)</option>
            </select>
          </div>

          <div class="form-group" id="bt-days-group">
            <label class="form-label" for="bt-days-input">
              <span id="bt-days-label">回测时间范围 (--days，留空 = 全部缓存)</span>
            </label>
            <input type="number" id="bt-days-input" min="1" max="3650" value="" placeholder="留空使用全部本地缓存，或输入最近 N 天 (如 30)" />
            <div class="preset-row" id="bt-days-presets">
              <button type="button" class="btn btn-sm bt-day-preset btn-primary" data-days="">全部缓存</button>
              <button type="button" class="btn btn-sm bt-day-preset" data-days="7">7天</button>
              <button type="button" class="btn btn-sm bt-day-preset" data-days="30">30天</button>
              <button type="button" class="btn btn-sm bt-day-preset" data-days="60">60天</button>
              <button type="button" class="btn btn-sm bt-day-preset" data-days="90">90天</button>
              <button type="button" class="btn btn-sm bt-day-preset" data-days="180">180天</button>
              <button type="button" class="btn btn-sm bt-day-preset" data-days="365">365天</button>
            </div>
          </div>

          <div class="form-group">
            <label class="check-chip" style="width:fit-content;">
              <input type="checkbox" id="bt-save-db" checked /> 写入 backtest.db 供图表复盘
            </label>
          </div>

          <div class="form-group">
            <div class="form-label">
              <span>等效 CLI 命令预览</span>
              <button class="btn btn-sm" id="bt-copy-cli" style="padding:1px 6px;">复制</button>
            </div>
            <div class="cli-preview" id="bt-cli-preview"></div>
          </div>

          <button class="btn btn-primary" id="bt-submit-btn" style="width:100%;padding:9px;">
            ▶ 开始运行回测
          </button>
        </div>
      </div>

      <div class="report-stack" id="bt-report-panel">
        <div class="card">
          <div class="empty-state">
            配置左侧回测参数并点击 <strong>「开始运行回测」</strong>，即可在后台异步运行 70/30 IS/OOS 样本内外回测或 A/B 对比，并一键跳转图表复盘。
          </div>
        </div>
      </div>
    </div>
  `;

  function syncMultiTfChipsFromState() {
    const selected = state.exec_tf ? state.exec_tf.split(",").map((s) => s.trim()).filter(Boolean) : [];
    container.querySelectorAll(".bt-tf-chk").forEach((chk) => {
      chk.checked = selected.includes(chk.value);
    });
    const execSel = document.getElementById("bt-exec-tf");
    if (execSel) {
      execSel.value = selected.length <= 1 ? (selected[0] || "") : "";
    }
  }

  function syncTfControls() {
    const showCtx = needsCtxTf();
    const labelEl = document.getElementById("bt-tf-label");
    const rowEl = document.getElementById("bt-tf-row");
    const ctxSel = document.getElementById("bt-ctx-tf");
    const execSel = document.getElementById("bt-exec-tf");
    const multiChips = document.getElementById("bt-multi-tf-chips");
    const hintEl = document.getElementById("bt-tf-hint");
    const presetRow = document.getElementById("bt-preset-row");

    if (labelEl) {
      labelEl.textContent = showCtx
        ? "周期对配置 (exec_tf × ctx_tf)"
        : "执行周期配置 (不勾选 = YAML 分品种多周期；勾选可自定义多周期并发)";
    }
    if (rowEl) {
      rowEl.style.display = showCtx ? "grid" : "none";
      rowEl.style.gridTemplateColumns = showCtx ? "1fr 1fr" : "1fr";
    }
    if (ctxSel) {
      ctxSel.style.display = showCtx ? "" : "none";
    }
    if (multiChips) {
      multiChips.style.display = showCtx ? "none" : "flex";
    }
    syncMultiTfChipsFromState();

    if (hintEl) {
      if (!showCtx) {
        if (state.exec_tf) {
          hintEl.textContent = `自定义多周期并发覆盖: 所有选中标的均运行 [${state.exec_tf}]（清空勾选即恢复 YAML 分品种默认）`;
        } else {
          const multiMap = appMeta?.strategy_exec_tfs_multi || {};
          const tfMap = appMeta?.strategy_exec_tfs || {};
          const pairs = state.symbols
            .map((sym) => {
              const key = `${state.strategy}:${sym}`;
              const multi = multiMap[key];
              if (Array.isArray(multi) && multi.length > 0) {
                return `${sym}:[${multi.join(",")}]`;
              }
              const mapped = tfMap[key];
              return mapped ? `${sym}:${mapped}` : null;
            })
            .filter(Boolean);
          hintEl.textContent = pairs.length
            ? `🏆 YAML 冠军多周期: ${pairs.join(" / ")}`
            : "已消除大周期依赖 · 支持多周期轨道并行";
        }
        hintEl.style.display = "block";
      } else {
        hintEl.style.display = "none";
      }
    }
    if (presetRow) {
      if (showCtx) {
        presetRow.innerHTML = `
          <button type="button" class="btn btn-sm bt-tf-preset" data-exec="15m" data-ctx="1h">15m+1h</button>
          <button type="button" class="btn btn-sm bt-tf-preset" data-exec="15m" data-ctx="4h">15m+4h</button>
          <button type="button" class="btn btn-sm bt-tf-preset" data-exec="5m" data-ctx="1h">5m+1h</button>
        `;
      } else {
        const cur = state.exec_tf || "";
        const presets = [
          { exec: "", label: "🏆 配置默认(多周期)" },
          { exec: "4h,1d", label: "4h+1d" },
          { exec: "5m,15m", label: "5m+15m" },
          { exec: "15m,1h", label: "15m+1h" },
          { exec: "4h", label: "4h" },
          { exec: "1h", label: "1h" },
          { exec: "15m", label: "15m" },
        ];
        presetRow.innerHTML = presets
          .map(
            (p) =>
              `<button type="button" class="btn btn-sm bt-tf-preset ${cur === p.exec ? "btn-primary" : ""}" data-exec="${p.exec}" data-ctx="">${p.label}</button>`
          )
          .join("");
      }
      presetRow.querySelectorAll(".bt-tf-preset").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.exec_tf = btn.dataset.exec;
          if (execSel) execSel.value = state.exec_tf;
          if (btn.dataset.ctx) {
            state.ctx_tf = btn.dataset.ctx;
            document.getElementById("bt-ctx-tf").value = state.ctx_tf;
          }
          syncTfControls();
          updateCliPreview();
        });
      });
    }
    const paGroup = document.getElementById("bt-pa-profile-group");
    if (paGroup) {
      paGroup.style.display = hasPaV21() ? "flex" : "none";
    }
    const sumEl = document.getElementById("bt-strategy-summary");
    if (sumEl) {
      const sMeta = appMeta?.pa_strategy_meta?.[state.strategy];
      sumEl.innerHTML = sMeta
        ? `<div class="risk-preview-desc">${escHtml(sMeta.summary)}</div>`
        : `<div class="risk-preview-desc">永续合约价格行为策略 (${escHtml(state.strategy)})</div>`;
    }
  }

  // Event bindings
  container.querySelectorAll("#bt-mode-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#bt-mode-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.mode = btn.dataset.mode;
      document.getElementById("bt-single-strategy-group").style.display = state.mode === "single" ? "flex" : "none";
      document.getElementById("bt-compare-strategy-group").style.display = state.mode === "compare" ? "flex" : "none";
      syncTfControls();
      syncRiskPreview();
      updateCliPreview();
    });
  });

  document.getElementById("bt-strategy-sel").addEventListener("change", (e) => {
    state.strategy = e.target.value;
    const sMeta = appMeta?.pa_strategy_meta?.[state.strategy];
    if (isSingleTfStrategy(state.strategy)) {
      state.exec_tf = "";
      document.getElementById("bt-exec-tf").value = "";
    } else {
      const recExec = sMeta?.default_exec_tf || (state.strategy === "pa_v1_mvp" ? "5m" : "15m");
      const recCtx = sMeta?.default_ctx_tf || "1h";
      state.exec_tf = recExec;
      state.ctx_tf = recCtx;
      document.getElementById("bt-exec-tf").value = recExec;
      document.getElementById("bt-ctx-tf").value = recCtx;
    }
    syncTfControls();
    syncRiskPreview();
    syncPaProfilePreview();
    updateCliPreview();
  });

  document.getElementById("bt-initial-equity")?.addEventListener("change", (e) => {
    const val = Number(e.target.value);
    if (val > 0) state.initial_equity = val;
  });

  container.querySelectorAll(".bt-cmp-strat").forEach((chk) => {
    chk.addEventListener("change", () => {
      state.compareStrategies = Array.from(container.querySelectorAll(".bt-cmp-strat:checked")).map((el) => el.value);
      syncTfControls();
      syncRiskPreview();
      updateCliPreview();
    });
  });

  container.querySelectorAll(".bt-sym-chk").forEach((chk) => {
    chk.addEventListener("change", () => {
      state.symbols = Array.from(container.querySelectorAll(".bt-sym-chk:checked")).map((el) => el.value);
      syncTfControls();
      updateCliPreview();
    });
  });

  document.getElementById("bt-sym-all")?.addEventListener("click", () => {
    state.symbols = [...configuredSymbols];
    container.querySelectorAll(".bt-sym-chk").forEach((chk) => {
      chk.checked = true;
    });
    syncTfControls();
    updateCliPreview();
  });

  container.querySelectorAll(".bt-tf-chk").forEach((chk) => {
    chk.addEventListener("change", () => {
      const picked = Array.from(container.querySelectorAll(".bt-tf-chk:checked")).map((el) => el.value);
      state.exec_tf = picked.join(",");
      syncTfControls();
      updateCliPreview();
    });
  });

  document.getElementById("bt-exec-tf").addEventListener("change", (e) => {
    state.exec_tf = e.target.value;
    syncTfControls();
    updateCliPreview();
  });
  document.getElementById("bt-ctx-tf").addEventListener("change", (e) => {
    state.ctx_tf = e.target.value;
    updateCliPreview();
  });

  function syncRiskPreview() {
    const presets = appMeta?.risk_presets || {};
    const preset = state.risk_level ? presets[state.risk_level] : null;
    const stratKey = state.mode === "single" ? state.strategy : (hasPaV21() ? "pa_v2.1" : state.compareStrategies[0]);
    const stratDefaultRisk = appMeta?.strategy_risks?.[stratKey] || appMeta?.risk || {};
    const p = preset?.params || stratDefaultRisk;
    const badgeEl = document.getElementById("bt-risk-badge");
    const previewEl = document.getElementById("bt-risk-preview");
    const isKelly = p.sizing_mode && p.sizing_mode !== "fixed";
    const fmtCap = (v) => (Number(v) <= 0 ? "不限" : `${v}单`);
    if (badgeEl) {
      if (isKelly) {
        badgeEl.textContent = `凯利 f=${p.kelly_fraction} / ${p.max_leverage}x`;
      } else if (p.risk_per_trade_pct) {
        badgeEl.textContent = `${(Number(p.risk_per_trade_pct) * 100).toFixed(2)}% / ${p.max_leverage}x`;
      } else {
        badgeEl.textContent = "默认";
      }
    }
    if (previewEl) {
      if (!p.risk_per_trade_pct) {
        previewEl.innerHTML = `<div class="risk-preview-desc">加载预设参数中...</div>`;
        return;
      }
      const pct = (v, digits = 1) => `${(Number(v) * 100).toFixed(digits)}%`;
      const desc =
        preset?.description ||
        (isKelly
          ? `YAML ${stratKey} 冠军风控：分数凯利 + 无限多单并发（由组合与相关性总风险上限兜底）`
          : `YAML ${stratKey || "全局"} 默认风控参数`);
      const sizingVal = isKelly
        ? `凯利 ${pct(p.kelly_min_risk_pct, 1)}~${pct(p.kelly_max_risk_pct, 1)}`
        : `固定 ${pct(p.risk_per_trade_pct, 2)}`;
      const ddThrottle = Number(p.drawdown_reduce_threshold_pct) > 0 ? `${pct(p.drawdown_reduce_threshold_pct, 0)}降仓` : "关闭";
      previewEl.innerHTML = `
        <div class="risk-preview-desc">${escHtml(desc)}</div>
        <div class="risk-preview-grid">
          <div class="risk-kv"><span class="rk">仓位模型</span><span class="rv">${escHtml(sizingVal)}</span></div>
          <div class="risk-kv"><span class="rk">最大杠杆</span><span class="rv">${escHtml(p.max_leverage)}x</span></div>
          <div class="risk-kv"><span class="rk">组合 / 同向</span><span class="rv">${pct(p.max_portfolio_risk_pct, 1)} / ${pct(p.max_correlated_risk_pct, 1)}</span></div>
          <div class="risk-kv"><span class="rk">单品种 / 周期</span><span class="rv">${fmtCap(p.max_positions_per_symbol)} / ${fmtCap(p.max_positions_per_tf)}</span></div>
          <div class="risk-kv"><span class="rk">回撤降仓 / 对冲</span><span class="rv">${escHtml(ddThrottle)} · ${p.allow_hedge ? "允许" : "禁止"}</span></div>
          <div class="risk-kv"><span class="rk">日熔断 / 费损</span><span class="rv">-${pct(p.daily_loss_limit_pct, 1)} / ≤${pct(p.max_fee_to_risk_ratio, 0)}</span></div>
        </div>
      `;
    }
  }

  container.querySelectorAll("#bt-risk-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#bt-risk-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.risk_level = btn.dataset.risk;
      syncRiskPreview();
      updateCliPreview();
    });
  });
  syncRiskPreview();

  function syncPaProfilePreview() {
    const profiles = appMeta?.strategy_profiles?.["pa_v2.1"] || {};
    const prof = state.strategy_level ? profiles[state.strategy_level] : null;
    const badgeEl = document.getElementById("bt-pa-badge");
    const previewEl = document.getElementById("bt-pa-preview");
    const setupKeys = [
      "enable_h2_l2_ema",
      "enable_h1_l1_tight",
      "enable_first_ema_gap",
      "enable_breakout_pullback",
      "enable_failed_breakout",
      "enable_tr_fade",
      "enable_wedge_reversal",
      "enable_double_top_bottom",
      "enable_mtr",
      "enable_bo_follow_through",
      "enable_tr_breakout",
      "enable_compression_breakout",
    ];
    if (!state.strategy_level) {
      const champ = appMeta?.pa_champion;
      const cp = champ?.params || {};
      if (badgeEl) {
        badgeEl.textContent = cp.swing_target_r
          ? `${cp.entry_order_mode || "limit_pullback"} / ${cp.swing_target_r}R`
          : "V2 冠军快照";
      }
      if (previewEl) {
        const enabledCount = champ?.enabled_setup_count ?? setupKeys.filter((k) => !!cp[k]).length;
        const totalCount = champ?.total_setup_count ?? setupKeys.length;
        const verTag = champ?.active_version?.version_id
          ? ` · 已入库版本 ${champ.active_version.version_id}（已归档旧版 ${champ.archived_version_count || 0} 条）`
          : "";
        previewEl.innerHTML = `
          <div class="risk-preview-desc">🏆 ${escHtml(champ?.label || "V2 无限多单并发通用冠军 (20261225_2305)")}（四标的共享零过拟合参数${escHtml(verTag)}）</div>
          <div class="risk-preview-grid">
            <div class="risk-kv"><span class="rk">启用 Setup</span><span class="rv">${enabledCount} / ${totalCount}</span></div>
            <div class="risk-kv"><span class="rk">入场模式</span><span class="rv">${escHtml(cp.entry_order_mode || "limit_pullback")}(${escHtml(cp.limit_entry_retrace || "0.35")})</span></div>
            <div class="risk-kv"><span class="rk">大势慢均线</span><span class="rv">EMA${escHtml(cp.slow_ema_period ?? 100)} (${escHtml(cp.slow_ema_filter_mode || "trend_only")})</span></div>
            <div class="risk-kv"><span class="rk">止盈 / 棘轮</span><span class="rv">${escHtml(cp.swing_target_r || "3.80")}R / ${escHtml(cp.profit_lock_trigger_r || "1.60")}→+${escHtml(cp.profit_lock_sl_r || "0.80")}R</span></div>
            <div class="risk-kv"><span class="rk">最小SL / 缓冲</span><span class="rv">${escHtml(cp.min_sl_atr || "2.80")} / ${escHtml(cp.sl_buffer_atr || "0.24")}ATR</span></div>
            <div class="risk-kv"><span class="rk">冷却 / TTL</span><span class="rv">${escHtml(cp.min_bars_between_signals ?? 3)}K / ${escHtml(cp.entry_ttl_bars ?? 4)}K</span></div>
          </div>
        `;
      }
      return;
    }
    const p = prof?.params;
    if (badgeEl) {
      badgeEl.textContent = p ? `CLV≥${p.signal_bar_clv_min} / ${p.swing_target_r}R` : state.strategy_level;
    }
    if (previewEl) {
      if (!p) {
        previewEl.innerHTML = `<div class="risk-preview-desc">加载 PA_V2.1 参数预设中...</div>`;
        return;
      }
      const enabledCount = setupKeys.filter((k) => !!p[k]).length;
      previewEl.innerHTML = `
        <div class="risk-preview-desc">${escHtml(prof.description || "")}</div>
        <div class="risk-preview-grid">
          <div class="risk-kv"><span class="rk">启用 Setup</span><span class="rv">${enabledCount} / ${setupKeys.length}</span></div>
          <div class="risk-kv"><span class="rk">实体 / CLV</span><span class="rv">${escHtml(p.trend_bar_body_ratio)} / ${escHtml(p.signal_bar_clv_min)}</span></div>
          <div class="risk-kv"><span class="rk">SL缓冲 / EV</span><span class="rv">${escHtml(p.sl_buffer_atr)}ATR / ${escHtml(p.min_ev_r)}R</span></div>
          <div class="risk-kv"><span class="rk">目标 Scalp/Sw</span><span class="rv">${escHtml(p.scalp_target_r)} / ${escHtml(p.swing_target_r)}R</span></div>
          <div class="risk-kv"><span class="rk">分批 / 保本</span><span class="rv">${(Number(p.partial_close_pct) * 100).toFixed(0)}% / ${escHtml(p.be_trigger_r)}R</span></div>
          <div class="risk-kv"><span class="rk">时间停 / TTL</span><span class="rv">${escHtml(p.time_stop_bars)}K / ${escHtml(p.entry_ttl_bars)}K</span></div>
        </div>
      `;
    }
  }

  container.querySelectorAll("#bt-pa-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      container.querySelectorAll("#bt-pa-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.strategy_level = btn.dataset.paLevel || "";
      syncPaProfilePreview();
      updateCliPreview();
    });
  });
  syncPaProfilePreview();

  // One-click load V2 Champion preset
  document.getElementById("bt-load-champ")?.addEventListener("click", () => {
    const champSyms = appMeta?.pa_champion?.symbols?.length ? [...appMeta.pa_champion.symbols] : [...configuredSymbols];
    state.mode = "single";
    state.strategy = "pa_v2.1";
    state.symbols = champSyms;
    state.exec_tf = "";
    state.risk_level = "";
    state.strategy_level = "";
    state.data_mode = "cache";
    state.days = null;
    state.save_db = true;

    container.querySelectorAll("#bt-mode-seg button").forEach((b) => b.classList.toggle("active", b.dataset.mode === "single"));
    document.getElementById("bt-single-strategy-group").style.display = "flex";
    document.getElementById("bt-compare-strategy-group").style.display = "none";
    document.getElementById("bt-strategy-sel").value = "pa_v2.1";
    container.querySelectorAll(".bt-sym-chk").forEach((chk) => {
      chk.checked = state.symbols.includes(chk.value);
    });
    container.querySelectorAll("#bt-risk-seg button").forEach((b) => b.classList.toggle("active", b.dataset.risk === ""));
    container.querySelectorAll("#bt-pa-seg button").forEach((b) => b.classList.toggle("active", (b.dataset.paLevel || "") === ""));
    document.getElementById("bt-data-mode").value = "cache";
    document.getElementById("bt-save-db").checked = true;

    syncTfControls();
    syncRiskPreview();
    syncPaProfilePreview();
    syncDaysControls();
    updateCliPreview();
    showToast("已一键加载 PA_V2.1 V2 无限多单并发通用冠军 (20261225_2305) 参数（4标的 + 分品种多周期 + 分数凯利）", "success");
  });

  function syncDaysControls() {
    const isRefresh = state.data_mode === "refresh";
    const labelEl = document.getElementById("bt-days-label");
    const inputEl = document.getElementById("bt-days-input");
    if (isRefresh && !state.days) {
      state.days = 90;
    }
    if (labelEl) {
      labelEl.textContent = isRefresh
        ? "全量重拉天数 (--refresh --days)"
        : state.days
          ? `回测时间范围：最近 ${state.days} 天 (--days ${state.days})`
          : "回测时间范围：全部本地缓存 (可输入最近 N 天)";
    }
    if (inputEl) {
      inputEl.value = state.days ? String(state.days) : "";
      inputEl.placeholder = isRefresh
        ? "输入重拉回溯天数 (默认 90)"
        : "留空使用全部本地缓存，或输入最近 N 天 (如 30)";
    }
    container.querySelectorAll(".bt-day-preset").forEach((btn) => {
      const val = btn.dataset.days;
      const isAllBtn = val === "";
      btn.disabled = isRefresh && isAllBtn;
      const active = isAllBtn ? state.days === null : Number(val) === state.days;
      btn.classList.toggle("btn-primary", active);
    });
  }

  document.getElementById("bt-data-mode").addEventListener("change", (e) => {
    state.data_mode = e.target.value;
    syncDaysControls();
    updateCliPreview();
  });

  document.getElementById("bt-days-input").addEventListener("input", (e) => {
    const raw = e.target.value.trim();
    if (!raw) {
      state.days = state.data_mode === "refresh" ? 90 : null;
    } else {
      const parsed = Math.max(1, Math.min(3650, Math.floor(Number(raw)) || 1));
      state.days = parsed;
    }
    syncDaysControls();
    updateCliPreview();
  });

  container.querySelectorAll(".bt-day-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const val = btn.dataset.days;
      state.days = val === "" ? null : Number(val);
      syncDaysControls();
      updateCliPreview();
    });
  });
  syncDaysControls();

  document.getElementById("bt-save-db").addEventListener("change", (e) => {
    state.save_db = e.target.checked;
    updateCliPreview();
  });

  document.getElementById("bt-copy-cli").addEventListener("click", () => copyText(computeCli()));

  const submitBtn = document.getElementById("bt-submit-btn");
  submitBtn.addEventListener("click", async () => {
    if (!state.symbols.length) {
      showToast("请至少选择一个交易对", "error");
      return;
    }
    if (state.mode === "compare" && state.compareStrategies.length < 2) {
      showToast("A/B 对比模式请至少选择 2 个策略", "error");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "⏳ 回测任务运行中...";
    try {
      const snap = await apiPost("/api/jobs/backtest", {
        symbols: state.symbols,
        mode: state.mode,
        strategy: state.strategy,
        compare_strategies: state.compareStrategies,
        exec_tf: state.exec_tf || null,
        ctx_tf: needsCtxTf() ? state.ctx_tf : null,
        risk_level: state.risk_level || null,
        strategy_level: hasPaV21() && state.strategy_level ? state.strategy_level : null,
        data_mode: state.data_mode,
        days: state.days,
        initial_equity: state.initial_equity,
        save_db: state.save_db,
      });
      trackJob(snap, {
        onDone: (finalSnap) => {
          submitBtn.disabled = false;
          submitBtn.textContent = "▶ 开始运行回测";
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            renderResults(finalSnap.result);
          }
        },
      });
    } catch (err) {
      submitBtn.disabled = false;
      submitBtn.textContent = "▶ 开始运行回测";
      showToast(`提交回测失败: ${err.message}`, "error");
    }
  });

  syncTfControls();
  updateCliPreview();
}

export function onBacktestViewActivated() {
  updateCliPreview();
}
