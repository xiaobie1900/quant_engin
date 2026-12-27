import { create } from "zustand";
import { copyToClipboard } from "./format";

/* ---------------- Toast ---------------- */
export type ToastType = "info" | "success" | "error";
export interface ToastItem {
  id: number;
  message: string;
  type: ToastType;
}
interface ToastState {
  items: ToastItem[];
  push: (message: string, type?: ToastType, durationMs?: number) => void;
  remove: (id: number) => void;
}
let toastSeq = 0;
export const useToastStore = create<ToastState>((set, get) => ({
  items: [],
  push: (message, type = "info", durationMs = 3400) => {
    const id = ++toastSeq;
    set({ items: [...get().items, { id, message, type }] });
    setTimeout(() => get().remove(id), durationMs);
  },
  remove: (id) => set({ items: get().items.filter((t) => t.id !== id) }),
}));

/** 命令式 toast(与旧版 showToast 同签名，便于视图直接调用)。 */
export function showToast(message: string, type: ToastType = "info", durationMs = 3400) {
  useToastStore.getState().push(message, type, durationMs);
}

/* ---------------- 全局 UI / 导航 ---------------- */
export type Product = "pa" | "ec";
export type ViewKey =
  | "chart" | "backtest" | "evolution" | "ops"
  | "ec-review" | "ec-backtest" | "ec-evolution" | "ec-ops";

export const VIEW_META: Record<ViewKey, { product: Product; path: string; label: string; icon: string; short: string }> = {
  chart: { product: "pa", path: "/pa/chart", label: "图表复盘", icon: "📈", short: "复盘" },
  backtest: { product: "pa", path: "/pa/backtest", label: "回测实验台", icon: "🧪", short: "回测" },
  evolution: { product: "pa", path: "/pa/evolution", label: "自动演进", icon: "🧬", short: "演进" },
  ops: { product: "pa", path: "/pa/ops", label: "模拟盘与运维", icon: "⚡", short: "运维" },
  "ec-review": { product: "ec", path: "/ec/review", label: "事件复盘", icon: "📊", short: "复盘" },
  "ec-backtest": { product: "ec", path: "/ec/backtest", label: "双周期回测", icon: "🧪", short: "回测" },
  "ec-evolution": { product: "ec", path: "/ec/evolution", label: "WFO 演进", icon: "🧬", short: "演进" },
  "ec-ops": { product: "ec", path: "/ec/ops", label: "Gate 运维与实盘", icon: "⚡", short: "运维" },
};
export const PRODUCT_VIEWS: Record<Product, ViewKey[]> = {
  pa: ["chart", "backtest", "evolution", "ops"],
  ec: ["ec-review", "ec-backtest", "ec-evolution", "ec-ops"],
};

export function viewFromPath(pathname: string): ViewKey | null {
  for (const [k, m] of Object.entries(VIEW_META)) {
    if (pathname === m.path || pathname.startsWith(m.path + "/")) return k as ViewKey;
  }
  return null;
}

interface UiState {
  sidebarCollapsed: boolean;
  toggleSidebar: () => void;
  /** 手机端「更多」抽屉 / 状态面板 */
  moreOpen: boolean;
  setMoreOpen: (v: boolean) => void;
  statusSheetOpen: boolean;
  setStatusSheetOpen: (v: boolean) => void;
  networkModalOpen: boolean;
  setNetworkModalOpen: (v: boolean) => void;
  /** 各产品线最近激活的视图(切换产品线时恢复) */
  lastView: Record<Product, ViewKey>;
  setLastView: (v: ViewKey) => void;
  /** 当前视图等效 CLI(顶栏「复制 CLI」) */
  cli: string;
  setCli: (cmd: string) => void;
  /** 跨视图跳转请求(复盘记录定位)，由目标视图消费后清空 */
  chartJump: { runId: string; symbol?: string | null } | null;
  requestChartJump: (j: { runId: string; symbol?: string | null } | null) => void;
  reviewJump: { runId: string; envMode: string } | null;
  requestReviewJump: (j: { runId: string; envMode: string } | null) => void;
}

export const useUiStore = create<UiState>((set) => ({
  sidebarCollapsed: false,
  toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
  moreOpen: false,
  setMoreOpen: (moreOpen) => set({ moreOpen }),
  statusSheetOpen: false,
  setStatusSheetOpen: (statusSheetOpen) => set({ statusSheetOpen }),
  networkModalOpen: false,
  setNetworkModalOpen: (networkModalOpen) => set({ networkModalOpen }),
  lastView: { pa: "chart", ec: "ec-review" },
  setLastView: (v) =>
    set((s) => ({ lastView: { ...s.lastView, [VIEW_META[v].product]: v } })),
  cli: ".\\.venv\\Scripts\\python.exe scripts/run_dashboard.py",
  setCli: (cli) => cli && set({ cli }),
  chartJump: null,
  requestChartJump: (chartJump) => set({ chartJump }),
  reviewJump: null,
  requestReviewJump: (reviewJump) => set({ reviewJump }),
}));

export function setActiveCli(cmd?: string | null) {
  if (cmd) useUiStore.getState().setCli(cmd);
}

export async function copyCliToClipboard(text?: string) {
  const cmd = text ?? useUiStore.getState().cli;
  if (!cmd) {
    showToast("暂无可复制的命令", "info");
    return;
  }
  const ok = await copyToClipboard(cmd);
  showToast(ok ? "已复制等效 CLI 命令" : "复制失败，请手动选择文本", ok ? "success" : "error");
}
