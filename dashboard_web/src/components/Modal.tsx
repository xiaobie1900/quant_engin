import { ReactNode, useEffect } from "react";

/** 桌面居中 Modal / 手机底部 Sheet(样式由 mobile.css 响应式切换)。 */
export function Modal({
  open, onClose, title, actions, children,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  return (
    <div className={`modal-backdrop ${open ? "open" : ""}`} onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal-dialog" role="dialog" aria-modal="true">
        <div className="modal-header">
          <div className="card-title">{title}</div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            {actions}
            <button className="btn btn-sm" onClick={onClose}>✕ 关闭</button>
          </div>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}
