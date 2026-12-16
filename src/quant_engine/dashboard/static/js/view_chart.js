/**
 * View 1: Chart & Audit (图表复盘)
 * - Dynamic theme sync for lightweight-charts
 * - Resizable horizontal & vertical split panes + chart fullscreen
 * - 6-card KPI strip, structured Chinese DecisionRationale inspector, 1H KeyZones
 * - Sortable & searchable multi-tab audit tables
 */

import { apiGet, escHtml, fmtTs, setActiveCli } from "./jobs.js";
import { getChartPalette, onThemeChange } from "./theme.js";

let chart = null;
let candleSeries = null;
let priceLines = [];

let currentEnv = "";
let currentRunId = "";
let currentTf = "5m";
let currentDetail = null;
let currentExperiments = [];
let currentRuns = [];
let currentRunSort = "created_at";
let currentTab = "trades";
let searchQuery = "";
let lastSelectedSnapshot = null;
let lastExtraLines = [];

const sortState = {
  trades: { key: null, dir: "asc" },
  signals: { key: null, dir: "asc" },
  orders: { key: null, dir: "asc" },
  experiments: { key: null, dir: "asc" },
};

const TABLE_COLUMNS = {
  trades: [
    { key: "position_id", label: "ID", type: "string", get: (t) => t.position_id },
    { key: "strategy_id", label: "策略/周期", type: "string", get: (t) => `${t.strategy_id || "pa_v1_mvp"} (${t.timeframe_pair || "5m+1h"})` },
    { key: "side", label: "方向", type: "string", get: (t) => t.side },
    { key: "open_scenario", label: "场景", type: "string", get: (t) => t.open_scenario },
    { key: "open_ts", label: "开仓时间", type: "number", get: (t) => t.open_ts },
    { key: "close_ts", label: "平仓时间", type: "number", get: (t) => t.close_ts },
    { key: "close_reason", label: "平仓原因", type: "string", get: (t) => t.close_reason },
    { key: "net_pnl", label: "净盈亏", type: "number", get: (t) => Number(t.net_pnl) },
    {
      key: "margin_roi_pct",
      label: "保证金收益率",
      type: "number",
      get: (t) => (t.margin_roi_pct !== null && t.margin_roi_pct !== undefined ? Number(t.margin_roi_pct) : null),
    },
    { key: "realized_r", label: "实现 R", type: "number", get: (t) => Number(t.realized_r) },
    { key: "mfe_r", label: "MFE", type: "number", get: (t) => Number(t.mfe_r) },
    { key: "mae_r", label: "MAE", type: "number", get: (t) => Number(t.mae_r) },
    { key: "rationale", label: "开仓理由摘要", type: "string", get: (t) => t.entry_rationale?.signal?.summary || "" },
  ],
  signals: [
    { key: "ts_event", label: "时间", type: "number", get: (s) => s.ts_event },
    { key: "strategy_id", label: "策略", type: "string", get: (s) => s.strategy_id || "pa_v1_mvp" },
    { key: "scenario_tag", label: "场景", type: "string", get: (s) => s.scenario_tag },
    { key: "side", label: "方向", type: "string", get: (s) => s.plan?.side || "" },
    { key: "entry_plan", label: "入场计划", type: "string", get: (s) => (s.plan?.entry_spec ? `${s.plan.entry_spec.order_type} @ ${s.plan.entry_spec.entry_price}` : "") },
    { key: "initial_stop_loss", label: "初始止损", type: "number", get: (s) => s.plan?.initial_stop_loss ?? null },
    { key: "risk_decision", label: "风控审批", type: "string", get: (s) => s.risk_decision },
    { key: "reject_reason", label: "拒绝原因", type: "string", get: (s) => s.reject_reason || "" },
    { key: "rationale", label: "决策理由", type: "string", get: (s) => s.signal_rationale?.signal?.summary || s.plan?.notes || "" },
  ],
  orders: [
    { key: "ts_event", label: "时间", type: "number", get: (o) => o.ts_event },
    { key: "client_order_id", label: "ClientOrderId", type: "string", get: (o) => o.client_order_id },
    { key: "position_id", label: "PositionId", type: "string", get: (o) => o.position_id },
    { key: "side", label: "方向", type: "string", get: (o) => o.side },
    { key: "purpose", label: "用途", type: "string", get: (o) => o.purpose },
    { key: "order_type", label: "类型", type: "string", get: (o) => o.order_type },
    {
      key: "notional_usdt",
      label: "数量 (U)",
      type: "number",
      get: (o) => (o.notional_usdt !== null && o.notional_usdt !== undefined ? Number(o.notional_usdt) : null),
    },
    { key: "price", label: "价格/触发价", type: "number", get: (o) => (o.price || o.stop_price ? Number(o.price || o.stop_price) : null) },
    { key: "reason_code", label: "触发码", type: "string", get: (o) => o.reason_code || "" },
    { key: "reason_detail", label: "订单理由", type: "string", get: (o) => o.reason_detail || "" },
  ],
  experiments: [
    { key: "created_at", label: "时间", type: "number", get: (e) => e.created_at },
    { key: "experiment_id", label: "实验 ID", type: "string", get: (e) => e.experiment_id },
    { key: "strategy_id", label: "策略", type: "string", get: (e) => e.strategy_id },
    { key: "symbol", label: "标的", type: "string", get: (e) => e.symbol },
    { key: "timeframe_pair", label: "周期对", type: "string", get: (e) => e.timeframe_pair },
    { key: "slice_mode", label: "背景模式", type: "string", get: (e) => e.slice_mode },
    { key: "is_exp", label: "IS Exp(R)", type: "number", get: (e) => Number(e.is_metrics?.expectancy_r ?? 0) },
    { key: "oos_exp", label: "OOS Exp(R)", type: "number", get: (e) => Number(e.oos_metrics?.expectancy_r ?? 0) },
    { key: "oos_trades", label: "OOS 笔数", type: "number", get: (e) => Number(e.oos_metrics?.trades ?? 0) },
    { key: "status", label: "闸门状态", type: "string", get: (e) => e.status },
  ],
};

function compareSortValues(a, b, type, dir) {
  const aEmpty = a === null || a === undefined || a === "" || (type === "number" && Number.isNaN(Number(a)));
  const bEmpty = b === null || b === undefined || b === "" || (type === "number" && Number.isNaN(Number(b)));
  if (aEmpty && bEmpty) return 0;
  if (aEmpty) return 1;
  if (bEmpty) return -1;
  const cmp =
    type === "number"
      ? Number(a) - Number(b)
      : String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
  return dir === "asc" ? cmp : -cmp;
}

function getFilteredSortedEntries(tab, items) {
  const q = searchQuery.trim().toLowerCase();
  let entries = items.map((item, origIdx) => ({ item, origIdx }));
  if (q) {
    entries = entries.filter(({ item }) => JSON.stringify(item).toLowerCase().includes(q));
  }
  const st = sortState[tab];
  if (!st || !st.key) return entries;
  const col = TABLE_COLUMNS[tab].find((c) => c.key === st.key);
  if (!col) return entries;
  return entries.sort((a, b) => compareSortValues(col.get(a.item), col.get(b.item), col.type, st.dir));
}

function renderTableHeader(tab) {
  const st = sortState[tab];
  const ths = TABLE_COLUMNS[tab]
    .map((col) => {
      const isSorted = st.key === col.key;
      const icon = isSorted ? (st.dir === "asc" ? "▲" : "▼") : "⇅";
      const cls = isSorted ? "sortable sorted" : "sortable";
      return `<th class="${cls}" data-sort="${col.key}">${col.label}<span class="sort-icon">${icon}</span></th>`;
    })
    .join("");
  return `<thead><tr>${ths}</tr></thead>`;
}

function alignBarTime(tsMs, tf) {
  const stepMap = { "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400 };
  const step = stepMap[tf] || 300;
  const sec = Math.floor(tsMs / 1000);
  return Math.floor(sec / step) * step;
}

function findClosestSnapshot(tsMs) {
  if (!currentDetail || !currentDetail.snapshots.length) return null;
  let best = currentDetail.snapshots[0];
  let bestDiff = Math.abs(best.ts_event - tsMs);
  for (const sn of currentDetail.snapshots) {
    const diff = Math.abs(sn.ts_event - tsMs);
    if (diff < bestDiff) {
      best = sn;
      bestDiff = diff;
    }
  }
  return best;
}

function clearPriceLines() {
  if (!candleSeries) return;
  for (const line of priceLines) {
    candleSeries.removePriceLine(line);
  }
  priceLines = [];
}

function renderSnapshotZones(snapshot, extraLines = []) {
  lastSelectedSnapshot = snapshot;
  lastExtraLines = extraLines;
  clearPriceLines();
  const zonesEl = document.getElementById("zones-list");
  if (!zonesEl) return;
  zonesEl.innerHTML = "";

  const showZones = document.getElementById("toggle-zones")?.checked ?? false;
  const showPlanLines = document.getElementById("toggle-plan-lines")?.checked ?? true;
  const pal = getChartPalette().colors;

  const isSingleTf = Boolean(snapshot?.indicators?.brooks_cycle);
  if (isSingleTf && snapshot?.indicators) {
    const ind = snapshot.indicators;
    const cycleColors = {
      BREAKOUT: "#089981",
      TIGHT_CHANNEL: "#10b981",
      BROAD_CHANNEL: "#3b82f6",
      TRADING_RANGE: "#f59e0b",
      BARBWIRE: "#ef4444",
    };
    const cyc = ind.brooks_cycle || "TRADING_RANGE";
    const ai = ind.always_in || "NEUTRAL";
    const ribbon = document.createElement("div");
    ribbon.className = "zone-pill";
    ribbon.style.borderLeft = `4px solid ${cycleColors[cyc] || "#64748b"}`;
    ribbon.textContent = `Always-In: ${ai} | 周期: ${cyc} | EMA20: ${ind.ema20 ? Number(ind.ema20).toFixed(2) : "-"} | H${ind.h_count || 0}/L${ind.l_count || 0}`;
    zonesEl.appendChild(ribbon);

    if (showZones && candleSeries && ind.tr_active === "true" && ind.tr_high && ind.tr_low) {
      priceLines.push(
        candleSeries.createPriceLine({
          price: Number(ind.tr_high),
          color: pal.warn,
          lineWidth: 1,
          lineStyle: LightweightCharts.LineStyle.Dotted,
          axisLabelVisible: true,
          title: "TR上沿",
        })
      );
      priceLines.push(
        candleSeries.createPriceLine({
          price: Number(ind.tr_low),
          color: pal.warn,
          lineWidth: 1,
          lineStyle: LightweightCharts.LineStyle.Dotted,
          axisLabelVisible: true,
          title: "TR下沿",
        })
      );
    }
  }

  if (snapshot && snapshot.htf_zones && snapshot.htf_zones.length) {
    const prefix = isSingleTf ? "单周期" : "1H";
    for (const z of snapshot.htf_zones) {
      const isRes = (z.role || "").includes("RESISTANCE");
      const div = document.createElement("div");
      div.className = "zone-pill " + (isRes ? "res" : "sup");
      div.textContent = `${z.role} [${Number(z.low).toFixed(2)} - ${Number(z.high).toFixed(2)}] 强度:${z.strength}${z.flipped ? " (S/R翻转)" : ""}`;
      zonesEl.appendChild(div);

      if (showZones && candleSeries) {
        const color = isRes ? pal.resZone : pal.supZone;
        priceLines.push(
          candleSeries.createPriceLine({
            price: Number(z.low),
            color,
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            axisLabelVisible: false,
            title: isRes ? `${prefix}阻力下沿` : `${prefix}支撑下沿`,
          })
        );
        priceLines.push(
          candleSeries.createPriceLine({
            price: Number(z.high),
            color,
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            axisLabelVisible: false,
            title: isRes ? `${prefix}阻力上沿` : `${prefix}支撑上沿`,
          })
        );
      }
    }
  } else if (!isSingleTf) {
    zonesEl.innerHTML = `<div class="muted" style="font-size:12px;">当前快照无 1H 关键区</div>`;
  }

  if (showPlanLines && candleSeries) {
    for (const line of extraLines) {
      if (line.price && !Number.isNaN(Number(line.price))) {
        priceLines.push(
          candleSeries.createPriceLine({
            price: Number(line.price),
            color: line.color,
            lineWidth: 2,
            lineStyle: LightweightCharts.LineStyle.Solid,
            axisLabelVisible: true,
            title: line.title,
          })
        );
      }
    }
  }
}

function renderMarkers() {
  if (!currentDetail || !candleSeries) return;
  const tf = currentDetail.timeframe;
  const showRejects = document.getElementById("toggle-rejects")?.checked ?? false;
  const pal = getChartPalette().colors;
  const markers = [];

  for (const t of currentDetail.trades) {
    const isLong = t.side === "LONG";
    markers.push({
      time: alignBarTime(t.open_ts, tf),
      position: isLong ? "belowBar" : "aboveBar",
      color: isLong ? pal.bull : pal.bear,
      shape: isLong ? "arrowUp" : "arrowDown",
      text: `${t.side} ${t.open_scenario}`,
    });
    const win = Number(t.net_pnl) >= 0;
    markers.push({
      time: alignBarTime(t.close_ts, tf),
      position: isLong ? "aboveBar" : "belowBar",
      color: win ? pal.accent : pal.warn,
      shape: "circle",
      text: `${t.close_reason} (${Number(t.realized_r) >= 0 ? "+" : ""}${Number(t.realized_r).toFixed(2)}R)`,
    });
  }

  if (currentDetail.trades.length === 0) {
    for (const o of currentDetail.orders) {
      const isLong = o.side === "LONG";
      markers.push({
        time: alignBarTime(o.ts_event, tf),
        position: isLong ? "belowBar" : "aboveBar",
        color: pal.warn,
        shape: isLong ? "arrowUp" : "arrowDown",
        text: `${o.purpose} ${o.order_type}`,
      });
    }
  }

  if (showRejects) {
    for (const s of currentDetail.signals) {
      if (s.risk_decision === "REJECTED") {
        markers.push({
          time: alignBarTime(s.ts_event, tf),
          position: "aboveBar",
          color: pal.muted,
          shape: "circle",
          text: `拒:${s.reject_reason}`,
        });
      }
    }
  }

  markers.sort((a, b) => a.time - b.time);
  candleSeries.setMarkers(markers);
}

function focusChartOn(tsStartMs, tsEndMs) {
  if (!chart) return;
  const startSec = Math.floor(tsStartMs / 1000) - 3600 * 2;
  const endSec = Math.floor((tsEndMs || tsStartMs) / 1000) + 3600 * 2;
  try {
    chart.timeScale().setVisibleRange({ from: startSec, to: endSec });
  } catch (_) {
    // ignore if range outside available bars
  }
}

function updateKpiStrip() {
  if (!currentDetail) return;
  const trades = currentDetail.trades || [];
  const signals = currentDetail.signals || [];
  const netPnl = trades.reduce((acc, t) => acc + Number(t.net_pnl), 0);
  const initEq = Number(currentDetail.run?.params?.initial_equity || 10000);
  const retPct = initEq > 0 ? (netPnl / initEq) * 100 : 0;
  const wins = trades.filter((t) => Number(t.net_pnl) > 0).length;
  const winRate = trades.length ? (wins / trades.length) * 100 : 0;
  const avgR = trades.length ? trades.reduce((a, t) => a + Number(t.realized_r), 0) / trades.length : 0;
  const avgMfe = trades.length ? trades.reduce((a, t) => a + Number(t.mfe_r), 0) / trades.length : 0;
  const avgMae = trades.length ? trades.reduce((a, t) => a + Number(t.mae_r), 0) / trades.length : 0;
  const approved = signals.filter((s) => s.risk_decision === "APPROVED").length;
  const approvalRate = signals.length ? (approved / signals.length) * 100 : 0;

  const pnlEl = document.getElementById("kpi-pnl");
  pnlEl.textContent = `${netPnl >= 0 ? "+" : ""}${netPnl.toFixed(2)} U`;
  pnlEl.className = `kpi-value ${netPnl >= 0 ? "pos" : "neg"}`;
  document.getElementById("kpi-ret").textContent = `${retPct >= 0 ? "+" : ""}${retPct.toFixed(2)}%`;

  document.getElementById("kpi-trades").textContent = String(trades.length);
  document.getElementById("kpi-bars").textContent = `${currentDetail.bars.length} 根 K 线`;

  const wrEl = document.getElementById("kpi-winrate");
  wrEl.textContent = `${winRate.toFixed(1)}%`;
  wrEl.className = `kpi-value ${winRate >= 50 ? "pos" : ""}`;
  document.getElementById("kpi-wl").textContent = `${wins} 胜 / ${trades.length - wins} 负`;

  const rEl = document.getElementById("kpi-avgr");
  rEl.textContent = `${avgR >= 0 ? "+" : ""}${avgR.toFixed(3)}R`;
  rEl.className = `kpi-value ${avgR >= 0 ? "pos" : "neg"}`;
  const rLvl = currentDetail.run?.params?.risk_level;
  const sLvl = currentDetail.run?.params?.strategy_level;
  const lvlMap = { conservative: "保守", moderate: "中等", aggressive: "激进" };
  const rLvlLabel = lvlMap[rLvl] || "";
  const sLvlLabel = lvlMap[sLvl] || "";
  const rLev = currentDetail.run?.params?.max_leverage;
  const rExtra = rLvlLabel ? ` <span class="risk-tier-pill ${escHtml(rLvl)}">风控:${escHtml(rLvlLabel)}${rLev ? ` ${escHtml(rLev)}x` : ""}</span>` : "";
  const sExtra = sLvlLabel ? ` <span class="risk-tier-pill ${escHtml(sLvl)}">策略:${escHtml(sLvlLabel)}</span>` : "";
  document.getElementById("kpi-runenv").innerHTML = `<span class="badge ${currentDetail.run.env_mode}">${currentDetail.run.env_mode}</span>${rExtra}${sExtra}`;

  document.getElementById("kpi-mfe").textContent = `+${avgMfe.toFixed(2)}R / ${avgMae.toFixed(2)}R`;
  document.getElementById("kpi-orders").textContent = `${currentDetail.orders.length} 笔委托`;

  document.getElementById("kpi-approval").textContent = `${approvalRate.toFixed(1)}%`;
  document.getElementById("kpi-signals").textContent = `${approved}/${signals.length} 信号通过`;
}

function renderInspectorHtml(html) {
  const insp = document.getElementById("inspector-detail");
  if (insp) insp.innerHTML = html;
}

function renderTable() {
  const container = document.getElementById("chart-table-container");
  if (!container) return;
  if (!currentDetail) {
    container.innerHTML = `<div class="empty-state">暂无运行记录，请先在「回测实验台」运行回测。</div>`;
    return;
  }

  const pal = getChartPalette().colors;

  if (currentTab === "trades") {
    const rows = getFilteredSortedEntries("trades", currentDetail.trades)
      .map(({ item: t, origIdx }) => {
        const pnl = Number(t.net_pnl);
        const cls = pnl >= 0 ? "pos" : "neg";
        const hasRoi = t.margin_roi_pct !== null && t.margin_roi_pct !== undefined && !Number.isNaN(Number(t.margin_roi_pct));
        const roiVal = hasRoi ? Number(t.margin_roi_pct) : null;
        const roiCls = roiVal !== null ? (roiVal >= 0 ? "pos" : "neg") : "muted";
        const roiText = roiVal !== null ? `${roiVal >= 0 ? "+" : ""}${roiVal.toFixed(2)}%` : "-";
        const roiTitle = t.margin_used ? `占用保证金 ${t.margin_used} U (${t.leverage || "5"}x)` : "无开仓成交记录";
        const ratSummary = t.entry_rationale?.signal?.summary || "-";
        return `<tr class="clickable" data-type="trade" data-idx="${origIdx}">
          <td class="mono">${escHtml(t.position_id)}</td>
          <td class="mono">${escHtml(t.strategy_id || "pa_v1_mvp")} (${escHtml(t.timeframe_pair || "5m+1h")})</td>
          <td><span class="badge ${escHtml(t.side)}">${escHtml(t.side)}</span></td>
          <td>${escHtml(t.open_scenario)}</td>
          <td class="mono">${fmtTs(t.open_ts)}</td>
          <td class="mono">${fmtTs(t.close_ts)}</td>
          <td class="mono">${escHtml(t.close_reason)}</td>
          <td class="num ${cls}">${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}</td>
          <td class="num ${roiCls}" title="${escHtml(roiTitle)}">${roiText}</td>
          <td class="num ${cls}">${Number(t.realized_r) >= 0 ? "+" : ""}${Number(t.realized_r).toFixed(2)}R</td>
          <td class="num">+${Number(t.mfe_r).toFixed(2)}R</td>
          <td class="num">${Number(t.mae_r).toFixed(2)}R</td>
          <td title="${escHtml(ratSummary)}">${escHtml(ratSummary.slice(0, 40))}${ratSummary.length > 40 ? "..." : ""}</td>
        </tr>`;
      })
      .join("");
    container.innerHTML = `<table>${renderTableHeader("trades")}<tbody>${rows || '<tr><td colspan="13" class="muted">暂无匹配的平仓交易记录</td></tr>'}</tbody></table>`;
  } else if (currentTab === "signals") {
    const rows = getFilteredSortedEntries("signals", currentDetail.signals)
      .map(({ item: s, origIdx }) => {
        const ratSummary = s.signal_rationale?.signal?.summary || s.plan?.notes || "-";
        return `<tr class="clickable" data-type="signal" data-idx="${origIdx}">
          <td class="mono">${fmtTs(s.ts_event)}</td>
          <td class="mono">${escHtml(s.strategy_id || "pa_v1_mvp")}</td>
          <td>${escHtml(s.scenario_tag)}</td>
          <td><span class="badge ${escHtml(s.plan?.side || "")}">${escHtml(s.plan?.side || "-")}</span></td>
          <td class="mono">${s.plan?.entry_spec ? `${escHtml(s.plan.entry_spec.order_type)} @ ${escHtml(s.plan.entry_spec.entry_price)}` : "-"}</td>
          <td class="num">${escHtml(s.plan?.initial_stop_loss || "-")}</td>
          <td><span class="badge ${escHtml(s.risk_decision)}">${escHtml(s.risk_decision)}</span></td>
          <td>${escHtml(s.reject_reason || "-")}</td>
          <td title="${escHtml(ratSummary)}">${escHtml(ratSummary.slice(0, 42))}${ratSummary.length > 42 ? "..." : ""}</td>
        </tr>`;
      })
      .join("");
    container.innerHTML = `<table>${renderTableHeader("signals")}<tbody>${rows || '<tr><td colspan="9" class="muted">暂无匹配的信号记录</td></tr>'}</tbody></table>`;
  } else if (currentTab === "orders") {
    const rows = getFilteredSortedEntries("orders", currentDetail.orders)
      .map(({ item: o, origIdx }) => {
        const hasUsdt = o.notional_usdt !== null && o.notional_usdt !== undefined && !Number.isNaN(Number(o.notional_usdt));
        const usdtText = hasUsdt ? `${Number(o.notional_usdt).toFixed(2)} U` : "-";
        const qtyTitle = `币本位数量: ${o.quantity}${o.ref_price ? ` · 参考价 ${o.ref_price}` : ""}`;
        return `
        <tr class="clickable" data-type="order" data-idx="${origIdx}">
          <td class="mono">${fmtTs(o.ts_event)}</td>
          <td class="mono">${escHtml(o.client_order_id)}</td>
          <td class="mono">${escHtml(o.position_id)}</td>
          <td><span class="badge ${escHtml(o.side)}">${escHtml(o.side)}</span></td>
          <td class="mono">${escHtml(o.purpose)}</td>
          <td class="mono">${escHtml(o.order_type)}</td>
          <td class="num" title="${escHtml(qtyTitle)}">${usdtText}</td>
          <td class="num">${escHtml(o.price || o.stop_price || "MARKET")}</td>
          <td class="mono">${escHtml(o.reason_code || "-")}</td>
          <td title="${escHtml(o.reason_detail || "")}">${escHtml((o.reason_detail || "-").slice(0, 38))}</td>
        </tr>`;
      })
      .join("");
    container.innerHTML = `<table>${renderTableHeader("orders")}<tbody>${rows || '<tr><td colspan="10" class="muted">暂无匹配的委托记录</td></tr>'}</tbody></table>`;
  } else {
    const rows = getFilteredSortedEntries("experiments", currentExperiments)
      .map(({ item: e, origIdx }) => {
        const isExp = Number(e.is_metrics?.expectancy_r ?? 0);
        const oosExp = Number(e.oos_metrics?.expectancy_r ?? 0);
        const badgeCls = e.gate_passed ? "APPROVED" : "REJECTED";
        return `<tr class="clickable" data-type="experiment" data-idx="${origIdx}">
          <td class="mono">${fmtTs(e.created_at)}</td>
          <td class="mono">${escHtml(e.experiment_id)}</td>
          <td class="mono">${escHtml(e.strategy_id)}</td>
          <td class="mono">${escHtml(e.symbol)}</td>
          <td class="mono">${escHtml(e.timeframe_pair)}</td>
          <td class="mono">${escHtml(e.slice_mode)}</td>
          <td class="num ${isExp >= 0 ? "pos" : "neg"}">${isExp >= 0 ? "+" : ""}${isExp.toFixed(3)}R</td>
          <td class="num ${oosExp >= 0 ? "pos" : "neg"}">${oosExp >= 0 ? "+" : ""}${oosExp.toFixed(3)}R</td>
          <td class="num">${e.oos_metrics?.trades ?? 0}</td>
          <td><span class="badge ${badgeCls}">${escHtml(e.status)}</span></td>
        </tr>`;
      })
      .join("");
    container.innerHTML = `<table>${renderTableHeader("experiments")}<tbody>${rows || '<tr><td colspan="10" class="muted">暂无演进实验记录（可在「自动演进」中心运行生成）</td></tr>'}</tbody></table>`;
  }

  container.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      const st = sortState[currentTab];
      if (st.key === key) {
        if (st.dir === "asc") st.dir = "desc";
        else {
          st.key = null;
          st.dir = "asc";
        }
      } else {
        st.key = key;
        st.dir = "asc";
      }
      renderTable();
    });
  });

  container.querySelectorAll("tr.clickable").forEach((tr) => {
    tr.addEventListener("click", () => {
      container.querySelectorAll("tr.selected-row").forEach((r) => r.classList.remove("selected-row"));
      tr.classList.add("selected-row");
      const type = tr.dataset.type;
      const idx = Number(tr.dataset.idx);

      if (type === "trade") {
        const t = currentDetail.trades[idx];
        const snap = findClosestSnapshot(t.open_ts);
        const sig = currentDetail.signals.find((s) => s.ts_event === t.open_ts && s.scenario_tag === t.open_scenario);
        const extra =
          sig && sig.plan
            ? [
                { price: sig.plan.entry_spec?.entry_price, color: pal.accent, title: "Entry" },
                { price: sig.plan.initial_stop_loss, color: pal.bear, title: "Init SL" },
                { price: sig.plan.exit_policy?.take_profit_price, color: pal.bull, title: "TP" },
              ]
            : [];
        renderSnapshotZones(snap, extra);
        focusChartOn(t.open_ts, t.close_ts);

        const entrySummary = t.entry_rationale?.signal?.summary || "无详细开仓理由记录";
        const slSummary = t.entry_rationale?.stop_loss?.summary || "-";
        const tpSummary = t.entry_rationale?.take_profit?.summary || "-";
        const exitSummary = t.exit_rationale?.summary || t.close_reason;
        const sbScore = t.entry_rationale?.signal_bar_score || "-";
        const pnlCls = Number(t.net_pnl) >= 0 ? "pos" : "neg";
        const hasRoi = t.margin_roi_pct !== null && t.margin_roi_pct !== undefined && !Number.isNaN(Number(t.margin_roi_pct));
        const roiVal = hasRoi ? Number(t.margin_roi_pct) : null;
        const roiCls = roiVal !== null ? (roiVal >= 0 ? "pos" : "neg") : "muted";
        const roiDetail = roiVal !== null
          ? `${roiVal >= 0 ? "+" : ""}${roiVal.toFixed(2)}%${t.margin_used ? ` (保证金 ${t.margin_used} U · ${t.leverage || "5"}x)` : ""}`
          : "-";

        renderInspectorHtml(`
          <div class="rationale-card">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <span class="mono" style="font-weight:700;">${escHtml(t.position_id)}</span>
              <span class="badge ${escHtml(t.side)}">${escHtml(t.side)} · ${escHtml(t.open_scenario)}</span>
            </div>
            <div class="rationale-row"><span class="k">策略 / 周期</span><span class="v mono">${escHtml(t.strategy_id || "pa_v1_mvp")} · ${escHtml(t.timeframe_pair || "5m+1h")}</span></div>
            <div class="rationale-row"><span class="k">实现 R / 盈亏</span><span class="v num ${pnlCls}">${Number(t.realized_r) >= 0 ? "+" : ""}${Number(t.realized_r).toFixed(2)}R (${Number(t.net_pnl).toFixed(2)} U, 费 ${Number(t.fee_r_cost || 0).toFixed(2)}R)</span></div>
            <div class="rationale-row"><span class="k">保证金收益率</span><span class="v num ${roiCls}">${escHtml(roiDetail)}</span></div>
            <div class="rationale-row"><span class="k">MFE / MAE</span><span class="v num">+${Number(t.mfe_r).toFixed(2)}R / ${Number(t.mae_r).toFixed(2)}R</span></div>
            <div class="rationale-row"><span class="k">信号评分</span><span class="v mono">${escHtml(sbScore)} · 状态 ${escHtml(snap ? snap.regime : "-")}</span></div>
          </div>
          <div class="rationale-box">
            <div style="font-size:11px;font-weight:700;margin-bottom:3px;color:var(--accent);">开仓决策理由</div>
            <div>${escHtml(entrySummary)}</div>
            <div class="muted" style="margin-top:4px;font-size:11px;">止损: ${escHtml(slSummary)} | 止盈: ${escHtml(tpSummary)}</div>
          </div>
          <div class="rationale-box exit">
            <div style="font-size:11px;font-weight:700;margin-bottom:3px;color:var(--warn-amber);">平仓归因 (${escHtml(t.close_reason)})</div>
            <div>${escHtml(exitSummary)}</div>
          </div>
        `);
      } else if (type === "signal") {
        const s = currentDetail.signals[idx];
        const snap = findClosestSnapshot(s.ts_event);
        const extra = s.plan
          ? [
              { price: s.plan.entry_spec?.entry_price, color: pal.accent, title: "计划入场" },
              { price: s.plan.initial_stop_loss, color: pal.bear, title: "计划止损" },
            ]
          : [];
        renderSnapshotZones(snap, extra);
        focusChartOn(s.ts_event, s.ts_event);

        const sigSummary = s.signal_rationale?.signal?.summary || s.plan?.notes || "-";
        const slSummary = s.signal_rationale?.stop_loss?.summary || "-";
        const tpSummary = s.signal_rationale?.take_profit?.summary || "-";
        renderInspectorHtml(`
          <div class="rationale-card">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <span class="mono" style="font-weight:700;">${escHtml(s.signal_id)}</span>
              <span class="badge ${escHtml(s.risk_decision)}">${escHtml(s.risk_decision)}</span>
            </div>
            <div class="rationale-row"><span class="k">策略 / 周期</span><span class="v mono">${escHtml(s.strategy_id || "pa_v1_mvp")} · ${escHtml(s.timeframe_pair || "5m+1h")}</span></div>
            <div class="rationale-row"><span class="k">场景 / 状态</span><span class="v">${escHtml(s.scenario_tag)} · ${escHtml(snap ? snap.regime : "-")}</span></div>
            <div class="rationale-row"><span class="k">拒绝原因</span><span class="v neg">${escHtml(s.reject_reason || "-")}</span></div>
          </div>
          <div class="rationale-box">
            <div style="font-size:11px;font-weight:700;margin-bottom:3px;color:var(--accent);">信号触发理由</div>
            <div>${escHtml(sigSummary)}</div>
            <div class="muted" style="margin-top:4px;font-size:11px;">止损规划: ${escHtml(slSummary)}<br/>止盈规划: ${escHtml(tpSummary)}</div>
          </div>
        `);
      } else if (type === "order") {
        const o = currentDetail.orders[idx];
        const snap = findClosestSnapshot(o.ts_event);
        renderSnapshotZones(snap, [{ price: o.price || o.stop_price, color: pal.warn, title: o.purpose }]);
        focusChartOn(o.ts_event, o.ts_event);
        const usdtDetail =
          o.notional_usdt !== null && o.notional_usdt !== undefined
            ? `${Number(o.notional_usdt).toFixed(2)} U (币本位 ${o.quantity})`
            : `${o.quantity}`;
        renderInspectorHtml(`
          <div class="rationale-card">
            <div class="rationale-row"><span class="k">委托 ID</span><span class="v mono">${escHtml(o.client_order_id)}</span></div>
            <div class="rationale-row"><span class="k">用途 / 类型</span><span class="v mono">${escHtml(o.purpose)} / ${escHtml(o.order_type)}</span></div>
            <div class="rationale-row"><span class="k">数量 (U)</span><span class="v num">${escHtml(usdtDetail)}</span></div>
            <div class="rationale-row"><span class="k">触发码</span><span class="v mono">${escHtml(o.reason_code || "-")}</span></div>
            <div class="rationale-row"><span class="k">订单理由</span><span class="v">${escHtml(o.reason_detail || "-")}</span></div>
          </div>
        `);
      } else if (type === "experiment") {
        const e = currentExperiments[idx];
        const checks = (e.gate_report?.checks || [])
          .map(
            (c) =>
              `<div style="margin-top:4px;"><span class="badge ${c.passed ? "OK" : "FAIL"}">${c.passed ? "OK" : "FAIL"}</span> <span class="mono">${escHtml(c.name)}</span>: ${escHtml(c.detail)}</div>`
          )
          .join("");
        renderInspectorHtml(`
          <div class="rationale-card">
            <div class="rationale-row"><span class="k">实验 ID</span><span class="v mono">${escHtml(e.experiment_id)}</span></div>
            <div class="rationale-row"><span class="k">策略 / 周期</span><span class="v mono">${escHtml(e.strategy_id)} / ${escHtml(e.timeframe_pair)}</span></div>
            <div class="rationale-row"><span class="k">闸门状态</span><span class="v"><span class="badge ${e.gate_passed ? "PASS" : "FAIL"}">${escHtml(e.status)}</span></span></div>
          </div>
          <div class="rationale-box">
            <div style="font-size:11px;font-weight:700;margin-bottom:3px;">4 道防过拟合闸门明细</div>
            ${checks || '<div class="muted">无明细</div>'}
          </div>
          <div class="rationale-card">
            <div style="font-size:11px;font-weight:700;color:var(--text-secondary);">核心参数快照</div>
            <div class="mono" style="font-size:11px;word-break:break-all;">${escHtml(JSON.stringify(e.params))}</div>
          </div>
        `);
      }
    });
  });
}

function isContinuousEnv() {
  return currentEnv === "DEMO" || currentEnv === "MAINNET";
}

function syncRunSelectorVisibility() {
  const continuous = isContinuousEnv();
  const runSel = document.getElementById("run-select");
  const sortSel = document.getElementById("run-sort-select");
  const badge = document.getElementById("env-continuous-badge");
  if (runSel) runSel.style.display = continuous ? "none" : "";
  if (sortSel) sortSel.style.display = continuous ? "none" : "";
  if (badge) {
    badge.style.display = continuous ? "" : "none";
    badge.textContent = currentEnv === "MAINNET" ? "实盘 · 连续实录" : "模拟盘 · 连续实录";
  }
}

async function loadRunDetail(runId, symbol = null) {
  const continuous = isContinuousEnv();
  if (!continuous && !runId) return;
  const params = new URLSearchParams({ timeframe: currentTf });
  if (symbol) params.set("symbol", symbol);
  const endpoint = continuous
    ? `/api/env/${encodeURIComponent(currentEnv)}/detail?${params}`
    : `/api/runs/${encodeURIComponent(runId)}/detail?${params}`;
  try {
    currentDetail = await apiGet(endpoint);
  } catch (err) {
    console.error("Failed to load detail:", err);
    return;
  }

  const symSel = document.getElementById("symbol-select");
  if (symSel) {
    symSel.innerHTML = (currentDetail.available_symbols || [])
      .map((s) => `<option value="${escHtml(s)}" ${s === currentDetail.symbol ? "selected" : ""}>${escHtml(s)}</option>`)
      .join("");
  }

  document.getElementById("cnt-trades").textContent = String(currentDetail.trades.length);
  document.getElementById("cnt-signals").textContent = String(currentDetail.signals.length);
  document.getElementById("cnt-orders").textContent = String(currentDetail.orders.length);

  updateKpiStrip();

  const emptyEl = document.getElementById("chart-empty-overlay");
  if (emptyEl) {
    emptyEl.style.display = currentDetail.bars.length ? "none" : "flex";
  }

  if (candleSeries) {
    candleSeries.setData(currentDetail.bars);
    renderMarkers();
    const latestSnap = currentDetail.snapshots.length
      ? currentDetail.snapshots[currentDetail.snapshots.length - 1]
      : null;
    renderSnapshotZones(latestSnap);
    if (currentDetail.bars.length && chart) {
      chart.timeScale().fitContent();
    }
  }
  renderTable();
}

async function loadExperiments() {
  try {
    currentExperiments = await apiGet("/api/experiments");
    const el = document.getElementById("cnt-experiments");
    if (el) el.textContent = String(currentExperiments.length);
  } catch (_) {}
}

export async function refreshChartView(preferredRunId = null, preferredSymbol = null) {
  await loadExperiments();
  if (preferredRunId && preferredRunId.startsWith("demo_") && currentEnv !== "DEMO") {
    currentEnv = "DEMO";
    document.querySelectorAll("#chart-env-seg button").forEach((b) => {
      b.classList.toggle("active", b.dataset.env === "DEMO");
    });
  } else if (preferredRunId && preferredRunId.startsWith("mainnet_") && currentEnv !== "MAINNET") {
    currentEnv = "MAINNET";
    document.querySelectorAll("#chart-env-seg button").forEach((b) => {
      b.classList.toggle("active", b.dataset.env === "MAINNET");
    });
  }

  syncRunSelectorVisibility();
  if (isContinuousEnv()) {
    currentRunId = `${currentEnv.toLowerCase()}_continuous`;
    await loadRunDetail(null, preferredSymbol || document.getElementById("symbol-select")?.value || null);
    return;
  }

  const qs = currentEnv ? `?env_mode=${encodeURIComponent(currentEnv)}` : "";
  currentRuns = await apiGet(`/api/runs${qs}`);
  renderRunSelector(preferredRunId, preferredSymbol);
}

function getSortedRuns(runs) {
  const list = [...runs];
  if (currentRunSort === "started_at") {
    list.sort((a, b) => (b.started_at || 0) - (a.started_at || 0));
  } else {
    list.sort((a, b) => {
      const diff = (b.created_at || b.started_at || 0) - (a.created_at || a.started_at || 0);
      if (diff !== 0) return diff;
      const aOos = a.params?.split_role === "OOS" ? 1 : 0;
      const bOos = b.params?.split_role === "OOS" ? 1 : 0;
      return bOos - aOos;
    });
  }
  return list;
}

async function renderRunSelector(preferredRunId = null, preferredSymbol = null) {
  const sel = document.getElementById("run-select");
  if (!sel) return;

  const runs = getSortedRuns(currentRuns);
  if (!runs.length) {
    sel.innerHTML = `<option value="">暂无运行记录 (先在回测实验台或模拟盘运行)</option>`;
    currentDetail = null;
    if (candleSeries) candleSeries.setData([]);
    renderTable();
    return;
  }

  sel.innerHTML = runs
    .map((r) => {
      const tag = `[${r.env_mode}]`;
      const stats = r.trade_count > 0 ? `${r.trade_count}笔 · ${r.net_pnl}U` : `${r.order_count}单 · ${r.signal_count}信号`;
      return `<option value="${escHtml(r.run_id)}">${escHtml(tag)} ${escHtml(r.name)} (${escHtml(stats)})</option>`;
    })
    .join("");

  if (preferredRunId && runs.some((r) => r.run_id === preferredRunId)) {
    currentRunId = preferredRunId;
  } else if (!currentRunId || !runs.some((r) => r.run_id === currentRunId)) {
    currentRunId = runs[0].run_id;
  }
  sel.value = currentRunId;
  await loadRunDetail(currentRunId, preferredSymbol);
}

export async function openRunInChart(runId, symbol = null) {
  // Reset env filter to ALL so any run_id can be found immediately
  currentEnv = "";
  document.querySelectorAll("#chart-env-seg button").forEach((b) => {
    b.classList.toggle("active", b.dataset.env === "");
  });
  await refreshChartView(runId, symbol);
}

function setupResizers() {
  const handleX = document.getElementById("split-handle-x");
  const inspector = document.getElementById("inspector-pane");
  if (handleX && inspector) {
    handleX.addEventListener("mousedown", (e) => {
      e.preventDefault();
      handleX.classList.add("dragging");
      const startX = e.clientX;
      const startW = inspector.getBoundingClientRect().width;
      const onMove = (ev) => {
        const delta = startX - ev.clientX;
        const next = Math.max(250, Math.min(620, startW + delta));
        inspector.style.width = `${next}px`;
      };
      const onUp = () => {
        handleX.classList.remove("dragging");
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });
  }

  const handleY = document.getElementById("split-handle-y");
  const bottom = document.getElementById("audit-bottom");
  const wrap = document.getElementById("chart-workspace");
  if (handleY && bottom && wrap) {
    handleY.addEventListener("mousedown", (e) => {
      e.preventDefault();
      handleY.classList.add("dragging");
      const startY = e.clientY;
      const startH = bottom.getBoundingClientRect().height;
      const maxH = wrap.getBoundingClientRect().height - 220;
      const onMove = (ev) => {
        const delta = startY - ev.clientY;
        const next = Math.max(140, Math.min(maxH, startH + delta));
        bottom.style.flex = `0 0 ${next}px`;
      };
      const onUp = () => {
        handleY.classList.remove("dragging");
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });
  }
}

export function initChartView() {
  const chartEl = document.getElementById("chart-container");
  if (!chartEl || typeof LightweightCharts === "undefined") return;

  const pal = getChartPalette();
  chart = LightweightCharts.createChart(chartEl, {
    layout: pal.layout,
    grid: pal.grid,
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: pal.timeScale.borderColor },
    rightPriceScale: { borderColor: pal.rightPriceScale.borderColor },
  });
  candleSeries = chart.addCandlestickSeries(pal.candles);

  new ResizeObserver(() => {
    if (chart && chartEl.clientWidth > 0 && chartEl.clientHeight > 0) {
      chart.applyOptions({ width: chartEl.clientWidth, height: chartEl.clientHeight });
    }
  }).observe(chartEl);

  // Instant theme sync without reload
  onThemeChange((_resolved, nextPal) => {
    if (!chart || !candleSeries) return;
    chart.applyOptions({
      layout: nextPal.layout,
      grid: nextPal.grid,
      timeScale: nextPal.timeScale,
      rightPriceScale: nextPal.rightPriceScale,
    });
    candleSeries.applyOptions(nextPal.candles);
    renderMarkers();
    if (lastSelectedSnapshot || lastExtraLines.length) {
      renderSnapshotZones(lastSelectedSnapshot, lastExtraLines);
    }
  });

  // Env segmented filter
  document.querySelectorAll("#chart-env-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#chart-env-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentEnv = btn.dataset.env;
      currentRunId = "";
      refreshChartView();
    });
  });

  // Timeframe segmented pills
  document.querySelectorAll("#chart-tf-seg button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#chart-tf-seg button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentTf = btn.dataset.tf;
      loadRunDetail(currentRunId, document.getElementById("symbol-select")?.value || null);
    });
  });

  document.getElementById("run-select")?.addEventListener("change", (e) => {
    currentRunId = e.target.value;
    loadRunDetail(currentRunId);
  });

  document.getElementById("run-sort-select")?.addEventListener("change", (e) => {
    currentRunSort = e.target.value || "created_at";
    renderRunSelector(currentRunId);
  });

  document.getElementById("symbol-select")?.addEventListener("change", (e) => {
    loadRunDetail(currentRunId, e.target.value);
  });

  document.getElementById("toggle-zones")?.addEventListener("change", () => {
    renderSnapshotZones(lastSelectedSnapshot, lastExtraLines);
  });

  document.getElementById("toggle-plan-lines")?.addEventListener("change", () => {
    renderSnapshotZones(lastSelectedSnapshot, lastExtraLines);
  });

  document.getElementById("toggle-rejects")?.addEventListener("change", renderMarkers);
  document.getElementById("refresh-btn")?.addEventListener("click", () => refreshChartView());

  // Fullscreen toggle
  const fsBtn = document.getElementById("btn-chart-fullscreen");
  const topSplit = document.getElementById("chart-top-split");
  if (fsBtn && topSplit) {
    fsBtn.addEventListener("click", () => {
      const isFs = topSplit.classList.toggle("fullscreen");
      fsBtn.textContent = isFs ? "✕ 退出全屏" : "⛶ 全屏";
    });
  }

  // Audit tabs & quick search
  document.querySelectorAll("#chart-audit-tabs button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#chart-audit-tabs button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentTab = btn.dataset.tab;
      renderTable();
    });
  });

  document.getElementById("audit-search-input")?.addEventListener("input", (e) => {
    searchQuery = e.target.value;
    renderTable();
  });

  setupResizers();
  setActiveCli(".\\.venv\\Scripts\\python.exe scripts/run_dashboard.py");
  refreshChartView();
}
