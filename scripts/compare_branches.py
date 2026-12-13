"""Unified metrics calculator & cross-branch comparison report generator (master vs feat/pa-v2-brooks-single-tf).

Reads SQLite `runs` and `trades` tables from master.db and branch.db using a single
unified metric calculator (including deterministic Bootstrap 95% CI for Exp(R)) and
writes Markdown reports.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class TradeRow:
    run_id: str
    position_id: str
    symbol: str
    side: str
    open_scenario: str
    open_ts: int
    close_ts: int
    close_reason: str
    gross_pnl: Decimal
    total_fee: Decimal
    net_pnl: Decimal
    realized_r: Decimal
    mfe_r: Decimal
    mae_r: Decimal
    strategy_id: str
    timeframe_pair: str
    fee_r_cost: Decimal
    entry_rationale_json: str


@dataclass(frozen=True, slots=True)
class MetricsSummary:
    trades: int
    win_rate: float
    expectancy_r: float
    ci_low_r: float
    ci_high_r: float
    profit_factor: float
    max_dd_r: float
    mfe_capture: float
    avg_fee_r: float
    net_pnl: float


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def bootstrap_mean_ci(
    values: list[float],
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> tuple[float, float]:
    """Deterministic percentile Bootstrap confidence interval for sample mean."""
    n = len(values)
    if n == 0:
        return (0.0, 0.0)
    if n == 1:
        return (values[0], values[0])
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        sample_sum = 0.0
        for _ in range(n):
            sample_sum += values[rng.randrange(n)]
        means.append(sample_sum / n)
    means.sort()
    lo_idx = int((alpha / 2.0) * n_boot)
    hi_idx = min(n_boot - 1, int((1.0 - alpha / 2.0) * n_boot))
    return (means[lo_idx], means[hi_idx])


def compute_metrics(trades: list[TradeRow], seed: int = 42) -> MetricsSummary:
    """Compute unified performance metrics from a sequence of closed TradeRows."""
    n = len(trades)
    if n == 0:
        return MetricsSummary(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    r_vals = [float(t.realized_r) for t in trades]
    wins = sum(1 for t in trades if t.net_pnl > ZERO)
    exp_r = sum(r_vals) / n
    ci_lo, ci_hi = bootstrap_mean_ci(r_vals, seed=seed)

    gross_win = sum(float(t.net_pnl) for t in trades if t.net_pnl > ZERO)
    gross_loss = abs(sum(float(t.net_pnl) for t in trades if t.net_pnl < ZERO))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)

    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in r_vals:
        cum += r
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd

    valid_mfe = [float(t.realized_r) / float(t.mfe_r) for t in trades if t.mfe_r > Decimal("0.2")]
    mfe_cap = (sum(valid_mfe) / len(valid_mfe)) if valid_mfe else 0.0
    avg_fee_r = sum(float(t.fee_r_cost) for t in trades) / n
    net_pnl = sum(float(t.net_pnl) for t in trades)

    return MetricsSummary(
        trades=n,
        win_rate=wins / n,
        expectancy_r=exp_r,
        ci_low_r=ci_lo,
        ci_high_r=ci_hi,
        profit_factor=pf,
        max_dd_r=max_dd,
        mfe_capture=mfe_cap,
        avg_fee_r=avg_fee_r,
        net_pnl=net_pnl,
    )


def load_runs_and_trades(db_path: Path) -> tuple[list[dict[str, Any]], dict[str, list[TradeRow]]]:
    """Load run metadata and grouped closed trades from a SQLiteStore database."""
    if not db_path.exists():
        return [], {}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        run_rows = [dict(r) for r in conn.execute("SELECT * FROM runs ORDER BY started_at ASC, run_id ASC").fetchall()]
        trades_by_run: dict[str, list[TradeRow]] = {}
        for r in conn.execute("SELECT * FROM trades ORDER BY open_ts ASC, position_id ASC").fetchall():
            row = TradeRow(
                run_id=r["run_id"],
                position_id=r["position_id"],
                symbol=r["symbol"],
                side=r["side"],
                open_scenario=r["open_scenario"],
                open_ts=int(r["open_ts"]),
                close_ts=int(r["close_ts"]),
                close_reason=r["close_reason"],
                gross_pnl=Decimal(str(r["gross_pnl"])),
                total_fee=Decimal(str(r["total_fee"])),
                net_pnl=Decimal(str(r["net_pnl"])),
                realized_r=Decimal(str(r["realized_r"])),
                mfe_r=Decimal(str(r["mfe_r"])),
                mae_r=Decimal(str(r["mae_r"])),
                strategy_id=str(r["strategy_id"]),
                timeframe_pair=str(r["timeframe_pair"]),
                fee_r_cost=Decimal(str(r["fee_r_cost"])),
                entry_rationale_json=str(r["entry_rationale_json"]),
            )
            trades_by_run.setdefault(row.run_id, []).append(row)
        return run_rows, trades_by_run
    finally:
        conn.close()


def _extract_split_tag(run_id: str, run_name: str) -> str:
    if "_oos_" in run_id or "OOS" in run_name:
        return "OOS"
    if "_is_" in run_id or "IS" in run_name:
        return "IS"
    return "FULL"


def _group_latest_runs(
    runs: list[dict[str, Any]],
    trades_by_run: dict[str, list[TradeRow]],
) -> dict[tuple[str, str, str, str], tuple[dict[str, Any], list[TradeRow]]]:
    """Keep the latest run per (strategy_id, timeframe_pair, symbol, split)."""
    grouped: dict[tuple[str, str, str, str], tuple[dict[str, Any], list[TradeRow]]] = {}
    for run in runs:
        params = json.loads(run.get("params_json") or "{}")
        summary = json.loads(run.get("summary_json") or "{}")
        strat = params.get("strategy_id") or summary.get("strategy_id") or "unknown"
        tf = params.get("timeframe_label") or params.get("timeframe_pair") or summary.get("timeframe_pair") or "?"
        sym = run.get("symbol") or ""
        split = _extract_split_tag(run["run_id"], run.get("name") or "")
        grouped[(strat, tf, sym, split)] = (run, trades_by_run.get(run["run_id"], []))
    return grouped


def format_db_summary_markdown(
    title: str,
    db_path: Path,
    snapshot_dir: Path | None = None,
) -> str:
    runs, trades_by_run = load_runs_and_trades(db_path)
    grouped = _group_latest_runs(runs, trades_by_run)

    lines: list[str] = [f"# {title}", ""]
    if snapshot_dir is not None and snapshot_dir.exists():
        lines.append("## 冻结数据快照（SHA256）")
        lines.append("")
        lines.append("| 文件 | 大小 (Bytes) | SHA256 |")
        lines.append("| :--- | ---: | :--- |")
        for p in sorted(snapshot_dir.glob("*.parquet")):
            lines.append(f"| `{p.name}` | {p.stat().st_size:,} | `{sha256_file(p)}` |")
        lines.append("")

    lines.append("## 70/30 IS/OOS 基准汇总（按策略 × 周期 × 标的）")
    lines.append("")
    lines.append(
        "| 策略 | 周期 | 标的 | IS 笔数 | IS Exp(R) | OOS 笔数 | OOS 胜率 | OOS Exp(R) | OOS 95% CI | OOS PF | OOS MaxDD(R) | MFE 捕获 | 费率/R | OOS NetPnL |"
    )
    lines.append(
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: |"
    )

    keys = sorted({(s, tf, sym) for (s, tf, sym, _) in grouped.keys()})
    for strat, tf, sym in keys:
        is_trades = grouped.get((strat, tf, sym, "IS"), ({}, []))[1]
        oos_trades = grouped.get((strat, tf, sym, "OOS"), ({}, []))[1]
        is_m = compute_metrics(is_trades)
        oos_m = compute_metrics(oos_trades)
        lines.append(
            f"| `{strat}` | `{tf}` | `{sym}` | {is_m.trades} | {is_m.expectancy_r:+.3f} | "
            f"{oos_m.trades} | {oos_m.win_rate * 100:.1f}% | {oos_m.expectancy_r:+.3f} | "
            f"[{oos_m.ci_low_r:+.3f}, {oos_m.ci_high_r:+.3f}] | {oos_m.profit_factor:.2f} | "
            f"{oos_m.max_dd_r:.2f} | {oos_m.mfe_capture * 100:.1f}% | {oos_m.avg_fee_r * 100:.1f}% | "
            f"{oos_m.net_pnl:+.2f} |"
        )

    lines.append("")
    lines.append("## 合并标的（BTC+ETH）OOS 汇总")
    lines.append("")
    lines.append(
        "| 策略 | 周期 | OOS 总笔数 | 胜率 | Exp(R) | 95% Bootstrap CI | PF | MaxDD(R) | MFE 捕获 | 费率/R | NetPnL |"
    )
    lines.append(
        "| :--- | :--- | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: |"
    )
    strat_tf_keys = sorted({(s, tf) for (s, tf, _, _) in grouped.keys()})
    for strat, tf in strat_tf_keys:
        combined: list[TradeRow] = []
        for (s, t, sym, split), (_, trows) in grouped.items():
            if s == strat and t == tf and split == "OOS":
                combined.extend(trows)
        combined.sort(key=lambda x: x.open_ts)
        m = compute_metrics(combined)
        lines.append(
            f"| `{strat}` | `{tf}` | {m.trades} | {m.win_rate * 100:.1f}% | {m.expectancy_r:+.3f} | "
            f"[{m.ci_low_r:+.3f}, {m.ci_high_r:+.3f}] | {m.profit_factor:.2f} | "
            f"{m.max_dd_r:.2f} | {m.mfe_capture * 100:.1f}% | {m.avg_fee_r * 100:.1f}% | {m.net_pnl:+.2f} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare master vs branch backtest SQLite databases.")
    parser.add_argument("--master-db", default="data/compare/master.db", help="Path to master baseline DB")
    parser.add_argument("--branch-db", default=None, help="Path to feature branch DB (optional for M0 baseline)")
    parser.add_argument("--snapshot-dir", default="data/compare/parquet_snapshot", help="Frozen parquet snapshot dir")
    parser.add_argument("--output", default=None, help="Output markdown file path")
    parser.add_argument("--title", default="PA_V2.1 基线与对比报告", help="Report title")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    master_db = Path(args.master_db)
    snap_dir = Path(args.snapshot_dir) if args.snapshot_dir else None

    if args.branch_db is None:
        md = format_db_summary_markdown(args.title, master_db, snap_dir)
    else:
        branch_db = Path(args.branch_db)
        md_master = format_db_summary_markdown("Master 基线（A / B 组）", master_db, snap_dir)
        md_branch = format_db_summary_markdown("新分支结果（C / D 组及回归对照）", branch_db, None)
        md = f"# {args.title}\n\n{md_master}\n---\n\n{md_branch}"

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
        print(f"Report written to {out_path}")
    else:
        print(md)


if __name__ == "__main__":
    main()
