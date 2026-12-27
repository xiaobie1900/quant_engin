import type { InspectorSelection, SnapshotItem } from "./types";

const CYCLE_COLORS: Record<string, string> = {
  BREAKOUT: "#089981",
  TIGHT_CHANNEL: "#10b981",
  BROAD_CHANNEL: "#3b82f6",
  TRADING_RANGE: "#f59e0b",
  BARBWIRE: "#ef4444",
};

interface Props {
  selection: InspectorSelection | null;
  activeSnapshot: SnapshotItem | null;
  width?: number;
}

/** 右侧决策检查器 + 1H KeyZones / 单周期 Brooks 状态快照。 */
export function DecisionInspector({ selection, activeSnapshot, width }: Props) {
  const isSingleTf = Boolean(activeSnapshot?.indicators?.brooks_cycle);
  const ind = activeSnapshot?.indicators;
  const htfZones = activeSnapshot?.htf_zones ?? [];

  return (
    <aside
      className="inspector-pane"
      id="inspector-pane"
      style={width ? { width: `${width}px` } : undefined}
    >
      <div className="inspector-section-title">决策检查器 (Decision Inspector)</div>

      <div id="inspector-detail">
        {!selection && (
          <div className="rationale-card">
            <div className="muted">
              点击下方任意交易、信号、委托或实验行，自动定位 K 线并还原当时的 1H 支撑阻力带与中文决策理由。
            </div>
          </div>
        )}

        {selection?.type === "trade" && <TradeInspector trade={selection.trade} snap={selection.snapshot} />}
        {selection?.type === "signal" && <SignalInspector signal={selection.signal} snap={selection.snapshot} />}
        {selection?.type === "order" && <OrderInspector order={selection.order} />}
        {selection?.type === "experiment" && <ExperimentInspector experiment={selection.experiment} />}
      </div>

      <div className="inspector-section-title" style={{ marginTop: 6 }}>
        1H KeyZones 快照
      </div>

      <div id="zones-list">
        {isSingleTf && ind && (
          <div
            className="zone-pill"
            style={{
              borderLeft: `4px solid ${CYCLE_COLORS[ind.brooks_cycle || "TRADING_RANGE"] || "#64748b"}`,
            }}
          >
            Always-In: {ind.always_in || "NEUTRAL"} | 周期: {ind.brooks_cycle || "TRADING_RANGE"} | EMA20:{" "}
            {ind.ema20 ? Number(ind.ema20).toFixed(2) : "-"} | H{ind.h_count || 0}/L{ind.l_count || 0}
          </div>
        )}

        {htfZones.length > 0 ? (
          htfZones.map((z, idx) => {
            const isRes = (z.role || "").includes("RESISTANCE");
            return (
              <div key={idx} className={`zone-pill ${isRes ? "res" : "sup"}`}>
                {z.role} [{Number(z.low).toFixed(2)} - {Number(z.high).toFixed(2)}] 强度:{z.strength}
                {z.flipped ? " (S/R翻转)" : ""}
              </div>
            );
          })
        ) : !isSingleTf ? (
          <div className="muted" style={{ fontSize: 12 }}>
            当前快照无 1H 关键区
          </div>
        ) : null}
      </div>
    </aside>
  );
}

function TradeInspector({
  trade: t,
  snap,
}: {
  trade: Extract<InspectorSelection, { type: "trade" }>["trade"];
  snap: SnapshotItem | null;
}) {
  const entrySummary = t.entry_rationale?.signal?.summary || "无详细开仓理由记录";
  const slSummary = t.entry_rationale?.stop_loss?.summary || "-";
  const tpSummary = t.entry_rationale?.take_profit?.summary || "-";
  const exitSummary = t.exit_rationale?.summary || t.close_reason;
  const sbScore = t.entry_rationale?.signal_bar_score ?? "-";
  const pnlCls = Number(t.net_pnl) >= 0 ? "pos" : "neg";
  const hasRoi =
    t.margin_roi_pct !== null && t.margin_roi_pct !== undefined && !Number.isNaN(Number(t.margin_roi_pct));
  const roiVal = hasRoi ? Number(t.margin_roi_pct) : null;
  const roiCls = roiVal !== null ? (roiVal >= 0 ? "pos" : "neg") : "muted";
  const roiDetail =
    roiVal !== null
      ? `${roiVal >= 0 ? "+" : ""}${roiVal.toFixed(2)}%${
          t.margin_used ? ` (保证金 ${t.margin_used} U · ${t.leverage || "5"}x)` : ""
        }`
      : "-";

  return (
    <>
      <div className="rationale-card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span className="mono" style={{ fontWeight: 700 }}>
            {t.position_id}
          </span>
          <span className={`badge ${t.side}`}>
            {t.side} · {t.open_scenario}
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">策略 / 周期</span>
          <span className="v mono">
            {t.strategy_id || "pa_v1_mvp"} · {t.timeframe_pair || "5m+1h"}
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">实现 R / 盈亏</span>
          <span className={`v num ${pnlCls}`}>
            {Number(t.realized_r) >= 0 ? "+" : ""}
            {Number(t.realized_r).toFixed(2)}R ({Number(t.net_pnl).toFixed(2)} U, 费{" "}
            {Number(t.fee_r_cost || 0).toFixed(2)}R)
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">保证金收益率</span>
          <span className={`v num ${roiCls}`}>{roiDetail}</span>
        </div>
        <div className="rationale-row">
          <span className="k">MFE / MAE</span>
          <span className="v num">
            +{Number(t.mfe_r).toFixed(2)}R / {Number(t.mae_r).toFixed(2)}R
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">信号评分</span>
          <span className="v mono">
            {String(sbScore)} · 状态 {snap ? snap.regime : "-"}
          </span>
        </div>
      </div>

      <div className="rationale-box">
        <div style={{ fontSize: 11, fontWeight: 700, marginBottom: 3, color: "var(--accent)" }}>
          开仓决策理由
        </div>
        <div>{entrySummary}</div>
        <div className="muted" style={{ marginTop: 4, fontSize: 11 }}>
          止损: {slSummary} | 止盈: {tpSummary}
        </div>
      </div>

      <div className="rationale-box exit">
        <div style={{ fontSize: 11, fontWeight: 700, marginBottom: 3, color: "var(--warn-amber)" }}>
          平仓归因 ({t.close_reason})
        </div>
        <div>{exitSummary}</div>
      </div>
    </>
  );
}

function SignalInspector({
  signal: s,
  snap,
}: {
  signal: Extract<InspectorSelection, { type: "signal" }>["signal"];
  snap: SnapshotItem | null;
}) {
  const sigSummary = s.signal_rationale?.signal?.summary || s.plan?.notes || "-";
  const slSummary = s.signal_rationale?.stop_loss?.summary || "-";
  const tpSummary = s.signal_rationale?.take_profit?.summary || "-";

  return (
    <>
      <div className="rationale-card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span className="mono" style={{ fontWeight: 700 }}>
            {s.signal_id}
          </span>
          <span className={`badge ${s.risk_decision}`}>{s.risk_decision}</span>
        </div>
        <div className="rationale-row">
          <span className="k">策略 / 周期</span>
          <span className="v mono">
            {s.strategy_id || "pa_v1_mvp"} · {s.timeframe_pair || "5m+1h"}
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">场景 / 状态</span>
          <span className="v">
            {s.scenario_tag} · {snap ? snap.regime : "-"}
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">拒绝原因</span>
          <span className="v neg">{s.reject_reason || "-"}</span>
        </div>
      </div>

      <div className="rationale-box">
        <div style={{ fontSize: 11, fontWeight: 700, marginBottom: 3, color: "var(--accent)" }}>
          信号触发理由
        </div>
        <div>{sigSummary}</div>
        <div className="muted" style={{ marginTop: 4, fontSize: 11 }}>
          止损规划: {slSummary}
          <br />
          止盈规划: {tpSummary}
        </div>
      </div>
    </>
  );
}

function OrderInspector({ order: o }: { order: Extract<InspectorSelection, { type: "order" }>["order"] }) {
  const usdtDetail =
    o.notional_usdt !== null && o.notional_usdt !== undefined
      ? `${Number(o.notional_usdt).toFixed(2)} U (币本位 ${o.quantity})`
      : `${o.quantity}`;

  return (
    <div className="rationale-card">
      <div className="rationale-row">
        <span className="k">委托 ID</span>
        <span className="v mono">{o.client_order_id}</span>
      </div>
      <div className="rationale-row">
        <span className="k">用途 / 类型</span>
        <span className="v mono">
          {o.purpose} / {o.order_type}
        </span>
      </div>
      <div className="rationale-row">
        <span className="k">数量 (U)</span>
        <span className="v num">{usdtDetail}</span>
      </div>
      <div className="rationale-row">
        <span className="k">触发码</span>
        <span className="v mono">{o.reason_code || "-"}</span>
      </div>
      <div className="rationale-row">
        <span className="k">订单理由</span>
        <span className="v">{o.reason_detail || "-"}</span>
      </div>
    </div>
  );
}

function ExperimentInspector({
  experiment: e,
}: {
  experiment: Extract<InspectorSelection, { type: "experiment" }>["experiment"];
}) {
  const checks = e.gate_report?.checks ?? [];

  return (
    <>
      <div className="rationale-card">
        <div className="rationale-row">
          <span className="k">实验 ID</span>
          <span className="v mono">{e.experiment_id}</span>
        </div>
        <div className="rationale-row">
          <span className="k">策略 / 周期</span>
          <span className="v mono">
            {e.strategy_id} / {e.timeframe_pair}
          </span>
        </div>
        <div className="rationale-row">
          <span className="k">闸门状态</span>
          <span className="v">
            <span className={`badge ${e.gate_passed ? "PASS" : "FAIL"}`}>{e.status}</span>
          </span>
        </div>
      </div>

      <div className="rationale-box">
        <div style={{ fontSize: 11, fontWeight: 700, marginBottom: 3 }}>4 道防过拟合闸门明细</div>
        {checks.length > 0 ? (
          checks.map((c, idx) => (
            <div key={idx} style={{ marginTop: 4 }}>
              <span className={`badge ${c.passed ? "OK" : "FAIL"}`}>{c.passed ? "OK" : "FAIL"}</span>{" "}
              <span className="mono">{c.name}</span>: {c.detail}
            </div>
          ))
        ) : (
          <div className="muted">无明细</div>
        )}
      </div>

      <div className="rationale-card">
        <div style={{ fontSize: 11, fontWeight: 700, color: "var(--text-secondary)" }}>核心参数快照</div>
        <div className="mono" style={{ fontSize: 11, wordBreak: "break-all" }}>
          {JSON.stringify(e.params ?? {})}
        </div>
      </div>
    </>
  );
}
