import { useEffect, useState } from "react";
import { Segmented, type SegOption } from "@/components/Segmented";
import { copyCliToClipboard } from "@/lib/stores";
import { deriveFeeMode, FALLBACK_EC_SYMBOLS } from "./cli";
import type {
  EventBacktestFormState,
  EventExecutionMode,
  EventFeeMode,
  EventHorizonMode,
  EventMetaResponse,
  EventSettlementTrack,
  EventSizingMode,
} from "./types";

const HORIZON_OPTIONS: SegOption<EventHorizonMode>[] = [
  { value: "dual_5m_15m", label: "5m + 15m 双周期" },
  { value: "5m", label: "仅 5m" },
  { value: "15m", label: "仅 15m" },
];

type NumericFieldKey =
  | "days"
  | "initial_equity"
  | "min_prob_5m"
  | "stake_pct_5m"
  | "min_prob_15m"
  | "stake_pct_15m";

function buildNumDrafts(form: EventBacktestFormState): Record<NumericFieldKey, string> {
  return {
    days: String(form.days),
    initial_equity: String(form.initial_equity),
    min_prob_5m: String(form.min_prob_5m),
    stake_pct_5m: String(form.stake_pct_5m),
    min_prob_15m: String(form.min_prob_15m),
    stake_pct_15m: String(form.stake_pct_15m),
  };
}

interface Props {
  meta?: EventMetaResponse | null;
  form: EventBacktestFormState;
  cli: string;
  submitting: boolean;
  resetTick: number;
  onChange: (patch: Partial<EventBacktestFormState>) => void;
  onLoadChampion: () => void;
  onSubmit: () => void;
}

export function EventBacktestConfigForm({
  meta,
  form,
  cli,
  submitting,
  resetTick,
  onChange,
  onLoadChampion,
  onSubmit,
}: Props) {
  const [drafts, setDrafts] = useState<Record<NumericFieldKey, string>>(() => buildNumDrafts(form));

  // 外部重置（如点击「冠军预设」）时同步数字输入草稿
  useEffect(() => {
    setDrafts(buildNumDrafts(form));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetTick]);

  const availableSymbols =
    meta?.symbols && meta.symbols.length > 0 ? meta.symbols : FALLBACK_EC_SYMBOLS;
  const champ = meta?.champion_preset;
  const presetId = champ?.preset_id || "双周期冠军预设";
  const champDesc =
    champ?.description ||
    "5m+15m 双周期同账户因果回测，精确模拟 Gate 0% Maker / 0.07·p·(1-p) Taker 费率";

  const feeMode = deriveFeeMode(form);
  const show5m = form.horizon_mode !== "15m";
  const show15m = form.horizon_mode !== "5m";

  const toggleSymbol = (sym: string, checked: boolean) => {
    const next = checked
      ? availableSymbols.filter((s) => s === sym || form.symbols.includes(s))
      : form.symbols.filter((s) => s !== sym);
    onChange({ symbols: next });
  };

  const handleFeeModeChange = (mode: EventFeeMode) => {
    onChange({
      use_maker_entry: mode === "maker",
      taker_half_spread: mode === "taker_stress" ? 0.01 : 0.0,
    });
  };

  const handleNumChange = (key: NumericFieldKey, raw: string) => {
    setDrafts((prev) => ({ ...prev, [key]: raw }));
    if (raw.trim() === "") return;
    const v = Number(raw);
    if (Number.isFinite(v)) {
      onChange({ [key]: key === "days" ? Math.trunc(v) : v } as Partial<EventBacktestFormState>);
    }
  };

  const handleNumBlur = (key: NumericFieldKey) => {
    const raw = drafts[key].trim();
    const v = Number(raw);
    if (raw === "" || !Number.isFinite(v)) {
      setDrafts((prev) => ({ ...prev, [key]: String(form[key]) }));
    } else if (key === "days") {
      const iv = Math.trunc(v);
      setDrafts((prev) => ({ ...prev, days: String(iv) }));
      onChange({ days: iv });
    }
  };

  return (
    <div className="card">
      <div className="card-header">
        <div className="card-title">🧪 事件合约因果回测配置</div>
        <button
          type="button"
          className="btn btn-sm"
          id="ec-bt-load-champ"
          title={`一键恢复 ${presetId} 冠军参数`}
          onClick={onLoadChampion}
        >
          🏆 冠军预设
        </button>
      </div>

      <div className="card-body">
        <div className="risk-preview-card" style={{ marginBottom: 10 }}>
          <div className="risk-preview-desc">{champDesc}</div>
        </div>

        <div className="form-group">
          <span className="form-label">事件周期模式</span>
          <Segmented
            id="ec-bt-horizon-seg"
            className="ec-bt-seg-full"
            ariaLabel="事件周期模式"
            value={form.horizon_mode}
            options={HORIZON_OPTIONS}
            onChange={(hm) => onChange({ horizon_mode: hm })}
          />
        </div>

        <div className="form-group">
          <span className="form-label">交易币种（{availableSymbols.length} 币种跨品种池化）</span>
          <div className="chip-group">
            {availableSymbols.map((sym) => (
              <label key={sym} className="check-chip">
                <input
                  type="checkbox"
                  className="ec-bt-sym"
                  value={sym}
                  checked={form.symbols.includes(sym)}
                  onChange={(e) => toggleSymbol(sym, e.target.checked)}
                />{" "}
                {sym}
              </label>
            ))}
          </div>
        </div>

        <div className="form-row-2">
          <div className="form-group">
            <label className="form-label" htmlFor="ec-bt-track">
              结算轨道
            </label>
            <select
              id="ec-bt-track"
              value={form.settlement_track}
              onChange={(e) => onChange({ settlement_track: e.target.value as EventSettlementTrack })}
            >
              <option value="SPOT_INDEX">SPOT_INDEX (现货中间价)</option>
              <option value="TWAP_60S">TWAP_60S (60s TWAP)</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="ec-bt-mode">
              执行模式
            </label>
            <select
              id="ec-bt-mode"
              value={form.execution_mode}
              onChange={(e) => onChange({ execution_mode: e.target.value as EventExecutionMode })}
            >
              <option value="anchor_5050_hold">anchor_5050_hold (冠军)</option>
              <option value="dynamic_edge_hold">dynamic_edge_hold</option>
              <option value="intra_window_swing">intra_window_swing</option>
              <option value="hybrid_ensemble">hybrid_ensemble</option>
            </select>
          </div>
        </div>

        <div className="form-row-2">
          <div className="form-group">
            <label className="form-label" htmlFor="ec-bt-sizing">
              仓位模式
            </label>
            <select
              id="ec-bt-sizing"
              value={form.sizing_mode}
              onChange={(e) => onChange({ sizing_mode: e.target.value as EventSizingMode })}
            >
              <option value="fixed_pct">fixed_pct (固定比例·零马丁)</option>
              <option value="fractional_kelly">fractional_kelly (分数凯利)</option>
              <option value="controlled_ladder">controlled_ladder (≤2阶受控)</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="ec-bt-fee-mode">
              成交费率压力
            </label>
            <select
              id="ec-bt-fee-mode"
              value={feeMode}
              onChange={(e) => handleFeeModeChange(e.target.value as EventFeeMode)}
            >
              <option value="taker_stress">Taker + 1tick 滑点 ($0.5275)</option>
              <option value="taker_live">Gate 实时 Taker ($0.5175)</option>
              <option value="maker">Maker 挂单 (0% 费率)</option>
            </select>
          </div>
        </div>

        <div className="form-row-2">
          <div className="form-group">
            <label className="form-label" htmlFor="ec-bt-days">
              评估窗口天数
            </label>
            <input
              type="number"
              id="ec-bt-days"
              min={3}
              max={365}
              value={drafts.days}
              onChange={(e) => handleNumChange("days", e.target.value)}
              onBlur={() => handleNumBlur("days")}
            />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="ec-bt-equity">
              初始资金 (USDT)
            </label>
            <input
              type="number"
              id="ec-bt-equity"
              min={100}
              max={10000000}
              step={100}
              value={drafts.initial_equity}
              onChange={(e) => handleNumChange("initial_equity", e.target.value)}
              onBlur={() => handleNumBlur("initial_equity")}
            />
          </div>
        </div>

        {show5m && (
          <div className="form-row-2" id="ec-bt-5m-row">
            <div className="form-group">
              <label className="form-label" htmlFor="ec-bt-p5">
                5m 胜率门槛
              </label>
              <input
                type="number"
                id="ec-bt-p5"
                step={0.005}
                min={0.5}
                max={0.85}
                value={drafts.min_prob_5m}
                onChange={(e) => handleNumChange("min_prob_5m", e.target.value)}
                onBlur={() => handleNumBlur("min_prob_5m")}
              />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="ec-bt-s5">
                5m 单笔仓位比例
              </label>
              <input
                type="number"
                id="ec-bt-s5"
                step={0.001}
                min={0.002}
                max={0.1}
                value={drafts.stake_pct_5m}
                onChange={(e) => handleNumChange("stake_pct_5m", e.target.value)}
                onBlur={() => handleNumBlur("stake_pct_5m")}
              />
            </div>
          </div>
        )}

        {show15m && (
          <div className="form-row-2" id="ec-bt-15m-row">
            <div className="form-group">
              <label className="form-label" htmlFor="ec-bt-p15">
                15m 胜率门槛
              </label>
              <input
                type="number"
                id="ec-bt-p15"
                step={0.005}
                min={0.5}
                max={0.85}
                value={drafts.min_prob_15m}
                onChange={(e) => handleNumChange("min_prob_15m", e.target.value)}
                onBlur={() => handleNumBlur("min_prob_15m")}
              />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor="ec-bt-s15">
                15m 单笔仓位比例
              </label>
              <input
                type="number"
                id="ec-bt-s15"
                step={0.001}
                min={0.002}
                max={0.1}
                value={drafts.stake_pct_15m}
                onChange={(e) => handleNumChange("stake_pct_15m", e.target.value)}
                onBlur={() => handleNumBlur("stake_pct_15m")}
              />
            </div>
          </div>
        )}

        <div className="form-group ec-bt-check-row">
          <label className="check-chip">
            <input
              type="checkbox"
              id="ec-bt-champ-factors"
              checked={form.use_champion_preset}
              onChange={(e) => onChange({ use_champion_preset: e.target.checked })}
            />{" "}
            使用冠军因子簇与权重
          </label>
          <label className="check-chip">
            <input
              type="checkbox"
              id="ec-bt-save-db"
              checked={form.save_db}
              onChange={(e) => onChange({ save_db: e.target.checked })}
            />{" "}
            写入 event_backtest.db
          </label>
        </div>

        <div className="form-group">
          <div className="form-label">
            <span>等效 CLI 命令预览</span>
            <button
              type="button"
              className="btn btn-sm ec-bt-cli-copy"
              id="ec-bt-copy-cli"
              onClick={() => copyCliToClipboard(cli)}
            >
              复制
            </button>
          </div>
          <div className="cli-preview" id="ec-bt-cli-preview">
            {cli}
          </div>
        </div>

        <div className="ec-bt-submit-wrap">
          <button
            type="button"
            className="btn btn-primary ec-bt-submit-btn"
            id="ec-bt-submit"
            disabled={submitting}
            onClick={onSubmit}
          >
            {submitting ? "⏳ 事件合约回测运行中..." : "▶ 开始运行事件合约回测"}
          </button>
        </div>
      </div>
    </div>
  );
}
