/**
 * Quant Engine Studio — Main Entrypoint & Dual Product-Line Router (PA | EC)
 */

import { apiGet, initJobsDrawer, showToast } from "./jobs.js";
import { initTheme } from "./theme.js";
import { initNetworkCheckModal } from "./network_check.js";
import { initBacktestView, onBacktestViewActivated } from "./view_backtest.js";
import { initChartView, openRunInChart, refreshChartView } from "./view_chart.js";
import { initEventBacktestView, onEventBacktestActivated } from "./view_event_backtest.js";
import { initEventEvolutionView, onEventEvolutionActivated } from "./view_event_evolution.js";
import { initEventOpsView, onEventOpsActivated, refreshEventLiveStatus } from "./view_event_ops.js";
import { initEventReviewView, onEventReviewActivated, openEventRunInReview } from "./view_event_review.js";
import { initEvolutionView, onEvolutionViewActivated } from "./view_evolution.js";
import { initOpsView, onOpsViewActivated, refreshLiveStatus } from "./view_ops.js";

let activeProduct = "pa";
let activeViewByProduct = {
  pa: "chart",
  ec: "ec-review",
};

function switchView(viewName) {
  const product = viewName.startsWith("ec-") ? "ec" : "pa";
  if (product !== activeProduct) {
    switchProduct(product, viewName);
    return;
  }
  activeViewByProduct[product] = viewName;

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
  } else if (viewName === "ec-review") {
    onEventReviewActivated();
  } else if (viewName === "ec-backtest") {
    onEventBacktestActivated();
  } else if (viewName === "ec-evolution") {
    onEventEvolutionActivated();
  } else if (viewName === "ec-ops") {
    onEventOpsActivated();
  }
}

function switchProduct(product, targetView = null) {
  activeProduct = product;
  document.querySelectorAll("#product-line-seg button").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.product === product);
  });
  document.querySelectorAll(".nav-item[data-product]").forEach((btn) => {
    btn.style.display = btn.dataset.product === product ? "" : "none";
  });
  const footerLabel = document.getElementById("sidebar-footer-label");
  if (footerLabel) {
    footerLabel.textContent = product === "ec" ? "EC_V1 · Event SQLite" : "PA · SQLite WAL";
  }
  const nextView = targetView || activeViewByProduct[product] || (product === "ec" ? "ec-review" : "chart");
  switchView(nextView);
}

async function jumpToChart(runId, symbol = null) {
  switchProduct("pa", "chart");
  await openRunInChart(runId, symbol);
}

async function jumpToEventReview(runId, envMode = "BACKTEST") {
  switchProduct("ec", "ec-review");
  await openEventRunInReview(runId, envMode);
}

async function bootstrap() {
  initTheme();
  initJobsDrawer();
  initNetworkCheckModal();

  // Sidebar collapse toggle
  const sidebar = document.getElementById("app-sidebar");
  document.getElementById("sidebar-toggle-btn")?.addEventListener("click", () => {
    sidebar?.classList.toggle("collapsed");
  });

  // Product-line switcher (PA | EC)
  document.querySelectorAll("#product-line-seg button").forEach((btn) => {
    btn.addEventListener("click", () => switchProduct(btn.dataset.product));
  });

  // Nav routing
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // Topbar live pills click directly to respective Ops center
  document.getElementById("topbar-live-pill")?.addEventListener("click", () => switchProduct("pa", "ops"));
  document.getElementById("topbar-ec-live-pill")?.addEventListener("click", () => switchProduct("ec", "ec-ops"));

  // Initialize review views immediately
  initChartView();
  initEventReviewView();

  // Fetch both PA and Event workbench metadata in parallel
  try {
    const [paMeta, ecMeta] = await Promise.all([
      apiGet("/api/workbench/meta"),
      apiGet("/api/event/meta"),
    ]);
    initBacktestView(paMeta, { onJumpToChart: jumpToChart });
    initEvolutionView(paMeta, { onJumpToChart: jumpToChart });
    initOpsView(paMeta, { onJumpToChart: jumpToChart });

    initEventBacktestView(ecMeta, { onJumpToReview: jumpToEventReview });
    initEventEvolutionView();
    initEventOpsView(ecMeta, { onJumpToReview: jumpToEventReview });
  } catch (err) {
    showToast(`加载工作台元数据失败: ${err.message}`, "error");
  }

  // Periodic lightweight live status heartbeats for both PA & EC daemons (10s)
  setInterval(() => {
    refreshLiveStatus();
    refreshEventLiveStatus();
  }, 10000);
}

bootstrap();
