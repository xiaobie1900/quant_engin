---
trigger: always_on
description: Quant Engine 核心架构原则、模块边界、事件主链路及策略扩展契约总览
---

# Quant Engine 架构指南与设计原则

> 本文件定义 `quant_engine` 的核心架构约束、分层边界与数据流。
> - 策略与子策略明细见 `.agents/rules/strategy-catalog.md`；
> - CLI 命令、环境变量与运维步骤见 `docs/mvp/runbook.md`；
> - 术语速查与全策略参数详解见 `docs/glossary_and_strategy_params.md`。

---

## 一、核心架构原则（7 条红线）

`quant_engine` 是**六边形（Ports & Adapters）、事件驱动、跨市场演进**的量化交易引擎（覆盖永续合约 PA 与事件合约 EC）。所有开发与重构必须遵守：

1. **单向依赖边界**：核心领域层（`domain/`、`strategy/`、`risk/`、`oms/`）只依赖抽象接口（`Protocol`/ABC）与纯领域模型，**严禁反向引用** `adapters/`、`storage/`、`dashboard/`、`backtest/`、`live/` 或任何交易所 SDK、网络库、数据库驱动。
2. **确定性时钟与定点精度**：领域与策略层严禁调用系统时钟（`datetime.now()`/`time.time()`），时间一律由事件 `ts_event`（UTC ms）驱动；价格、数量、盈亏与指标计算一律使用 `Decimal`。
3. **单一职责与契约优先**：上下文/指标、信号生成、风控门控、持仓状态机、外部适配与持久化严格分离；模块间仅通过不可变/强类型领域契约（`Bar`、`TradePlan`、`OrderSpec`、`FillEvent`、`TradeRecord` 等）通信，内部实现可独立替换。
4. **可插拔扩展（开闭原则）**：策略引擎（`StrategyEngineProtocol`）、Setup 检测器、`OpposingLevelProvider`、`PositionAdvisor`、行情源、执行器与存储均面向接口注册组装，扩展不改主循环。
5. **配置驱动与开关隔离**：阈值、风控比例与实验开关收口至强类型配置（Pydantic / 不可变 `dataclass`），禁止散落魔法数字。
6. **回测 / 模拟盘 / 实盘同构**：强制复用同一套 `MultiTimeframeResampler` + `strategy/` + `risk/` + `oms/` 核心链路，仅替换外层行情源与执行器适配器（`PaperExecutor` vs `BinanceDemoExecutor` / `GateEventExecutor`）。
7. **测试护城河**：领域层纯内存无外部 IO；行为调整或重构前后须维护单元测试并运行 `pytest` 全量验证。

---

## 二、系统分层与核心模块

```text
应用编排与交互层:  backtest/*  │  live/*  │  evolution/*  │  dashboard/*
                         │ 组装与驱动
                         ▼
核心领域层 (Pure Domain · Zero IO · Decimal)          基础设施适配层
  strategy/ ──▶ risk/ ──▶ oms/                        adapters/* (WS/REST/Exec/Net/Notify)
     └─(Ports: OpposingLevel / PositionAdvisor)─┘     storage/*  (SQLite / Parquet)
  domain/ (enums, models, event_models) · config.py
```

| 目录 / 模块 | 核心类 / 文件 | 职责与边界 |
|---|---|---|
| `src/quant_engine/domain/` | `enums.py`, `models.py`, `event_models.py` | 不可变领域契约：永续模型（`Bar`, `InstrumentSpec`, `TradePlan`, `PlanRationale`, `OrderSpec`, `FillEvent`, `TradeRecord`, `ParamVersionRecord`）与事件合约模型（`RichBar`, `GateEventFeeModel`, `EventOrderBookQuote`, `EventSignalPlan`, `EventTradeRecord`）。 |
| `src/quant_engine/config.py` | `AppConfig`, `StrategyEntryConfig`, `RiskConfig` | 优先级 `init > OS Env (QE_*) > .env > YAML`。策略中心化分块（风控:策略:个股 = 1:1:N）：`strategy.strategies.<id>` 下维护 `risk`、`params`、`profiles` 与 `symbols`（支持 `exec_tfs` 多周期列表、`tf_params` 覆盖）；内置 `BTC/ETH`（`CRYPTO_MAJOR`）与 `XAU/XAG`（`PRECIOUS_METAL`）规格。 |
| `src/quant_engine/strategy/` | `registry.py`, `ports.py`, `multi_resampler.py`, `pa_v2/`, `pa_v2_1/`, `event_contract/` | 策略注册表、端口协议、无前视多周期重采样器、滚动 EMA/ATR、三大 PA 策略与 `ec_v1` 事件合约引擎。 |
| `src/quant_engine/risk/` | `PortfolioRiskGate`, `EventRiskGate` | 永续 6 阶段硬风控（去重、熔断、费损比、阻力空间、仓位计算：支持 `fixed`/`fractional_kelly`/`adaptive_kelly` 与回撤降仓；`max_positions_per_symbol=0` & `max_positions_per_tf=0` 支持跨周期/同周期多单并发，由组合总风险与相关性风险兜底）；事件合约风控支持固定/凯利/≤2阶受控阶梯、同窗并发锁、回撤半仓与日熔断。 |
| `src/quant_engine/oms/` | `PositionManager`, `ReconciliationEngine` | 多持仓状态机（`IDLE->PENDING_ENTRY->OPEN_INITIAL->OPEN_TRAILING->CLOSING->CLOSED`），按 `timeframe_filter` 隔离多周期轨道，管理 TTL/BE/分批止盈/追踪止损/MFE-MAE 与 `PositionAdvisor` 回调；`ReconciliationEngine` 负责启动与重连 4 类账本对账（接管仓位补挂 SL/TP、离线平仓补结算、缺失止损补挂、陈旧挂单清理）。 |
| `src/quant_engine/backtest/` | `BacktestRunner`, `EventBacktestRunner`, `MultiHorizonEventRunner` | 永续多周期并发回测（保守撮合、资金费率、PF/Payoff）；事件合约单/双周期（`5m+15m`）因果回测（Gate 费率、BSM 报价、Phase 1 入场与 Phase 2 结算隔离、裸 EV 与 MC95 审计）。 |
| `src/quant_engine/live/` | `LiveTradingEngine` | 实盘/模拟盘主循环（与 `BacktestRunner` 同构）：历史预热 -> 启动对账 -> 5m WS 订阅 -> 重采样驱动各 `(symbol, tf)` 实例 -> 风控与 OMS -> 下单（支持 `dry_run`）。 |
| `src/quant_engine/adapters/` | `paper_executor.py`, `binance_*`, `event_ws.py`, `rich_kline_fetcher.py`, `gate_event.py`, `connectivity.py`, `notifier.py` | 交易所与模拟适配：Binance 永续/历史/WS；事件合约双源 1m WS `BinanceDual1mWSFeed`（现货 `:9443/stream` + 永续 `/market/stream`）、`RichKlineFetcher`（HTTP 418 全局熔断）；`connectivity.py` 全链路诊断预检；`GateEventExecutor`（Shadow Dry-Run 与 API v4 HMAC-SHA512）。 |
| `src/quant_engine/storage/` | `SQLiteStore`, `EventSQLiteStore`, `ParquetStore`, `EventParquetStore`, `RollingEvent1mCache` | **环境×产品线物理隔离**：永续分库 `data/{backtest,demo,mainnet}.db`；事件合约分库 `data/event_{backtest,demo,mainnet}.db`（回测按 `run_id` 隔离，模拟/实盘连续单调实录+自然键去重）；Parquet 缓存 5m 历史与 `data/parquet/event_1m/` 1m 富数据。 |
| `src/quant_engine/evolution/` | `DatasetCurator`, `EvolutionOptimizer`, `PromotionGate`, `DriftMonitor` | 防过拟合演化闭环：行情切片 -> 消融 + Optuna WFO -> 4 关晋级门禁（OOS 笔数、衰减比、参数高原、MC95 回撤）-> 滚动漂移监控（GREEN/YELLOW/RED）。 |
| `src/quant_engine/dashboard/` | `app.py`, `schemas.py`, `tasks.py`, `event_tasks.py`, `static/*` | FastAPI + Lightweight Charts 双产品线工作台（顶栏切换 PA/EC，共享异步任务与 SSE 日志）：PA 侧覆盖复盘/多周期回测/演进/Binance 模拟盘；EC 侧独立覆盖事件复盘/5m+15m 回测/Purged WFO/Gate 守护进程。 |

### 核心事件主链路（回测与实盘同构）

```text
Base 5m Bar -> MultiTimeframeResampler (合成各 (symbol, exec_tf) / ctx_tf)
  ├─ ctx_tf 收盘 ──▶ StrategyEngine.on_context_bar()  [仅多周期策略]
  └─ exec_tf 收盘 ─▶ 1. Execution 回报撮合 -> OMS.on_fill()
                     2. OMS.on_bar(bar, timeframe_filter=tf) -> MFE/MAE、TTL、BE/棘轮/追踪止损、PositionAdvisor
                     3. StrategyEngine[tf].on_exec_bar() -> 0..N TradePlan
                     4. PortfolioRiskGate.evaluate() -> 6 阶段风控与凯利仓位
                     5. APPROVED -> OMS.submit_plan() -> ExecutionAdapter.place_order() -> SQLiteStore 审计
```

---

## 三、策略体系与扩展契约

- **统一契约**（`src/quant_engine/strategy/registry.py`）：所有策略实现 `StrategyEngineProtocol`（`strategy_id`、`exec_tf`、`ctx_tf`、`required_timeframes()`、`on_context_bar()`、`on_exec_bar()`、`build_snapshot()`），可选暴露 `opposing_level_provider`（供风控测阻力空间）与 `position_advisor`（供 OMS 主动管理持仓：`TIGHTEN_STOP`/`EXIT_NOW`/`MOVE_TO_BE`/`TRAIL_TO`）。
- **已注册策略总览**（`default_strategy_registry`，明细见 `.agents/rules/strategy-catalog.md`）：

| Strategy ID | 实现路径 | 周期架构 | 核心模型 | 子策略/模式 | 持仓顾问 | 定位 |
|---|---|---|---|---|---|---|
| `pa_v1_mvp` | `strategy/registry.py` + `scenarios/` | 多周期 (`5m+1h`) | 1H KeyZone + 4 态 `MarketRegime` | 3 Scenario | 无 | MVP 零回归基准 |
| `pa_v2` | `strategy/pa_v2/` | 多周期 (`15m+1h`) | HTF BOS/CHoCH + 4 态周期 + 信号 K 评分 | 4 Setup | 无 (OMS 结构追踪) | Phase 2 结构化 PA |
| `pa_v2.1` | `strategy/pa_v2_1/` | 单周期轨道 · 多周期并行 (`ctx_tf=None`) | L0–L6 Brooks 流水线 + 5 态周期 + 净交易者方程 | 12 Setup | `PaV21PositionAdvisor` | **永续主力策略** |
| `ec_v1` | `strategy/event_contract/` | 1m 基准 -> `5m+15m` 双事件窗 | 20 因果微观因子 + 滚动 Purged WFO 校准集成 + BSM | 4 执行模式 | `EventRiskGate` | **事件合约主力策略** |

---

## 四、常用入口与验证

- **PA 永续脚本**：`scripts/run_backtest.py`（回测）、`scripts/run_live_demo.py`（模拟/实盘）、`scripts/run_evolution.py` / `auto_optimize_pa_v2_1.py` / `optimize_pa_v2_1_btc.py`（演化寻优）、`scripts/diagnose_pa_v2_1.py`（离线诊断）、`scripts/manage_champion_versions.py`（冠军版本入库与 `config/champion_history.json` 同步）、`scripts/compare_branches.py`、`scripts/smoke_demo_order.py`。
- **EC 事件合约脚本**：`scripts/sync_event_data.py`（1m 双源同步）、`scripts/run_event_backtest.py`（单/双周期回测）、`scripts/evolve_event_strategy.py` / `evolve_dual_horizon.py`（Purged WFO 进化）、`scripts/run_event_live.py`（Shadow / Gate 实盘）。
- **工作台与测试**：`scripts/run_dashboard.py`（默认端口 `8000`）；每次修改代码后运行 `pytest` 确保全量测试通过。
