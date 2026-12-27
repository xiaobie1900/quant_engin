interface Props {
  meta: any;
}

export function EventEnvCard({ meta }: Props) {
  const env = meta?.environment || {};
  const risk = meta?.champion_preset?.shared_risk || {};
  const dbs = meta?.db_paths || {};

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🛡️ Gate 环境、独立三库与风控护栏</div>
        <span className="badge OK">零明文密钥</span>
      </div>
      <div className="card-body">
        {!meta ? (
          <div className="empty-state" style={{ padding: 20 }}>
            加载环境配置中…
          </div>
        ) : (
          <>
            <div className="ecops-env-grid">
              <div className="metric-box">
                <div className="k">Gate 目标环境 (QE_GATE__USE_TESTNET)</div>
                <div className="mono ecops-env-value">
                  {env.gate_use_testnet ? (
                    <span className="badge APPROVED">TESTNET 模拟盘</span>
                  ) : (
                    <span className="badge FAIL">MAINNET 实盘</span>
                  )}
                  <div className="muted ecops-env-sub">{env.gate_endpoint || "-"}</div>
                </div>
              </div>

              <div className="metric-box">
                <div className="k">Gate API Key / Secret</div>
                <div className="mono ecops-env-value">
                  <div>{env.gate_api_key_status || "未配置"}</div>
                  <div className="muted ecops-env-sub">
                    {env.gate_api_secret_status || "未配置"}
                  </div>
                </div>
              </div>

              <div className="metric-box">
                <div className="k">飞书 / Telegram 推送</div>
                <div className="mono ecops-env-value" style={{ fontSize: 12 }}>
                  {env.feishu_status || "未配置"} / {env.telegram_status || "未配置"}
                </div>
              </div>

              <div className="metric-box">
                <div className="k">事件独立数据库（物理隔离）</div>
                <div className="mono muted ecops-env-sub" style={{ marginTop: 4 }}>
                  <div>BT: {dbs.BACKTEST || "-"}</div>
                  <div>DEMO/LIVE: 连续实录无会话割裂</div>
                </div>
              </div>
            </div>

            <div className="form-label" style={{ marginBottom: 4 }}>
              事件合约共享风控护栏（零马丁 / 零倍投）
            </div>
            <div className="risk-preview-grid">
              <div className="risk-kv">
                <span className="rk">日内硬熔断</span>
                <span className="rv">
                  -{((risk.daily_loss_limit_pct ?? 0.05) * 100).toFixed(1)}%
                </span>
              </div>
              <div className="risk-kv">
                <span className="rk">回撤自动半仓</span>
                <span className="rv">
                  ≥ {((risk.dd_half_size_pct ?? 0.09) * 100).toFixed(1)}%
                </span>
              </div>
              <div className="risk-kv">
                <span className="rk">全局在途风险上限</span>
                <span className="rv">
                  {((risk.max_global_open_risk_pct ?? 0.048) * 100).toFixed(1)}%
                </span>
              </div>
              <div className="risk-kv">
                <span className="rk">同窗并发 (5m / 15m)</span>
                <span className="rv">
                  {risk.max_concurrent_5m ?? 1} / {risk.max_concurrent_15m ?? 2}
                </span>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
