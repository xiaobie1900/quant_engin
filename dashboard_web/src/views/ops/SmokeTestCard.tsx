import { useEffect, useState } from "react";
import { apiPost } from "@/lib/api";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { showToast } from "@/lib/stores";

interface SmokeStep {
  step: number;
  name: string;
  status: string;
  detail: string;
  duration_ms?: number | null;
}

const DEFAULT_STEPS: SmokeStep[] = [
  { step: 1, name: "鉴权与账户权益查询", status: "PENDING", detail: "等待执行", duration_ms: null },
  { step: 2, name: "持仓与挂单查询", status: "PENDING", detail: "等待执行", duration_ms: null },
  { step: 3, name: "挂 90% 现价安全限价单", status: "PENDING", detail: "等待执行", duration_ms: null },
  { step: 4, name: "openOrders 挂单核验", status: "PENDING", detail: "等待执行", duration_ms: null },
  { step: 5, name: "自动撤单清理", status: "PENDING", detail: "等待执行", duration_ms: null },
];

interface Props {
  symbols: string[];
}

/** Card 2: 模拟盘 API 5 步冒烟测试 */
export function SmokeTestCard({ symbols }: Props) {
  const [symbol, setSymbol] = useState<string>(symbols[0] || "BTCUSDT");
  const [running, setRunning] = useState(false);
  const [steps, setSteps] = useState<SmokeStep[]>(DEFAULT_STEPS);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // 元数据加载完成后，若当前选中标的为空或不在列表中则同步为首个标的
  useEffect(() => {
    if (symbols.length > 0 && !symbols.includes(symbol)) {
      setSymbol(symbols[0]);
    }
  }, [symbols, symbol]);

  const handleRun = async () => {
    const targetSymbol = symbol || symbols[0] || "BTCUSDT";
    setRunning(true);
    setSteps(DEFAULT_STEPS);
    setErrorMsg(null);
    try {
      const snap = await apiPost<JobSnapshot>("/api/jobs/smoke-test", { symbol: targetSymbol });
      trackJob(snap, {
        onDone: (finalSnap) => {
          setRunning(false);
          const resultSteps: SmokeStep[] | undefined = finalSnap.result?.steps;
          if (finalSnap.status === "SUCCEEDED" && resultSteps) {
            setSteps(resultSteps);
            setErrorMsg(null);
          } else {
            setSteps(resultSteps || DEFAULT_STEPS);
            setErrorMsg(finalSnap.error || "冒烟测试失败");
          }
        },
      });
    } catch (err: any) {
      setRunning(false);
      showToast(`冒烟测试提交失败: ${err.message}`, "error");
    }
  };

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🩺 模拟盘 API 5 步冒烟测试</div>
        <div className="ops-header-actions">
          <select
            aria-label="冒烟测试标的"
            value={symbol}
            onChange={(e) => setSymbol(e.target.value)}
            style={{ padding: "4px 8px" }}
          >
            {(symbols.length > 0 ? symbols : ["BTCUSDT"]).map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={running}
            onClick={() => void handleRun()}
          >
            {running ? "⏳ 测试中..." : "▶ 运行 5 步测试"}
          </button>
        </div>
      </div>
      <div className="card-body">
        {steps.map((s) => (
          <div key={s.step} className="smoke-step">
            <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
              <span className={`badge ${s.status}`}>
                {s.step}. {s.status}
              </span>
              <div style={{ minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 12 }}>{s.name}</div>
                <div
                  className="muted mono"
                  style={{ fontSize: 11, overflow: "hidden", textOverflow: "ellipsis" }}
                >
                  {s.detail}
                </div>
              </div>
            </div>
            <span className="mono muted" style={{ fontSize: 11, flexShrink: 0 }}>
              {s.duration_ms !== null && s.duration_ms !== undefined ? `${s.duration_ms}ms` : ""}
            </span>
          </div>
        ))}
        {errorMsg && (
          <div className="rationale-box exit" style={{ marginTop: 8, color: "var(--bear-red)" }}>
            {errorMsg}
          </div>
        )}
      </div>
    </div>
  );
}
