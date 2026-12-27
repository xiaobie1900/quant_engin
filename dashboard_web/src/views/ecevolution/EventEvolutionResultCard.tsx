import { EventEvolutionResult, fmtPct, fmtSignedPct, isFiniteNum } from "./types";

interface Props {
  result: EventEvolutionResult | null;
}

/**
 * 演进验收结果面板（对应旧版 #ec-evo-result-panel）。
 * 支持展示刚完成的任务结果，也支持点击历史实验行进行回看。
 */
export function EventEvolutionResultCard({ result }: Props) {
  if (!result) {
    return (
      <div id="ec-evo-result-panel">
        <div className="card">
          <div className="empty-state">
            严格隔离前 120 天 DEV 滚动 Purged WFO 与最后 30 天封存盲测，100% 保证成交 Taker
            费率压测，结果实时流式输出至底部任务终端。
          </div>
        </div>
      </div>
    );
  }

  const h = result.holdout_metrics ?? {};
  const d = result.dev_metrics ?? {};
  const redlines = result.redlines ?? [];

  const devRetClass = isFiniteNum(d.return_30d_equiv_pct)
    ? d.return_30d_equiv_pct >= 0
      ? "pos"
      : "neg"
    : "";
  const holdoutRetClass = isFiniteNum(h.return_30d_equiv_pct)
    ? h.return_30d_equiv_pct >= 0
      ? "pos"
      : "neg"
    : "";
  const holdoutEvClass = isFiniteNum(h.bare_ev_pct)
    ? h.bare_ev_pct >= 0
      ? "pos"
      : "neg"
    : "";

  return (
    <div id="ec-evo-result-panel">
      <div className="card">
        <div className="card-header ec-evo-card-header">
          <div className="card-title">
            <span>🧬 事件合约演进验收结果</span>
            <span className={`badge ${result.gate_passed ? "PASS" : "FAIL"}`}>
              {result.gate_passed ? "PASS -> SHADOW" : "CHECK REPORT"}
            </span>
          </div>
          {result.experiment_id && (
            <span className="mono muted" style={{ fontSize: 11 }}>
              {result.experiment_id}
            </span>
          )}
        </div>
        <div className="card-body">
          <div className="metric-grid" style={{ marginBottom: 10 }}>
            <div className="metric-box">
              <div className="k">DEV 30日收益</div>
              <div className={`v ${devRetClass}`}>{fmtSignedPct(d.return_30d_equiv_pct)}</div>
            </div>
            <div className="metric-box">
              <div className="k">Holdout 30日收益</div>
              <div className={`v ${holdoutRetClass}`}>{fmtSignedPct(h.return_30d_equiv_pct)}</div>
            </div>
            <div className="metric-box">
              <div className="k">Holdout 裸EV / 胜率</div>
              <div className={`v ${holdoutEvClass}`}>
                {isFiniteNum(h.bare_ev_pct)
                  ? `${fmtSignedPct(h.bare_ev_pct)} / ${fmtPct(h.win_rate_pct)}`
                  : "-"}
              </div>
            </div>
            <div className="metric-box">
              <div className="k">Holdout MaxDD / MC95</div>
              <div className="v neg">
                {isFiniteNum(h.max_drawdown_pct)
                  ? `${fmtPct(h.max_drawdown_pct)} / ${fmtPct(h.mc95_max_drawdown_pct)}`
                  : "-"}
              </div>
            </div>
          </div>

          {redlines.length > 0 ? (
            <div>
              <div className="form-label">封存盲测 4 项验收红线</div>
              {redlines.map((r, idx) => (
                <div key={`${r.name}-${idx}`} className="ec-evo-redline-row">
                  <div>
                    <span className={`badge ${r.passed ? "OK" : "FAIL"}`}>
                      {r.passed ? "PASS" : "FAIL"}
                    </span>{" "}
                    {r.name}
                  </div>
                  <span className="mono" style={{ fontWeight: 600 }}>
                    {r.detail}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <div className="muted" style={{ fontSize: 12 }}>
              完整详情请查看后台任务日志与报告文件：{result.raw_report_path || "-"}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
