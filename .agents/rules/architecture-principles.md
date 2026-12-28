---
trigger: always_on
description: Quant Engine 核心架构红线、双产品线（永续 PA / 事件 EC）模块边界、事件主链路与文档索引
---

# Quant Engine 架构指南与设计原则

> **双产品线演进定位**：
> - **永续合约线（PA · Binance USDS-M）**：唯一实盘主力 **`pa_v2.1`**（规则见 `.agents/rules/pa-v2-1.md`）。
> - **事件合约线（EC · Gate.io `5m+15m`）**：唯一实盘主力 **`ec_v1`**（规则见 `.agents/rules/ec-v1.md`）。
> - 历史策略 `pa_v1_mvp`、`pa_v2` 已冻结归档（低权重，仅保留接口兼容与零回归对比）。
> - **详细文档索引**：完整策略与冠军明细见 `docs/strategy_catalog.md`；术语与全量参数见 `docs/glossary_and_strategy_params.md`；CLI 与运维见 `docs/mvp/runbook.md`。

---

## 一、核心架构原则（7 条红线）

`quant_engine` 是**六边形（Ports & Adapters）、事件驱动、零前视**的量化引擎，所有改动必须遵守：

1. **单向依赖边界**：核心领域层（`domain/`、`strategy/`、`risk/`、`oms/`）只依赖抽象接口（`Protocol`/ABC）与纯领域模型，**严禁反向引用** `adapters/`、`storage/`、`dashboard/`、`backtest/`、`live/` 或交易所 SDK / 网络库 / 数据库驱动。
2. **确定性时钟与定点精度**：领域与策略层严禁调用系统时钟（`datetime.now()`/`time.time()`），时间一律由事件 `ts_event`（UTC ms）驱动；价格、数量、盈亏与 PA 指标一律使用 `Decimal`（EC 特征/概率矩阵在 `factors.py`/`probability.py` 用 NumPy，但报价、费率、下单与账本结算严格转回 `Decimal`）。
3. **单一职责与契约优先**：特征/上下文、信号生成、风控门控、持仓状态机、外部适配与持久化严格解耦；模块间仅通过不可变领域契约通信。
4. **可插拔扩展（开闭原则）**：策略引擎（`StrategyEngineProtocol`）、PA Setup、`OpposingLevelProvider`、`PositionAdvisor`、EC 执行模式、行情源、执行器与存储均面向接口组装，扩展不改主循环。
5. **配置驱动与开关隔离**：阈值、风控比例与实验开关收口至强类型配置（`AppConfig` / `PaV21Config` / `EventStrategyConfig`），禁止散落魔法数字；配置优先级 `init > OS Env (QE_*) > .env > YAML`。
6. **回测 / 模拟盘 / 实盘同构**：
   - PA 线复用同一套 `MultiTimeframeResampler` + `PaV21Engine` + `PortfolioRiskGate` + `PositionManager`，仅替换行情源与执行器（`PaperExecutor` vs `BinanceDemoExecutor`）。
   - EC 线复用同一套 `EventFactorExtractor` + `fit_pooled_event_ensemble()` + `EventExecutionPolicy` + `EventRiskGate`，保证回测与 `run_event_live.py` 完全同构。
7. **测试护城河与产品线隔离**：领域层纯内存无外部 IO；PA 与 EC 的数据库、Parquet 缓存、守护进程与工作台视图物理隔离；每次修改代码后须运行 `pytest` 全量验证。

---

## 二、系统分层与模块边界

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

| 分层 / 线路 | 目录与核心类 | 职责与边界 |
|---|---|---|
| **公共基础** | `domain/` (`enums`, `models`, `event_models`), `config.py` (`AppConfig`) | 不可变领域契约；策略中心化配置（风控:策略:个股 = 1:1:N，支持 `exec_tfs` 与 `tf_params`）；内置 `BTC/ETH` 与 `XAU/XAG` 规格。 |
| **PA 永续线** | `strategy/pa_v2_1/`, `risk/PortfolioRiskGate`, `oms/PositionManager`, `oms/ReconciliationEngine`, `backtest/runner.py`, `live/engine.py`, `evolution/*` | 纯单周期轨道多周期并发（`ctx_tf=None`）；6 阶段硬风控 + 凯利/回撤降仓；OMS 按 `timeframe_filter` 隔离多单与 4 类对账；消融 + Optuna WFO + 4 关门禁 + 漂移监控。 |
| **EC 事件线** | `strategy/event_contract/`, `risk/EventRiskGate`, `backtest/event_runner.py`, `adapters/event_ws.py`, `rich_kline_fetcher.py`, `gate_event.py` | 1m 双源富数据 -> 20 因果因子 -> 6 币种池化 Purged WFO 校准概率 -> BSM 与 Gate 费率校验 -> Phase 1 入场 / Phase 2 结算隔离；支持 Shadow 与 Gate API v4。 |
| **存储与工作台** | `storage/` (`SQLiteStore`, `EventSQLiteStore`, `ParquetStore`, `EventParquetStore`, `RollingEvent1mCache`), `dashboard/`, `dashboard_web/` | 双线分库：`data/{backtest,demo,mainnet}.db` 与 `data/event_{backtest,demo,mainnet}.db`；FastAPI + React/TypeScript/Tailwind/PWA + Lightweight Charts 响应式多端工作台（桌面/平板/手机自适应，支持内网访问令牌 `QE_DASHBOARD_TOKEN`；PA 模拟盘与 EC Gate 守护进程可并行运行）。 |

---

## 三、策略注册总览（`default_strategy_registry`）

| 产品线 | Strategy ID | 权重定位 | 周期架构 | 实现路径 |
|---|---|---|---|---|
| **永续 (PA)** | **`pa_v2.1`** | **唯一实盘主力（高权重）** | 纯单周期轨道 · 多周期并发 (`ctx_tf=None`) | `strategy/pa_v2_1/` |
| **事件 (EC)** | **`ec_v1`** | **唯一实盘主力（高权重）** | 1m 双源 -> `5m+15m` 双事件窗 | `strategy/event_contract/` |
| 历史归档 (PA) | `pa_v2` / `pa_v1_mvp` | 低权重冻结（仅兼容/回归） | 多周期 (`15m+1h` / `5m+1h`) | `strategy/pa_v2/`, `strategy/scenarios/` |

---

## 四、常用入口与验证

- **PA 永续线**：`scripts/run_backtest.py`、`run_live_demo.py`、`run_evolution.py`、`auto_optimize_pa_v2_1.py`、`optimize_pa_v2_1_btc.py`、`diagnose_pa_v2_1.py`、`manage_champion_versions.py`、`compare_branches.py`、`smoke_demo_order.py`；TradingView 1:1 回测移植见 `tradingview/pa_v2_1_strategy.pine`（使用说明见 `tradingview/README.md`）。
- **EC 事件线**：`scripts/sync_event_data.py`、`run_event_backtest.py`、`evolve_event_strategy.py`、`evolve_dual_horizon.py`、`run_event_live.py`。
- **工作台与测试**：`scripts/run_dashboard.py`（默认端口 `8000`）；改动后运行 `pytest` 全量验证。
