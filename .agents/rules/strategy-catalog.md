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

## 三、`pa_v2.1`（v2.1 · 纯单周期 Al Brooks 价格行为引擎 · 支持分品种多周期并行 · 当前主力策略）

- **核心设计理念**：严格遵循 Al Brooks 原典，每条执行轨道**强制纯单周期锁定**（`ctx_tf=None`，零 HTF K 线与零 HTF 阻力磁铁，避免跨周期噪音与过拟合）；同时支持按品种通过 `exec_tfs` 配置 1 至多个独立单周期轨道并行运行（如 `BTCUSDT: ["4h"]`、`ETHUSDT/XAUUSDT/XAGUSDT: ["4h", "1d"]`），各轨道通过 OMS `timeframe_filter` 与 `MAX_POSITIONS_PER_TF` 严格隔离。同一根 K 线经由 **L0 → L6 七层流水线** 幂等分析：
  - **L0 `BarAnatomy`**（`anatomy.py`）：单次遍历提取不可变 `BarFeatures`（CLV、实体/影线比、ATR 比、前 K 重叠度、趋势 K / 十字星 / 内包 `ii` / `ioi` / 高潮 K / EMA 缺口 K）。
  - **L1 `ChartContext`**（`context.py` + `levels.py`）：维护单周期 EMA20（含斜率与连续缺口计数）、可选同周期慢均线（`slow_ema_period`）、ATR14、无前视 Minor（lr=2）/ Major（lr=5）摆动点、交易区间 `TradingRangeState`（及防前视前一根快照 `prev_tr`）、趋势线破坏与通道线过冲状态；`SingleTfOpposingLevelProvider` 为风控提供纯单周期对向摆动/区间边界，支持 `opposing_cap_mode`（`nearest` / `skip_with_trend` / `tr_only` / `off`）。
  - **L2 `MarketCycleEngine`**（`cycle.py`）：维护 `AlwaysInDirection`（`AIL` / `AIS` / `NEUTRAL`）与 **5 态 `BrooksCycle`**（`BREAKOUT` / `TIGHT_CHANNEL` / `BROAD_CHANNEL` / `TRADING_RANGE` / `BARBWIRE`），其中 `BARBWIRE` 为硬禁交易状态；支持单根爆发翻转（`single_bar_bo_atr`）与慢均线浅旗形护旗（`preserve_ai_with_slow_ema`），解决趋势启动滞后与旗形误清 Always-In 问题。
  - **L3 `BarCounter`**（`bar_count.py`）：严格追踪 H1/H2/H3 与 L1/L2/L3 回调计数（含 `h2_setup_armed` / `l2_setup_armed` 预挂单状态）及三推楔形计数（`bull_push_count` / `bear_push_count`）。
  - **L4 12 个可插拔 Brooks Setup 检测器**（`setups/`）：按优先级竞争选优，统一受 `passes_brooks_discipline()` 与过热追高过滤 `is_overextended_from_ema()`（`max_ema_dist_atr`）约束。
  - **L5 `TradersEquationPlanner`**（`traders_equation.py`）：按 `(Setup × Cycle)` 匹配先验胜率 $P$，支持止损 ATR 下/上限（`min_sl_atr` / `max_sl_atr`）、入场方式（`entry_order_mode`: `stop` / `market_close` / `limit_pullback`）、对向封顶策略（`opposing_cap_mode`）与波段出场模式（`swing_exit_mode`: `partial_trail` / `fixed_tp`），扣除双边手续费与滑点后校验净交易者方程 $P \cdot \text{Reward}_{\text{net}} - (1-P) \cdot \text{Risk}_{\text{net}} \ge \text{min\_ev\_r}$ 并构建 `TradePlan`（`signal_id` 包含周期标签防多周期去重冲突）与中文 `PlanRationale`。
  - **L6 `PaV21PositionAdvisor`**（`advisor.py`）：实现 `PositionAdvisor` 端口，每根执行 K 线收盘向 OMS 提供主动管理建议——独立可配的 Always-In 翻转离场（`enable_ai_flip_exit`）与连续强反向 K 离场（`reversal_exit_adverse_bars` / `reversal_exit_max_bars_held`）、可配 MFE 门槛的时间止损（`time_stop_bars` / `time_stop_min_mfe_r`）、**利润棘轮锁定（`profit_lock_trigger_r` -> `profit_lock_sl_r`，事件码 `ADVISOR_PROFIT_LOCK`）**、可选弱延续收紧止损，以及支持 `minor_swing` / `atr`（吊灯）/ `ema` 三种追踪止损模式。

- **已实现 12 个 Brooks Setup 详细说明（`src/quant_engine/strategy/pa_v2_1/setups/`）**：

| # | Setup 枚举 (`BrooksSetupType`) | 文件与配置开关 | 适用周期 (`BrooksCycle`) | 风格 & 入场方式 | 核心触发逻辑 |
|---|---|---|---|---|---|
| 1 | `H2_L2_EMA` | `h2_l2_ema.py` (`enable_h2_l2_ema`, 默认开) | `BROAD_CHANNEL`, `TIGHT_CHANNEL` | `SWING` · `STOP_MARKET` | 顺 Always-In 方向，回踩 EMA20 附近（`h2_near_ema_atr` 内）形成 H2/L2 二次入场（开启 `enable_h3_l3_flag` 后亦支持三推旗形 H3/L3）。 |
| 2 | `H1_L1_TIGHT` | `h1_l1_tight.py` (`enable_h1_l1_tight`, 默认开) | `TIGHT_CHANNEL`, `BREAKOUT` | `SCALP` · `STOP_MARKET` | 突破后早期（`<= h1_max_bars_since_bo` 根 K 线）强窄通道内，不碰 EMA20 且连续缺口 K `>= 2` 时的首次浅回调 H1/L1 买/卖点，防止末期追高。 |
| 3 | `FIRST_EMA_GAP` | `first_ema_gap.py` (`enable_first_ema_gap`, 默认开) | 顺势缺口后回踩 | `SWING` · `STOP_MARKET` | Brooks 经典“20 缺口 K 线规则”：连续 `>= 20` 根 K 线完全位于 EMA20 一侧后，3 根内首次回踩触及 EMA20 并收盘企稳于顺势侧。 |
| 4 | `BREAKOUT_PULLBACK` | `breakout_pullback.py` (`enable_breakout_pullback`, 默认开) | `BREAKOUT`, `TIGHT_CHANNEL`, `BROAD_CHANNEL` | `SWING` · `STOP_MARKET` | 强趋势 K 线实体突破 Major Swing（超 `>= bo_pb_min_break_atr`）后的**首次**回踩企稳（按摆动点去重，每个摆动仅触发一次，要求强收盘 CLV）。 |
| 5 | `FAILED_BREAKOUT` | `failed_breakout.py` (`enable_failed_breakout`, 默认开) | `TRADING_RANGE` | `SCALP` · `STOP_MARKET` | 交易区间边界（剔除最近 2 根后的参考高低点）被刺破后 1~2 根内迅速收回区间内，配合强反向信号 K（CLV 极值 + 振幅 `>= fbo_min_range_atr`）反向回归对边。 |
| 6 | `TR_FADE` | `tr_fade.py` (`enable_tr_fade`, **默认关**) | `TRADING_RANGE` | `SCALP` · `LIMIT` (Maker) | 区间成熟（`>= 4` 根）后价格位于下 1/3 或上 1/3 区域、近 3 根有刺破边缘收回确认且止损空间足够（`sl_pct >= 0.55%`），挂信号 K 中点 Maker 限价单高抛低吸。 |
| 7 | `WEDGE_REVERSAL` | `wedge_reversal.py` (`enable_wedge_reversal`, 默认开) | `BROAD_CHANNEL`, `TRADING_RANGE` | `SWING` · `STOP_MARKET` | 严禁逆 Breakout/Tight Channel；检测三推楔形（`push_count >= 3`）叠加通道线过冲（`channel_overshoot`）并收出强反向信号 K。 |
| 8 | `DOUBLE_TOP_BOTTOM` | `double_top_bottom.py` (`enable_double_top_bottom`, 默认开) | `TRADING_RANGE`, `BROAD_CHANNEL` | `SWING` · `STOP_MARKET` | 间隔至少 3 根 K 线二次测试 Minor Low/High 形成双底/双顶（含顺 AIL/AIS 的 Higher-Low 双底与 Lower-High 双顶变体）并现强反转信号 K。 |
| 9 | `MTR` | `mtr.py` (`enable_mtr`, 默认开) | 非 `BARBWIRE` | `SWING` · `STOP_MARKET` | 主要趋势反转：必须先有趋势线破坏（`trendline_broken`），回测 Major High/Low 失败（容差 `<= 0.20 ATR`）且**仅允许二次入场**（H2/L2 确认）。 |
| 10 | `BO_FOLLOW_THROUGH` | `bo_follow_through.py` (`enable_bo_follow_through`, **默认关**) | `BREAKOUT` | `SWING` · `STOP_MARKET` | 突破启动期（`bars_since_breakout <= 1`）强同向趋势 K（非高潮）收破确认小波段极值，顺势捕捉趋势启动段（可选测量目标）。 |
| 11 | `TR_BREAKOUT` | `tr_breakout.py` (`enable_tr_breakout`, **默认关**) | 非 `BARBWIRE` | `SWING` · `STOP_MARKET` | 严格读取上一根 K 线快照 `prev_tr`（零前视）：成熟震荡区间（`>= tr_bo_min_bars_in_range` 根）被强趋势 K 收破边界 `>= tr_bo_min_close_beyond_atr×ATR` 时顺势突破入场。 |
| 12 | `COMPRESSION_BREAKOUT` | `compression_breakout.py` (`enable_compression_breakout`, **默认关**) | 非 `BARBWIRE` | `SWING` · `STOP_MARKET` | 严格基于前 `comp_lookback` 根已收盘 K 线统计窄幅蓄势箱体（零前视，含 `ii`/`ioi` 缩量盘整），在强趋势 K（非高潮、未过热偏离均线）收破边界 `>= comp_min_break_atr×ATR` 时顺势突破入场。 |

> **当前已落地的 V2 无限多单并发通用冠军快照（2026-12-25，见 `config/settings.example.yaml`、`src/quant_engine/config.py` 与 `config/champion_history.json`）**：
> - **彻底取消单品种/单周期单仓限制**：默认 `max_positions_per_symbol=0`、`max_positions_per_tf=0`、`allow_hedge=true`（同一标的跨周期如 `5m+15m`、`4h+1d` 及同周期均支持多单并发），统一由 **Fractional Kelly**（`kelly_fraction=0.12`、夹紧 `[0.8%, 1.8%]`、`12%` 回撤阶梯降仓）与组合总风险 `6.0%` / 同相关性组同向风险 `4.5%` 兜底。
> - **核心防过拟合参数（四标的共享零过拟合参数）**：保留三大高盈亏比核心 Setup `H2_L2_EMA`（含 `H3/L3`）、`BREAKOUT_PULLBACK`、`COMPRESSION_BREAKOUT`；针对无限多单并发优化升级为 **`entry_order_mode=limit_pullback`（回撤 `0.35` Maker 限价入场、TTL 4 根）** + **`slow_ema_period=100`（`trend_only` 顺大势过滤防震荡叠仓）** + **`min_bars_between_signals=3`** + **`swing_target_r=3.80`** + **早期利润棘轮（`profit_lock_trigger_r=1.60` 锁 `+0.80R`）** + `single_bar_bo_atr=1.40` / `min_sl_atr=2.80` / `comp_max_height_atr=2.00`。
> - **分品种弹性多周期配置**：`BTCUSDT: ["4h"]`；`ETHUSDT / XAUUSDT / XAGUSDT: ["4h", "1d"]`（支持在 YAML 中自由为任意标的增删 `5m/15m/30m/1h/4h/1d` 并配置 `tf_params`）。
> - **严格 75/25 开发集与封存盲测实绩**（统一账户 4 标的组合，含完整费率/滑点与资金费率）：
>   - **开发集（前 75%）**：`325` 笔、`WR 40.9%`、盈亏比 `1.96`、**PF `1.36`**、**`+70.6R`**、`MaxDD 19.3%`、**净收益 `+109.8%`**（`Ret/DD 5.69x`，4/4 标的盈利）。
>   - **封存盲测集（最后 25%）**：`90` 笔、**`WR 48.9%`**、盈亏比 `1.92`、**PF `1.83`**、**`+38.8R`**、**`MaxDD 10.4%`**、**净收益 `+60.3%`**（**`Ret/DD 5.78x`，4/4 标的 100% 盈利**：`BTC +2.9% / PF 1.11`、`ETH +27.6% / PF 2.26`、`XAU +4.1% / PF 2.15`、`XAG +13.7% / PF 2.93`）。
>   - **全历史周期（100%）**：`422` 笔、**`WR 42.7%`**、盈亏比 `1.89`、**PF `1.42`**、**`+99.6R`**、`MaxDD 19.3%`、**净收益 `+179.3%`**（**`Ret/DD 9.29x`**，较 V1 归档冠军 `+105.3% / 7.58x` 全面跃升）。
> - **旧冠军归档**：初代 V1 冠军（`stop` 入场 / `max_positions_per_tf=1`，封存盲测 `+42.1% / PF 1.86`，全历史 `+105.3% / DD 13.9%`）已完整保留为 `ARCHIVED` 状态写入 `data/backtest.db` (`param_versions`) 与 `config/champion_history.json`（含精确 CST 保存/归档时间与简介）。

---

## 四、`ec_v1`（v1.0 · Gate.io `5m+15m` 双周期多因子加密货币事件合约引擎）

- **产品定位与费率契约**：面向 Gate.io 原生 USDT 订单簿二元事件合约（份额价 `0.01~0.99 USDT`，到期获胜兑付 `1.00 USDT`、失败归零），覆盖 `ETHUSDT`、`BTCUSDT`、`SOLUSDT`、`BNBUSDT`、`XRPUSDT`、`DOGEUSDT` 共 6 大主流加密标的。核心数学契约由 `GateEventFeeModel` 精确刻画：**Maker 费率 `0%`、到期结算费率 `0%`、Taker 费率 `qty * 0.07 * p * (1 - p)`**（在 `p = 0.50` 时每份收 `0.0175 USDT`），支持 `SPOT_INDEX`（Chainlink Top-of-Book 现货中间价）与 `TWAP_60S`（Chainlink 60s TWAP）双结算轨道。
- **核心流水线架构**（`src/quant_engine/strategy/event_contract/`）：
  - **严格因果特征层**（`factors.py`，`EventFactorExtractor`）：基于 1m 现货 + 永续双源富数据（含真实 `taker_buy_base_vol` 与 `trade_count`）提取 5 大簇共 **20 个零前视因子**：
    - 簇 A（跨市场期现价格发现）：`F01_twap_spot_lead_basis`、`F02_perp_spot_basis_z60`、`F03_perp_spot_basis_z240`、`F04_perp_spot_basis_vel_3m`、`F05_perp_minus_spot_ret_5m`
    - 簇 B（多尺度均值回归与挤压）：`F06_spot_mr_15m_norm`、`F07_spot_mr_30m_norm`、`F08_spot_mr_60m_norm`、`F09_mtf_ema_ribbon_alignment`、`F10_vwap_sigma_deviation`、`F11_bb_kc_squeeze_momentum`
    - 簇 C（主动订单流与短周期衰竭）：`F12_true_ofi_perp_minus_spot`、`F13_whale_trade_size_shock`、`F14_connors_rsi_exhaustion`
    - 簇 D（波动率体制与近邻模拟）：`F15_har_rv_and_vr_regime`、`F16_lorentzian_knn_prob`（严格历史窗口洛伦兹距离 k-NN）
    - 簇 E（1m 基差跳变与跨品种领先）：`F17_basis_d1_shock`、`F18_mkt_mr_30m_consensus`、`F19_idio_mr_30m_residual`、`F20_btc_lead_basis_and_ret3m`
  - **跨品种池化校准概率层**（`probability.py`，`EventProbabilityEnsemble`）：纯 NumPy 实现 L2 逻辑回归（IRLS）+ 体制门控交互模型 + 浅层正则化 GBDT，采用严格隔离的滚动 Purged WFO 训练窗口（45 天池化 6 币种、2 窗隔离带、每 2 天滚动重训）与末尾 20% 样本外 Platt / Isotonic 概率校准；在 `TWAP_60S` 与盘中分钟采用 BSM 数字期权公允价 $\Phi(d_2)$ + 残差方向 logit 融合。
  - **4 套可热切换冗余执行模式**（`policies.py`，`EventExecutionMode`）：

| # | 执行模式 (`EventExecutionMode`) | 核心交易与出场逻辑 | 适用场景 |
|---|---|---|---|
| 1 | `anchor_5050_hold`（**默认冠军模式**） | 锚定 `50:50` 赔率区（`0.47~0.53`），在模型校准胜率 $\ge \text{min\_prob\_win}$ 且净 EV 达标时开仓并持有至到期结算（规避提前平仓二次点差与 Taker 磨损）。 | 主力 `5m` / `15m` 高周转正期望复利 |
| 2 | `dynamic_edge_hold` | 在全赔率区间（`0.28~0.72`）实时计算净数学期望 $\hat{P} - p_{\text{eff}} \ge \text{min\_ev}$，捕捉折价或动量延续机会并持有到期。 | `TWAP_60S` 非 0.50 开盘价或盘中折价狙击 |
| 3 | `intra_window_swing` | 盘中概率错配入场并附加显式 `early_tp_price` / `early_sl_price`，在到期前于订单簿提前平仓。 | 备用波段模式（需低点差盘口） |
| 4 | `hybrid_ensemble` | 开盘 50:50 主仓（附极端黑天鹅提前止损保护）叠加盘中折价二次狙击。 | 备用混合冗余模式 |

  - **风控与双周期同步引擎**（`risk/event_gate.py` + `backtest/event_runner.py`）：`EventRiskGate` 支持 `fixed_pct` / `fractional_kelly` / `controlled_ladder`（硬封顶最多 2 阶、严禁无限马丁、恢复阶抬高胜率门槛、连亏触发冷却窗）及日内硬熔断、回撤半仓保护与同窗口并发限额；`MultiHorizonEventRunner` 在同一账户时钟上同步驱动 `5m + 15m` 双周期（严格 Phase 1 全量入场审批 -> Phase 2 到期时间戳结算，零窗口内泄露）。

> **已通过 150 天 6 币种滚动 WFO 与最后 30 天封存盲测的实盘冠军快照（`DUAL_FIX_11_20_c3b`，见 `config/settings.example.yaml`）**：
> - **`5m` 引擎**：`f17_btc_log_100`（17 正交因子含 `F17` 1m 基差跳变与 `F20` BTC 领先，纯 L2 逻辑回归 `l2_reg=100` + Platt），`anchor_5050_hold`，`min_prob_win=0.585`，固定仓位 `1.1%`，同窗并发上限 `3`。
> - **`15m` 引擎**：`f16_ens_65_25_10`（16 正交因子，0.65 Logistic + 0.25 Gated + 0.10 GBDT + Platt），`anchor_5050_hold`，`min_prob_win=0.605`，固定仓位 `2.0%`，同窗并发上限 `2`。
> - **共享风控护栏**：日内硬熔断 `-5.0%`、回撤 `≥9.0%` 自动半仓、全局在途风险上限 `4.8%`（零马丁、零倍投）。
> - **最后 30 天封存盲测实绩**（100% 保证成交全额 Gate Taker 费率，零 Maker 乐观假设）：
>   - 超保守压力测试（含额外 1-tick 滑点，成本 `0.5275 USDT/张`）：`1,213` 笔、`WR=58.20%`（`15m` 胜率 `62.50%`、`5m` 胜率 `57.87%`，6 币种全部盈利）、裸等额 EV `+11.67%`、**30 日净收益 `+237.38%`**、**MaxDD `17.45%`**、**MC95 `24.49%`**（全部 4 项验收红线通过）。
>   - Gate 实时盘口 Taker（成本 `0.5175 USDT/张`）：**30 日净收益 `+272.86%`**、裸 EV `+13.33%`、**MaxDD `17.01%`**、**MC95 `23.99%`**。
