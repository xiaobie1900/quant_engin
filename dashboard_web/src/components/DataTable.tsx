import { ReactNode, useMemo, useState } from "react";

export interface Column<T> {
  key: string;
  header: ReactNode;
  render: (row: T, index: number) => ReactNode;
  /** 提供后表头可点击排序 */
  sortValue?: (row: T) => number | string | null | undefined;
  className?: string;
  /** 手机卡片模式：作为卡片标题行(左侧)；至多一列 */
  cardTitle?: boolean;
  /** 手机卡片模式：作为卡片标题行右侧徽标；至多一列 */
  cardBadge?: boolean;
  /** 手机卡片模式隐藏该列(次要列) */
  hideOnMobile?: boolean;
}

interface Props<T> {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T, index: number) => string;
  onRowClick?: (row: T, index: number) => void;
  selectedKey?: string | null;
  empty?: ReactNode;
  defaultSort?: { key: string; dir: "asc" | "desc" };
  /** 手机端是否切换为卡片(默认 true)；宽表且列语义复杂时可设为 false 退回横向滚动 */
  mobileCards?: boolean;
  maxHeight?: number | string;
}

/**
 * 响应式表格：桌面渲染 <table>(保留排序/选中/点击)，
 * 手机(≤768px)由 CSS 自动切换为卡片列表，两套 DOM 同源数据，无需 JS 媒体查询。
 */
export function DataTable<T>({
  rows, columns, rowKey, onRowClick, selectedKey, empty, defaultSort, mobileCards = true, maxHeight,
}: Props<T>) {
  const [sort, setSort] = useState(defaultSort ?? null);

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const col = columns.find((c) => c.key === sort.key);
    if (!col?.sortValue) return rows;
    const get = col.sortValue;
    const dir = sort.dir === "asc" ? 1 : -1;
    return [...rows].sort((a, b) => {
      const va = get(a), vb = get(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      if (typeof va === "number" && typeof vb === "number") return (va - vb) * dir;
      return String(va).localeCompare(String(vb)) * dir;
    });
  }, [rows, columns, sort]);

  if (rows.length === 0) {
    return <div className="empty-state">{empty ?? "暂无数据"}</div>;
  }

  const titleCol = columns.find((c) => c.cardTitle) ?? columns[0];
  const badgeCol = columns.find((c) => c.cardBadge);
  const bodyCols = columns.filter((c) => c !== titleCol && c !== badgeCol && !c.hideOnMobile);

  return (
    <div className={`dt-wrap ${mobileCards ? "has-cards" : ""}`}>
      <div className="table-wrap dt-table-wrap" style={maxHeight ? { maxHeight } : undefined}>
        <table>
          <thead>
            <tr>
              {columns.map((c) => {
                const sortable = !!c.sortValue;
                const isSorted = sort?.key === c.key;
                return (
                  <th
                    key={c.key}
                    className={`${sortable ? "sortable" : ""} ${isSorted ? "sorted" : ""} ${c.className ?? ""}`}
                    onClick={
                      sortable
                        ? () => setSort(isSorted && sort!.dir === "desc" ? { key: c.key, dir: "asc" } : { key: c.key, dir: "desc" })
                        : undefined
                    }
                  >
                    {c.header}
                    {sortable && <span className="sort-icon">{isSorted ? (sort!.dir === "asc" ? "▲" : "▼") : "⇅"}</span>}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {sorted.map((row, i) => {
              const key = rowKey(row, i);
              return (
                <tr
                  key={key}
                  className={`${onRowClick ? "clickable" : ""} ${selectedKey === key ? "selected-row" : ""}`}
                  onClick={onRowClick ? () => onRowClick(row, i) : undefined}
                >
                  {columns.map((c) => (
                    <td key={c.key} className={c.className}>{c.render(row, i)}</td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {mobileCards && (
        <div className="dt-cards">
          {sorted.map((row, i) => {
            const key = rowKey(row, i);
            return (
              <div
                key={key}
                className={`dt-card ${selectedKey === key ? "selected-row" : ""}`}
                onClick={onRowClick ? () => onRowClick(row, i) : undefined}
              >
                <div className="dt-card-head">
                  <span>{titleCol.render(row, i)}</span>
                  {badgeCol && <span>{badgeCol.render(row, i)}</span>}
                </div>
                <div className="dt-card-grid">
                  {bodyCols.map((c) => (
                    <div key={c.key}>
                      <span className="k">{c.header}</span>
                      <span className="v">{c.render(row, i)}</span>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
