import { NavLink } from "react-router-dom";
import { PRODUCT_VIEWS, VIEW_META, useUiStore } from "@/lib/stores";
import { Modal } from "./Modal";
import { StatusPills, ThemeSwitch, useActiveProduct, useActiveView } from "./Topbar";
import { copyCliToClipboard } from "@/lib/stores";
import { logout } from "./Auth";

/** 桌面/平板左侧导航(平板由 CSS 收窄为图标栏)。 */
export function Sidebar() {
  const product = useActiveProduct();
  const collapsed = useUiStore((s) => s.sidebarCollapsed);
  return (
    <nav className={`sidebar ${collapsed ? "collapsed" : ""}`} id="app-sidebar">
      {PRODUCT_VIEWS[product].map((v) => (
        <NavLink
          key={v}
          to={VIEW_META[v].path}
          title={VIEW_META[v].label}
          className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}
        >
          <span className="nav-icon">{VIEW_META[v].icon}</span>
          <span className="nav-label">{VIEW_META[v].label}</span>
        </NavLink>
      ))}
      <div className="sidebar-spacer" />
      <div className="sidebar-footer">
        <div className="sidebar-footer-text mono" id="sidebar-footer-label">
          {product === "ec" ? "EC_V1 · Event SQLite" : "PA · SQLite WAL"}
        </div>
      </div>
    </nav>
  );
}

/** 手机端底部 Tab：当前产品线 4 个视图 + 「更多」(状态/主题/CLI/退出)。 */
export function BottomTabs() {
  const product = useActiveProduct();
  const active = useActiveView();
  const setStatusSheetOpen = useUiStore((s) => s.setStatusSheetOpen);
  return (
    <nav className="bottom-tabs" aria-label="主导航">
      {PRODUCT_VIEWS[product].map((v) => (
        <NavLink key={v} to={VIEW_META[v].path} className={`tab ${active === v ? "active" : ""}`}>
          <span className="ti">{VIEW_META[v].icon}</span>
          <span>{VIEW_META[v].short}</span>
        </NavLink>
      ))}
      <button className="tab" onClick={() => setStatusSheetOpen(true)}>
        <span className="ti">⋯</span>
        <span>更多</span>
      </button>
    </nav>
  );
}

/** 手机端「状态与设置」底部 Sheet：四枚胶囊 + 主题 + 复制 CLI + 退出登录。 */
export function StatusSheet() {
  const open = useUiStore((s) => s.statusSheetOpen);
  const setOpen = useUiStore((s) => s.setStatusSheetOpen);
  return (
    <Modal open={open} onClose={() => setOpen(false)} title="状态与设置">
      <div className="sheet-list">
        <StatusPills onNavigate={() => setOpen(false)} />
      </div>
      <div className="sheet-section-title">主题</div>
      <ThemeSwitch />
      <div className="sheet-section-title">工具</div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button className="btn" onClick={() => void copyCliToClipboard()}>⌘ 复制 CLI</button>
        <button className="btn" onClick={() => void logout()}>退出登录</button>
      </div>
    </Modal>
  );
}
