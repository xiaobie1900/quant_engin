# Quant Engine 双产品线策略明细手册

> **演进路线与维护权重**：
> - **永续合约线（PA · Binance USDS-M）**：唯一实盘与持续演进主力为 **`pa_v2.1`**；
> - **事件合约线（EC · Gate.io `5m+15m`）**：唯一实盘与持续演进主力为 **`ec_v1`**；
> - `pa_v2` 已冻结归档（低权重），仅保留接口兼容与历史回归对比；早期 `pa_v1_mvp` 已下线移除。
> - 架构总览见 `.agents/rules/architecture-principles.md`；术语与全量参数见 `docs/glossary_and_strategy_params.md`；CLI 与运维见 `docs/mvp/runbook.md`。

---

## 一、永续合约线（PA）— 唯一实盘主力：`pa_v2.1`

- **定位与核心铁律**（`src/quant_engine/strategy/pa_v2_1/`）：纯单周期 Al Brooks 价格行为引擎。每条轨道**强制单周期锁定**（`ctx_tf=None`，零 HTF K 线/零 HTF 阻力，杜绝跨周期噪音与前视）；同时支持按品种在 `config/settings*.yaml` 通过 `exec_tfs` 并行启动多条独立轨道（及 `tf_params` 周期覆盖），由 OMS `timeframe_filter` 严格隔离。
- **TradingView 1:1 回测脚本**：[pa_v2_1_strategy.pine](../tradingview/pa_v2_1_strategy.pine)（说明见 [README.md](../tradingview/README.md)），完整复刻 L0–L6、`PortfolioRiskGate` 与 `PositionManager` 生命周期，并支持按图表任意周期动态运行或切换预设。

### 1.1 L0–L6 七层流水线与核心模块

| 层级 | 模块文件 | 核心机制与关键防线（`PaV21Config` 强类型驱动） |
|---|---|---|
| **L0 K 线解剖** | `anatomy.py` (`BarAnatomy`) | 单次提取不可变 `BarFeatures`：CLV、实体/影线比、ATR 比、前 K 重叠度；识别趋势 K（`trend_bar_body_ratio=0.50`, `trend_bar_clv_min=0.66`）、十字星（`doji_body_ratio=0.20`）、高潮 K（`climax_bar_atr=2.40`）、极小 K（`min_bar_atr=0.25`）、内包 `ii`/`ioi` 与 EMA 缺口 K。 |
| **L1 单周期上下文** | `context.py` (`ChartContext`), `levels.py` (`SingleTfOpposingLevelProvider`) | 维护单周期 EMA20（斜率与连续缺口计数 `ema_gap_streak_min=20`）、可选同周期慢均线（`slow_ema_period` + `slow_ema_filter_mode` + `require_slow_ema_warmup` 预热完整性门控 + `slow_ema_align_ema20` 快慢均线栈共振 + `min_ema_slope_atr` 均线斜率过滤）、ATR14、无前视 Minor(`lr=2`)/Major(`lr=5`) 摆动、`TradingRangeState`（严格保留前 K 快照 `prev_tr` 防突破前视）、趋势线破坏与通道过冲；`levels.py` 为风控 Stage 4 提供单周期对向摆动/区间边界，支持 `opposing_cap_mode`（`nearest`/`skip_with_trend`/`tr_only`/`off`）与 `opposing_min_touches`。 |
| **L2 市场周期** | `cycle.py` (`MarketCycleEngine`) | 输出 `AlwaysInDirection`（`AIL`/`AIS`/`NEUTRAL`）与 5 态 `BrooksCycle`（`BREAKOUT`/`TIGHT_CHANNEL`/`BROAD_CHANNEL`/`TRADING_RANGE`/`BARBWIRE`）。`BARBWIRE`（近 5 根 ≥3 十字星且重叠度 ≥0.62）为**硬禁交易状态**；支持单根爆发翻转（`single_bar_bo_atr`）与慢均线浅旗形护旗（`preserve_ai_with_slow_ema`），解决趋势启动滞后与回调误清方向问题。 |
| **L3 回调与楔形计数** | `bar_count.py` (`BarCounter`) | 严格追踪 H1–H3 / L1–L3 回调计数（含 `h2_setup_armed` / `l2_setup_armed` 预挂单状态）与三推楔形计数（`bull_push_count` / `bear_push_count`）。 |
| **L4 形态竞争** | `setups/*.py` (12 Detectors) | 12 个独立可开关 Setup 按优先级竞争选优；统一过 `passes_brooks_discipline()`（`tr_discipline_mode`: `strict`/`relaxed`）、`min_bars_between_signals` 冷却与 `is_overextended_from_ema()`（`max_ema_dist_atr` 过热防追高）。 |
| **L5 交易者方程** | `traders_equation.py` (`TradersEquationPlanner`) | 按 `(Setup × Cycle)` 查先验胜率 $P$（9 档可进化先验 `wr_*`）；SL 几何受 `sl_buffer_atr`、`min_sl_atr`、`max_sl_atr` 约束；支持 3 种入场模式（`entry_order_mode`: `stop` 突破单 / `market_close` 收盘市价 / `limit_pullback` 按 `limit_entry_retrace` 挂 Maker 限价单 + `entry_ttl_bars`）与 2 种波段出场（`swing_exit_mode`: `partial_trail` 分批平仓+追踪 / `fixed_tp` 固定止盈）；扣双边费率滑点校验净期望 $P\cdot R_{\text{net}}-(1-P)\cdot \text{Risk}_{\text{net}}\ge \text{min\_ev\_r}$，生成带周期标签 `signal_id` 的 `TradePlan` 与中文 `PlanRationale`。 |
| **L6 主动持仓顾问** | `advisor.py` (`PaV21PositionAdvisor`) | 每根收盘 K 线向 OMS 输出主动指令：保本移动（`be_trigger_r` + `be_fee_buffer_r`）、**利润棘轮锁定**（`profit_lock_trigger_r` -> 锁 `+profit_lock_sl_r`，事件码 `ADVISOR_PROFIT_LOCK`）、MFE 时间止损（`time_stop_bars` / `time_stop_min_mfe_r`）、Always-In 翻转离场（`enable_ai_flip_exit`）、连续强反向 K 离场（`reversal_exit_adverse_bars` / `reversal_exit_max_bars_held`）、弱延续收紧（`enable_weak_ft_tighten`）及 `minor_swing`/`atr`/`ema` 三模式追踪止损。 |

### 1.2 12 个 Brooks Setup 明细（`src/quant_engine/strategy/pa_v2_1/setups/`）

> 标 **★** 为当前 V4 实盘冠军启用的 6 大核心 Setup（其中 `30m` 精细增强层与 `1h` 战术机动层仅启用 `#1 H2_L2_EMA`、`#3 COMPRESSION_BREAKOUT`、`#4 H1_L1_TIGHT` 三项顺势/蓄势形态，`4h/1d` 战略核心层启用全部 6 项★形态），其余默认可按消融/实验开关独立启停。

| # | Setup 枚举 (`BrooksSetupType`) | 源码默认 | 适用周期 | 风格·默认入场 | 核心触发与防线逻辑 |
|---|---|---|---|---|---|
| 1 | ★ **`H2_L2_EMA`** | 开 | `BROAD/TIGHT_CHANNEL` | SWING·STOP | 顺 Always-In 回踩 EMA20（`h2_near_ema_atr` 内）形成 H2/L2；开启 `enable_h3_l3_flag` 后兼容三推旗形 H3/L3。 |
| 2 | `BREAKOUT_PULLBACK` | 开 | `BREAKOUT/CHANNEL` | SWING·STOP | 强趋势 K 实体突破 Major Swing（`>=bo_pb_min_break_atr`）后的**首次**回踩企稳（按摆动去重，强 CLV）。 |
| 3 | ★ **`COMPRESSION_BREAKOUT`** | 关 | 非 `BARBWIRE` | SWING·STOP | 基于前 `comp_lookback` 根蓄势窄箱（高度 `<=comp_max_height_atr`，含 `ii`/`ioi`，零前视），强趋势 K 非高潮/未过热收破边界 `>=comp_min_break_atr`。 |
| 4 | ★ **`H1_L1_TIGHT`** | 开 | `TIGHT_CHANNEL/BREAKOUT` | SCALP·STOP | 突破早期（`<=h1_max_bars_since_bo`）不碰 EMA20 且连续缺口 ≥2 的首次浅回调。 |
| 5 | `FIRST_EMA_GAP` | 开 | 顺势缺口回踩 | SWING·STOP | 连续 ≥20 根位于 EMA20 同侧后，3 根内首次回踩触及 EMA20 并企稳。 |
| 6 | `FAILED_BREAKOUT` | 开 | `TRADING_RANGE` | SCALP·STOP | 刺破参考区间边界（剔除近 2 根）后 1~2 根内收回并现强反向信号 K（振幅 `>=fbo_min_range_atr`）。 |
| 7 | `TR_FADE` | 关 | `TRADING_RANGE` | SCALP·LIMIT | 成熟区间（≥4 根）上下 1/3 边缘刺破收回且 `sl_pct>=0.55%`，挂中点 Maker 限价单。 |
| 8 | `WEDGE_REVERSAL` | 开 | `BROAD_CHANNEL/TR` | SWING·STOP | 三推楔形（`push_count>=3`）+ 通道过冲 + 强反向 K（严禁逆强趋势/突破）。 |
| 9 | ★ **`DOUBLE_TOP_BOTTOM`** | 开 | `TR/BROAD_CHANNEL` | SWING·STOP | 间隔 ≥3 根二次测试 Minor 极值（含 HL 双底/LH 双顶变体）现强反转 K。 |
| 10 | `MTR` | 开 | 非 `BARBWIRE` | SWING·STOP | 先破趋势线，回测 Major 极值失败（`<=0.20 ATR`）且仅允许 H2/L2 二次入场。 |
| 11 | ★ **`BO_FOLLOW_THROUGH`** | 关 | `BREAKOUT` | SWING·STOP | 突破启动期（`bars_since_breakout<=1`）非高潮强同向 K 收破确认小波段极值。 |
| 12 | ★ **`TR_BREAKOUT`** | 关 | 非 `BARBWIRE` | SWING·STOP | 严格读前 K `prev_tr`（零前视）：成熟区间（`>=tr_bo_min_bars_in_range`）被强趋势 K 收破 `>=tr_bo_min_close_beyond_atr`。 |

### 1.3 风控协同与当前 V4 实盘冠军快照（2026-12-30）

- **跨周期凯利风控**（`PortfolioRiskGate`）：`max_positions_per_symbol=0`、`max_positions_per_tf=2`、`allow_hedge=true`；采用 **Fractional Kelly**（`kelly_fraction=0.12`，单笔基础 `[0.8%, 1.4%]`，`16%` 平滑回撤降仓）叠加 **`tf_risk_multipliers`（`30m: 0.75x, 1h: 0.45x, 4h: 1.10x, 1d: 0.90x`）**，由组合总风险上限 `5.0%`、相关性同向风险 `3.6%` 兜底。
- **分层三周期零过拟合参数**（见 `config/settings.example.yaml` 与 `config/champion_history.json`）：
  - **品种周期**：`BTCUSDT: ["30m", "1h", "4h"]`，`ETHUSDT / XAGUSDT: ["1h", "4h"]`，`XAUUSDT: ["4h", "1d"]`；
  - **`4h/1d` 战略核心层**：启用 6 大 Setup（`H2_L2_EMA`+`H3/L3`、`H1_L1_TIGHT`、`COMPRESSION_BREAKOUT`、`TR_BREAKOUT`、`BO_FOLLOW_THROUGH`、`DOUBLE_TOP_BOTTOM`），`slow_ema_period=100`（`trend_only`）+ `require_slow_ema_warmup=true` + `slow_ema_align_ema20=true`，浅回撤 `limit_pullback`（`limit_entry_retrace=0.18`，TTL `4`）、`min_sl_atr=2.60`、`swing_target_r=3.20`、利润棘轮 `1.40R -> +0.75R`、`max_ema_dist_atr=2.40`；
  - **`1h` 战术机动层（`tf_params["1h"]`）**：`slow_ema_period=200`（10 日宏观趋势对齐）+ `slow_ema_align_ema20=true` + `min_ema_slope_atr=0.05` + `min_bars_between_signals=5` + `max_ema_dist_atr=2.00`，仅保留 `H2_L2_EMA`、`H1_L1_TIGHT`、`COMPRESSION_BREAKOUT` 三项顺势/蓄势形态；
  - **`30m` 精细增强层（`BTCUSDT.tf_params["30m"]`）**：`slow_ema_period=400`（8.3 日宏观对齐）+ `min_signal_body_ratio=0.45` + `signal_bar_clv_min=0.62` + `max_recent_overlap=0.74`（近 10K 重叠度去噪）+ `min_sl_atr=3.00` + `swing_target_r=3.60` + 棘轮 `1.50R -> +0.80R` + `min_bars_between_signals=8`（独立 3 年 `262` 笔 / `PF 1.43` / `+118.0%` / `DD 13.4%`，5/5 半年度全正，7/7 参数高原邻域扰动全胜）。
  - **小周期实证边界结论**：同步评估了 `BTCUSDT`/`ETHUSDT` 的 `5m`/`15m`/`30m`——`5m` 在 VIP0 费率+滑点下全负期望（`PF 0.75~0.92`）明确淘汰；`15m` 配合新增 `min_prior_win_rate=0.55` 窄通道高胜率门槛可实现独立正期望（`ETH 15m` 3 年 `PF 1.15 / +53.8%`），但叠加进组合会挤占相关性预算且削弱盲测表现，故保留引擎开关但实盘冠军仅启用最优的 `BTCUSDT 30m`。
- **847,067 根 5m K 线（3.02 年）全历史与盲测验证实绩**（含双边 Maker `0.02%` / Taker `0.05%` / `2bps` 滑点 / `0.01%/8h` 资金费率 / `conservative_same_bar=true`）：
  - **开发集 `DEV`（`2023-12-26 ~ 2026-07-03`，2.52 年）**：`796` 笔、`WR 48.0%`、**PF `1.38`**、`+145.7R`、**`+236.48%`**、`MaxDD 21.28%`（**`Ret/DD 11.11x`**，对比 V3 基线 `+187.98% / DD 21.81%`）；
  - **封存盲测 `BLIND_6M`（`2026-07-03 ~ 2026-12-30`，180 天）**：`213` 笔、`WR 44.1%`、盈亏比 `1.50`、**PF `1.17`**、`+23.9R`、**`+16.92%`**、`MaxDD 27.49%`（对比 V3 基线 `+0.57% / PF 1.01 / DD 30.99%`；其中 `30m` 单轨贡献 `21` 笔 / `+13.0R` / `PF 2.30`）；
  - **近一年 `LAST_1Y`（365 天）**：`358` 笔、**`WR 49.7%`**、**PF `1.44`**、`+98.4R`、**`+139.95%`**、`MaxDD 22.83%`（`Ret/DD 6.13x`）；
  - **全量 3 年 `FULL_3Y`（`2023-12-26 ~ 2026-12-30`）**：`987` 笔、**`WR 47.5%`**、**PF `1.31`**、`+171.9R`、**`+301.10%`**、**`MaxDD 22.30%`**（**`Ret/DD 13.50x`**，较 V3 同口径 `+210.38% / DD 26.51% / Ret/DD 7.94x` 收益提升 `+90.72pct`、回撤下降 `4.21pct`；旧版 V1/V2/V3 冠军已归档至 `config/champion_history.json`）。

---

## 二、事件合约线（EC）— 唯一实盘主力：`ec_v1`

- **定位与费率契约**（`src/quant_engine/strategy/event_contract/`）：面向 Gate.io USDT 订单簿二元事件合约（份额价 `0.01~0.99`，胜付 `1.00`、败归零），覆盖 `ETH/BTC/SOL/BNB/XRP/DOGE` 6 币种。`GateEventFeeModel` 精确刻画：**Maker `0%`、结算 `0%`、Taker `qty * 0.07 * p * (1 - p)`**（`p=0.50` 时 `0.0175/张`）；支持 `SPOT_INDEX`（Chainlink 现货中间价）与 `TWAP_60S` 双结算轨道。

### 2.1 核心流水线与防泄露红线

1. **严格因果 20 因子层**（`factors.py` · `EventFactorExtractor`）：基于 1m 现货 + 永续双源富数据（含真实 `taker_buy_base_vol` 与 `trade_count`），严格取 `window_start_indices - 1` 特征（零窗口内前视）：
   - **簇 A（跨市场期现价格发现）**：`F01_twap_spot_lead_basis`、`F02_perp_spot_basis_z60`、`F03_perp_spot_basis_z240`、`F04_perp_spot_basis_vel_3m`、`F05_perp_minus_spot_ret_5m`
   - **簇 B（多尺度均值回归与挤压）**：`F06_spot_mr_15m_norm`、`F07_spot_mr_30m_norm`、`F08_spot_mr_60m_norm`、`F09_mtf_ema_ribbon_alignment`、`F10_vwap_sigma_deviation`、`F11_bb_kc_squeeze_momentum`
   - **簇 C（主动订单流与衰竭）**：`F12_true_ofi_perp_minus_spot`、`F13_whale_trade_size_shock`、`F14_connors_rsi_exhaustion`
   - **簇 D（波动率体制与洛伦兹近邻）**：`F15_har_rv_and_vr_regime`（体制门控输入）、`F16_lorentzian_knn_prob`（严格历史窗口 k-NN）
   - **簇 E（1m 基差跳变与跨品种领先）**：`F17_basis_d1_shock`、`F18_mkt_mr_30m_consensus`、`F19_idio_mr_30m_residual`、`F20_btc_lead_basis_and_ret3m`
2. **跨品种池化校准概率层**（`probability.py` · `EventProbabilityEnsemble` + `engine.py` · `fit_pooled_event_ensemble()`）：
   - 纯 NumPy 实现 **L2 逻辑回归（IRLS）+ 体制门控交互模型（以 `F15` 为门控）+ 浅层正则化 GBDT**；
   - **防过拟合与回测/实盘同构**：6 币种池化滚动 **Purged WFO**（45 天训练窗、2 窗隔离带 `purge_windows=2`、定期滚动重训）+ 样本外 Platt / Isotonic 概率校准；始终以 `y_up_spot` 为标签，避免 `TWAP_60S` 轨道重复计算期现基差，盘中/TWAP 再与 BSM 数字期权公允价 $\Phi(d_2)$ 融合。
3. **4 套热切换执行模式**（`policies.py` · `EventExecutionMode`）：

| # | 执行模式 | 核心入场与出场逻辑 | 适用场景 |
|---|---|---|---|
| 1 | ★ **`anchor_5050_hold`**（冠军） | 锚定 `0.47~0.53` 赔率区，校准胜率 `>= min_prob_win` 且净 EV 达标后持有到期结算（规避提前平仓二次点差与 Taker 磨损）。 | 主力 `5m` / `15m` 高周转复利 |
| 2 | `dynamic_edge_hold` | 全赔率区（`0.28~0.72`）捕捉 $\hat{P}-p_{\text{eff}}\ge \text{min\_ev\_per\_share}$ 折价并持有到期。 | `TWAP_60S` 非 0.50 开盘或盘中折价狙击 |
| 3 | `intra_window_swing` | 盘中概率错配入场，附 `early_tp_gain` / `early_sl_drop`（限 `early_exit_min/max_minute`）提前平仓。 | 备用波段模式（需低点差） |
| 4 | `hybrid_ensemble` | 开盘 50:50 主仓（附黑天鹅提前止损）+ 盘中折价二次狙击。 | 备用混合冗余模式 |

4. **事件风控与双周期同步**（`risk/event_gate.py` + `backtest/event_runner.py`）：
   - `EventRiskGate` 支持 `fixed_pct` / `fractional_kelly` / `controlled_ladder`（**硬封顶 ≤2 阶，严禁无限马丁**，恢复阶抬高胜率门槛，达上限连亏触发冷却窗）、日内硬熔断、回撤半仓、同窗相关性并发锁与全局在途风险上限；
   - `MultiHorizonEventRunner` 同步驱动 `5m + 15m`（严格 Phase 1 全量入场审批 -> Phase 2 到期时间戳结算，零泄露）。

### 2.2 当前双周期实盘冠军快照（`DUAL_V4_CHR_CTR_W7_20261227_1250`）

- **`5m` 引擎**：`f17_btc_log_100`（17 正交因子含 `F17` 与 `F20`，纯 L2 Logistic `l2_reg=100` + Platt），`anchor_5050_hold`，`min_prob_win=0.585`，固定仓位 **`0.8%`**，同窗上限 **`1`**，`chronological_cal_split=true`，**`center_prior_bias=true`**（50/50 中性先验），**`retrain_interval_windows=2016`**（7 天固定 UTC 周期重训 + 磁盘持久化缓存），`min_window_sigma_bps=0.0`。
- **`15m` 引擎**：`f16_ens_65_25_10`（16 正交因子，0.65 Logistic + 0.25 Gated + 0.10 GBDT + Platt），`anchor_5050_hold`，`min_prob_win=0.605`，固定仓位 **`2.2%`**，同窗上限 `2`，`chronological_cal_split=true`，**`center_prior_bias=true`**（含 GBDT `base_logit=0`），**`retrain_interval_windows=672`**（7 天固定 UTC 周期重训 + 磁盘持久化缓存），`min_window_sigma_bps=0.0`。
- **共享护栏**：日内硬熔断 `-5.0%`、回撤 `≥9.0%` 半仓、全局在途风险 `4.8%`（零马丁、零倍投）。
- **415 天 / 717 万根 1m 数据全年验证（全额 Taker +1 tick 滑点 `0.5275/张`，同实盘 `knn=480` 口径）**：
  - `BLIND`（`2025-12-22 ~ 2026-09-03`，255d 纯未触碰盲测）：WR **`59.04%`**、裸 EV **`+13.00%`**、**`MaxDD 17.7%`**（较 V3 同口径 `21.0%` 下降 3.3pct）；
  - `FULL_YEAR`（`2025-12-22 ~ 2026-12-26`，370d）：`8,733` 笔、`WR 58.89%`、裸 EV `+12.71%`、**`MaxDD 17.7%`**、**`MC95 29.5%`**、多空占比 `47.3%`、**`13/13` 个自然月全盈利**（中位月收益 **`+106.2%`**，最差月 **`+9.6%`**）。
- **历史归档**：旧冠军 `DUAL_FIX_11_20_c3b`、`DUAL_V2_CHR_VOL16_C1` 与 `DUAL_V3_CHR_C1_BAL_20261226_2158` 均已归档至 `data/event_backtest.db` 的 `event_param_versions`（状态 `ARCHIVED`）。

---

## 三、历史归档策略（低权重 · 冻结维护）

> 以下策略仅用于回归测试与历史 A/B 对比，**不作为实盘候选，非修复兼容性问题不做演进**。

| Strategy ID | 产品线 / 周期 | 核心逻辑概要 | 子策略清单 |
|---|---|---|---|
| `pa_v2` | 永续 (`15m+1h`) | `strategy/pa_v2/`：HTF `StructureTracker`(BOS/CHoCH) + 4 态周期 + `EnhancedKeyZoneRegistry`(Swing/PDH/PWH) + `SignalBarScorer` + 结构追踪止损。 | `H2_L2_PULLBACK`、`BO_RETEST_FLIP`、`FAILED_BO_SWEEP`、`MTR_REVERSAL`(默认关) |
