import { useEffect, useMemo, useState } from "react";
import { Segmented, SegOption } from "@/components/Segmented";
import { copyCliToClipboard } from "@/lib/stores";
import {
  PA_V21_SETUP_KEYS,
  RISK_LEVEL_BADGE,
  formatCap,
  formatPct,
  hasPaV21,
  isSingleTfStrategy,
  needsCtxTf,
} from "./cli";
import type { BacktestFormState, BacktestMode, DataMode, RiskLevel, WorkbenchMeta } from "./types";

const DAY_PRESETS: Array<{ value: number | null; label: string }> = [
  { value: null, label: "全部缓存" },
  { value: 7, label: "7天" },
  { value: 30, label: "30天" },
  { value: 60, label: "60天" },
  { value: 90, label: "90天" },
  { value: 180, label: "180天" },
  { value: 365, label: "365天" },
];

const SINGLE_TF_PRESETS: Array<{ exec: string; label: string }> = [
  { exec: "", label: "🏆 配置默认(多周期)" },
  { exec: "4h,1d", label: "4h+1d" },
  { exec: "5m,15m", label: "5m+15m" },
  { exec: "15m,1h", label: "15m+1h" },
  { exec: "4h", label: "4h" },
  { exec: "1h", label: "1h" },
  { exec: "15m", label: "15m" },
];

const DUAL_TF_PRESETS: Array<{ exec: string; ctx: string; label: string }> = [
  { exec: "15m", ctx: "1h", label: "15m+1h" },
  { exec: "15m", ctx: "4h", label: "15m+4h" },
  { exec: "5m", ctx: "1h", label: "5m+1h" },
];

interface Props {
  meta?: WorkbenchMeta | null;
  metaLoading: boolean;
  state: BacktestFormState;
  cli: string;
  submitting: boolean;
  onChange: (updater: (prev: BacktestFormState) => BacktestFormState) => void;
  onLoadChampion: () => void;
  onSubmit: () => void;
}

export function BacktestConfigForm({
  meta,
  metaLoading,
  state,
  cli,
  submitting,
  onChange,
  onLoadChampion,
  onSubmit,
}: Props) {
  const strategies = useMemo(
    () => meta?.strategies ?? ["pa_v1_mvp", "pa_v2", "pa_v2.1"],
    [meta?.strategies],
  );
  const configuredSymbols = useMemo(
    () => (meta?.symbols ?? []).map((s) => s.symbol),
    [meta?.symbols],
  );
  const allExecTfs = useMemo(
    () => meta?.exec_timeframes ?? ["5m", "15m", "30m", "1h", "4h", "1d"],
    [meta?.exec_timeframes],
  );
  const allCtxTfs = useMemo(
    () => meta?.ctx_timeframes ?? ["1h", "4h", "1d"],
    [meta?.ctx_timeframes],
  );

  const showCtx = needsCtxTf(state, meta);
  const showPaProfile = hasPaV21(state);
  const isRefresh = state.data_mode === "refresh";

  // 输入框本地文本态，避免在输入/清空数字时被立即强行覆写
  const [equityText, setEquityText] = useState(String(state.initial_equity));
  const [daysText, setDaysText] = useState(state.days != null ? String(state.days) : "");

  useEffect(() => {
    setEquityText(String(state.initial_equity));
  }, [state.initial_equity]);

  useEffect(() => {
    setDaysText(state.days != null ? String(state.days) : "");
  }, [state.days]);

  const selectedExecTfs = useMemo(
    () =>
      state.exec_tf
        ? state.exec_tf
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean)
        : [],
    [state.exec_tf],
  );

  // 动态构造风控与 PA_V2.1 分段选项（顺序来自 /api/workbench/meta）
  const riskOptions: SegOption<RiskLevel>[] = useMemo(() => {
    const order = meta?.risk_preset_order ?? ["conservative", "moderate", "aggressive"];
    const base: SegOption<RiskLevel>[] = [
      {
        value: "",
        label: "🏆 冠军风控",
        title: "不传 --risk-level，使用 YAML 策略级冠军风控（分数凯利 + 单品种无限多单并发）",
      },
    ];
    for (const key of order) {
      const b = RISK_LEVEL_BADGE[key];
      const preset = meta?.risk_presets?.[key];
      const short = preset?.short_label || b?.short || key;
      base.push({
        value: key as RiskLevel,
        label: `${b?.icon ?? ""} ${short}`.trim(),
        title: preset?.description,
      });
    }
    return base;
  }, [meta?.risk_preset_order, meta?.risk_presets]);

  const paProfileOptions: SegOption<RiskLevel>[] = useMemo(() => {
    const order = meta?.strategy_profile_order ?? ["conservative", "moderate", "aggressive"];
    const base: SegOption<RiskLevel>[] = [
      {
        value: "",
        label: "🏆 V2冠军快照",
        title: "使用 YAML active_snapshots V2 无限多单并发冠军快照",
      },
    ];
    for (const key of order) {
      const b = RISK_LEVEL_BADGE[key];
      const prof = meta?.strategy_profiles?.["pa_v2.1"]?.[key];
      const short = prof?.short_label || b?.short || key;
      base.push({
        value: key as RiskLevel,
        label: `${b?.icon ?? ""} ${short}`.trim(),
        title: prof?.description,
      });
    }
    return base;
  }, [meta?.strategy_profile_order, meta?.strategy_profiles]);

  const modeOptions: SegOption<BacktestMode>[] = [
    { value: "single", label: "单策略回测" },
    { value: "compare", label: "同场 A/B 对比" },
  ];

  // 单周期模式下的 YAML 分品种多周期提示
  const singleTfHint = useMemo(() => {
    if (showCtx) return "";
    if (state.exec_tf) {
      return `自定义多周期并发覆盖: 所有选中标的均运行 [${state.exec_tf}]（清空勾选即恢复 YAML 分品种默认）`;
    }
    const multiMap = meta?.strategy_exec_tfs_multi ?? {};
    const tfMap = meta?.strategy_exec_tfs ?? {};
    const pairs = state.symbols
      .map((sym) => {
        const key = `${state.strategy}:${sym}`;
        const multi = multiMap[key];
        if (Array.isArray(multi) && multi.length > 0) {
          return `${sym}:[${multi.join(",")}]`;
        }
        const mapped = tfMap[key];
        return mapped ? `${sym}:${mapped}` : null;
      })
      .filter(Boolean);
    return pairs.length
      ? `🏆 YAML 冠军多周期: ${pairs.join(" / ")}`
      : "已消除大周期依赖 · 支持多周期轨道并行";
  }, [showCtx, state.exec_tf, state.symbols, state.strategy, meta]);

  // 风控预览数据
  const riskPreview = useMemo(() => {
    const presets = meta?.risk_presets ?? {};
    const preset = state.risk_level ? presets[state.risk_level] : null;
    const stratKey =
      state.mode === "single"
        ? state.strategy
        : hasPaV21(state)
          ? "pa_v2.1"
          : state.compareStrategies[0];
    const stratDefaultRisk = (stratKey ? meta?.strategy_risks?.[stratKey] : undefined) ?? meta?.risk ?? {};
    const p = preset?.params ?? stratDefaultRisk;
    const isKelly = Boolean(p.sizing_mode && p.sizing_mode !== "fixed");

    let badge = "默认";
    if (isKelly) {
      badge = `凯利 f=${p.kelly_fraction} / ${p.max_leverage}x`;
    } else if (p.risk_per_trade_pct) {
      badge = `${(Number(p.risk_per_trade_pct) * 100).toFixed(2)}% / ${p.max_leverage}x`;
    }

    const desc =
      preset?.description ||
      (isKelly
        ? `YAML ${stratKey} 冠军风控：分数凯利 + 无限多单并发（由组合与相关性总风险上限兜底）`
        : `YAML ${stratKey || "全局"} 默认风控参数`);

    const sizingVal = isKelly
      ? `凯利 ${formatPct(p.kelly_min_risk_pct, 1)}~${formatPct(p.kelly_max_risk_pct, 1)}`
      : `固定 ${formatPct(p.risk_per_trade_pct, 2)}`;
    const ddThrottle =
      Number(p.drawdown_reduce_threshold_pct) > 0
        ? `${formatPct(p.drawdown_reduce_threshold_pct, 0)}降仓`
        : "关闭";

    return { p, badge, desc, sizingVal, ddThrottle };
  }, [meta, state.risk_level, state.mode, state.strategy, state.compareStrategies]);

  // PA_V2.1 底层参数预览数据
  const paPreview = useMemo(() => {
    const profiles = meta?.strategy_profiles?.["pa_v2.1"] ?? {};
    if (!state.strategy_level) {
      const champ = meta?.pa_champion;
      const cp = champ?.params ?? {};
      const badge = cp.swing_target_r
        ? `${cp.entry_order_mode || "limit_pullback"} / ${cp.swing_target_r}R`
        : "V2 冠军快照";
      const enabledCount =
        champ?.enabled_setup_count ?? PA_V21_SETUP_KEYS.filter((k) => Boolean(cp[k])).length;
      const totalCount = champ?.total_setup_count ?? PA_V21_SETUP_KEYS.length;
      const verTag = champ?.active_version?.version_id
        ? ` · 已入库版本 ${champ.active_version.version_id}（已归档旧版 ${champ.archived_version_count || 0} 条）`
        : "";
      return {
        isChampion: true as const,
        badge,
        label: champ?.label || "V2 冠军快照",
        verTag,
        enabledCount,
        totalCount,
        cp,
      };
    }
    const prof = profiles[state.strategy_level];
    const p = prof?.params;
    const badge = p ? `CLV≥${p.signal_bar_clv_min} / ${p.swing_target_r}R` : state.strategy_level;
    const enabledCount = p ? PA_V21_SETUP_KEYS.filter((k) => Boolean(p[k])).length : 0;
    return {
      isChampion: false as const,
      badge,
      description: prof?.description || "",
      enabledCount,
      totalCount: PA_V21_SETUP_KEYS.length,
      p,
    };
  }, [meta, state.strategy_level]);

  const handleModeChange = (mode: BacktestMode) => {
    onChange((prev) => {
      const next: BacktestFormState = { ...prev, mode };
      // 切入需要 ctx_tf 的模式时，若 exec_tf 含多周期逗号列表则归一为首项，防止下拉框失步
      if (needsCtxTf(next, meta) && next.exec_tf.includes(",")) {
        next.exec_tf = next.exec_tf.split(",")[0]?.trim() || "15m";
      }
      return next;
    });
  };

  const handleStrategyChange = (nextStrat: string) => {
    const sMeta = meta?.pa_strategy_meta?.[nextStrat];
    onChange((prev) => {
      if (isSingleTfStrategy(nextStrat, meta)) {
        return { ...prev, strategy: nextStrat, exec_tf: "" };
      }
      const recExec = sMeta?.default_exec_tf || (nextStrat === "pa_v1_mvp" ? "5m" : "15m");
      const recCtx = sMeta?.default_ctx_tf || "1h";
      return { ...prev, strategy: nextStrat, exec_tf: recExec, ctx_tf: recCtx };
    });
  };

  const handleCompareToggle = (stratId: string, checked: boolean) => {
    onChange((prev) => {
      const nextSet = new Set(prev.compareStrategies);
      if (checked) nextSet.add(stratId);
      else nextSet.delete(stratId);
      const nextCompare = strategies.filter((s) => nextSet.has(s));
      const next: BacktestFormState = { ...prev, compareStrategies: nextCompare };
      if (needsCtxTf(next, meta) && next.exec_tf.includes(",")) {
        next.exec_tf = next.exec_tf.split(",")[0]?.trim() || "15m";
      }
      return next;
    });
  };

  const handleSymbolToggle = (sym: string, checked: boolean) => {
    onChange((prev) => {
      const nextSet = new Set(prev.symbols);
      if (checked) nextSet.add(sym);
      else nextSet.delete(sym);
      return { ...prev, symbols: configuredSymbols.filter((s) => nextSet.has(s)) };
    });
  };

  const handleMultiTfToggle = (tf: string, checked: boolean) => {
    onChange((prev) => {
      const cur = prev.exec_tf
        ? prev.exec_tf
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean)
        : [];
      const nextSet = new Set(cur);
      if (checked) nextSet.add(tf);
      else nextSet.delete(tf);
      const ordered = allExecTfs.filter((t) => nextSet.has(t));
      return { ...prev, exec_tf: ordered.join(",") };
    });
  };

  const handleDataModeChange = (nextMode: DataMode) => {
    onChange((prev) => ({
      ...prev,
      data_mode: nextMode,
      days: nextMode === "refresh" && !prev.days ? 90 : prev.days,
    }));
  };

  const handleDaysInput = (raw: string) => {
    setDaysText(raw);
    const trimmed = raw.trim();
    if (!trimmed) {
      onChange((prev) => ({ ...prev, days: null }));
      return;
    }
    const num = Math.floor(Number(trimmed));
    if (Number.isFinite(num) && num >= 1) {
      const clamped = Math.min(3650, num);
      onChange((prev) => ({ ...prev, days: clamped }));
    }
  };

  const handleDaysBlur = () => {
    if (isRefresh && !state.days) {
      onChange((prev) => ({ ...prev, days: 90 }));
      setDaysText("90");
    } else {
      setDaysText(state.days != null ? String(state.days) : "");
    }
  };

  const handleEquityInput = (raw: string) => {
    setEquityText(raw);
    const num = Number(raw);
    if (Number.isFinite(num) && num > 0) {
      onChange((prev) => ({ ...prev, initial_equity: num }));
    }
  };

  const daysLabel = isRefresh
    ? "全量重拉天数 (--refresh --days)"
    : state.days
      ? `回测时间范围：最近 ${state.days} 天 (--days ${state.days})`
      : "回测时间范围：全部本地缓存 (可输入最近 N 天)";

  const stratSummary =
    meta?.pa_strategy_meta?.[state.strategy]?.summary ||
    `永续合约价格行为策略 (${state.strategy})`;

  const champBtnTitle = meta?.pa_champion?.label
    ? `一键选中 ${meta.pa_champion.label}（${meta.pa_champion.symbols?.length ?? configuredSymbols.length}标的 + 分品种多周期 + 分数凯利无限多单 + 冠军快照）`
    : "一键选中 PA_V2.1 冠军参数（全标的 + 分品种多周期 + 分数凯利无限多单 + 冠军快照）";

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🧪 回测实验参数配置</div>
        <button
          type="button"
          className="btn btn-sm"
          id="bt-load-champ"
          title={champBtnTitle}
          onClick={onLoadChampion}
          disabled={metaLoading}
        >
          🏆 冠军预设
        </button>
      </div>

      <div className="card-body">
        {/* 运行模式 */}
        <div className="form-group">
          <span className="form-label">运行模式</span>
          <Segmented
            id="bt-mode-seg"
            className="bt-seg-full"
            value={state.mode}
            options={modeOptions}
            onChange={handleModeChange}
            ariaLabel="运行模式"
          />
        </div>

        {/* 单策略选择 */}
        {state.mode === "single" ? (
          <div className="form-group" id="bt-single-strategy-group">
            <label className="form-label" htmlFor="bt-strategy-sel">
              策略选择
            </label>
            <select
              id="bt-strategy-sel"
              value={state.strategy}
              onChange={(e) => handleStrategyChange(e.target.value)}
            >
              {strategies.map((s) => (
                <option key={s} value={s}>
                  {meta?.pa_strategy_meta?.[s]?.label || s}
                </option>
              ))}
            </select>
            <div className="risk-preview-card" id="bt-strategy-summary" style={{ marginTop: 6 }}>
              <div className="risk-preview-desc">{stratSummary}</div>
            </div>
          </div>
        ) : (
          <div className="form-group" id="bt-compare-strategy-group">
            <span className="form-label">A/B 对比策略（多选）</span>
            <div className="chip-group">
              {strategies.map((s) => (
                <label key={s} className="check-chip">
                  <input
                    type="checkbox"
                    className="bt-cmp-strat"
                    value={s}
                    checked={state.compareStrategies.includes(s)}
                    onChange={(e) => handleCompareToggle(s, e.target.checked)}
                  />{" "}
                  {s}
                </label>
              ))}
            </div>
          </div>
        )}

        {/* 交易对多选 */}
        <div className="form-group">
          <div className="form-label">
            <span>交易对多选（含加密 + 贵金属）</span>
            <button
              type="button"
              className="btn btn-sm"
              id="bt-sym-all"
              style={{ padding: "1px 6px", minHeight: 24 }}
              onClick={() => onChange((prev) => ({ ...prev, symbols: [...configuredSymbols] }))}
              disabled={configuredSymbols.length === 0}
            >
              全选 {configuredSymbols.length || 4} 标的
            </button>
          </div>
          <div className="chip-group">
            {configuredSymbols.map((sym) => (
              <label key={sym} className="check-chip">
                <input
                  type="checkbox"
                  className="bt-sym-chk"
                  value={sym}
                  checked={state.symbols.includes(sym)}
                  onChange={(e) => handleSymbolToggle(sym, e.target.checked)}
                />{" "}
                {sym}
              </label>
            ))}
          </div>
        </div>

        {/* 周期配置 */}
        <div className="form-group">
          <span className="form-label" id="bt-tf-label">
            {showCtx
              ? "周期对配置 (exec_tf × ctx_tf)"
              : "执行周期配置 (不勾选 = YAML 分品种多周期；勾选可自定义多周期并发)"}
          </span>

          {showCtx ? (
            <div className="form-row-2" id="bt-tf-row">
              <select
                id="bt-exec-tf"
                value={selectedExecTfs.length <= 1 ? selectedExecTfs[0] || "" : ""}
                onChange={(e) => onChange((prev) => ({ ...prev, exec_tf: e.target.value }))}
              >
                <option value="">🏆 执行: 配置默认 (分品种多周期)</option>
                {allExecTfs.map((t) => (
                  <option key={t} value={t}>
                    执行: {t}
                  </option>
                ))}
              </select>
              <select
                id="bt-ctx-tf"
                value={state.ctx_tf}
                onChange={(e) => onChange((prev) => ({ ...prev, ctx_tf: e.target.value }))}
              >
                {allCtxTfs.map((t) => (
                  <option key={t} value={t}>
                    背景: {t}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <>
              <div className="chip-group" id="bt-multi-tf-chips" style={{ marginTop: 2 }}>
                {allExecTfs.map((t) => (
                  <label key={t} className="check-chip">
                    <input
                      type="checkbox"
                      className="bt-tf-chk"
                      value={t}
                      checked={selectedExecTfs.includes(t)}
                      onChange={(e) => handleMultiTfToggle(t, e.target.checked)}
                    />{" "}
                    {t}
                  </label>
                ))}
              </div>
              <div className="muted mono" id="bt-tf-hint" style={{ fontSize: 11, marginTop: 4 }}>
                {singleTfHint}
              </div>
            </>
          )}

          <div className="preset-row" id="bt-preset-row">
            {showCtx
              ? DUAL_TF_PRESETS.map((p) => {
                  const active = state.exec_tf === p.exec && state.ctx_tf === p.ctx;
                  return (
                    <button
                      key={p.label}
                      type="button"
                      className={`btn btn-sm bt-tf-preset ${active ? "btn-primary" : ""}`}
                      onClick={() =>
                        onChange((prev) => ({ ...prev, exec_tf: p.exec, ctx_tf: p.ctx }))
                      }
                    >
                      {p.label}
                    </button>
                  );
                })
              : SINGLE_TF_PRESETS.map((p) => {
                  const active = (state.exec_tf || "") === p.exec;
                  return (
                    <button
                      key={p.label}
                      type="button"
                      className={`btn btn-sm bt-tf-preset ${active ? "btn-primary" : ""}`}
                      onClick={() => onChange((prev) => ({ ...prev, exec_tf: p.exec }))}
                    >
                      {p.label}
                    </button>
                  );
                })}
          </div>
        </div>

        {/* 账户风控等级 */}
        <div className="form-group">
          <div className="form-label">
            <span>账户风控等级 (RiskConfig)</span>
            <span className="muted mono" id="bt-risk-badge" style={{ fontWeight: 500 }}>
              {riskPreview.badge}
            </span>
          </div>
          <Segmented
            id="bt-risk-seg"
            className="bt-seg-full bt-seg-4"
            value={state.risk_level}
            options={riskOptions}
            onChange={(risk_level) => onChange((prev) => ({ ...prev, risk_level }))}
            ariaLabel="账户风控等级"
          />
          <div className="risk-preview-card" id="bt-risk-preview">
            {!riskPreview.p.risk_per_trade_pct ? (
              <div className="risk-preview-desc">加载预设参数中...</div>
            ) : (
              <>
                <div className="risk-preview-desc">{riskPreview.desc}</div>
                <div className="risk-preview-grid">
                  <div className="risk-kv">
                    <span className="rk">仓位模型</span>
                    <span className="rv">{riskPreview.sizingVal}</span>
                  </div>
                  <div className="risk-kv">
                    <span className="rk">最大杠杆</span>
                    <span className="rv">{String(riskPreview.p.max_leverage)}x</span>
                  </div>
                  <div className="risk-kv">
                    <span className="rk">组合 / 同向</span>
                    <span className="rv">
                      {formatPct(riskPreview.p.max_portfolio_risk_pct, 1)} /{" "}
                      {formatPct(riskPreview.p.max_correlated_risk_pct, 1)}
                    </span>
                  </div>
                  <div className="risk-kv">
                    <span className="rk">单品种 / 周期</span>
                    <span className="rv">
                      {formatCap(riskPreview.p.max_positions_per_symbol)} /{" "}
                      {formatCap(riskPreview.p.max_positions_per_tf)}
                    </span>
                  </div>
                  <div className="risk-kv">
                    <span className="rk">回撤降仓 / 对冲</span>
                    <span className="rv">
                      {riskPreview.ddThrottle} · {riskPreview.p.allow_hedge ? "允许" : "禁止"}
                    </span>
                  </div>
                  <div className="risk-kv">
                    <span className="rk">日熔断 / 费损</span>
                    <span className="rv">
                      -{formatPct(riskPreview.p.daily_loss_limit_pct, 1)} / ≤
                      {formatPct(riskPreview.p.max_fee_to_risk_ratio, 0)}
                    </span>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>

        {/* 初始资金 */}
        <div className="form-group">
          <label className="form-label" htmlFor="bt-initial-equity">
            初始资金 (USDT)
          </label>
          <input
            type="number"
            id="bt-initial-equity"
            min={100}
            max={10000000}
            step={100}
            value={equityText}
            onChange={(e) => handleEquityInput(e.target.value)}
            onBlur={() => setEquityText(String(state.initial_equity))}
          />
        </div>

        {/* PA_V2.1 底层参数等级 */}
        {showPaProfile && (
          <div className="form-group" id="bt-pa-profile-group">
            <div className="form-label">
              <span>PA_V2.1 底层参数等级 (PaV21Config)</span>
              <span className="muted mono" id="bt-pa-badge" style={{ fontWeight: 500 }}>
                {paPreview.badge}
              </span>
            </div>
            <Segmented
              id="bt-pa-seg"
              className="bt-seg-full bt-seg-4"
              value={state.strategy_level}
              options={paProfileOptions}
              onChange={(strategy_level) => onChange((prev) => ({ ...prev, strategy_level }))}
              ariaLabel="PA_V2.1 底层参数等级"
            />
            <div className="risk-preview-card" id="bt-pa-preview">
              {paPreview.isChampion ? (
                <>
                  <div className="risk-preview-desc">
                    🏆 {paPreview.label}（四标的共享零过拟合参数{paPreview.verTag}）
                  </div>
                  <div className="risk-preview-grid">
                    <div className="risk-kv">
                      <span className="rk">启用 Setup</span>
                      <span className="rv">
                        {paPreview.enabledCount} / {paPreview.totalCount}
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">入场模式</span>
                      <span className="rv">
                        {String(paPreview.cp.entry_order_mode || "limit_pullback")}(
                        {String(paPreview.cp.limit_entry_retrace || "0.35")})
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">大势慢均线</span>
                      <span className="rv">
                        EMA{String(paPreview.cp.slow_ema_period ?? 100)} (
                        {String(paPreview.cp.slow_ema_filter_mode || "trend_only")})
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">止盈 / 棘轮</span>
                      <span className="rv">
                        {String(paPreview.cp.swing_target_r || "3.80")}R /{" "}
                        {String(paPreview.cp.profit_lock_trigger_r || "1.60")}→+
                        {String(paPreview.cp.profit_lock_sl_r || "0.80")}R
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">最小SL / 缓冲</span>
                      <span className="rv">
                        {String(paPreview.cp.min_sl_atr || "2.80")} /{" "}
                        {String(paPreview.cp.sl_buffer_atr || "0.24")}ATR
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">冷却 / TTL</span>
                      <span className="rv">
                        {String(paPreview.cp.min_bars_between_signals ?? 3)}K /{" "}
                        {String(paPreview.cp.entry_ttl_bars ?? 4)}K
                      </span>
                    </div>
                  </div>
                </>
              ) : !paPreview.p ? (
                <div className="risk-preview-desc">加载 PA_V2.1 参数预设中...</div>
              ) : (
                <>
                  <div className="risk-preview-desc">{paPreview.description}</div>
                  <div className="risk-preview-grid">
                    <div className="risk-kv">
                      <span className="rk">启用 Setup</span>
                      <span className="rv">
                        {paPreview.enabledCount} / {paPreview.totalCount}
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">实体 / CLV</span>
                      <span className="rv">
                        {String(paPreview.p.trend_bar_body_ratio)} /{" "}
                        {String(paPreview.p.signal_bar_clv_min)}
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">SL缓冲 / EV</span>
                      <span className="rv">
                        {String(paPreview.p.sl_buffer_atr)}ATR / {String(paPreview.p.min_ev_r)}R
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">目标 Scalp/Sw</span>
                      <span className="rv">
                        {String(paPreview.p.scalp_target_r)} / {String(paPreview.p.swing_target_r)}R
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">分批 / 保本</span>
                      <span className="rv">
                        {(Number(paPreview.p.partial_close_pct) * 100).toFixed(0)}% /{" "}
                        {String(paPreview.p.be_trigger_r)}R
                      </span>
                    </div>
                    <div className="risk-kv">
                      <span className="rk">时间停 / TTL</span>
                      <span className="rv">
                        {String(paPreview.p.time_stop_bars)}K / {String(paPreview.p.entry_ttl_bars)}
                        K
                      </span>
                    </div>
                  </div>
                </>
              )}
            </div>
          </div>
        )}

        {/* 行情数据策略 */}
        <div className="form-group">
          <label className="form-label" htmlFor="bt-data-mode">
            行情数据策略
          </label>
          <select
            id="bt-data-mode"
            value={state.data_mode}
            onChange={(e) => handleDataModeChange(e.target.value as DataMode)}
          >
            <option value="cache">使用本地缓存（离线秒跑）</option>
            <option value="update">增量补齐最新 K 线 (--update)</option>
            <option value="refresh">全量重拉最近 N 天 (--refresh)</option>
          </select>
        </div>

        {/* 回测时间范围 */}
        <div className="form-group" id="bt-days-group">
          <label className="form-label" htmlFor="bt-days-input">
            <span id="bt-days-label">{daysLabel}</span>
          </label>
          <input
            type="number"
            id="bt-days-input"
            min={1}
            max={3650}
            value={daysText}
            placeholder={
              isRefresh
                ? "输入重拉回溯天数 (默认 90)"
                : "留空使用全部本地缓存，或输入最近 N 天 (如 30)"
            }
            onChange={(e) => handleDaysInput(e.target.value)}
            onBlur={handleDaysBlur}
          />
          <div className="preset-row" id="bt-days-presets">
            {DAY_PRESETS.map((p) => {
              const isAll = p.value === null;
              const disabled = isRefresh && isAll;
              const active = isAll ? state.days === null : state.days === p.value;
              return (
                <button
                  key={p.label}
                  type="button"
                  className={`btn btn-sm bt-day-preset ${active ? "btn-primary" : ""}`}
                  disabled={disabled}
                  onClick={() => onChange((prev) => ({ ...prev, days: p.value }))}
                >
                  {p.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* 落盘开关 */}
        <div className="form-group">
          <label className="check-chip" style={{ width: "fit-content" }}>
            <input
              type="checkbox"
              id="bt-save-db"
              checked={state.save_db}
              onChange={(e) => onChange((prev) => ({ ...prev, save_db: e.target.checked }))}
            />{" "}
            写入 backtest.db 供图表复盘
          </label>
        </div>

        {/* 等效 CLI 预览 */}
        <div className="form-group">
          <div className="form-label">
            <span>等效 CLI 命令预览</span>
            <button
              type="button"
              className="btn btn-sm"
              id="bt-copy-cli"
              style={{ padding: "1px 6px", minHeight: 24 }}
              onClick={() => copyCliToClipboard(cli)}
            >
              复制
            </button>
          </div>
          <div className="cli-preview" id="bt-cli-preview">
            {cli}
          </div>
        </div>

        {/* 主提交按钮 */}
        <div className="bt-submit-wrap">
          <button
            type="button"
            className="btn btn-primary bt-submit-btn"
            id="bt-submit-btn"
            disabled={submitting}
            onClick={onSubmit}
          >
            {submitting ? "⏳ 回测任务运行中..." : "▶ 开始运行回测"}
          </button>
        </div>
      </div>
    </div>
  );
}
