import { useToastStore } from "@/lib/stores";

export function Toasts() {
  const items = useToastStore((s) => s.items);
  return (
    <div className="toast-container" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} className={`toast ${t.type}`}>
          <span>{t.type === "success" ? "✅" : t.type === "error" ? "❌" : "ℹ️"}</span>
          <span>{t.message}</span>
        </div>
      ))}
    </div>
  );
}
