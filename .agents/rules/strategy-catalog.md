---
trigger: always_on
description: Quant Engine 全部已注册策略引擎（pa_v1_mvp / pa_v2 / pa_v2.1 / ec_v1）与子策略明细及当前冠军配置快照
---

# Quant Engine 策略与子策略明细手册

> 架构总览与依赖边界见 `.agents/rules/architecture-principles.md`；术语速查与全量参数见 `docs/glossary_and_strategy_params.md`。

---

## 一、`pa_v1_mvp`（v1.0 · 5m+1H 基准策略）

- **架构**：`HTFContextEngine` 维护 1H EMA20/ATR14 与 `KeyZoneRegistry`（无前视 Swing + S/R Flip），划分 4 态 `MarketRegime`（`BREAKOUT_AIL` / `TREND_PULLBACK` / `RANGE_SWEEP` / `BARBWIRE_NO_TRADE`）；每根 5m 收盘依次触发 3 个 `ScenarioPlugin`（`src/quant_engine/strategy/scenarios/`）：
  1. **`BREAKOUT_AIL`**：`regime == BREAKOUT_AIL` 且 5m 连续 2 根同向 K -> `MARKET` 入场；SL 取近 3 根极值 `+0.3 ATR` 与 `1.5 ATR` 较宽者；`TARGET_THEN_TRAIL`（2.0R 目标，1.0R 平半仓跟踪）。
  2. **`TREND_PULLBACK`**：`regime == TREND_PULLBACK`，顺 1H 方向回踩 EMA20（`0.3 ATR` 容差）收吞没反转 K -> 极值外 1 tick `STOP_MARKET`（TTL 3 根）；SL 近 4 根极值 `+0.2 ATR` 或 `1.2 ATR`；`TARGET_THEN_TRAIL`。
  3. **`RANGE_SWEEP`**：`regime == RANGE_SWEEP`，刺破 1H 关键区边界后收回并现反向确认 K -> 极值外 1 tick `STOP_MARKET`（TTL 3 根）；SL 扫荡极值外 1 tick（≥1.2 ATR）；`FIXED_LIMIT_TP`（1.8R）。

---

## 二、`pa_v2`（v2.0 · 5 层多周期价格行为策略）

- **架构**（`src/quant_engine/strategy/pa_v2/`）：L1 `StructureTracker`（HTF BOS/CHoCH）+ `MarketCycleClassifier`（4 态 `STRONG_TREND`/`BROAD_CHANNEL`/`TRADING_RANGE`/`CHOP_BARBWIRE`）+ `EnhancedKeyZoneRegistry`（Swing/PDH-PDL/PWH-PWL 与新鲜度衰减）；L2 形态检测；L3 `SignalBarScorer`（CLV/实体/影线/ATR 区间过滤）；L4 计划构建（`STOP_CONFIRM`/`LIMIT_RETRACE`、限价分批止盈、带费缓冲 BE、`STRUCTURE_SWING` 追踪）；L5 中文 `PlanRationale`。
- **4 个 Setup**（`src/quant_engine/strategy/pa_v2/setups/`）：
  1. **`H2_L2_PULLBACK`**（默认开）：顺势 2 腿回调（强趋势可允许 H1/L1）触及 EMA20 或 HTF 顺向区。
  2. **`BO_RETEST_FLIP`**（默认开）：非 `CHOP_BARBWIRE`，回踩近 8 根 HTF 内发生 S/R Flip 且新鲜度 `>= 0.70` 的关键区企稳。
  3. **`FAILED_BO_SWEEP`**（默认开）：仅 `TRADING_RANGE` 边缘（避开中轴），刺破新鲜度 `>= 0.70` 边界区收回反向，固定止盈回归中轴/对边。
  4. **`MTR_REVERSAL`**（默认关）：HTF `TRANSITION_CHOCH` 后执行周期二次测试形成 HL/LH 反转。

---

## 三、`pa_v2.1`（v2.1 · 纯单周期 Al Brooks 引擎 · 永续主力策略）

- **核心流水线**（`src/quant_engine/strategy/pa_v2_1/`）：每条轨道强制纯单周期（`ctx_tf=None`），支持按品种通过 `exec_tfs` 多周期并行，经 **L0–L6** 幂等分析：
  - **L0 `BarAnatomy`**：单次提取不可变 `BarFeatures`（CLV、实体/影线/ATR 比、重叠度、趋势 K / 十字星 / `ii` / `ioi` / 高潮 K / EMA 缺口）。
  - **L1 `ChartContext` & `SingleTfOpposingLevelProvider`**：单周期 EMA20、可选慢均线（`slow_ema_period`）、ATR14、无前视 Minor(lr=2)/Major(lr=5) 摆动、`TradingRangeState`（含防前视 `prev_tr`）、趋势线破坏/通道过冲与单周期对向阻力（`opposing_cap_mode`）。
  - **L2 `MarketCycleEngine`**：`AlwaysInDirection`（AIL/AIS/NEUTRAL，含单根爆发翻转 `single_bar_bo_atr` 与慢均线护旗）+ 5 态 `BrooksCycle`（`BREAKOUT`/`TIGHT_CHANNEL`/`BROAD_CHANNEL`/`TRADING_RANGE`/`BARBWIRE` 硬禁交易）。
  - **L3 `BarCounter`**：追踪 H1–H3 / L1–L3 回调计数（含预挂单 armed 状态）与三推楔形计数。
  - **L4 12 个可插拔 Setup**：按优先级竞争，统一受 `passes_brooks_discipline()` 与 `max_ema_dist_atr` 过热过滤约束。
  - **L5 `TradersEquationPlanner`**：按 `(Setup × Cycle)` 匹配先验胜率 $P$，支持 `entry_order_mode`（`stop`/`market_close`/`limit_pullback`）与 `swing_exit_mode`（`partial_trail`/`fixed_tp`），扣费滑点校验 $P\cdot R_{\text{net}}-(1-P)\cdot \text{Risk}_{\text{net}}\ge \text{min\_ev\_r}$ 生成含周期标签 `signal_id` 的 `TradePlan`。
  - **L6 `PaV21PositionAdvisor`**：Always-In 翻转/连续强反向 K 离场、MFE 时间止损、**利润棘轮锁定（`ADVISOR_PROFIT_LOCK`）**、及 `minor_swing`/`atr`/`ema` 追踪止损。

- **12 个 Brooks Setup**（`src/quant_engine/strategy/pa_v2_1/setups/`）：

| # | Setup 枚举 | 开关默认 | 适用周期 | 风格·入场 | 核心触发逻辑 |
|---|---|---|---|---|---|
| 1 | `H2_L2_EMA` | 开 | `BROAD/TIGHT_CHANNEL` | SWING·STOP | 顺 Always-In 回踩 EMA20（`h2_near_ema_atr`）形成 H2/L2（开 `enable_h3_l3_flag` 支持 H3/L3）。 |
| 2 | `H1_L1_TIGHT` | 开 | `TIGHT_CHANNEL/BREAKOUT` | SCALP·STOP | 突破早期（`<=h1_max_bars_since_bo`）不碰 EMA20 且连续缺口 ≥2 的首次浅回调。 |
| 3 | `FIRST_EMA_GAP` | 开 | 顺势缺口回踩 | SWING·STOP | 连续 ≥20 根位于 EMA20 同侧后，3 根内首次回踩触及 EMA20 并企稳。 |
| 4 | `BREAKOUT_PULLBACK` | 开 | `BREAKOUT/CHANNEL` | SWING·STOP | 强趋势 K 实体突破 Major Swing（`>=bo_pb_min_break_atr`）后的首次回踩企稳（按摆动去重）。 |
| 5 | `FAILED_BREAKOUT` | 开 | `TRADING_RANGE` | SCALP·STOP | 刺破区间参考边界后 1~2 根内收回并现强反向信号 K（振幅 `>=fbo_min_range_atr`）。 |
| 6 | `TR_FADE` | **关** | `TRADING_RANGE` | SCALP·LIMIT | 成熟区间（≥4 根）上下 1/3 边缘刺破收回且 `sl_pct>=0.55%`，挂中点 Maker 限价单。 |
| 7 | `WEDGE_REVERSAL` | 开 | `BROAD_CHANNEL/TR` | SWING·STOP | 三推楔形（`push_count>=3`）+ 通道过冲 + 强反向 K（严禁逆强趋势）。 |
| 8 | `DOUBLE_TOP_BOTTOM` | 开 | `TR/BROAD_CHANNEL` | SWING·STOP | 间隔 ≥3 根二次测试 Minor 极值（含 HL 双底/LH 双顶变体）现强反转 K。 |
| 9 | `MTR` | 开 | 非 `BARBWIRE` | SWING·STOP | 先破趋势线，回测 Major 极值失败（`<=0.20 ATR`）且仅允许 H2/L2 二次入场。 |
| 10 | `BO_FOLLOW_THROUGH` | **关** | `BREAKOUT` | SWING·STOP | 突破启动期（`bars_since_breakout<=1`）非高潮强同向 K 收破确认小波段极值。 |
| 11 | `TR_BREAKOUT` | **关** | 非 `BARBWIRE` | SWING·STOP | 读前 K `prev_tr`（零前视）：成熟震荡区间被强趋势 K 收破边界 `>=tr_bo_min_close_beyond_atr`。 |
| 12 | `COMPRESSION_BREAKOUT` | **关** | 非 `BARBWIRE` | SWING·STOP | 基于前 `comp_lookback` 根蓄势箱体（含 `ii`/`ioi`），强趋势 K（非高潮/未过热）收破边界。 |

> **当前 V2 冠军快照（2026-12-25，详见 `config/settings.example.yaml` 与 `config/champion_history.json`）**：
> - **并发与风控**：`max_positions_per_symbol=0`、`max_positions_per_tf=0`、`allow_hedge=true`；Fractional Kelly（`kelly_fraction=0.12`，夹紧 `[0.8%, 1.8%]`，`12%` 回撤阶梯降仓），总风险上限 `6.0%`、相关性同向 `4.5%`。
> - **四标的共享参数**：启用 `H2_L2_EMA`（含 H3/L3）+ `BREAKOUT_PULLBACK` + `COMPRESSION_BREAKOUT`；`entry_order_mode=limit_pullback`（回撤 `0.35` / TTL 4 根）、`slow_ema_period=100`（`trend_only`）、`min_bars_between_signals=3`、`swing_target_r=3.80`、利润棘轮 `1.60R->+0.80R`、`single_bar_bo_atr=1.40`、`min_sl_atr=2.80`、`comp_max_height_atr=2.00`。
> - **周期与实绩**：`BTCUSDT: ["4h"]`，`ETH/XAU/XAG: ["4h", "1d"]`；封存盲测（25%）`90` 笔 `WR 48.9% / PF 1.83 / +60.3% / DD 10.4%`（4/4 盈利）；全历史 `422` 笔 `PF 1.42 / +179.3% / DD 19.3%`（Ret/DD `9.29x`）。旧 V1 冠军已归档至 `param_versions` 与 `champion_history.json`。

---

## 四、`ec_v1`（v1.0 · Gate.io `5m+15m` 双周期事件合约引擎 · EC 主力策略）

- **契约与标的**：覆盖 `ETH/BTC/SOL/BNB/XRP/DOGE` 6 币种 USDT 二元事件合约（份额 `0.01~0.99`，胜付 `1.00`）；`GateEventFeeModel`：Maker `0%`、结算 `0%`、Taker `qty * 0.07 * p * (1-p)`，支持 `SPOT_INDEX` 与 `TWAP_60S` 结算。
- **核心流水线**（`src/quant_engine/strategy/event_contract/`）：
  - **20 因果因子**（`factors.py` · 基于 1m 现货+永续富数据）：簇 A 跨市场期现基差（`F01–F05`）、簇 B 多尺度均值回归/EMA/VWAP/挤压（`F06–F11`）、簇 C 主动订单流/鲸鱼成交/短周期衰竭（`F12–F14`）、簇 D 波动率体制/洛伦兹 k-NN（`F15–F16`）、簇 E 1m 基差跳变与跨品种/BTC 领先（`F17–F20`）。
  - **校准概率集成**（`probability.py`）：纯 NumPy L2 Logistic + 体制门控 + 浅层 GBDT，45 天 6 币种池化滚动 Purged WFO（2 窗隔离、每 2 天重训）+ Platt/Isotonic 校准；盘中/TWAP 叠加 BSM 数字期权公允价 $\Phi(d_2)$。
  - **4 套执行模式**（`policies.py`）：

| # | 执行模式 (`EventExecutionMode`) | 核心逻辑 | 适用场景 |
|---|---|---|---|
| 1 | `anchor_5050_hold`（**默认冠军**） | 锚定 `0.47~0.53` 赔率区，校准胜率与净 EV 达标后持有到期结算。 | 主力 `5m`/`15m` 正期望复利 |
| 2 | `dynamic_edge_hold` | 全赔率区（`0.28~0.72`）捕捉 $\hat{P}-p_{\text{eff}}\ge \text{min\_ev}$ 折价并持有到期。 | `TWAP_60S` 或盘中折价狙击 |
| 3 | `intra_window_swing` | 盘中概率错配入场，设显式 `early_tp_price`/`early_sl_price` 提前平仓。 | 备用波段模式（需低点差） |
| 4 | `hybrid_ensemble` | 开盘 50:50 主仓（附黑天鹅止损）+ 盘中折价二次狙击。 | 备用混合冗余模式 |

  - **风控与双周期同步**：`EventRiskGate`（`fixed_pct`/`fractional_kelly`/`controlled_ladder` ≤2 阶禁无限马丁、日熔断、回撤半仓、同窗并发限额）+ `MultiHorizonEventRunner`（Phase 1 入场审批 -> Phase 2 到期结算，零泄露）。

> **当前实盘冠军快照（`DUAL_FIX_11_20_c3b`，详见 `config/settings.example.yaml`）**：
> - `5m`：`f17_btc_log_100`（17 因子纯 L2 Logistic `l2_reg=100` + Platt），`min_prob_win=0.585`，固定仓位 `1.1%`，同窗上限 `3`。
> - `15m`：`f16_ens_65_25_10`（16 因子 0.65/0.25/0.10 集成 + Platt），`min_prob_win=0.605`，固定仓位 `2.0%`，同窗上限 `2`。
> - 共享护栏：日熔断 `-5.0%`、回撤 `≥9.0%` 半仓、全局在途风险 `4.8%`；30 天封存盲测（全额 Taker +1 tick 滑点）：`1,213` 笔、`WR 58.20%`、裸 EV `+11.67%`、`+237.38%`、`MaxDD 17.45%`、`MC95 24.49%`（6/6 币种盈利）。
