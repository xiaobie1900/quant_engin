import { Column, DataTable } from "@/components/DataTable";
import {
  AblationRow,
  EvolutionResult,
  PaWorkbenchMeta,
  REGIME_COLORS,
  fmtFixed,
  isSingleTfStrategy,
} from "./types";

interface Props {
  result: EvolutionResult | null;
  meta: PaWorkbenchMeta | undefined;
  onJumpToChart: (runId: string, symbol: string) => void;
}

/** 渲染演进完成后的分品种结果：市场背景切片分布、Stage 1 消融排行榜、Stage 2 候选与 4 道闸门体检。 */
export function EvolutionResults({ result, meta, onJumpToChart }: Props) {
  if (!result || !result.symbols?.length) {
    return (
      <div id="evo-results-panel" className="report-stack">
        <div className="card">
          <div className="empty-state">
            配置左侧参数并点击 <strong>「启动自动演进流水线」</strong>，后台将执行 Stage 1
            周期/模块消融 → Stage 2 Optuna TPE Rolling WFO → 4 道防过拟合闸门体检。
          </div>
        </div>
      </div>
    );
  }

  return (
    <div id="evo-results-panel" className="report-stack">
      {result.symbols.map((block) => {
        const regEntries = Object.entries(block.regime_distribution ?? {});
        const tfColLabel = isSingleTfStrategy(meta, block.strategy_id) ? "执行周期" : "周期对";
        const ablationRows = block.ablation_results ?? [];
        const candidates = block.top_candidates ?? [];
        const persistedRunIds = block.persisted_run_ids ?? [];

        const ablationCols: Column<AblationRow>[] = [
          {
            key: "rank",
            header: "排名",
            className: "num",
            hideOnMobile: true,
            render: (_r, idx) => `#${idx + 1}`,
          },
          {
            key: "timeframe_pair",
            header: tfColLabel,
            className: "mono",
            cardTitle: true,
            sortValue: (r) => r.timeframe_pair,
            render: (r) => r.timeframe_pair,
          },
          {
            key: "preset_name",
            header: "消融预设",
            className: "mono",
            cardBadge: true,
            sortValue: (r) => r.preset_name,
            render: (r) => r.preset_name,
          },
          {
            key: "trades",
            header: "笔数",
            className: "num",
            sortValue: (r) => r.trades,
            render: (r) => r.trades ?? 0,
          },
          {
            key: "win_rate",
            header: "胜率",
            className: "num",
            sortValue: (r) => r.win_rate,
            render: (r) => `${fmtFixed(r.win_rate, 1)}%`,
          },
          {
            key: "expectancy_r",
            header: "Exp(R)",
            className: "num",
            sortValue: (r) => r.expectancy_r,
            render: (r) => (
              <span className={(r.expectancy_r ?? 0) >= 0 ? "pos" : "neg"}>
                {fmtFixed(r.expectancy_r, 3, true)}R
              </span>
            ),
          },
          {
            key: "max_drawdown_r",
            header: "MaxDD",
            className: "num",
            sortValue: (r) => r.max_drawdown_r,
            render: (r) => `${fmtFixed(r.max_drawdown_r, 2)}R`,
          },
          {
            key: "net_pnl",
            header: "净盈亏",
            className: "num",
            sortValue: (r) => r.net_pnl,
            render: (r) => (
              <span className={(r.net_pnl ?? 0) >= 0 ? "pos" : "neg"}>
                {fmtFixed(r.net_pnl, 2, true)}
              </span>
            ),
          },
        ];

        return (
          <div key={`${block.symbol}-${block.strategy_id}`} className="report-stack">
            {/* 市场背景切片分布 */}
            <div className="card">
              <div className="card-header">
                <div className="card-title">
                  <span>
                    📊 {block.symbol} 市场背景切片分布 ({block.slice_mode})
                  </span>
                  {Boolean(block.curated_bars_count && block.total_cached_bars) && (
                    <span className="badge BACKTEST">
                      切片 {block.curated_bars_count} / {block.total_cached_bars} 根
                    </span>
                  )}
                </div>
              </div>
              <div className="card-body">
                {regEntries.length > 0 ? (
                  <>
                    <div className="dist-bar">
                      {regEntries.map(([k, pct]) => (
                        <div
                          key={k}
                          style={{
                            width: `${pct}%`,
                            background: REGIME_COLORS[k] ?? "#3b82f6",
                          }}
                          title={`${k}: ${pct}%`}
                        />
                      ))}
                    </div>
                    <div className="dist-legend">
                      {regEntries.map(([k, pct]) => (
                        <span key={k} className="mono">
                          <span
                            className="legend-dot"
                            style={{ background: REGIME_COLORS[k] ?? "#3b82f6" }}
                          />
                          {k} {pct}%
                        </span>
                      ))}
                    </div>
                  </>
                ) : (
                  <div className="muted" style={{ fontSize: 12 }}>
                    无市场背景分布数据
                  </div>
                )}
              </div>
            </div>

            {/* Stage 1 消融排行榜 */}
            <div className="card">
              <div className="card-header">
                <div className="card-title">
                  🔬 Stage 1 周期与模块消融排行榜 · {block.symbol}
                </div>
              </div>
              <div className="card-body" style={{ padding: 0 }}>
                <DataTable
                  rows={ablationRows}
                  columns={ablationCols}
                  rowKey={(r, i) => `${r.timeframe_pair}-${r.preset_name}-${i}`}
                  empty="无消融结果"
                  maxHeight={240}
                />
              </div>
            </div>

            {/* Stage 2 Optuna WFO 候选与闸门体检 */}
            <div>
              <div className="form-label" style={{ marginBottom: 6 }}>
                🧬 Stage 2 Optuna WFO 候选与闸门体检 · {block.symbol}
              </div>
              {candidates.length === 0 ? (
                <div className="card">
                  <div className="empty-state">无候选参数产出</div>
                </div>
              ) : (
                candidates.map((c, idx) => {
                  const runId = persistedRunIds[idx] ?? "";
                  return (
                    <div
                      key={c.experiment_id || `${block.symbol}-cand-${idx}`}
                      className="card"
                      style={{ marginBottom: 10 }}
                    >
                      <div className="card-header evo-cand-header">
                        <div className="card-title">
                          <span>候选 #{idx + 1}</span>
                          <span className="badge BACKTEST">{c.timeframe_pair}</span>
                          <span className={`badge ${c.gate_passed ? "PASS" : "FAIL"}`}>
                            {c.gate_passed ? "PASS -> SHADOW" : "GATE FAIL"}
                          </span>
                        </div>
                        <div className="evo-cand-actions">
                          <span className="mono muted" style={{ fontSize: 11 }}>
                            {c.experiment_id}
                          </span>
                          {runId && (
                            <button
                              type="button"
                              className="btn btn-sm btn-primary evo-jump-chart"
                              onClick={() => onJumpToChart(runId, block.symbol)}
                            >
                              📈 看图复盘
                            </button>
                          )}
                        </div>
                      </div>
                      <div className="card-body">
                        <div className="metric-grid" style={{ marginBottom: 10 }}>
                          <div className="metric-box">
                            <div className="k">IS Exp(R)</div>
                            <div className={`v ${(c.is_expectancy_r ?? 0) >= 0 ? "pos" : "neg"}`}>
                              {fmtFixed(c.is_expectancy_r, 3, true)}R
                            </div>
                          </div>
                          <div className="metric-box">
                            <div className="k">OOS Exp(R)</div>
                            <div className={`v ${(c.oos_expectancy_r ?? 0) >= 0 ? "pos" : "neg"}`}>
                              {fmtFixed(c.oos_expectancy_r, 3, true)}R
                            </div>
                          </div>
                          <div className="metric-box">
                            <div className="k">OOS 笔数 / 胜率</div>
                            <div className="v">
                              {c.oos_trades_count ?? 0} · {fmtFixed(c.oos_win_rate, 1)}%
                            </div>
                          </div>
                          {c.oos_max_dd_r != null && (
                            <div className="metric-box">
                              <div className="k">OOS MaxDD</div>
                              <div className="v">{fmtFixed(c.oos_max_dd_r, 2)}R</div>
                            </div>
                          )}
                        </div>

                        <div className="form-label">4 道防过拟合晋升闸门逐项体检</div>
                        {(c.gate_checks ?? []).map((ch) => (
                          <div key={ch.name} className="evo-gate-row">
                            <span className={`badge ${ch.passed ? "OK" : "FAIL"}`}>
                              {ch.passed ? "OK" : "FAIL"}
                            </span>
                            <span className="mono evo-gate-name">{ch.name}</span>
                            <span className="muted evo-gate-detail">{ch.detail}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
