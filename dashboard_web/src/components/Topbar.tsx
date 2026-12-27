import { useNavigate } from "react-router-dom";
import { isJobActive, sortedJobs, useJobsStore } from "@/lib/jobs";
import { useLiveStatus } from "@/lib/queries";
import { VIEW_META, copyCliToClipboard, useUiStore } from "@/lib/stores";
import { useThemeStore, ThemeMode } from "@/lib/theme";
import { Segmented } from "./Segmented";
import { openNetworkModal, useNetworkStore } from "./Network";

/** 四枚状态胶囊：后台任务 / PA 模拟盘 / EC 事件盘 / 网络体检(桌面在顶栏，手机在状态 Sheet)。 */
export function StatusPills({ onNavigate }: { onNavigate?: () => void }) {
  const navigate = useNavigate();
  const jobsMap = useJobsStore((s) => s.jobs);
  const setDrawerOpen = useJobsStore((s) => s.setDrawerOpen);
  const drawerOpen = useJobsStore((s) => s.drawerOpen);
  const pa = useLiveStatus("pa").data;
  const ec = useLiveStatus("ec").data;
  const net = useNetworkStore((s) => s.report);

  const jobs = sortedJobs(jobsMap);
  const running = jobs.filter(isJobActive);

  const paOnline = !!pa?.running;
  const ecOnline = !!ec?.running;
  const ecMode = ec?.mode === "mainnet" ? "GATE-MAINNET" : ec?.mode === "testnet" ? "GATE-TESTNET" : "SHADOW";

  let netCls = "status-pill", dot = "pulse-dot", netTxt = "网络体检";
  if (net) {
    if (net.overall_status === "OK") { netCls = "status-pill live-online"; dot = "pulse-dot green"; netTxt = "网络: 正常"; }
    else if (net.overall_status === "WARN") { dot = "pulse-dot amber"; netTxt = "网络: 有警告"; }
    else { netCls = "status-pill net-fail"; dot = "pulse-dot red"; netTxt = "网络: 异常"; }
  }

  return (
    <>
      <button
        className={`status-pill ${running.length ? "running" : ""}`}
        id="topbar-job-pill"
        title="查看后台异步任务与实时日志"
        onClick={() => { setDrawerOpen(!drawerOpen); onNavigate?.(); }}
      >
        <span className={`pulse-dot ${running.length ? "amber" : ""}`} />
        <span>{running.length ? `任务运行中 (${running.length}) · ${running[0].progress ?? 0}%` : `后台任务 (${jobs.length})`}</span>
      </button>
      <button
        className={`status-pill ${paOnline ? "live-online" : ""}`}
        id="topbar-live-pill"
        title="前往永续模拟盘实时引擎控制台"
        onClick={() => { navigate(VIEW_META.ops.path); onNavigate?.(); }}
      >
        <span className={`pulse-dot ${paOnline ? "green" : ""}`} />
        <span>{paOnline ? `模拟盘: 运行中 (${pa?.dry_run ? "DRY-RUN" : "DEMO"})` : "模拟盘: 离线"}</span>
      </button>
      <button
        className={`status-pill ${ecOnline ? "live-online" : ""}`}
        id="topbar-ec-live-pill"
        title="前往事件合约 Shadow/Gate 实时引擎控制台"
        onClick={() => { navigate(VIEW_META["ec-ops"].path); onNavigate?.(); }}
      >
        <span className={`pulse-dot ${ecOnline ? "green" : ""}`} />
        <span>{ecOnline ? `EC事件盘: 运行中 (${ecMode})` : "EC事件盘: 离线"}</span>
      </button>
      <button
        className={netCls}
        id="topbar-net-pill"
        title="检测永续合约 (PA) 与事件合约 (EC) 全链路网络、代理、IP 封禁及鉴权状态"
        onClick={() => { openNetworkModal(true); onNavigate?.(); }}
      >
        <span className={dot} />
        <span>{netTxt}</span>
      </button>
    </>
  );
}

export function ThemeSwitch() {
  const mode = useThemeStore((s) => s.mode);
  const setMode = useThemeStore((s) => s.setMode);
  return (
    <Segmented<ThemeMode>
      ariaLabel="主题切换"
      value={mode}
      onChange={setMode}
      options={[
        { value: "dark", label: "🌙 深色", title: "Obsidian Pro 深色主题" },
        { value: "light", label: "☀️ 浅色", title: "Crisp Studio 浅色主题" },
        { value: "system", label: "🖥️ 系统", title: "跟随操作系统主题" },
      ]}
    />
  );
}

export function Topbar() {
  const navigate = useNavigate();
  const lastView = useUiStore((s) => s.lastView);
  const toggleSidebar = useUiStore((s) => s.toggleSidebar);
  const setStatusSheetOpen = useUiStore((s) => s.setStatusSheetOpen);
  const product = useActiveProduct();
  const jobsMap = useJobsStore((s) => s.jobs);
  const runningCount = Object.values(jobsMap).filter(isJobActive).length;
  const paOn = !!useLiveStatus("pa").data?.running;
  const ecOn = !!useLiveStatus("ec").data?.running;
  const anyLive = paOn || ecOn || runningCount > 0;

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button className="sidebar-toggle" id="sidebar-toggle-btn" title="折叠/展开导航栏" onClick={toggleSidebar}>☰</button>
        <div className="brand">
          <span className="brand-mark">QE</span>
          <span>Quant Engine Studio</span>
          <span className="brand-sub">本地量化工作台</span>
        </div>
        <Segmented<"pa" | "ec">
          id="product-line-seg"
          className=""
          ariaLabel="产品线切换"
          value={product}
          onChange={(p) => navigate(VIEW_META[lastView[p]].path)}
          options={[
            { value: "pa", label: <>📊 <span className="pl-full">永续合约 </span>(PA)</>, title: "永续合约价格行为策略 (PA_V1 / PA_V2 / PA_V2.1)" },
            { value: "ec", label: <>🎯 <span className="pl-full">事件合约 </span>(EC)</>, title: "Gate 加密货币事件合约策略 (ec_v1 5m+15m)" },
          ]}
        />
      </div>
      <div className="topbar-right">
        <div className="topbar-pills" style={{ display: "contents" }}><StatusPills /></div>
        <div className="topbar-actions" style={{ display: "contents" }}>
          <button className="btn btn-sm" id="topbar-copy-cli" title="复制当前视图等效 CLI 命令" onClick={() => void copyCliToClipboard()}>
            ⌘ 复制 CLI
          </button>
          <ThemeSwitch />
        </div>
        <button className="btn btn-sm status-compact" aria-label="状态与设置" onClick={() => setStatusSheetOpen(true)}>
          <span className={`pulse-dot ${anyLive ? "green" : ""}`} /> 状态
        </button>
      </div>
    </header>
  );
}

import { useLocation } from "react-router-dom";
import { viewFromPath } from "@/lib/stores";
export function useActiveView() {
  const { pathname } = useLocation();
  return viewFromPath(pathname) ?? "chart";
}
export function useActiveProduct() {
  return VIEW_META[useActiveView()].product;
}
