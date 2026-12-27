import { ReactNode } from "react";

export interface SegOption<V extends string> {
  value: V;
  label: ReactNode;
  title?: string;
}

/** 分段选择器(对应旧版 .segmented)。 */
export function Segmented<V extends string>({
  value, options, onChange, className, id, ariaLabel,
}: {
  value: V;
  options: SegOption<V>[];
  onChange: (v: V) => void;
  className?: string;
  id?: string;
  ariaLabel?: string;
}) {
  return (
    <div className={`segmented ${className ?? ""}`} id={id} aria-label={ariaLabel}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          title={o.title}
          className={o.value === value ? "active" : ""}
          onClick={() => onChange(o.value)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
