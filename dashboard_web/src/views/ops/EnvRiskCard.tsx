interface Props {
  meta: any;
}

function StatusBadge({ val }: { val?: string | null }) {
  const text = val || "未配置";
  const ok = Boolean(val) && !String(val).startsWith("未配置");
  return <span className={`badge ${ok ? "APPROVED" : "ARCHIVED"}`}>{text}</span>;
}

function fmtCap(v: unknown): string {
  return Number(v) <= 0 ? "不限 (0)" : `${v} 单`;
}

/** Card 4: 环境与风控配置检视（只读脱敏） */
export function EnvRiskCard({ meta }: Props) {
  const env = meta?.environment || {};
  const defStrat: string = meta?.default_strategy || "pa_v2.1";
  const risk = meta?.strategy_risks?.[defStrat] || meta?.risk || {};
  const isKelly = Boolean(risk.sizing_mode && risk.sizing_mode !== "fixed");

  const sizingDesc = isKelly
    ? `分数凯利 f=${risk.kelly_fraction} (${(Number(risk.kelly_min_risk_pct) * 100).toFixed(1)}~${(Number(risk.kelly_max_risk_pct) * 100).toFixed(1)}%)`
    : `固定比例 ${(Number(risk.risk_per_trade_pct) * 100).toFixed(2)}%`;

  const ddThrottle =
    Number(risk.drawdown_reduce_threshold_pct) > 0
      ? `≥${(Number(risk.drawdown_reduce_threshold_pct) * 100).toFixed(0)}% 自动降仓`
      : "关闭";

  const riskItems: Array<{ label: string; value: string }> = [
    { label: "仓位计算模型", value: sizingDesc },
    { label: "总在途风险上限", value: `${(Number(risk.max_portfolio_risk_pct) * 100).toFixed(2)}%` },
    { label: "同向相关性上限", value: `${(Number(risk.max_correlated_risk_pct) * 100).toFixed(2)}%` },
    { label: "回撤自适应降仓", value: ddThrottle },
    {
      label: "单品种 / 单周期并发",
      value: `${fmtCap(risk.max_positions_per_symbol)} / ${fmtCap(risk.max_positions_per_tf)}`,
    },
    { label: "同品种双向对冲", value: risk.allow_hedge ? "允许" : "禁止" },
    {
      label: "单日亏损熔断",
      value: `-${(Number(risk.daily_loss_limit_pct) * 100).toFixed(1)}% / ${risk.max_consecutive_losses ?? "-"}连亏`,
    },
    {
      label: "最大杠杆 / 费损上限",
      value: `${risk.max_leverage ?? "-"}x / ≤${(Number(risk.max_fee_to_risk_ratio) * 100).toFixed(0)}%`,
    },
  ];

  const renderProxy = () => {
    if (env.proxy_mode === "explicit" || env.proxy_enabled) {
      return (
        <>
          <span className="badge APPROVED">已显式启用</span>{" "}
          {env.effective_proxy || env.socks5_proxy || env.http_proxy || "-"}
        </>
      );
    }
    if (env.proxy_mode === "system" && env.effective_proxy) {
      return (
        <>
          <span className="badge APPROVED">跟随系统代理</span> {env.effective_proxy}
        </>
      );
    }
    return <span className="badge ARCHIVED">直连（无代理）</span>;
  };

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🛡️ 环境与风控配置检视（只读脱敏）</div>
        <span className="badge OK">零明文密钥</span>
      </div>
      <div className="card-body">
        {!meta ? (
          <div className="empty-state">加载环境与风控配置中…</div>
        ) : (
          <>
            <div className="ops-env-grid">
              <div className="metric-box">
                <div className="k">代理状态 (QE_PROXY)</div>
                <div style={{ marginTop: 4, fontSize: 12 }} className="mono">
                  {renderProxy()}
                </div>
              </div>
              <div className="metric-box">
                <div className="k">币安合约模式</div>
                <div style={{ marginTop: 4, fontSize: 12 }} className="mono">
                  <span className={`badge ${env.binance_use_demo ? "DEMO" : "MAINNET"}`}>
                    {env.binance_use_demo ? "DEMO 模拟盘" : "MAINNET 实盘"}
                  </span>
                </div>
              </div>
              <div className="metric-box">
                <div className="k">API Key / Secret (严格脱敏)</div>
                <div style={{ marginTop: 4, display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <StatusBadge val={env.binance_api_key_status} />
                  <StatusBadge val={env.binance_api_secret_status} />
                </div>
              </div>
              <div className="metric-box">
                <div className="k">通知渠道就绪状态</div>
                <div style={{ marginTop: 4, display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span style={{ fontSize: 11 }} className="muted">
                    飞书:
                  </span>
                  <StatusBadge val={env.feishu_status} />
                  <span style={{ fontSize: 11 }} className="muted">
                    TG:
                  </span>
                  <StatusBadge val={env.telegram_status} />
                </div>
              </div>
            </div>

            <div className="form-label" style={{ marginBottom: 5 }}>
              组合风控 6 道闸门生效参数 ({defStrat} 冠军风控 · 只读)
            </div>

            {/* 桌面端 4 列紧凑表格 */}
            <div className="table-wrap ops-table-box ops-risk-desktop">
              <table>
                <thead>
                  <tr>
                    <th>风控项</th>
                    <th>生效值</th>
                    <th>风控项</th>
                    <th>生效值</th>
                  </tr>
                </thead>
                <tbody>
                  {[0, 2, 4, 6].map((idx) => (
                    <tr key={idx}>
                      <td>{riskItems[idx].label}</td>
                      <td className="num">{riskItems[idx].value}</td>
                      <td>{riskItems[idx + 1].label}</td>
                      <td className="num">{riskItems[idx + 1].value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* 手机端单列键值列表，零横向溢出 */}
            <div className="ops-risk-mobile">
              {riskItems.map((it) => (
                <div key={it.label} className="ops-risk-kv">
                  <span className="k">{it.label}</span>
                  <span className="v mono">{it.value}</span>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
