import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useOnActivated } from "@/components/viewActive";
import { apiPost } from "@/lib/api";
import { trackJob, type JobSnapshot } from "@/lib/jobs";
import { useEcMeta } from "@/lib/queries";
import { setActiveCli, showToast, useUiStore } from "@/lib/stores";
import { EventBacktestConfigForm } from "./ecbacktest/EventBacktestConfigForm";
import { EventBacktestReportPanel } from "./ecbacktest/EventBacktestReportPanel";
import {
  buildChampionEventBacktestForm,
  buildDefaultEventBacktestForm,
  computeEventBacktestCli,
} from "./ecbacktest/cli";
import type {
  EventBacktestFormState,
  EventBacktestReportPayload,
  EventMetaResponse,
} from "./ecbacktest/types";
import "./ecbacktest/ecbacktest.css";

function validateForm(form: EventBacktestFormState): string | null {
  if (!form.symbols.length) return "请至少选择一个交易币种";
  if (!Number.isInteger(form.days) || form.days < 3 || form.days > 365) {
    return "评估窗口天数必须在 3 ~ 365 之间";
  }
  if (!Number.isFinite(form.initial_equity) || form.initial_equity <= 0 || form.initial_equity > 10_000_000) {
    return "初始资金必须在 1 ~ 10,000,000 USDT 之间";
  }
  if (form.horizon_mode !== "15m") {
    if (!Number.isFinite(form.min_prob_5m) || form.min_prob_5m < 0.5 || form.min_prob_5m > 0.85) {
      return "5m 胜率门槛必须在 0.50 ~ 0.85 之间";
    }
    if (!Number.isFinite(form.stake_pct_5m) || form.stake_pct_5m < 0.002 || form.stake_pct_5m > 0.1) {
      return "5m 单笔仓位比例必须在 0.002 ~ 0.10 之间";
    }
  }
  if (form.horizon_mode !== "5m") {
    if (!Number.isFinite(form.min_prob_15m) || form.min_prob_15m < 0.5 || form.min_prob_15m > 0.85) {
      return "15m 胜率门槛必须在 0.50 ~ 0.85 之间";
    }
    if (!Number.isFinite(form.stake_pct_15m) || form.stake_pct_15m < 0.002 || form.stake_pct_15m > 0.1) {
      return "15m 单笔仓位比例必须在 0.002 ~ 0.10 之间";
    }
  }
  return null;
}

export default function EventBacktestView() {
  const navigate = useNavigate();
  const { data: meta } = useEcMeta() as { data?: EventMetaResponse };

  const [form, setForm] = useState<EventBacktestFormState>(() => buildDefaultEventBacktestForm(meta));
  const [resetTick, setResetTick] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [report, setReport] = useState<EventBacktestReportPayload | null>(null);
  const metaHydratedRef = useRef(false);

  // 首次拿到 /api/event/meta 时，从后端同步默认币种与共享风控参数（不覆盖用户后续修改）
  useEffect(() => {
    if (!meta || metaHydratedRef.current) return;
    metaHydratedRef.current = true;
    setForm((prev) => ({
      ...prev,
      symbols: meta.symbols && meta.symbols.length > 0 ? [...meta.symbols] : prev.symbols,
      max_concurrent_5m: meta.champion_preset?.shared_risk?.max_concurrent_5m ?? prev.max_concurrent_5m,
      max_concurrent_15m: meta.champion_preset?.shared_risk?.max_concurrent_15m ?? prev.max_concurrent_15m,
      daily_loss_limit_pct: meta.champion_preset?.shared_risk?.daily_loss_limit_pct ?? prev.daily_loss_limit_pct,
      dd_half_size_pct: meta.champion_preset?.shared_risk?.dd_half_size_pct ?? prev.dd_half_size_pct,
    }));
  }, [meta]);

  const cli = useMemo(() => computeEventBacktestCli(form), [form]);

  // 视图保活期间，每次重新切回本视图或参数变化时同步顶栏 CLI
  useOnActivated(() => {
    setActiveCli(cli);
  });
  useEffect(() => {
    setActiveCli(cli);
  }, [cli]);

  const handlePatch = (patch: Partial<EventBacktestFormState>) => {
    setForm((prev) => ({ ...prev, ...patch }));
  };

  const handleLoadChampion = () => {
    setForm((prev) => buildChampionEventBacktestForm(meta, prev));
    setResetTick((n) => n + 1);
    const presetLabel = meta?.champion_preset?.preset_id || meta?.champion_preset?.label || "双周期冠军预设";
    showToast(`已加载双周期冠军预设 ${presetLabel}`, "success");
  };

  const handleSubmit = async () => {
    const errMsg = validateForm(form);
    if (errMsg) {
      showToast(errMsg, "error");
      return;
    }
    setSubmitting(true);
    try {
      const snap = await apiPost<JobSnapshot>("/api/event/jobs/backtest", form);
      trackJob(snap, {
        onDone: (finalSnap) => {
          setSubmitting(false);
          if (finalSnap.status === "SUCCEEDED" && finalSnap.result) {
            setReport(finalSnap.result as EventBacktestReportPayload);
          }
        },
      });
    } catch (err: any) {
      setSubmitting(false);
      showToast(`提交事件合约回测失败: ${err?.message || "未知错误"}`, "error");
    }
  };

  const handleJumpToReview = (runId: string) => {
    useUiStore.getState().requestReviewJump({ runId, envMode: "BACKTEST" });
    navigate("/ec/review");
  };

  return (
    <div className="lab-grid ec-bt-view">
      <EventBacktestConfigForm
        meta={meta}
        form={form}
        cli={cli}
        submitting={submitting}
        resetTick={resetTick}
        onChange={handlePatch}
        onLoadChampion={handleLoadChampion}
        onSubmit={handleSubmit}
      />
      <EventBacktestReportPanel report={report} onJumpToReview={handleJumpToReview} />
    </div>
  );
}
