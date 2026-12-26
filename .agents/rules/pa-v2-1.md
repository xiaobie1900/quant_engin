---
trigger: model_decision
description: 永续合约线（PA）唯一实盘主力策略 pa_v2.1 的核心红线、L0–L6 契约、多周期并发风控与当前 V2 冠军配置要点。在开发、调试、回测、演进或排查 pa_v2.1、PortfolioRiskGate、OMS 或永续实盘时加载。
---

# 永续合约线（PA）规则 — 主力策略 `pa_v2.1`

> 后续永续合约线的实盘与维护升级**仅聚焦 `pa_v2.1`**；`pa_v1_mvp` 与 `pa_v2` 已冻结归档（低权重，仅用于接口兼容与零回归测试）。
> 完整 12 Setup 详表与冠军历史回测明细见 `docs/strategy_catalog.md`；全量 `PaV21Config` 参数见 `docs/glossary_and_strategy_params.md`。

## 一、核心设计铁律

1. **纯单周期锁定（`ctx_tf=None`）**：每条 `PaV21Engine` 轨道严格只消费自身周期 K 线，零 HTF K 线、零 HTF 阻力磁铁。多周期并行通过按品种配置 `exec_tfs` 启动多条独立实例实现，由 OMS `timeframe_filter` 隔离。
2. **零前视偏差（No Lookahead）**：
   - Minor(`lr=2`) / Major(`lr=5`) 摆动必须等右侧 `lr` 根 K 线收盘后才确认；
   - 突破类 Setup（`TR_BREAKOUT`、`COMPRESSION_BREAKOUT`）必须读取前 K 快照（`prev_tr` 或前 `comp_lookback` 根已收盘 K 线），严禁包含当前 K 线本身。
3. **回测/实盘同构**：`BacktestRunner` 与 `LiveTradingEngine` 必须共用同一套 `MultiTimeframeResampler -> PositionManager.on_bar(timeframe_filter=tf) -> PaV21Engine.on_exec_bar() -> PortfolioRiskGate.evaluate()` 链路；`TradePlan.signal_id` 必须含周期标签防跨周期去重冲突。

## 二、L0–L6 流水线与关键端口（`src/quant_engine/strategy/pa_v2_1/`）

- **L0 `anatomy.py`**：提取不可变 `BarFeatures`（CLV、实体/影线/ATR 比、重叠度、趋势 K / 十字星 / `ii` / `ioi` / 高潮 K / EMA 缺口）。
- **L1 `context.py` + `levels.py`**：单周期 EMA20、可选慢均线（`slow_ema_period` + `slow_ema_filter_mode`: `off`/`all`/`trend_only`）、ATR14、摆动、`TradingRangeState`（保留 `prev_tr`）；`SingleTfOpposingLevelProvider` 为风控 Stage 4 提供单周期阻力（`opposing_cap_mode`）。
- **L2 `cycle.py`**：输出 `AlwaysInDirection`（`AIL`/`AIS`/`NEUTRAL`）与 5 态 `BrooksCycle`（`BARBWIRE` 硬禁交易）；支持 `single_bar_bo_atr` 单根爆发翻转与 `preserve_ai_with_slow_ema` 护旗。
- **L3 `bar_count.py`**：追踪 H1–H3 / L1–L3 回调计数（含 `h2/l2_setup_armed`）与三推楔形计数。
- **L4 `setups/*.py`**：12 个可独立开关 Brooks Setup 按优先级竞争；统一过 `passes_brooks_discipline()`、`min_bars_between_signals` 与 `max_ema_dist_atr` 过热过滤。
- **L5 `traders_equation.py`**：按 `(Setup × Cycle)` 查先验胜率 $P$，支持 `entry_order_mode`（`stop`/`market_close`/`limit_pullback`）与 `swing_exit_mode`（`partial_trail`/`fixed_tp`），扣双边费率滑点校验净期望 $\ge \text{min\_ev\_r}$。
- **L6 `advisor.py`**：实现 `PositionAdvisor` 端口，提供保本、**利润棘轮锁定（`ADVISOR_PROFIT_LOCK`）**、MFE 时间止损、Always-In 翻转/连续反向 K 离场与 `minor_swing`/`atr`/`ema` 追踪止损。

## 三、风控协同与当前 V2 实盘冠军要点

- **风控并发**（`PortfolioRiskGate`）：`max_positions_per_symbol=0`、`max_positions_per_tf=0`、`allow_hedge=true`；Fractional Kelly（`kelly_fraction=0.12`，单笔 `[0.8%, 1.8%]`，`12%` 回撤阶梯降仓），总风险上限 `6.0%`、相关性同向 `4.5%` 兜底。
- **V2 冠军核心配置（`20261225_2305`）**（四标的共享零过拟合参数，详见 `config/settings.example.yaml`）：
  - 启用 3 大核心 Setup：`H2_L2_EMA`（`enable_h3_l3_flag=true`）+ `BREAKOUT_PULLBACK` + `COMPRESSION_BREAKOUT`；
  - `entry_order_mode=limit_pullback`（回撤 `0.35`，TTL `4`）、`slow_ema_period=100`（`trend_only`）、`min_bars_between_signals=3`、`swing_target_r=3.80`、利润棘轮 `1.60R -> +0.80R`、`single_bar_bo_atr=1.40`、`min_sl_atr=2.80`、`comp_max_height_atr=2.00`；
  - 品种周期：`BTCUSDT: ["4h"]`，`ETH/XAU/XAG: ["4h", "1d"]`（封存盲测 PF `1.83` / `+60.3%` / DD `10.4%`，4/4 标的盈利）。
