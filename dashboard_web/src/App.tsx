import { Suspense, lazy, useEffect, useState, ComponentType } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { ViewActiveContext } from "@/components/viewActive";
import { BottomTabs, Sidebar, StatusSheet } from "@/components/Nav";
import { Topbar, useActiveView } from "@/components/Topbar";
import { JobsDrawer } from "@/components/JobsDrawer";
import { NetworkModal } from "@/components/Network";
import { Toasts } from "@/components/Toasts";
import { ViewKey, VIEW_META, useUiStore } from "@/lib/stores";
import { useThemeSync } from "@/lib/theme";

interface ViewDef {
  Component: ComponentType;
  panelClass?: string;
}

// 视图按需分包；每个视图一个文件，default 导出组件
const VIEWS: Record<ViewKey, ViewDef> = {
  chart: { Component: lazy(() => import("@/views/ChartView")), panelClass: "view-chart-panel" },
  backtest: { Component: lazy(() => import("@/views/BacktestView")) },
  evolution: { Component: lazy(() => import("@/views/EvolutionView")) },
  ops: { Component: lazy(() => import("@/views/OpsView")) },
  "ec-review": { Component: lazy(() => import("@/views/EventReviewView")), panelClass: "view-chart-panel" },
  "ec-backtest": { Component: lazy(() => import("@/views/EventBacktestView")) },
  "ec-evolution": { Component: lazy(() => import("@/views/EventEvolutionView")) },
  "ec-ops": { Component: lazy(() => import("@/views/EventOpsView")) },
};

/**
 * 视图保活：首次访问才挂载，之后切换仅 display 切换，保留表单/图表/选中状态，
 * 与旧版「所有 view-panel 常驻 DOM」行为一致(例如回测进行中切页不丢进度)。
 */
function Workspace() {
  const active = useActiveView();
  const setLastView = useUiStore((s) => s.setLastView);
  const [visited, setVisited] = useState<Set<ViewKey>>(() => new Set([active]));

  useEffect(() => {
    setVisited((prev) => (prev.has(active) ? prev : new Set(prev).add(active)));
    setLastView(active);
  }, [active, setLastView]);

  return (
    <main className="workspace">
      {(Object.keys(VIEWS) as ViewKey[]).map((key) => {
        if (!visited.has(key) && key !== active) return null;
        const { Component, panelClass } = VIEWS[key];
        const isActive = key === active;
        return (
          <section
            key={key}
            id={`view-${key}`}
            className={`view-panel ${panelClass ?? ""} ${isActive ? "active" : ""}`}
          >
            <ViewActiveContext.Provider value={isActive}>
              <Suspense fallback={<div className="empty-state">加载中…</div>}>
                <Component />
              </Suspense>
            </ViewActiveContext.Provider>
          </section>
        );
      })}
    </main>
  );
}

export default function App() {
  useThemeSync();
  return (
    <div className="app-shell">
      <Topbar />
      <div className="main-viewport">
        <Sidebar />
        <Routes>
          <Route path="/" element={<Navigate to={VIEW_META.chart.path} replace />} />
          <Route path="/pa/*" element={<Workspace />} />
          <Route path="/ec/*" element={<Workspace />} />
          <Route path="*" element={<Navigate to={VIEW_META.chart.path} replace />} />
        </Routes>
      </div>
      <BottomTabs />
      <JobsDrawer />
      <NetworkModal />
      <StatusSheet />
      <Toasts />
    </div>
  );
}
