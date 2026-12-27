import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Segmented, SegOption } from "@/components/Segmented";
import { useOnActivated, useViewActive } from "@/components/viewActive";
import { apiGet, apiPost } from "@/lib/api";
import { JobSnapshot, trackJob } from "@/lib/jobs";
import { useEcMeta } from "@/lib/queries";
import { copyCliToClipboard, setActiveCli, showToast } from "@/lib/stores";
import { EventEvolutionResultCard } from "./ecevolution/EventEvolutionResultCard";
import { EventExperimentsCard } from "./ecevolution/EventExperimentsCard";
import { EventParamVersionsCard } from "./ecevolution/EventParamVersionsCard";
import {
  computeEventEvolutionCli,
  DEFAULT_EC_EVO_FORM,
  EventEvolutionFormState,
  EventEvolutionMode,
  EventEvolutionResult,
  EventExperimentItem,
  EventParamVersionItem,
  EventSettlementTrack,
  experimentToResult,
  parseIntStrict,
  validateEventEvolutionForm,
} from "./ecevolution/types";
import "./ecevolution/ecevolution.css";

const MODE_OPTIONS: SegOption<EventEvolutionMode>[] = [
  { value: "dual_horizon", label: "5m+15m 双周期联合验收" },
  { value: "single_horizon", label: "单周期 Optuna WFO" },
];

/**
 * EC View 3: 事件合约 Purged WFO 演进与版本审批台。
 * 对应旧版 view_event_evolution.js，并补齐历史实验记录 (/api/event/experiments) 展示与点击回看。
 */
export default function EventEvolutionView() {
  const isActive = useViewActive();
  const { data: ecMeta } = useEcMeta();

  const [form, setForm] = useState<EventEvolutionFormState>(DEFAULT_EC_EVO_FORM);
  const [submitting, setSubmitting] = useState(false);
  const [evoResult, setEvoResult] = useState<EventEvolutionResult | null>(null);
  const [selectedExpId, setSelectedExpId] = useState<string | null>(null);

  const cli = useMemo(() => computeEventEvolutionCli(form), [form]);

  // 仅当视图处于激活状态时同步全局顶栏 CLI，避免保活视图后台覆盖其他视图命令
  useEffect(() => {
    if (isActive) setActiveCli(cli);
  }, [isActive, cli]);

  const paramVersionsQuery = useQuery<EventParamVersionItem[], Error>({
    queryKey: ["ec-param-versions"],
    queryFn: () => apiGet<EventParamVersionItem[]>("/api/event/param-versions"),
  });

  const experimentsQuery = useQuery<EventExperimentItem[], Error>({
    queryKey: ["ec-experiments"],
    queryFn: () => apiGet<EventExperimentItem[]>("/api/event/experiments"),
  });

  useOnActivated(() => {
    setActiveCli(cli);
    paramVersionsQuery.refetch();
    experimentsQuery.refetch();
  });

  async function handleSubmit() {
    const errMsg = validateEventEvolutionForm(form);
    if (errMsg) {
      showToast(errMsg, "error");
      return;
    }

    const payload = {
      mode: form.mode,
      window_minutes: form.window_minutes,
      settlement_track: form.settlement_track,
      trials: parseIntStrict(form.trials) ?? 60,
      holdout_days: parseIntStrict(form.holdout_days) ?? 30,
      save_db: form.save_db,
    };

    setSubmitting(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/event/jobs/evolution", payload);
      trackJob(snap, {
        onDone: async (finalSnap) => {
          setSubmitting(false);
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            const res = finalSnap.result as EventEvolutionResult;
            setEvoResult(res);
            setSelectedExpId(res.experiment_id ?? null);
            await Promise.all([paramVersionsQuery.refetch(), experimentsQuery.refetch()]);
          }
        },
      });
    } catch (err: any) {
      setSubmitting(false);
      showToast(`启动演进失败: ${err?.message || "未知错误"}`, "error");
    }
  }

  function handleSelectExperiment(exp: EventExperimentItem) {
    setSelectedExpId(exp.experiment_id);
    setEvoResult(experimentToResult(exp));
  }

  const strategyId = ecMeta?.strategy_id || "ec_v1";
  const championLabel = ecMeta?.champion_preset?.label;

  return (
    <div className="lab-grid">
      {/* 左侧：演进流水线参数表单 */}
      <div className="card">
        <div className="card-header">
          <div className="card-title">🧬 事件合约 Purged WFO 演进</div>
          <span className="badge BACKTEST">{strategyId}</span>
        </div>
        <div className="card-body">
          {championLabel && (
            <div className="ec-evo-champion-hint">
              当前基准冠军：<strong>{championLabel}</strong>
            </div>
          )}

          <div className="form-group">
            <span className="form-label">演进流水线模式</span>
            <Segmented
              id="ec-evo-mode-seg"
              className="ec-evo-mode-seg"
              ariaLabel="演进流水线模式"
              value={form.mode}
              options={MODE_OPTIONS}
              onChange={(mode) => setForm((prev) => ({ ...prev, mode }))}
            />
          </div>

          {form.mode === "single_horizon" && (
            <div id="ec-evo-single-opts">
              <div className="form-row-2">
                <div className="form-group">
                  <label className="form-label" htmlFor="ec-evo-win">
                    事件窗口
                  </label>
                  <select
                    id="ec-evo-win"
                    value={form.window_minutes}
                    onChange={(e) =>
                      setForm((prev) => ({
                        ...prev,
                        window_minutes: Number(e.target.value) === 15 ? 15 : 5,
                      }))
                    }
                  >
                    <option value={5}>5m 事件合约</option>
                    <option value={15}>15m 事件合约</option>
                  </select>
                </div>
                <div className="form-group">
                  <label className="form-label" htmlFor="ec-evo-track">
                    结算轨道
                  </label>
                  <select
                    id="ec-evo-track"
                    value={form.settlement_track}
                    onChange={(e) =>
                      setForm((prev) => ({
                        ...prev,
                        settlement_track: e.target.value as EventSettlementTrack,
                      }))
                    }
                  >
                    <option value="SPOT_INDEX">SPOT_INDEX</option>
                    <option value="TWAP_60S">TWAP_60S</option>
                  </select>
                </div>
              </div>

              <div className="form-row-2">
                <div className="form-group">
                  <label className="form-label" htmlFor="ec-evo-trials">
                    Optuna 试验轮数
                  </label>
                  <input
                    type="number"
                    id="ec-evo-trials"
                    min={5}
                    max={200}
                    value={form.trials}
                    onChange={(e) => setForm((prev) => ({ ...prev, trials: e.target.value }))}
                  />
                </div>
                <div className="form-group">
                  <label className="form-label" htmlFor="ec-evo-holdout">
                    封存盲测天数
                  </label>
                  <input
                    type="number"
                    id="ec-evo-holdout"
                    min={7}
                    max={90}
                    value={form.holdout_days}
                    onChange={(e) =>
                      setForm((prev) => ({ ...prev, holdout_days: e.target.value }))
                    }
                  />
                </div>
              </div>
            </div>
          )}

          <div className="form-group">
            <label className="check-chip" style={{ width: "fit-content" }}>
              <input
                type="checkbox"
                id="ec-evo-save-db"
                checked={form.save_db}
                onChange={(e) => setForm((prev) => ({ ...prev, save_db: e.target.checked }))}
              />
              实验与通过版本写入 event_backtest.db
            </label>
          </div>

          <div className="form-group">
            <div className="form-label">
              <span>等效 CLI 命令预览</span>
              <button
                type="button"
                className="btn btn-sm"
                id="ec-evo-copy-cli"
                style={{ padding: "1px 6px" }}
                onClick={() => copyCliToClipboard(cli)}
              >
                复制
              </button>
            </div>
            <div className="cli-preview" id="ec-evo-cli-preview">
              {cli}
            </div>
          </div>

          <div className="ec-evo-submit-bar">
            <button
              type="button"
              className="btn btn-primary"
              id="ec-evo-submit"
              style={{ width: "100%", padding: 9 }}
              disabled={submitting}
              onClick={handleSubmit}
            >
              {submitting ? "⏳ WFO 演进运行中..." : "🧬 启动事件合约 WFO 演进"}
            </button>
          </div>
        </div>
      </div>

      {/* 右侧：验收结果 + 参数版本审批台 + 历史演进实验记录 */}
      <div className="report-stack">
        <EventEvolutionResultCard result={evoResult} />

        <EventParamVersionsCard
          versions={paramVersionsQuery.data ?? []}
          isLoading={paramVersionsQuery.isFetching}
          error={paramVersionsQuery.error}
          onRefresh={() => paramVersionsQuery.refetch()}
        />

        <EventExperimentsCard
          experiments={experimentsQuery.data ?? []}
          selectedId={selectedExpId}
          isLoading={experimentsQuery.isFetching}
          error={experimentsQuery.error}
          onRefresh={() => experimentsQuery.refetch()}
          onSelect={handleSelectExperiment}
        />
      </div>
    </div>
  );
}
