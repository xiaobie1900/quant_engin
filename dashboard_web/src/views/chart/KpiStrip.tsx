import type { RunDetail } from "./types";

const LEVEL_MAP: Record<string, string> = {
  conservative: "保守",
  moderate: "中等",
  aggressive: "激进",
};

interface Props {
  detail: RunDetail | null;
}

/** 6 卡片 KPI 概览条(与旧版 #view-chart .kpi-strip 完全对齐)。 */
export function KpiStrip({ detail }: Props) {
  const trades = detail?.trades ?? [];
  const signals = detail?.signals ?? [];
  const orders = detail?.orders ?? [];
  const bars = detail?.bars ?? [];

  const netPnl = trades.reduce((acc, t) => acc + Number(t.net_pnl), 0);
  const initEq = Number(detail?.run?.params?.initial_equity || 10000);
  const retPct = initEq > 0 ? (netPnl / initEq) * 100 : 0;
  const wins = trades.filter((t) => Number(t.net_pnl) > 0).length;
  const winRate = trades.length ? (wins / trades.length) * 100 : 0;
  const avgR = trades.length ? trades.reduce((a, t) => a + Number(t.realized_r), 0) / trades.length : 0;
  const avgMfe = trades.length ? trades.reduce((a, t) => a + Number(t.mfe_r), 0) / trades.length : 0;
  const avgMae = trades.length ? trades.reduce((a, t) => a + Number(t.mae_r), 0) / trades.length : 0;
  const approved = signals.filter((s) => s.risk_decision === "APPROVED").length;
  const approvalRate = signals.length ? (approved / signals.length) * 100 : 0;

  const rLvl = detail?.run?.params?.risk_level as string | undefined;
  const sLvl = detail?.run?.params?.strategy_level as string | undefined;
  const rLvlLabel = rLvl ? LEVEL_MAP[rLvl] || "" : "";
  const sLvlLabel = sLvl ? LEVEL_MAP[sLvl] || "" : "";
  const rLev = detail?.run?.params?.max_leverage;
  const envMode = detail?.run?.env_mode;

  return (
    <div className="kpi-strip">
      <div className="kpi-card">
        <span className="kpi-label">净盈亏 / 收益率</span>
        <span className={`kpi-value ${detail ? (netPnl >= 0 ? "pos" : "neg") : ""}`}>
          {detail ? `${netPnl >= 0 ? "+" : ""}${netPnl.toFixed(2)} U` : "0.00 U"}
        </span>
        <span className="kpi-sub">
          {detail ? `${retPct >= 0 ? "+" : ""}${retPct.toFixed(2)}%` : "+0.00%"}
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">闭环交易笔数</span>
        <span className="kpi-value">{trades.length}</span>
        <span className="kpi-sub">{bars.length} 根 K 线</span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">胜率</span>
        <span className={`kpi-value ${detail && winRate >= 50 ? "pos" : ""}`}>
          {winRate.toFixed(1)}%
        </span>
        <span className="kpi-sub">
          {wins} 胜 / {trades.length - wins} 负
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">实现 R 均值</span>
        <span className={`kpi-value ${detail ? (avgR >= 0 ? "pos" : "neg") : ""}`}>
          {`${avgR >= 0 ? "+" : ""}${avgR.toFixed(3)}R`}
        </span>
        <span className="kpi-sub">
          {envMode ? (
            <>
              <span className={`badge ${envMode}`}>{envMode}</span>
              {rLvlLabel && (
                <>
                  {" "}
                  <span className={`risk-tier-pill ${rLvl}`}>
                    风控:{rLvlLabel}
                    {rLev ? ` ${rLev}x` : ""}
                  </span>
                </>
              )}
              {sLvlLabel && (
                <>
                  {" "}
                  <span className={`risk-tier-pill ${sLvl}`}>策略:{sLvlLabel}</span>
                </>
              )}
            </>
          ) : (
            "-"
          )}
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">MFE / MAE 均值</span>
        <span className="kpi-value">
          +{avgMfe.toFixed(2)}R / {avgMae.toFixed(2)}R
        </span>
        <span className="kpi-sub">{orders.length} 笔委托</span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">信号审批通过率</span>
        <span className="kpi-value">{approvalRate.toFixed(1)}%</span>
        <span className="kpi-sub">
          {approved}/{signals.length} 信号通过
        </span>
      </div>
    </div>
  );
}
