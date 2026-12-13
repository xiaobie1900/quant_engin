"""Unified metrics calculator & cross-branch comparison report generator (master vs feat/pa-v2-brooks-single-tf).

Reads SQLite `runs` and `trades` tables from master.db and branch.db using a single
unified metric calculator (including deterministic Bootstrap 95% CI for Exp(R)),
optional 4-fold WFO metadata, Setup/CloseReason/Cycle attribution, and formal
pass/fail judgment per docs/phase2/pa_v2_1_brooks_rebuild.md Section 4.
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


def _extract_group_tag(run_id: str, strategy_id: str) -> str:
    if "_d_evo_" in run_id:
        return "D_EVOLVED"
    if "_ctrl_" in run_id:
        return "CTRL_PARITY"
    if strategy_id == "pa_v2.1":
        return "C_DEFAULT"
    return "MASTER"


def _group_runs(
    runs: list[dict[str, Any]],
    trades_by_run: dict[str, list[TradeRow]],
) -> dict[tuple[str, str, str, str, str], tuple[dict[str, Any], list[TradeRow]]]:
    """Keep the latest run per (group, strategy_id, timeframe_label, symbol, split)."""
    grouped: dict[tuple[str, str, str, str, str], tuple[dict[str, Any], list[TradeRow]]] = {}
    for run in runs:
        params = json.loads(run.get("params_json") or "{}")
        summary = json.loads(run.get("summary_json") or "{}")
        strat = params.get("strategy_id") or summary.get("strategy_id") or "unknown"
        tf = params.get("timeframe_label") or params.get("timeframe_pair") or summary.get("timeframe_pair") or "?"
        sym = run.get("symbol") or ""
        split = _extract_split_tag(run["run_id"], run.get("name") or "")
        grp = _extract_group_tag(run["run_id"], strat)
        grouped[(grp, strat, tf, sym, split)] = (run, trades_by_run.get(run["run_id"], []))
    return grouped


def _extract_cycle(t: TradeRow) -> str:
    try:
        rat = json.loads(t.entry_rationale_json or "{}")
        ev = (rat.get("signal") or {}).get("evidence") or {}
        return str(ev.get("cycle") or "UNKNOWN")
    except Exception:
        return "UNKNOWN"


def _format_attribution_table(title: str, trades: list[TradeRow], key_fn) -> list[str]:
    grouped: dict[str, list[TradeRow]] = {}
    for t in trades:
        grouped.setdefault(key_fn(t), []).append(t)
    lines = [f"### {title}", ""]
    if not grouped:
        lines.append("（无已平仓交易）")
        lines.append("")
        return lines
    lines.append("| 分组 | 笔数 | 胜率 | Exp(R) | PF | MaxDD(R) | 费率/R | NetPnL |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for k in sorted(grouped.keys()):
        m = compute_metrics(grouped[k])
        lines.append(
            f"| `{k}` | {m.trades} | {m.win_rate * 100:.1f}% | {m.expectancy_r:+.3f} | "
            f"{m.profit_factor:.2f} | {m.max_dd_r:.2f} | {m.avg_fee_r * 100:.1f}% | {m.net_pnl:+.2f} |"
        )
    lines.append("")
    return lines


def format_db_summary_markdown(
    title: str,
    db_path: Path,
    snapshot_dir: Path | None = None,
) -> str:
    runs, trades_by_run = load_runs_and_trades(db_path)
    grouped = _group_runs(runs, trades_by_run)

    lines: list[str] = [f"# {title}", ""]
    if snapshot_dir is not None and snapshot_dir.exists():
        lines.append("## 冻结数据快照（SHA256）")
        lines.append("")
        lines.append("| 文件 | 大小 (Bytes) | SHA256 |")
        lines.append("| :--- | ---: | :--- |")
        for p in sorted(snapshot_dir.glob("*.parquet")):
            lines.append(f"| `{p.name}` | {p.stat().st_size:,} | `{sha256_file(p)}` |")
        lines.append("")

    lines.append("## 70/30 IS/OOS 汇总（按组别 × 策略 × 周期 × 标的）")
    lines.append("")
    lines.append(
        "| 组别 | 策略 | 周期 | 标的 | IS 笔数 | IS Exp(R) | OOS 笔数 | OOS 胜率 | OOS Exp(R) | OOS 95% CI | OOS PF | OOS MaxDD(R) | MFE 捕获 | 费率/R | OOS NetPnL |"
    )
    lines.append(
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: |"
    )

    keys = sorted({(g, s, tf, sym) for (g, s, tf, sym, _) in grouped.keys()})
    for grp, strat, tf, sym in keys:
        is_trades = grouped.get((grp, strat, tf, sym, "IS"), ({}, []))[1]
        oos_trades = grouped.get((grp, strat, tf, sym, "OOS"), ({}, []))[1]
        is_m = compute_metrics(is_trades)
        oos_m = compute_metrics(oos_trades)
        lines.append(
            f"| `{grp}` | `{strat}` | `{tf}` | `{sym}` | {is_m.trades} | {is_m.expectancy_r:+.3f} | "
            f"{oos_m.trades} | {oos_m.win_rate * 100:.1f}% | {oos_m.expectancy_r:+.3f} | "
            f"[{oos_m.ci_low_r:+.3f}, {oos_m.ci_high_r:+.3f}] | {oos_m.profit_factor:.2f} | "
            f"{oos_m.max_dd_r:.2f} | {oos_m.mfe_capture * 100:.1f}% | {oos_m.avg_fee_r * 100:.1f}% | "
            f"{oos_m.net_pnl:+.2f} |"
        )

    lines.append("")
    lines.append("## 合并标的（BTC+ETH）OOS 汇总")
    lines.append("")
    lines.append(
        "| 组别 | 策略 | 周期 | OOS 总笔数 | 胜率 | Exp(R) | 95% Bootstrap CI | PF | MaxDD(R) | MFE 捕获 | 费率/R | NetPnL |"
    )
    lines.append(
        "| :--- | :--- | :--- | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: |"
    )
    combo_keys = sorted({(g, s, tf) for (g, s, tf, _, _) in grouped.keys()})
    for grp, strat, tf in combo_keys:
        combined: list[TradeRow] = []
        for (g, s, t, sym, split), (_, trows) in grouped.items():
            if g == grp and s == strat and t == tf and split == "OOS":
                combined.extend(trows)
        combined.sort(key=lambda x: x.open_ts)
        m = compute_metrics(combined)
        lines.append(
            f"| `{grp}` | `{strat}` | `{tf}` | {m.trades} | {m.win_rate * 100:.1f}% | {m.expectancy_r:+.3f} | "
            f"[{m.ci_low_r:+.3f}, {m.ci_high_r:+.3f}] | {m.profit_factor:.2f} | "
            f"{m.max_dd_r:.2f} | {m.mfe_capture * 100:.1f}% | {m.avg_fee_r * 100:.1f}% | {m.net_pnl:+.2f} |"
        )
    lines.append("")
    return "\n".join(lines)


GLOSSARY_SECTION = """## 专业术语速查表（报告阅读说明）

| 专业缩写 / 术语 | 中文全称与通俗解释 |
| :--- | :--- |
| **IS / OOS** | **In-Sample（样本内）/ Out-of-Sample（样本外）**：将历史数据按时间切为前 70%（用来调参研发的 IS）和后 30%（严禁偷看的考试盲测区 OOS），检验策略是否真有效而非死记硬背历史。 |
| **Exp(R)** | **Expectancy in R（单笔期望收益，以风险单位 R 计）**：每冒 1 份止损风险（1R），平均扣除手续费与滑点后能净赚多少份 R。`> 0` 为正期望（长期盈利），`< 0` 为负期望。 |
| **Bootstrap 95% CI** | **自助法 95% 置信区间**：把所有已平仓交易的盈亏 R 随机有放回重抽样 2000 次，算出期望收益有 95% 把握落入的区间 `[下限, 上限]`；下限越高，说明盈利越不是靠运气。 |
| **PF** | **Profit Factor（盈亏因子）**：总盈利金额 ÷ 总亏损金额。`> 1.0` 表示整体盈利，`> 1.3` 通常代表较好的盈亏质量。 |
| **MaxDD(R)** | **Maximum Drawdown in R（最大回撤，以 R 计）**：资金曲线从阶段最高点到后续最低点的最大连续回落幅度（单位为 R）。越小越稳健。 |
| **MFE 捕获** | **Maximum Favorable Excursion Capture（最大浮盈捕获率）**：最终落袋的 `realized_r` 占持仓期间曾达到的最大浮盈 `mfe_r` 的比例。越接近 100% 说明利润回吐越少。 |
| **费率/R** | **单笔双边手续费与滑点占 1R 止损风险的比例**：反映交易摩擦对盈利空间的吞噬程度，一般越低越好（通常希望 `< 10%`）。 |
| **WFO** | **Walk-Forward Optimization（滚动前进验证）**：把全年数据按时间顺序切成 4 个不重叠的滚动盲测折（Fold 0~3），检查策略在不同季度的行情里是否持续为正，防止只适应某一段行情。 |
| **CTRL_PARITY** | **同进程回归对照（Control Parity）**：在新分支用相同代码重新跑一遍旧版 `pa_v2 (15m+1h)`，核对是否与 `master` 逐笔完全一致，证明底层改造没有破坏旧策略。 |
| **Always-In (AIL / AIS)** | **Al Brooks「永远在场」方向**：如果此刻必须持仓，应该做多（`AIL`，Always-In Long）还是做空（`AIS`，Always-In Short），无明确方向则为中性（`NEUTRAL`）。 |
| **BrooksCycle（5 态周期）** | Al Brooks 市场周期状态：`BREAKOUT`（突破尖峰）→ `TIGHT_CHANNEL`（窄通道强趋势）→ `BROAD_CHANNEL`（宽通道震荡趋势）→ `TRADING_RANGE`（交易区间）↔ `BARBWIRE`（铁丝网，十字星密集禁入区）。 |
| **Setup（交易结构）** | 9 类单周期入场形态：`MTR`（主要趋势反转二次入场）、`H2_L2_EMA`（均线二次回调）、`H1_L1_TIGHT`（窄通道首次浅回调）、`BREAKOUT_PULLBACK`（突破回踩）、`FIRST_EMA_GAP`（连续 20 根缺口 K 后首次回踩均线）、`FAILED_BREAKOUT`（区间假突破）、`TR_FADE`（区间边缘高抛低吸）、`WEDGE_REVERSAL`（楔形三推反转）、`DOUBLE_TOP_BOTTOM`（双顶/双底）。 |
| **CloseReason（平仓原因）** | `INITIAL_SL`（初始止损）、`TRAILING_SL`（保本/波段追踪止损）、`LIMIT_TP`（限价止盈）、`PREMISE_INVALID`（入场前提失效主动离场）、`TIME_STOP`（持仓超时无进展时间止损）。 |
| **CLV / ATR** | **CLV**（Close Location Value，收盘位置 0~1，越接近 1 说明多头收盘越强）；**ATR**（Average True Range，平均真实波幅，用来衡量近期每根 K 线的正常波动大小）。 |
"""


def build_full_compare_report(
    title: str,
    master_db: Path,
    branch_db: Path,
    snapshot_dir: Path | None = None,
    meta_path: Path | None = None,
) -> str:
    m_runs, m_trades = load_runs_and_trades(master_db)
    b_runs, b_trades = load_runs_and_trades(branch_db)
    m_grp = _group_runs(m_runs, m_trades)
    b_grp = _group_runs(b_runs, b_trades)
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if (meta_path and meta_path.exists()) else {}

    # 1. Determine master best group (combined BTC+ETH OOS Exp(R) with >= 30 trades)
    master_best_name = ""
    master_best_m = MetricsSummary(0, 0.0, -999.0, -999.0, -999.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    for grp, strat, tf in sorted({(g, s, t) for (g, s, t, _, _) in m_grp.keys()}):
        comb: list[TradeRow] = []
        for (g, s, t, _, split), (_, rows) in m_grp.items():
            if g == grp and s == strat and t == tf and split == "OOS":
                comb.extend(rows)
        comb.sort(key=lambda x: x.open_ts)
        cm = compute_metrics(comb)
        if cm.trades >= 30 and cm.expectancy_r > master_best_m.expectancy_r:
            master_best_m = cm
            master_best_name = f"{strat} ({tf})"

    # 2. Determine branch best pa_v2.1 group (combined BTC+ETH OOS Exp(R) with >= 30 trades)
    v21_best_name = ""
    v21_best_key: tuple[str, str, str] | None = None
    v21_best_m = MetricsSummary(0, 0.0, -999.0, -999.0, -999.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    v21_all_oos: list[TradeRow] = []
    for grp, strat, tf in sorted({(g, s, t) for (g, s, t, _, _) in b_grp.keys()}):
        if strat != "pa_v2.1":
            continue
        comb = []
        for (g, s, t, _, split), (_, rows) in b_grp.items():
            if g == grp and s == strat and t == tf and split == "OOS":
                comb.extend(rows)
        comb.sort(key=lambda x: x.open_ts)
        v21_all_oos.extend(comb)
        cm = compute_metrics(comb)
        if cm.trades >= 30 and cm.expectancy_r > v21_best_m.expectancy_r:
            v21_best_m = cm
            v21_best_name = f"{grp} {strat} ({tf})"
            v21_best_key = (grp, strat, tf)

    # Also check Group D combined across symbols (symbols may pick different TFs)
    d_comb: list[TradeRow] = []
    for (g, s, _, _, split), (_, rows) in b_grp.items():
        if g == "D_EVOLVED" and s == "pa_v2.1" and split == "OOS":
            d_comb.extend(rows)
    d_comb.sort(key=lambda x: x.open_ts)
    d_m = compute_metrics(d_comb)
    if d_m.trades >= 30 and d_m.expectancy_r > v21_best_m.expectancy_r:
        v21_best_m = d_m
        v21_best_name = "D_EVOLVED pa_v2.1 (BTC+ETH 演进优胜周期)"
        v21_best_key = ("D_EVOLVED", "pa_v2.1", "EVOLVED")

    # 3. Check 4-fold WFO positive fold ratio
    wfo_data = meta.get("wfo_4fold") or {}
    best_wfo_pos = 0
    best_wfo_total = 4
    wfo_lines: list[str] = []
    if wfo_data:
        wfo_lines.append("## 4 折滚动前进验证（WFO）")
        wfo_lines.append("")
        wfo_lines.append("| 组合 | Fold 0 | Fold 1 | Fold 2 | Fold 3 | 正向折数 |")
        wfo_lines.append("| :--- | ---: | ---: | ---: | ---: | :---: |")
        for k, folds in sorted(wfo_data.items()):
            pos = sum(1 for f in folds if f["trades"] > 0 and f["exp_r"] > 0)
            best_wfo_pos = max(best_wfo_pos, pos)
            cells = [f"{f['exp_r']:+.3f}R ({f['trades']}笔)" for f in folds]
            while len(cells) < 4:
                cells.append("-")
            wfo_lines.append(f"| `{k}` | {cells[0]} | {cells[1]} | {cells[2]} | {cells[3]} | {pos}/{len(folds)} |")
        wfo_lines.append("")

    # 4. Regression parity check (master pa_v2 15m+1h vs branch CTRL_PARITY pa_v2 15m+1h)
    parity_lines = ["## 同进程回归校验（新分支 `pa_v2 15m+1h` vs `master`）", ""]
    for sym in ("BTCUSDT", "ETHUSDT"):
        m_rows = m_grp.get(("MASTER", "pa_v2", "15m+1h", sym, "OOS"), ({}, []))[1]
        b_rows = b_grp.get(("CTRL_PARITY", "pa_v2", "15m+1h", sym, "OOS"), ({}, []))[1]
        m_sig = [(r.position_id, r.open_ts, r.close_ts, r.close_reason, str(r.net_pnl), str(r.realized_r)) for r in m_rows]
        b_sig = [(r.position_id, r.open_ts, r.close_ts, r.close_reason, str(r.net_pnl), str(r.realized_r)) for r in b_rows]
        exact = m_sig == b_sig and len(m_sig) > 0
        parity_lines.append(
            f"- `{sym}` `pa_v2 (15m+1h)` OOS: master={len(m_sig)}笔 vs branch={len(b_sig)}笔 -> **{'逐笔完全一致 (EXACT MATCH)' if exact else '存在差异'}**"
        )
    parity_lines.append("")

    # 5. Formal judgment rule
    ci_beats_master = v21_best_m.trades >= 30 and v21_best_m.ci_low_r > master_best_m.expectancy_r
    wfo_passes = best_wfo_pos >= 3
    overall_pass = ci_beats_master and wfo_passes

    verdict_lines = [
        "## 最终判定结论（严格按规格书第 4 节判定规则）",
        "",
        f"- **Master 最佳组（OOS ≥ 30 笔）**：`{master_best_name}`，OOS `Exp(R)` 点估计 = **`{master_best_m.expectancy_r:+.3f}R`**（95% CI `[{master_best_m.ci_low_r:+.3f}, {master_best_m.ci_high_r:+.3f}]`，PF=`{master_best_m.profit_factor:.2f}`，笔数=`{master_best_m.trades}`）",
        f"- **PA_V2.1 最佳组（OOS ≥ 30 笔）**：`{v21_best_name or '无满足30笔组'}`，OOS `Exp(R)` = **`{v21_best_m.expectancy_r:+.3f}R`**，95% Bootstrap CI 下限 = **`{v21_best_m.ci_low_r:+.3f}R`**（PF=`{v21_best_m.profit_factor:.2f}`，笔数=`{v21_best_m.trades}`）",
        f"- **条件 1（PA_V2.1 置信区间下限 > Master 最佳点估计）**：{'✅ 通过' if ci_beats_master else '❌ 未通过'}（`{v21_best_m.ci_low_r:+.3f}R` vs `{master_best_m.expectancy_r:+.3f}R`）",
        f"- **条件 2（4 折 WFO 正向折数 ≥ 3/4）**：{'✅ 通过' if wfo_passes else '❌ 未通过'}（最高 `{best_wfo_pos}/{best_wfo_total}` 折为正）",
        f"- **综合结论**：**{'✅ 达标（PA_V2.1 统计显著优于 master）' if overall_pass else '❌ 未达标（当前版本尚未在统计显著性上超越 master，以下如实给出归因）'}**",
        "",
    ]

    # 6. Attribution for Final Solidified PA_V2.1 (BTC+ETH scoped config) AND all PA_V2.1 OOS trades
    final_solidified_meta = meta.get("final_solidified") or {}
    final_lines: list[str] = []
    if d_comb:
        final_lines.append("## 优胜最终版配置独立归因（BTCUSDT + ETHUSDT 分币种固化版）")
        final_lines.append("")
        if final_solidified_meta:
            final_lines.append("### 固化默认参数表（按币种作用域隔离）")
            final_lines.append("")
            final_lines.append("| 标的 | 固化周期 | 启用 Setup 列表 | 核心参数摘要 |")
            final_lines.append("| :--- | :---: | :--- | :--- |")
            for sym, info in sorted(final_solidified_meta.items()):
                p = info.get("params") or {}
                enabled_setups = [k.replace("enable_", "").upper() for k, v in p.items() if k.startswith("enable_") and k not in ("enable_weak_ft_tighten", "enable_strong_reversal_exit") and v]
                core_str = ", ".join(
                    f"{k}={p[k]}"
                    for k in ("signal_bar_clv_min", "sl_buffer_atr", "scalp_target_r", "swing_target_r", "partial_close_pct", "be_trigger_r", "trail_buffer_atr", "time_stop_bars", "enable_strong_reversal_exit")
                    if k in p
                )
                final_lines.append(f"| `{sym}` | `{info.get('exec_tf', '?')}` | `{', '.join(enabled_setups) or 'DEFAULT'}` | `{core_str}` |")
            final_lines.append("")
        final_lines.extend(_format_attribution_table("最终固化版 · 按 Setup（交易结构）归因（OOS）", d_comb, lambda t: t.open_scenario))
        final_lines.extend(_format_attribution_table("最终固化版 · 按 CloseReason（平仓原因）归因（OOS）", d_comb, lambda t: t.close_reason))
        final_lines.extend(_format_attribution_table("最终固化版 · 按 BrooksCycle（市场周期状态）归因（OOS）", d_comb, _extract_cycle))

    attr_lines = ["## PA_V2.1 全周期测试矩阵 OOS 汇总归因（含未启用周期）", ""]
    attr_lines.extend(_format_attribution_table("按 Setup（交易结构）归因（所有 PA_V2.1 OOS 合并）", v21_all_oos, lambda t: t.open_scenario))
    attr_lines.extend(_format_attribution_table("按 CloseReason（平仓原因）归因", v21_all_oos, lambda t: t.close_reason))
    attr_lines.extend(_format_attribution_table("按 BrooksCycle（市场周期状态）归因", v21_all_oos, _extract_cycle))

    md_master = format_db_summary_markdown("Master 基线（A / B 组）", master_db, snapshot_dir)
    md_branch = format_db_summary_markdown("新分支结果（C 组默认基准 / D 组最终固化版及回归对照）", branch_db, None)

    parts = [
        f"# {title}",
        "",
        GLOSSARY_SECTION,
        *verdict_lines,
        *parity_lines,
        md_master,
        "---",
        "",
        md_branch,
        *wfo_lines,
        *final_lines,
        *attr_lines,
    ]
    return "\n".join(parts)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare master vs branch backtest SQLite databases.")
    parser.add_argument("--master-db", default="data/compare/master.db", help="Path to master baseline DB")
    parser.add_argument("--branch-db", default=None, help="Path to feature branch DB (optional for M0 baseline)")
    parser.add_argument("--snapshot-dir", default="data/compare/parquet_snapshot", help="Frozen parquet snapshot dir")
    parser.add_argument("--meta-json", default="data/compare/m5_experiment_meta.json", help="Optional M5 WFO/D metadata JSON")
    parser.add_argument("--output", default=None, help="Output markdown file path")
    parser.add_argument("--title", default="PA_V2.1 vs Master 跨分支公平对比报告", help="Report title")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    master_db = Path(args.master_db)
    snap_dir = Path(args.snapshot_dir) if args.snapshot_dir else None
    meta_path = Path(args.meta_json) if args.meta_json else None

    if args.branch_db is None:
        md = format_db_summary_markdown(args.title, master_db, snap_dir)
    else:
        md = build_full_compare_report(args.title, master_db, Path(args.branch_db), snap_dir, meta_path)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
        print(f"Report written to {out_path}")
    else:
        print(md)


if __name__ == "__main__":
    main()
