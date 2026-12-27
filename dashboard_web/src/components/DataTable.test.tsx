import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { DataTable, type Column } from "./DataTable";

interface Row {
  id: string;
  symbol: string;
  pnl: number;
}

const cols: Column<Row>[] = [
  { key: "symbol", header: "品种", render: (r) => r.symbol, cardTitle: true, sortValue: (r) => r.symbol },
  { key: "pnl", header: "盈亏", render: (r) => `${r.pnl}U`, cardBadge: true, sortValue: (r) => r.pnl },
];

describe("DataTable", () => {
  it("renders empty state when rows is empty", () => {
    render(<DataTable rows={[]} columns={cols} rowKey={(r) => r.id} empty="无记录" />);
    expect(screen.getByText("无记录")).toBeInTheDocument();
  });

  it("renders both table and mobile cards, sorts by column, and fires onRowClick", () => {
    const onRowClick = vi.fn();
    const rows: Row[] = [
      { id: "1", symbol: "ETHUSDT", pnl: 50 },
      { id: "2", symbol: "BTCUSDT", pnl: 200 },
    ];
    const { container } = render(
      <DataTable rows={rows} columns={cols} rowKey={(r) => r.id} onRowClick={onRowClick} selectedKey="2" />,
    );

    expect(container.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(container.querySelectorAll(".dt-card")).toHaveLength(2);

    // 点击盈亏表头排序（首次降序）
    fireEvent.click(screen.getByText("盈亏"));
    const firstRowText = container.querySelector("tbody tr")?.textContent;
    expect(firstRowText).toContain("BTCUSDT");

    // 再次点击升序
    fireEvent.click(screen.getByText("盈亏"));
    const firstRowAsc = container.querySelector("tbody tr")?.textContent;
    expect(firstRowAsc).toContain("ETHUSDT");

    // 点击行回调
    fireEvent.click(container.querySelector("tbody tr")!);
    expect(onRowClick).toHaveBeenCalledTimes(1);
  });
});
