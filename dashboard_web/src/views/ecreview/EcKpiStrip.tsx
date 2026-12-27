import { toNum, type EventSummary } from "./types";

interface Props {
  summary: EventSummary;
}

/**
 * EC 事件复盘 6 卡片 KPI 概览条：
 * 净盈亏/期末权益、30日等效收益、事件胜率、裸等额 EV、最大回撤 MaxDD、概率校准 Brier。
 */
export function EcKpiStrip({ summary }: Props) {
  const pnl = toNum(summary.net_pnl_usdt);
  const endingEq = toNum(summary.ending_equity);
  const ret30 = toNum(summary.return_30d_equiv_pct);
  const totalRet = toNum(summary.total_return_pct);
  const winRate = toNum(summary.win_rate_pct);
  const wins = toNum(summary.wins);
  const losses = toNum(summary.losses);
  const totalTrades = toNum(summary.total_trades);
  const bareEv = toNum(summary.bare_ev_pct);
  const totalFees = toNum(summary.total_fees_usdt);
  const maxDd = toNum(summary.max_drawdown_pct);
  const mc95 = toNum(summary.mc95_max_drawdown_pct);
  const brier = toNum(summary.brier_score);
  const ece = toNum(summary.ece_calibration);

  return (
    <div className="kpi-strip">
      <div className="kpi-card">
        <span className="kpi-label">净盈亏 / 期末权益</span>
        <span className={`kpi-value ${pnl >= 0 ? "pos" : "neg"}`} id="ec-kpi-pnl">
          {pnl >= 0 ? "+" : ""}
          {pnl.toFixed(2)} U
        </span>
        <span className="kpi-sub" id="ec-kpi-eq">
          期末 {endingEq.toFixed(2)} U
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">30日等效收益</span>
        <span className={`kpi-value ${ret30 >= 0 ? "pos" : "neg"}`} id="ec-kpi-ret30">
          {ret30 >= 0 ? "+" : ""}
          {ret30.toFixed(1)}%
        </span>
        <span className="kpi-sub" id="ec-kpi-ret-sub">
          区间 {totalRet.toFixed(1)}%
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">事件胜率</span>
        <span className="kpi-value" id="ec-kpi-wr">
          {winRate.toFixed(2)}%
        </span>
        <span className="kpi-sub" id="ec-kpi-wl">
          {wins} 胜 / {losses} 负 ({totalTrades} 笔)
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">裸等额 EV</span>
        <span className={`kpi-value ${bareEv >= 0 ? "pos" : "neg"}`} id="ec-kpi-ev">
          {bareEv >= 0 ? "+" : ""}
          {bareEv.toFixed(2)}%
        </span>
        <span className="kpi-sub" id="ec-kpi-fee">
          手续费 {totalFees.toFixed(2)} U
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">最大回撤 MaxDD</span>
        <span className="kpi-value neg" id="ec-kpi-dd">
          {maxDd.toFixed(2)}%
        </span>
        <span className="kpi-sub" id="ec-kpi-mc95">
          MC95: {mc95.toFixed(2)}%
        </span>
      </div>

      <div className="kpi-card">
        <span className="kpi-label">概率校准 Brier</span>
        <span className="kpi-value" id="ec-kpi-brier">
          {brier.toFixed(4)}
        </span>
        <span className="kpi-sub" id="ec-kpi-ece">
          ECE: {ece.toFixed(4)}
        </span>
      </div>
    </div>
  );
}
