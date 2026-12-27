import { useMemo } from "react";
import { Column, DataTable } from "@/components/DataTable";
import { REJECT_BAR_COLORS, RISK_LEVEL_BADGE, formatCap } from "./cli";
import type {
  BacktestReport,
  BacktestResult,
  ScenarioStats,
  StrategySplitEntry,
  WorkbenchMeta,
} from "./types";

interface Props {
  result: BacktestResult | null;
  meta?: WorkbenchMeta | null;
  onJumpToChart: (runId: string, symbol: string) => void;
}

const scenarioColumns: Column<ScenarioStats>[] = [
  {
    key: "scenario",
    header: "场景",
    cardTitle: true,
    render: (s) => s.scenario,
    sortValue: (s) => s.scenario,
  },
  {
    key: "trades",
    header: "笔数",
    className: "num",
    render: (s) => s.trades,
    sortValue: (s) => s.trades,
  },
  {
    key: "win_rate",
    header: "胜率",
    className: "num",
    render: (s) => `${s.win_rate.toFixed(1)}%`,
    sortValue: (s) => s.win_rate,
  },
  {
    key: "expectancy_r",
    header: "Exp(R)",
    className: "num",
    cardBadge: true,
    render: (s) => (
      <span className={s.expectancy_r >= 0 ? "pos" : "neg"}>
        {s.expectancy_r >= 0 ? "+" : ""}
        {s.expectancy_r.toFixed(3)}R
      </span>
    ),
    sortValue: (s) => s.expectancy_r,
  },
  {
    key: "net_pnl",
    header: "净盈亏",
    className: "num",
    render: (s) => (
      <span className={s.net_pnl >= 0 ? "pos" : "neg"}>
        {s.net_pnl >= 0 ? "+" : ""}
        {s.net_pnl.toFixed(2)}
      </span>
    ),
    sortValue: (s) => s.net_pnl,
  },
  {
    key: "max_drawdown_r",
    header: "MaxDD",
    className: "num",
    render: (s) => `${s.max_drawdown_r.toFixed(2)}R`,
    sortValue: (s) => s.max_drawdown_r,
  },
  {
    key: "mfe_mae",
    header: "MFE / MAE",
    className: "num",
    render: (s) => `+${s.avg_mfe_r.toFixed(2)}R / ${s.avg_mae_r.toFixed(2)}R`,
    sortValue: (s) => s.avg_mfe_r,
  },
];

const closeReasonColumns: Column<ScenarioStats>[] = [
  {
    key: "scenario",
    header: "平仓原因",
    className: "mono",
    cardTitle: true,
    render: (s) => s.scenario,
    sortValue: (s) => s.scenario,
  },
  {
    key: "trades",
    header: "笔数",
    className: "num",
    render: (s) => s.trades,
    sortValue: (s) => s.trades,
  },
  {
    key: "win_rate",
    header: "胜率",
    className: "num",
    render: (s) => `${s.win_rate.toFixed(1)}%`,
    sortValue: (s) => s.win_rate,
  },
  {
    key: "expectancy_r",
    header: "Exp(R)",
    className: "num",
    cardBadge: true,
    render: (s) => (
      <span className={s.expectancy_r >= 0 ? "pos" : "neg"}>
        {s.expectancy_r >= 0 ? "+" : ""}
        {s.expectancy_r.toFixed(3)}R
      </span>
    ),
    sortValue: (s) => s.expectancy_r,
  },
  {
    key: "net_pnl",
    header: "净盈亏",
    className: "num",
    render: (s) => (
      <span className={s.net_pnl >= 0 ? "pos" : "neg"}>
        {s.net_pnl >= 0 ? "+" : ""}
        {s.net_pnl.toFixed(2)}
      </span>
    ),
    sortValue: (s) => s.net_pnl,
  },
];

function ReportCard({
  label,
  rep,
  symbol,
  saveDb,
  onJumpToChart,
}: {
  label: string;
  rep: BacktestReport;
  symbol: string;
  saveDb: boolean;
  onJumpToChart: (runId: string, symbol: string) => void;
}) {
  const retCls = rep.return_pct >= 0 ? "pos" : "neg";
  const expCls = rep.expectancy_r >= 0 ? "pos" : "neg";

  const rejects = useMemo(
    () => Object.entries(rep.reject_reasons ?? {}),
    [rep.reject_reasons],
  );
  const totalRej = useMemo(
    () => rejects.reduce((sum, [, count]) => sum + count, 0),
    [rejects],
  );

  const scenarios = rep.by_scenario ?? [];
  const closeReasons = rep.by_close_reason ?? [];

  const payoffText =
    rep.payoff_ratio != null && Number.isFinite(rep.payoff_ratio)
      ? rep.payoff_ratio.toFixed(2)
      : "-";
  const pfText =
    rep.profit_factor != null && Number.isFinite(rep.profit_factor)
      ? rep.profit_factor.toFixed(2)
      : "-";

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">
          <span>{label}</span>
          <span className="badge BACKTEST">
            {rep.strategy_id} · {rep.timeframe_pair}
          </span>
        </div>
        {saveDb && rep.run_id ? (
          <button
            type="button"
            className="btn btn-sm btn-primary bt-jump-chart"
            onClick={() => onJumpToChart(rep.run_id, symbol)}
          >
            📈 打开图表深度复盘
          </button>
        ) : (
          <span className="muted mono" style={{ fontSize: 11 }}>
            未落盘
          </span>
        )}
      </div>

      <div className="card-body">
        <div className="metric-grid">
          <div className="metric-box">
            <div className="k">期末权益</div>
            <div className="v">{rep.ending_equity.toFixed(2)} U</div>
          </div>
          <div className="metric-box">
            <div className="k">收益率</div>
            <div className={`v ${retCls}`}>
              {rep.return_pct >= 0 ? "+" : ""}
              {rep.return_pct.toFixed(2)}%
            </div>
          </div>
          <div className="metric-box">
            <div className="k">闭环交易 / 胜率</div>
            <div className="v">
              {rep.total_trades} 笔 · {rep.win_rate.toFixed(1)}%
            </div>
          </div>
          <div className="metric-box">
            <div className="k">期望收益 / 盈亏比</div>
            <div className={`v ${expCls}`}>
              {rep.expectancy_r >= 0 ? "+" : ""}
              {rep.expectancy_r.toFixed(3)}R · {payoffText}
            </div>
          </div>
          <div className="metric-box">
            <div className="k">利润因子 PF / 回撤</div>
            <div className="v">
              {pfText} · <span className="neg">{rep.max_drawdown_r.toFixed(2)}R</span>
            </div>
          </div>
          <div className="metric-box">
            <div className="k">MFE 捕获率</div>
            <div className="v">{rep.mfe_capture_ratio.toFixed(1)}%</div>
          </div>
        </div>

        {/* 风控拒单原因分布 */}
        {totalRej > 0 && (
          <div style={{ marginTop: 10 }}>
            <div className="form-label">
              <span>风控拒单原因分布 (共 {totalRej} 次)</span>
            </div>
            <div className="dist-bar">
              {rejects.map(([k, v], i) => {
                const pct = ((v / totalRej) * 100).toFixed(1);
                return (
                  <div
                    key={k}
                    style={{
                      width: `${pct}%`,
                      background: REJECT_BAR_COLORS[i % REJECT_BAR_COLORS.length],
                    }}
                    title={`${k}: ${v} (${pct}%)`}
                  />
                );
              })}
            </div>
            <div className="dist-legend">
              {rejects.map(([k, v], i) => (
                <span key={k} className="mono">
                  <span
                    className="legend-dot"
                    style={{ background: REJECT_BAR_COLORS[i % REJECT_BAR_COLORS.length] }}
                  />
                  {k}: {v}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* 分场景绩效明细 */}
        {scenarios.length > 0 ? (
          <div style={{ marginTop: 12 }}>
            <div className="form-label" style={{ marginBottom: 4 }}>
              分场景 (Scenario) 绩效明细
            </div>
            <div className="bt-report-table-box">
              <DataTable
                rows={scenarios}
                columns={scenarioColumns}
                rowKey={(s) => s.scenario}
                maxHeight={190}
              />
            </div>
          </div>
        ) : (
          <div className="muted" style={{ marginTop: 10, fontSize: 12 }}>
            该区间无已平仓交易 (信号: {rep.total_signals}, 通过: {rep.approved_signals}, 拒绝:{" "}
            {rep.rejected_signals})
          </div>
        )}

        {/* 平仓原因归因 */}
        {closeReasons.length > 0 && (
          <div style={{ marginTop: 10 }}>
            <div className="form-label" style={{ marginBottom: 4 }}>
              平仓原因 (close_reason) 归因
            </div>
            <div className="bt-report-table-box">
              <DataTable
                rows={closeReasons}
                columns={closeReasonColumns}
                rowKey={(s) => s.scenario}
                maxHeight={170}
              />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function CompareSummaryCard({
  symbol,
  barCount,
  strategies,
}: {
  symbol: string;
  barCount: number;
  strategies: StrategySplitEntry[];
}) {
  const bestExp = useMemo(
    () => Math.max(...strategies.map((s) => s.out_of_sample.expectancy_r)),
    [strategies],
  );
  const bestRet = useMemo(
    () => Math.max(...strategies.map((s) => s.out_of_sample.return_pct)),
    [strategies],
  );

  const columns: Column<StrategySplitEntry>[] = useMemo(
    () => [
      {
        key: "strategy_id",
        header: "策略",
        className: "mono",
        cardTitle: true,
        render: (s) => <span style={{ fontWeight: 600 }}>{s.strategy_id}</span>,
        sortValue: (s) => s.strategy_id,
      },
      {
        key: "timeframe_pair",
        header: "周期对",
        className: "mono",
        render: (s) => s.timeframe_pair,
        sortValue: (s) => s.timeframe_pair,
      },
      {
        key: "is_trades",
        header: "IS 笔数",
        className: "num",
        render: (s) => s.in_sample.total_trades,
        sortValue: (s) => s.in_sample.total_trades,
      },
      {
        key: "is_exp",
        header: "IS Exp(R)",
        className: "num",
        render: (s) => (
          <span className={s.in_sample.expectancy_r >= 0 ? "pos" : "neg"}>
            {s.in_sample.expectancy_r >= 0 ? "+" : ""}
            {s.in_sample.expectancy_r.toFixed(3)}R
          </span>
        ),
        sortValue: (s) => s.in_sample.expectancy_r,
      },
      {
        key: "oos_trades",
        header: "OOS 笔数",
        className: "num",
        render: (s) => s.out_of_sample.total_trades,
        sortValue: (s) => s.out_of_sample.total_trades,
      },
      {
        key: "oos_wr",
        header: "OOS 胜率",
        className: "num",
        render: (s) => `${s.out_of_sample.win_rate.toFixed(1)}%`,
        sortValue: (s) => s.out_of_sample.win_rate,
      },
      {
        key: "oos_exp",
        header: "OOS Exp(R)",
        className: "num",
        render: (s) => (
          <span
            className={s.out_of_sample.expectancy_r >= 0 ? "pos" : "neg"}
            style={s.out_of_sample.expectancy_r === bestExp ? { fontWeight: 700 } : undefined}
          >
            {s.out_of_sample.expectancy_r >= 0 ? "+" : ""}
            {s.out_of_sample.expectancy_r.toFixed(3)}R
          </span>
        ),
        sortValue: (s) => s.out_of_sample.expectancy_r,
      },
      {
        key: "oos_dd",
        header: "OOS MaxDD",
        className: "num",
        render: (s) => `${s.out_of_sample.max_drawdown_r.toFixed(2)}R`,
        sortValue: (s) => s.out_of_sample.max_drawdown_r,
      },
      {
        key: "mfe_capture",
        header: "MFE 捕获",
        className: "num",
        render: (s) => `${s.out_of_sample.mfe_capture_ratio.toFixed(1)}%`,
        sortValue: (s) => s.out_of_sample.mfe_capture_ratio,
      },
      {
        key: "oos_ret",
        header: "OOS 收益%",
        className: "num",
        cardBadge: true,
        render: (s) => (
          <span
            className={s.out_of_sample.return_pct >= 0 ? "pos" : "neg"}
            style={s.out_of_sample.return_pct === bestRet ? { fontWeight: 700 } : undefined}
          >
            {s.out_of_sample.return_pct >= 0 ? "+" : ""}
            {s.out_of_sample.return_pct.toFixed(2)}%
          </span>
        ),
        sortValue: (s) => s.out_of_sample.return_pct,
      },
    ],
    [bestExp, bestRet],
  );

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">
          🏆 同场 A/B 对比汇总 · {symbol} ({barCount} 根 5m K 线)
        </div>
      </div>
      <div className="card-body" style={{ padding: 0 }}>
        <DataTable
          rows={strategies}
          columns={columns}
          rowKey={(s) => `${s.strategy_id}_${s.timeframe_pair}`}
        />
      </div>
    </div>
  );
}

export function BacktestReportPanel({ result, meta, onJumpToChart }: Props) {
  if (!result || !result.symbols?.length) {
    return (
      <div className="report-stack" id="bt-report-panel">
        <div className="card">
          <div className="empty-state">
            配置左侧回测参数并点击 <strong>「开始运行回测」</strong>
            ，即可在后台异步运行 70/30 IS/OOS 样本内外回测或 A/B 对比，并一键跳转图表复盘。
          </div>
        </div>
      </div>
    );
  }

  const rCfg = result.risk_config;
  const rLvl = result.risk_level || "default";
  const metaPreset = meta?.risk_presets?.[rLvl];
  const rBadge = RISK_LEVEL_BADGE[rLvl] || { short: "YAML 冠军默认", icon: "🏆", cls: "moderate" };
  const rLabel = metaPreset?.label || rBadge.short;

  const sLvl = result.strategy_level || "";
  const sProf = result.strategy_profile_params;
  const sMeta = sLvl ? meta?.strategy_profiles?.["pa_v2.1"]?.[sLvl] : undefined;
  const sBadge = RISK_LEVEL_BADGE[sLvl] || { short: "V2 冠军快照", icon: "🏆", cls: "moderate" };

  const sizingTag =
    rCfg && rCfg.sizing_mode && rCfg.sizing_mode !== "fixed"
      ? `分数凯利 f=${rCfg.kelly_fraction} (${(Number(rCfg.kelly_min_risk_pct) * 100).toFixed(1)}~${(Number(rCfg.kelly_max_risk_pct) * 100).toFixed(1)}%)`
      : rCfg
        ? `单笔 ${(Number(rCfg.risk_per_trade_pct) * 100).toFixed(2)}%`
        : "";

  return (
    <div className="report-stack" id="bt-report-panel">
      {(rCfg || sProf) && (
        <div className="card">
          <div
            className="card-body"
            style={{ padding: "10px 14px", display: "flex", flexDirection: "column", gap: 8 }}
          >
            {rCfg && (
              <div className="bt-summary-row">
                <div className="bt-summary-left">
                  <span className={`risk-tier-pill ${rBadge.cls}`}>
                    {rBadge.icon} 账户风控: {rLabel}
                  </span>
                  <span className="muted" style={{ fontSize: 12 }}>
                    {metaPreset?.description ||
                      "使用 YAML 策略级冠军风控（含凯利仓位与多单并发）"}
                  </span>
                </div>
                <div className="mono muted bt-summary-meta">
                  {sizingTag} · {String(rCfg.max_leverage)}x · 组合{" "}
                  {(Number(rCfg.max_portfolio_risk_pct) * 100).toFixed(1)}% · 同向{" "}
                  {(Number(rCfg.max_correlated_risk_pct) * 100).toFixed(1)}% · 并发(品种/周期){" "}
                  {formatCap(rCfg.max_positions_per_symbol)}/{formatCap(rCfg.max_positions_per_tf)}{" "}
                  · {rCfg.allow_hedge ? "允许对冲" : "禁对冲"} · 日熔断 -
                  {(Number(rCfg.daily_loss_limit_pct) * 100).toFixed(1)}%
                </div>
              </div>
            )}

            {sLvl && (
              <div className="bt-summary-row bt-summary-row-sep">
                <div className="bt-summary-left">
                  <span className={`risk-tier-pill ${sBadge.cls}`}>
                    {sBadge.icon} PA_V2.1 底层参数: {sMeta?.label || sBadge.short}
                  </span>
                  {sMeta?.description && (
                    <span className="muted" style={{ fontSize: 12 }}>
                      {sMeta.description}
                    </span>
                  )}
                </div>
                {sProf && (
                  <div className="mono muted bt-summary-meta">
                    实体≥{String(sProf.trend_bar_body_ratio)} · CLV≥
                    {String(sProf.signal_bar_clv_min)} · SL缓冲 {String(sProf.sl_buffer_atr)}ATR ·
                    目标 {String(sProf.scalp_target_r)}/{String(sProf.swing_target_r)}R · 分批{" "}
                    {(Number(sProf.partial_close_pct) * 100).toFixed(0)}% · 保本{" "}
                    {String(sProf.be_trigger_r)}R · 时间停 {String(sProf.time_stop_bars)}K
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {result.symbols.map((symBlock) => (
        <div key={symBlock.symbol} className="report-stack">
          {result.mode === "compare" && symBlock.strategies.length > 1 && (
            <CompareSummaryCard
              symbol={symBlock.symbol}
              barCount={symBlock.bar_count}
              strategies={symBlock.strategies}
            />
          )}

          {symBlock.strategies.map((entry) => (
            <div
              key={`${symBlock.symbol}_${entry.strategy_id}_${entry.timeframe_pair}`}
              className="is-oos-grid"
            >
              <ReportCard
                label={`${symBlock.symbol} · 样本内 IS (70%)`}
                rep={entry.in_sample}
                symbol={symBlock.symbol}
                saveDb={result.save_db}
                onJumpToChart={onJumpToChart}
              />
              <ReportCard
                label={`${symBlock.symbol} · 样本外 OOS (30%)`}
                rep={entry.out_of_sample}
                symbol={symBlock.symbol}
                saveDb={result.save_db}
                onJumpToChart={onJumpToChart}
              />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
