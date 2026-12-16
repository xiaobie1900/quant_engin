---
trigger: always_on
description: Quant Engine 全部已实现策略引擎（pa_v1_mvp / pa_v2 / pa_v2.1）与各子策略（Scenario / Setup）的详细触发与风控说明
---

# Quant Engine 策略与子策略明细手册

> 本文件由 `architecture-principles.md` 拆分独立维护，专门记录 `quant_engine` 全部已注册策略引擎及其子策略（Scenario / Setup）的实现细节与激活快照。
>
> 架构总览与依赖边界见 `.agents/rules/architecture-principles.md`；术语速查与全量参数说明见 `docs/glossary_and_strategy_params.md`。

---

## 一、`pa_v1_mvp`（v1.0 · 5m+1H MVP 基准策略）

- **架构说明**：由 `HTFContextEngine` 维护 1H 周期的 EMA20/ATR14 与 `KeyZoneRegistry`（通过 `SwingZoneProvider` 无前视偏差识别 1H 摆动高低点，支持重叠区合并与实体突破后的 S/R Flip 角色转换），将市场划分为 4 种 `MarketRegime`（`BREAKOUT_AIL`、`TREND_PULLBACK`、`RANGE_SWEEP`、`BARBWIRE_NO_TRADE`）。每根 5m K 线收盘后，依次调用 3 个 `ScenarioPlugin`。
- **已实现子策略（`src/quant_engine/strategy/scenarios/`）**：
  1. **`BREAKOUT_AIL`**（`breakout_ail.py` · 强势突破顺势追进）
     - **触发条件**：`regime == BREAKOUT_AIL`，5m 出现连续 2 根同向阳/阴 K 线。
     - **入场与风控**：`MARKET` 市价入场；止损取近 3 根极值外扩 `0.3 ATR` 与 `1.5 ATR` 中的更宽者；采用 `TARGET_THEN_TRAIL`（`2.0R` 目标，达 `1.0R` 后平半仓并启动跟踪）。
  2. **`TREND_PULLBACK`**（`trend_pullback.py` · 趋势回踩 EMA20 反转）
     - **触发条件**：`regime == TREND_PULLBACK`，顺 1H `trend_side`，5m 回调触及 EMA20 附近（`0.3 ATR` 容差）并收出吞没前一根反向 K 开盘价的顺势反转 K。
     - **入场与风控**：信号 K 极值外 1 tick 挂 `STOP_MARKET` 突破入场（TTL 3 根，破止损撤单）；止损取近 4 根极值外扩 `0.2 ATR` 与 `1.2 ATR` 中的更宽者；采用 `TARGET_THEN_TRAIL`（`2.0R` 目标，`1.0R` 触发跟踪）。
  3. **`RANGE_SWEEP`**（`range_sweep.py` · 震荡区间关键区假突破扫荡）
     - **触发条件**：`regime == RANGE_SWEEP`，5m 在 1H 支撑/阻力区（含 S/R Flip 区）附近刺破边界后收盘拉回区内且收出反向确认 K。
     - **入场与风控**：信号 K 极值外 1 tick 挂 `STOP_MARKET`（TTL 3 根）；止损在扫荡极值外 1 tick（至少 `1.2 ATR`）；采用 `FIXED_LIMIT_TP`（固定 `1.8R` 限价止盈）。

---

## 二、`pa_v2`（v2.0 · 5 层多周期价格行为策略）

- **架构说明**（`src/quant_engine/strategy/pa_v2/`）：
  - **L1 结构与关键区**：`StructureTracker` 追踪 HTF 无前视摆动点与 `StructureState`（`BULL_STRUCTURE` / `BEAR_STRUCTURE` / `TRANSITION_CHOCH` / `RANGE_BOUND`）；`MarketCycleClassifier` 输出 4 态 `MarketCycle`（`STRONG_TREND` / `BROAD_CHANNEL` / `TRADING_RANGE` / `CHOP_BARBWIRE`）；`EnhancedKeyZoneRegistry` 聚合 Swing、日内高低点（PDH/PDL）、周高低点（PWH/PWL）并计算触碰衰减后的 `freshness` 与 `effective_strength`。
  - **L2 形态检测**：4 个可独立开关的 `SetupDetector`。
  - **L3 信号 K 评分**：`SignalBarScorer` 基于 CLV、实体占比、影线占比、K 线 ATR 大小区间过滤弱信号与过热高潮 K。
  - **L4 计划构建**：支持 `STOP_CONFIRM` 与 `LIMIT_RETRACE` 入场模式，支持限价分批止盈（`use_limit_partial_tp`）、带手续费缓冲的保本（`be_trigger_r` + `be_fee_buffer_r`）、`STRUCTURE_SWING` 结构跟踪止损、时间止损与前提失效止损。
  - **L5 决策理由**：为每个 `TradePlan` 附带结构化中文 `PlanRationale`（信号/入场/止损/止盈证据链）。
- **已实现子策略（`src/quant_engine/strategy/pa_v2/setups/`）**：
  1. **`H2_L2_PULLBACK`**（`h2_l2_pullback.py` · 双腿回调，默认开启）
     - **逻辑**：在 `STRONG_TREND` 或 `BROAD_CHANNEL` 中顺 `trend_bias`，统计近 12 根 K 线的逆势回调腿数；常规要求至少 2 腿回调（H2/L2），强趋势中开启 `allow_h1_in_strong_trend` 时允许首次回调（H1/L1）；要求回踩触及执行周期 EMA20 或 HTF 顺向支撑/阻力区。
  2. **`BO_RETEST_FLIP`**（`bo_retest_flip.py` · 突破回踩顶底转换，默认开启）
     - **逻辑**：非 `CHOP_BARBWIRE` 环境下，寻找近期（默认 8 根 HTF K 线内）发生 S/R Flip 且新鲜度 `>= 0.70` 的关键区，等待执行周期回踩测试该区且收盘企稳于中轴之上/之下，不追第一波突破。
  3. **`FAILED_BO_SWEEP`**（`failed_bo_sweep.py` · 区间边缘流动性扫荡，默认开启）
     - **逻辑**：仅在 `TRADING_RANGE` 触发，避开区间中轴；检测价格刺破新鲜度 `>= 0.70` 的 HTF 边界区（含 PDH/PDL）后迅速收回并收出反向 K，采用 `FIXED_LIMIT_TP` 博弈回归区间中轴或对边。
  4. **`MTR_REVERSAL`**（`mtr_reversal.py` · 主要趋势反转，默认关闭供消融实验）
     - **逻辑**：要求 HTF 结构已处于 `TRANSITION_CHOCH`（结构破坏），执行周期二次测试未创新低/新高形成 Higher Low / Lower High 后反转确认入场。

---

## 三、`pa_v2.1`（v2.1 · 纯单周期 Al Brooks 价格行为引擎 · 当前主力策略）

- **核心设计理念**：严格遵循 Al Brooks 原典，**强制纯单周期锁定**（`ctx_tf=None`，零 HTF K 线与零 HTF 阻力磁铁，避免跨周期噪音与过拟合）。同一根 K 线经由 **L0 → L6 七层流水线** 幂等分析：
  - **L0 `BarAnatomy`**（`anatomy.py`）：单次遍历提取不可变 `BarFeatures`（CLV、实体/影线比、ATR 比、前 K 重叠度、趋势 K / 十字星 / 内包 `ii` / `ioi` / 高潮 K / EMA 缺口 K）。
  - **L1 `ChartContext`**（`context.py` + `levels.py`）：维护单周期 EMA20（含斜率与连续缺口计数）、ATR14、无前视 Minor（lr=2）/ Major（lr=5）摆动点、交易区间 `TradingRangeState`（上/下 1/3 分位）、趋势线破坏与通道线过冲状态；`SingleTfOpposingLevelProvider` 为风控提供纯单周期对向摆动/区间边界。
  - **L2 `MarketCycleEngine`**（`cycle.py`）：维护 `AlwaysInDirection`（`AIL` / `AIS` / `NEUTRAL`）与 **5 态 `BrooksCycle`**（`BREAKOUT` / `TIGHT_CHANNEL` / `BROAD_CHANNEL` / `TRADING_RANGE` / `BARBWIRE`），其中 `BARBWIRE` 为硬禁交易状态，且对 TR 误清 Always-In 做结构保护。
  - **L3 `BarCounter`**（`bar_count.py`）：严格追踪 H1/H2/H3 与 L1/L2/L3 回调计数（含 `h2_setup_armed` / `l2_setup_armed` 预挂单状态）及三推楔形计数（`bull_push_count` / `bear_push_count`）。
  - **L4 9 个可插拔 Brooks Setup 检测器**（`setups/`）：按优先级竞争选优，统一受 `passes_brooks_discipline()` 约束（过滤高潮/过小/铁丝网/顺势纪律）。
  - **L5 `TradersEquationPlanner`**（`traders_equation.py`）：按 `(Setup × Cycle)` 匹配先验胜率 $P$，扣除双边手续费与滑点后校验净交易者方程 $P \cdot \text{Reward}_{\text{net}} - (1-P) \cdot \text{Risk}_{\text{net}} \ge \text{min\_ev\_r}$，区分 `SCALP`（快打目标）与 `SWING`（分批止盈 + 结构跟踪）构建 `TradePlan` 与中文 `PlanRationale`。
  - **L6 `PaV21PositionAdvisor`**（`advisor.py`）：实现 `PositionAdvisor` 端口，每根执行 K 线收盘向 OMS 提供主动管理建议——Always-In 反向翻转离场、入场早期连续 2 根强反向趋势 K 破信号极值离场、达 `time_stop_bars` 且 `MFE < 0.5R` 时间止损、可选弱延续收紧止损（默认关闭），以及基于 Minor Swing 的结构跟踪与保本移损。

- **已实现 9 个 Brooks Setup 详细说明（`src/quant_engine/strategy/pa_v2_1/setups/`）**：

| # | Setup 枚举 (`BrooksSetupType`) | 文件与配置开关 | 适用周期 (`BrooksCycle`) | 风格 & 入场方式 | 核心触发逻辑 |
|---|---|---|---|---|---|
| 1 | `H2_L2_EMA` | `h2_l2_ema.py` (`enable_h2_l2_ema`, 默认开) | `BROAD_CHANNEL`, `TIGHT_CHANNEL` | `SWING` · `STOP_MARKET` | 顺 Always-In 方向，回踩 EMA20 附近（`0.85 ATR` 内）形成 H2/L2 二次入场（支持信号 K 预挂单 `armed` 或突破确认）。 |
| 2 | `H1_L1_TIGHT` | `h1_l1_tight.py` (`enable_h1_l1_tight`, 默认开) | `TIGHT_CHANNEL`, `BREAKOUT` | `SCALP` · `STOP_MARKET` | 突破后早期（`<= 8` 根 K 线）强窄通道内，不碰 EMA20 且连续缺口 K `>= 2` 时的首次浅回调 H1/L1 买/卖点，防止末期追高。 |
| 3 | `FIRST_EMA_GAP` | `first_ema_gap.py` (`enable_first_ema_gap`, 默认开) | 顺势缺口后回踩 | `SWING` · `STOP_MARKET` | Brooks 经典“20 缺口 K 线规则”：连续 `>= 20` 根 K 线完全位于 EMA20 一侧后，3 根内首次回踩触及 EMA20 并收盘企稳于顺势侧。 |
| 4 | `BREAKOUT_PULLBACK` | `breakout_pullback.py` (`enable_breakout_pullback`, 默认开) | `BREAKOUT`, `TIGHT_CHANNEL`, `BROAD_CHANNEL` | `SWING` · `STOP_MARKET` | 强趋势 K 线实体突破 Major Swing（超 `>= 0.20 ATR`）后的**首次**回踩企稳（按摆动点去重，每个摆动仅触发一次，要求强收盘 CLV）。 |
| 5 | `FAILED_BREAKOUT` | `failed_breakout.py` (`enable_failed_breakout`, 默认开) | `TRADING_RANGE` | `SCALP` · `STOP_MARKET` | 交易区间边界（剔除最近 2 根后的参考高低点）被刺破后 1~2 根内迅速收回区间内，配合强反向信号 K（CLV 极值 + 振幅 `>= 0.35 ATR`）反向回归对边。 |
| 6 | `TR_FADE` | `tr_fade.py` (`enable_tr_fade`, **默认关**) | `TRADING_RANGE` | `SCALP` · `LIMIT` (Maker) | 区间成熟（`>= 4` 根）后价格位于下 1/3 或上 1/3 区域、近 3 根有刺破边缘收回确认且止损空间足够（`sl_pct >= 0.55%`），挂信号 K 中点 Maker 限价单高抛低吸。 |
| 7 | `WEDGE_REVERSAL` | `wedge_reversal.py` (`enable_wedge_reversal`, 默认开) | `BROAD_CHANNEL`, `TRADING_RANGE` | `SWING` · `STOP_MARKET` | 严禁逆 Breakout/Tight Channel；检测三推楔形（`push_count >= 3`）叠加通道线过冲（`channel_overshoot`）并收出强反向信号 K。 |
| 8 | `DOUBLE_TOP_BOTTOM` | `double_top_bottom.py` (`enable_double_top_bottom`, 默认开) | `TRADING_RANGE`, `BROAD_CHANNEL` | `SWING` · `STOP_MARKET` | 间隔至少 3 根 K 线二次测试 Minor Low/High 形成双底/双顶（含顺 AIL/AIS 的 Higher-Low 双底与 Lower-High 双顶变体）并现强反转信号 K。 |
| 9 | `MTR` | `mtr.py` (`enable_mtr`, 默认开) | 非 `BARBWIRE` | `SWING` · `STOP_MARKET` | 主要趋势反转：必须先有趋势线破坏（`trendline_broken`），回测 Major High/Low 失败（容差 `<= 0.20 ATR`）且**仅允许二次入场**（H2/L2 确认）。 |

> **当前已落地的实盘/回测激活快照**（见 `src/quant_engine/config.py` `StrategyProfileConfig.active_snapshots` & `strategy_exec_tfs`）：
> - `pa_v2.1:BTCUSDT`：执行周期 `15m`，开启除 `TR_FADE` 外的 8 个 Setup，开启强反转离场。
> - `pa_v2.1:ETHUSDT`：执行周期 `30m`，开启 `H2_L2_EMA`、`FAILED_BREAKOUT`、`WEDGE_REVERSAL`、`DOUBLE_TOP_BOTTOM`、`MTR` 5 个 Setup。
