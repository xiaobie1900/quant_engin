---
trigger: always_on
description: Quant Engine 核心架构原则、双产品线（永续 PA / 事件 EC）分层边界、事件主链路及主力策略契约
---

# Quant Engine 架构指南与设计原则

> 本引擎采用**双产品线并行演进**架构：
> - **永续合约线（PA · Binance USDS-M）**：唯一实盘与持续演进主力为 **`pa_v2.1`**（支持 `BTC/ETH/XAU/XAG` 分品种多周期多单并发）。
> - **事件合约线（EC · Gate.io `5m+15m`）**：唯一实盘与持续演进主力为 **`ec_v1`**（6 币种 1m 双源微观因子 + Purged WFO 校准概率集成）。
> - 历史策略 `pa_v1_mvp`、`pa_v2` 已冻结为低权重归档基准，仅保留接口兼容与回归验证，不再做新特性开发。
> - 关联文档：策略详解见 `.agents/rules/strategy-catalog.md`；CLI 与运维见 `docs/mvp/runbook.md`；术语与全量参数见 `docs/glossary_and_strategy_params.md`。

---

## 一、核心架构原则（7 条红线）

`quant_engine` 是**六边形（Ports & Adapters）、事件驱动、零前视**的量化引擎。所有开发与重构必须遵守：

1. **单向依赖边界**：核心领域层（`domain/`、`strategy/`、`risk/`、`oms/`）只依赖抽象接口（`Protocol`/ABC）与纯领域模型，**严禁反向引用** `adapters/`、`storage/`、`dashboard/`、`backtest/`、`live/` 或交易所 SDK / 网络库 / 数据库驱动。
2. **确定性时钟与定点精度**：领域与策略层严禁调用系统时钟（`datetime.now()`/`time.time()`），时间推进一律由事件 `ts_event`（UTC ms）驱动；价格、数量、盈亏与 PA 指标一律使用 `Decimal`（EC 概率矩阵计算在 `probability.py`/`factors.py` 使用 NumPy，但报价、费率、下单与账本结算严格转回 `Decimal`）。
3. **单一职责与契约优先**：特征/上下文、信号生成、风控门控、持仓状态机、外部适配与持久化严格解耦；模块间仅通过不可变领域契约通信，内部实现可独立替换。
4. **可插拔扩展（开闭原则）**：策略引擎（`StrategyEngineProtocol`）、PA Setup、`OpposingLevelProvider`、`PositionAdvisor`、EC 执行模式、行情源、执行器与存储均面向接口组装，扩展不改主循环。
5. **配置驱动与开关隔离**：阈值、风控比例与实验开关收口至强类型配置（`AppConfig` / `PaV21Config` / `EventStrategyConfig`），禁止散落魔法数字；配置优先级 `init > OS Env (QE_*) > .env > YAML`。
6. **回测 / 模拟盘 / 实盘同构**：
   - PA 线强制复用同一套 `MultiTimeframeResampler` + `PaV21Engine` + `PortfolioRiskGate` + `PositionManager`，仅替换外层行情源与执行器（`PaperExecutor` vs `BinanceDemoExecutor`）。
   - EC 线强制复用同一套 `EventFactorExtractor` + `fit_pooled_event_ensemble()` + `EventExecutionPolicy` + `EventRiskGate`，保证回测与 `run_event_live.py` 的特征提取、滚动训练校准与风控逻辑完全同构。
7. **测试护城河与产品线隔离**：领域层纯内存无外部 IO；PA 与 EC 的数据库、Parquet 缓存、守护进程与工作台视图物理隔离；每次代码修改后须运行 `pytest` 全量验证。

---

## 二、系统分层与双产品线架构

```text
应用编排与交互层:  backtest/*  │  live/*  │  evolution/*  │  dashboard/* (顶栏切换 PA / EC)
                         │ 组装与驱动
                         ▼
核心领域层 (Pure Domain · Zero IO)                    基础设施适配层
  [PA 永续线] strategy/pa_v2_1 ─▶ risk/PortfolioRiskGate ─▶ oms/PositionManager
                 └─(Ports: OpposingLevel / PositionAdvisor)─┘
  [EC 事件线] strategy/event_contract ─▶ risk/EventRiskGate ─▶ EventRunner / GateLive
  公共基础:   domain/ (enums, models, event_models) · config.py · strategy/registry.py
                                                      adapters/* (Binance / Gate / Net / Notify)
                                                      storage/*  (SQLite / Parquet 双线分库)
```

### 2.1 公共基础设施层

| 目录 / 模块 | 核心类 / 文件 | 职责与边界 |
|---|---|---|
| `src/quant_engine/domain/` | `enums.py`, `models.py`, `event_models.py` | 不可变领域契约：PA 模型（`Bar`, `InstrumentSpec`, `TradePlan`, `PlanRationale`, `OrderSpec`, `FillEvent`, `TradeRecord`, `ParamVersionRecord`）与 EC 模型（`RichBar`, `GateEventFeeModel`, `EventOrderBookQuote`, `EventSignalPlan`, `EventTradeRecord`）。 |
| `src/quant_engine/config.py` | `AppConfig`, `StrategyEntryConfig`, `RiskConfig` | **策略中心化分块（风控:策略:个股 = 1:1:N）**：在 `strategy.strategies.<id>` 下维护 `risk`、`params`、`profiles` 与 `symbols`（支持 `exec_tfs` 多周期列表、`tf_params` 周期覆盖）；内置 `BTC/ETH`（`CRYPTO_MAJOR`）与 `XAU/XAG`（`PRECIOUS_METAL`）规格。 |
| `src/quant_engine/adapters/` | `connectivity.py`, `network.py`, `notifier.py` | 全链路网络诊断与启动预检（出口 IP、币安/Gate 时钟与鉴权、`-1003` 解封时间解码）、代理适配与告警通知。 |
| `src/quant_engine/dashboard/` | `app.py`, `schemas.py`, `tasks.py`, `event_tasks.py`, `static/*` | FastAPI + Lightweight Charts 双产品线工作台（顶栏切换 PA/EC，共享异步任务与 SSE 日志；PA 模拟盘与 EC Gate 守护进程可独立并行运行）。 |

---

### 2.2 永续合约线（PA · 主力 `pa_v2.1`）

- **核心链路（回测与实盘同构）**：
  ```text
  Base 5m Bar (Parquet / Binance WS)
    ─▶ MultiTimeframeResampler (按各品种 exec_tfs 合成独立单周期 K 线，ctx_tf=None)
    ─▶ 1. Execution 回报撮合 ─▶ PositionManager.on_fill()
       2. PositionManager.on_bar(bar, timeframe_filter=tf) ─▶ MFE/MAE、TTL、BE/棘轮/追踪止损、回调 PaV21PositionAdvisor
       3. PaV21Engine[symbol, tf].on_exec_bar() ─▶ L0~L5 流水线输出 0..N TradePlan (signal_id 含周期标签)
       4. PortfolioRiskGate.evaluate() ─▶ 6 阶段硬风控 + Fractional/Adaptive Kelly + 回撤阶梯降仓
       5. APPROVED ─▶ PositionManager.submit_plan() ─▶ ExecutionAdapter.place_order() ─▶ SQLiteStore 审计
  ```
- **核心模块分工**：
  - `strategy/pa_v2_1/`：`PaV21Engine`（纯单周期轨道，每轨道 `ctx_tf=None`）+ `SingleTfOpposingLevelProvider`（供风控 Stage 4 测单周期阻力）+ `PaV21PositionAdvisor`（L6 主动持仓顾问：`TIGHTEN_STOP`/`EXIT_NOW`/`MOVE_TO_BE`/`TRAIL_TO`/`ADVISOR_PROFIT_LOCK`）。
  - `risk/portfolio_gate.py`（`PortfolioRiskGate`）：6 阶段门控（去重、熔断、费损比、阻力空间、凯利/固定仓位、组合与相关性风控）；支持 `max_positions_per_symbol=0` 与 `max_positions_per_tf=0` 放开同品种跨周期与同周期多单并发，由 `max_portfolio_risk_pct`（6%）与 `max_correlated_risk_pct`（4.5%）统一兜底。
  - `oms/position_sm.py` & `reconciliation.py`：`PositionManager` 多持仓状态机（`IDLE->PENDING_ENTRY->OPEN_INITIAL->OPEN_TRAILING->CLOSING->CLOSED`），按 `timeframe_filter` 隔离多周期轨道；`ReconciliationEngine` 负责启动与 WS 重连 4 类对账（Cases A/B/C/D：接管仓位补挂 SL/TP、离线平仓补结算、缺失止损补挂、陈旧挂单清理）。
  - `backtest/runner.py` & `live/engine.py`：`BacktestRunner`（多周期并发、保守撮合、资金费率、PF/Payoff）与 `LiveTradingEngine`（多周期预热 -> 启动对账 -> 5m WS 驱动 -> `BinanceDemoExecutor`）。
  - `evolution/`：`DatasetCurator`（7 天滚动行情切片）-> `EvolutionOptimizer`（Setup 消融 + Optuna WFO）-> `PromotionGate`（4 关门禁：OOS 笔数、衰减比、参数高原、MC95 回撤）-> `DriftMonitor`（GREEN/YELLOW/RED）。
  - `storage/` & `adapters/`：分库 `data/{backtest,demo,mainnet}.db` + 5m `ParquetStore`；适配 `binance_ws.py` / `binance_history.py` / `binance_demo.py` / `paper_executor.py`。

---

### 2.3 事件合约线（EC · 主力 `ec_v1`）

- **核心链路（双周期 `5m+15m` 零泄露因果同构）**：
  ```text
  1m Dual-Source RichBar (现货 :9443/stream + 永续 /market/stream 含真实 taker_buy & trade_count)
    ─▶ EventFactorExtractor (严格使用 window_start - 1 及之前 K 线计算 20 因果微观因子)
    ─▶ fit_pooled_event_ensemble() (6 币种 45 天滚动 Purged WFO，2 窗隔离带 + Platt/Isotonic 校准)
    ─▶ Phase 1 (窗口入场): EventExecutionPolicy (结合 BSM 公允价与 Gate Taker 费率校验净 EV)
                          ─▶ EventRiskGate (同窗并发锁 / 全局在途风险 / 回撤半仓 / 日熔断)
                          ─▶ GateEventExecutor (Shadow Dry-Run 或 API v4 HMAC-SHA512)
    ─▶ Phase 2 (到期结算): 按结算轨道 (SPOT_INDEX / TWAP_60S) 独立结算落库 EventSQLiteStore
  ```
- **核心模块分工**：
  - `strategy/event_contract/`：`EventContractEngine` + `EventFactorExtractor`（20 因果因子）+ `EventProbabilityEnsemble`（纯 NumPy L2 Logistic / Gated / 浅层 GBDT + 校准）+ 4 套热切换 `EventExecutionPolicy`。
  - `risk/event_gate.py`（`EventRiskGate`）：支持 `fixed_pct` / `fractional_kelly` / `controlled_ladder`（硬封顶 ≤2 阶，严禁无限马丁）、同窗相关性并发上限、回撤半仓与日内熔断。
  - `backtest/event_runner.py`：`EventBacktestRunner` 与 `MultiHorizonEventRunner`（同一账户同步驱动 `5m+15m`，Phase 1 入场与 Phase 2 结算严格隔离，输出裸等额 EV 与 1000 次 MC95 审计）。
  - `adapters/` & `storage/`：`BinanceDual1mWSFeed`（双源 1m WS）、`RichKlineFetcher`（HTTP 418 立即全局熔断不重试）、`GateEventExecutor`；分库 `data/event_backtest.db`（按 `run_id` 隔离）与 `data/event_{demo,mainnet}.db`（连续单调实录 + 自然键去重）；`EventParquetStore`（`data/parquet/event_1m/`）与 `RollingEvent1mCache`（`.live_cache/`）。

---

## 三、策略注册总览（按产品线与权重分层）

> 统一契约：`StrategyEngineProtocol`（`strategy/registry.py`），全局注册于 `default_strategy_registry`。明细见 `.agents/rules/strategy-catalog.md`。

| 产品线 | Strategy ID | 定位与维护权重 | 周期架构 | 核心机制 | 实现路径 |
|---|---|---|---|---|---|
| **永续 (PA)** | **`pa_v2.1`** | **唯一实盘主力（高权重 · 持续演进）** | 纯单周期轨道 · 多周期并发 (`ctx_tf=None`) | L0–L6 Brooks 流水线 + 12 Setup + 净交易者方程 + L6 主动持仓顾问 | `strategy/pa_v2_1/` |
| **事件 (EC)** | **`ec_v1`** | **唯一实盘主力（高权重 · 持续演进）** | 1m 双源 -> `5m+15m` 双事件窗 | 20 因果微观因子 + 池化 Purged WFO 校准集成 + BSM + 4 执行模式 | `strategy/event_contract/` |
| 历史归档 (PA) | `pa_v2` | 低权重归档（仅兼容/对比） | 多周期 (`15m+1h`) | HTF BOS/CHoCH + 4 Setup + 信号 K 评分 | `strategy/pa_v2/` |
| 历史归档 (PA) | `pa_v1_mvp` | 低权重归档（零回归基准） | 多周期 (`5m+1h`) | 1H KeyZone + 3 Scenario | `strategy/scenarios/` |

---

## 四、常用入口与验证

- **PA 永续线**：`scripts/run_backtest.py`、`scripts/run_live_demo.py`、`scripts/run_evolution.py`、`scripts/auto_optimize_pa_v2_1.py`、`scripts/optimize_pa_v2_1_btc.py`、`scripts/diagnose_pa_v2_1.py`、`scripts/manage_champion_versions.py`（同步 `param_versions` 与 `config/champion_history.json`）、`scripts/compare_branches.py`、`scripts/smoke_demo_order.py`。
- **EC 事件线**：`scripts/sync_event_data.py`（1m 双源同步）、`scripts/run_event_backtest.py`（单/双周期回测）、`scripts/evolve_event_strategy.py`、`scripts/evolve_dual_horizon.py`（Purged WFO 进化）、`scripts/run_event_live.py`（Shadow / Gate API v4 实盘）。
- **工作台与测试**：`scripts/run_dashboard.py`（默认端口 `8000`）；所有改动完成后运行 `pytest` 全量验证。
