---
trigger: model_decision
description: 永续合约线（PA）唯一实盘主力策略 pa_v2.1 的核心红线、L0–L6 契约、多周期并发风控与当前 V3 冠军配置要点。在开发、调试、回测、演进或排查 pa_v2.1、PortfolioRiskGate、OMS 或永续实盘时加载。
---

# 永续合约线（PA）规则 — 主力策略 `pa_v2.1`

> 后续永续合约线的实盘与维护升级**仅聚焦 `pa_v2.1`**；`pa_v2` 已冻结归档（低权重，仅用于接口兼容与回归测试），早期 `pa_v1_mvp` 已下线移除。
> 完整 12 Setup 详表与冠军历史回测明细见 `docs/strategy_catalog.md`；全量 `PaV21Config` 参数见 `docs/glossary_and_strategy_params.md`。

## 一、核心设计铁律

1. **纯单周期锁定（`ctx_tf=None`）**：每条 `PaV21Engine` 轨道严格只消费自身周期 K 线，零 HTF K 线、零 HTF 阻力磁铁。多周期并行通过按品种配置 `exec_tfs` 与 `tf_params` 启动多条独立实例实现，由 OMS `timeframe_filter` 隔离。
2. **零前视偏差（No Lookahead）与完整预热防线**：
   - Minor(`lr=2`) / Major(`lr=5`) 摆动必须等右侧 `lr` 根 K 线收盘后才确认；
   - 突破类 Setup（`TR_BREAKOUT`、`COMPRESSION_BREAKOUT`）必须读取前 K 快照（`prev_tr` 或前 `comp_lookback` 根已收盘 K 线），严禁包含当前 K 线本身；
   - 开启 `require_slow_ema_warmup=true` 时，慢均线未完成初始化前严禁放行信号；实盘启动前由 `run_live_demo.py` 自动增量补齐本地 5m Parquet 尾部断档，盘中断线重连由 `LiveTradingEngine` 按 `_last_bar_open` 动态回补缺失闭合 K 线。
3. **回测/实盘同构**：`BacktestRunner` 与 `LiveTradingEngine` 必须共用同一套 `MultiTimeframeResampler -> PositionManager.on_bar(timeframe_filter=tf) -> PaV21Engine.on_exec_bar() -> PortfolioRiskGate.evaluate()` 链路；`TradePlan.signal_id` 必须含周期标签防跨周期去重冲突。

## 二、L0–L6 流水线与关键端口（`src/quant_engine/strategy/pa_v2_1/`）

- **L0 `anatomy.py`**：提取不可变 `BarFeatures`（CLV、实体/影线/ATR 比、重叠度、趋势 K / 十字星 / `ii` / `ioi` / 高潮 K / EMA 缺口）；支持 `min_signal_body_ratio` 强实体信号 K 门槛。
- **L1 `context.py` + `levels.py`**：单周期 EMA20、可选慢均线（`slow_ema_period` + `slow_ema_filter_mode` + `require_slow_ema_warmup` + `slow_ema_align_ema20` 均线栈共振 + `min_ema_slope_atr` 斜率过滤）、ATR14、摆动、`TradingRangeState`（保留 `prev_tr`）、小周期因果质量过滤（`min_atr_pct`、`max_recent_overlap`、`min_volume_ratio`）；`SingleTfOpposingLevelProvider` 为风控 Stage 4 提供单周期阻力（`opposing_cap_mode`）。
- **L2 `cycle.py`**：输出 `AlwaysInDirection`（`AIL`/`AIS`/`NEUTRAL`）与 5 态 `BrooksCycle`（`BARBWIRE` 硬禁交易）；支持 `single_bar_bo_atr` 单根爆发翻转与 `preserve_ai_with_slow_ema` 护旗。
- **L3 `bar_count.py`**：追踪 H1–H3 / L1–L3 回调计数（含 `h2/l2_setup_armed`）与三推楔形计数。
- **L4 `setups/*.py`**：12 个可独立开关 Brooks Setup 按优先级竞争；统一过 `passes_brooks_discipline()` / `passes_trend_stack_filter()`、`min_bars_between_signals` 与 `max_ema_dist_atr` 过热过滤。
- **L5 `traders_equation.py`**：按 `(Setup × Cycle)` 查先验胜率 $P$，支持 `min_prior_win_rate` 胜率硬门槛、`max_fee_r` 周期费损上限、`entry_order_mode`（`stop`/`market_close`/`limit_pullback`）与 `swing_exit_mode`（`partial_trail`/`fixed_tp`），扣双边费率滑点校验净期望 $\ge \text{min\_ev\_r}$。
- **L6 `advisor.py`**：实现 `PositionAdvisor` 端口，提供保本、**利润棘轮锁定（`ADVISOR_PROFIT_LOCK`）**、MFE 时间止损、Always-In 翻转/连续反向 K 离场与 `minor_swing`/`atr`/`ema` 追踪止损。

## 三、风控协同与当前 V4 实盘冠军要点（2026-12-30）

- **跨周期凯利风控**（`PortfolioRiskGate`）：`max_positions_per_symbol=0`、`max_positions_per_tf=2`、`allow_hedge=true`；Fractional Kelly（`kelly_fraction=0.12`，单笔基础 `[0.8%, 1.4%]`，`16%` 平滑回撤降仓）配合 **`tf_risk_multipliers`（`30m: 0.75x, 1h: 0.45x, 4h: 1.10x, 1d: 0.90x`）** 平衡跨周期预算，总风险上限 `5.0%`、相关性同向 `3.6%` 兜底。
- **V4 分层三周期均线栈增强冠军配置**（详见 `config/settings.example.yaml`）：
  - **品种周期**：`BTCUSDT: ["30m", "1h", "4h"]`，`ETHUSDT / XAGUSDT: ["1h", "4h"]`，`XAUUSDT: ["4h", "1d"]`（经 3 年全量消融实证：`5m` 在 VIP0 费率下全负期望淘汰；`15m` 配合 `min_prior_win_rate=0.55` 独立可正期望但组合中挤占 `BTC 30m` 与 `4h` 相关性预算，故默认仅启用经 7/7 参数高原验证的 `BTCUSDT 30m`）；
  - **`4h/1d` 战略核心层**：启用 6 大高胜率 Setup（`H2_L2_EMA`+`H3/L3`、`H1_L1_TIGHT`、`COMPRESSION_BREAKOUT`、`TR_BREAKOUT`、`BO_FOLLOW_THROUGH`、`DOUBLE_TOP_BOTTOM`），`slow_ema_period=100` + `slow_ema_align_ema20=true` + `require_slow_ema_warmup=true`，浅回撤 `limit_pullback(0.18)`、`min_sl_atr=2.60`、`swing_target_r=3.20`、棘轮 `1.40R -> +0.75R`、`max_ema_dist_atr=2.40`；
  - **`1h` 战术机动层（`tf_params["1h"]`）**：`slow_ema_period=200`（10 日宏观趋势对齐）+ `slow_ema_align_ema20=true` + `min_ema_slope_atr=0.05` + `min_bars_between_signals=5` + 仅保留 3 大顺势/蓄势 Setup（`H2_L2_EMA`、`H1_L1_TIGHT`、`COMPRESSION_BREAKOUT`）；
  - **`30m` 精细增强层（`BTCUSDT.tf_params["30m"]`）**：`slow_ema_period=400`（8.3 日宏观对齐）+ `min_signal_body_ratio=0.45` + `signal_bar_clv_min=0.62` + `max_recent_overlap=0.74` + `min_sl_atr=3.00` + `swing_target_r=3.60` + 棘轮 `1.50R -> +0.80R` + `min_bars_between_signals=8`（独立 3 年 `PF 1.43 / +118.0% / DD 13.4%`，5/5 半年全正，7/7 邻域扰动全胜）；
  - **847,067 根 5m K 线全 3 年统一账户实绩**（VIP0 费率 + 2bps 滑点 + 0.01%/8h 资金费率 + `conservative_same_bar=true`）：`DEV (2.52y)` `796` 笔 / `WR 48.0%` / `PF 1.38` / `+236.48%` / `DD 21.28%`（`Ret/DD 11.11x`）；`BLIND_6M (180d)` `213` 笔 / `PF 1.17` / `+23.9R` / `+16.92%` / `DD 27.49%`（`30m` 单轨 `21` 笔 / `+13.0R` / `PF 2.30`）；`LAST_1Y` `358` 笔 / `WR 49.7%` / `PF 1.44` / `+139.95%` / `DD 22.83%`；`FULL_3Y` `987` 笔 / `WR 47.5%` / `PF 1.31` / **`+301.10%`** / **`MaxDD 22.30%`**（**`Ret/DD 13.50x`**，较 V3 同口径 `+210.38% / DD 26.51%` 收益提升 `+90.72pct`、回撤下降 `4.21pct`）。
