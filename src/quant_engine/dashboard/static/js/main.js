/**
 * Quant Engine Studio — Main Entrypoint & Cross-View Router
 */

import { apiGet, initJobsDrawer, showToast } from "./jobs.js";
import { initTheme } from "./theme.js";
import { initBacktestView, onBacktestViewActivated } from "./view_backtest.js";
import { initChartView, openRunInChart, refreshChartView } from "./view_chart.js";
import { initEvolutionView, onEvolutionViewActivated } from "./view_evolution.js";
import { initOpsView, onOpsViewActivated, refreshLiveStatus } from "./view_ops.js";

let activeView = "chart";

function switchView(viewName) {
  activeView = viewName;
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `view-${viewName}`);
  });

  if (viewName === "chart") {
    refreshChartView();
  } else if (viewName === "backtest") {
    onBacktestViewActivated();
  } else if (viewName === "evolution") {
    onEvolutionViewActivated();
  } else if (viewName === "ops") {
    onOpsViewActivated();
  }
}

async function jumpToChart(runId, symbol = null) {
  switchView("chart");
  await openRunInChart(runId, symbol);
}

async function bootstrap() {
  initTheme();
  initJobsDrawer();

  // Sidebar collapse toggle
  const sidebar = document.getElementById("app-sidebar");
  document.getElementById("sidebar-toggle-btn")?.addEventListener("click", () => {
    sidebar?.classList.toggle("collapsed");
  });

  // Nav routing
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // Topbar live pill clicks to Ops view
  document.getElementById("topbar-live-pill")?.addEventListener("click", () => switchView("ops"));

  // Initialize Chart view immediately
  initChartView();

  // Fetch workbench metadata and initialize Lab / Evolution / Ops views
  try {
    const meta = await apiGet("/api/workbench/meta");
    initBacktestView(meta, { onJumpToChart: jumpToChart });
    initEvolutionView(meta, { onJumpToChart: jumpToChart });
    initOpsView(meta, { onJumpToChart: jumpToChart });
  } catch (err) {
    showToast(`加载工作台元数据失败: ${err.message}`, "error");
  }

  // Periodic lightweight live status heartbeat (10s)
  setInterval(() => {
    refreshLiveStatus();
  }, 10000);
}

bootstrap();
