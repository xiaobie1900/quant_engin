---
trigger: always_on
description: Quant Engine 核心架构原则、模块边界、事件主链路及全部已实现策略与子策略总览
---

# Quant Engine 架构指南与设计原则

> 本文档面向新会话与协作者，集中说明 `quant_engine` 的**设计理念、核心架构约束、当前系统分层与数据流、以及策略扩展契约总览**，便于快速建立全局上下文并安全开展开发、重构与策略迭代。
>
> - 各策略引擎与子策略（Scenario / Setup）详细说明见 `.agents/rules/strategy-catalog.md`；
> - 命令行参数、环境变量与运维步骤见 `docs/mvp/runbook.md`（修改脚本或配置时须同步维护）；
> - 专业术语速查与全策略参数详解见 `docs/glossary_and_strategy_params.md`（修改术语、风控或策略参数时须同步维护）。

---

## 一、设计理念与核心架构原则（高内聚 · 低耦合 · 可演化）

`quant_engine` 是一个**六边形（Ports & Adapters）、事件驱动、跨市场演进的纯价格行为（Price Action）量化交易引擎**（当前 MVP/Phase 2 聚焦 Binance USDS-M 永续合约，架构已预留美股/贵金属/能源期货的资产类别与交易日历扩展）。

所有开发与重构必须严格遵守以下 **7 条核心架构原则**：

1. **单向依赖边界（Ports & Adapters）**
   - 核心领域层（`domain/`、`strategy/`、`risk/`、`oms/`）只定义并依赖抽象接口（`Protocol` / ABC）与纯领域模型，**严禁反向引用** `adapters/`、`storage/`、`dashboard/`、`backtest/`、`live/` 或任何交易所 SDK、网络库、数据库驱动。
   - 领域与策略层严禁调用系统时钟（`datetime.now()` / `time.time()`），时间推进一律基于事件携带的 `ts_event`（UTC 毫秒时间戳）；所有价格、数量、盈亏与指标计算一律使用 `Decimal` 定点精度，杜绝浮点误差。

2. **单一职责与模块高内聚**
   - 每个模块只对一类业务变化负责：上下文/指标计算、信号生成、风控门控、持仓状态机、外部适配与持久化严格分离；避免出现跨层职责混杂的巨型类或函数。
   - 优先通过小而专一的辅助函数/策略组件组合行为，避免重复逻辑。

3. **契约优先，内部可替换**
   - 模块间通过不可变或强类型的领域模型与事件（`Bar`、`TradePlan`、`OrderSpec`、`FillEvent`、`TradeRecord`、`DecisionRationale` 等）通信，不直接依赖其他模块的私有状态。
   - 只要输入/输出契约不变，模块内部实现应保持可随时独立重构或替换。

4. **面向扩展与可插拔（开闭原则）**
   - 策略引擎（`StrategyEngineProtocol`）、策略场景/形态检测器（Scenarios / Setups）、对向阻力提供者（`OpposingLevelProvider`）、持仓管理顾问（`PositionAdvisor`）、行情源、执行器与存储实现均面向接口注册与组装；新增、替换或对比实验时尽量不改动引擎主循环。

5. **配置驱动与功能开关**
   - 策略阈值、风控比例与实验性特性开关收口到强类型配置（`Pydantic` / 不可变 `dataclass`），禁止在业务分支中散落魔法数字或硬编码开关；新特性应支持独立启停与安全回退。

6. **回测 / 模拟盘 / 实盘同构**
   - 回测与实盘强制复用同一套 `MultiTimeframeResampler` + `strategy/` + `risk/` + `oms/` 核心链路，仅替换外层数据源与执行器适配器（`PaperExecutor` vs `BinanceDemoExecutor`），避免双份实现分叉。

7. **测试护城河与架构守卫**
   - 领域层保持纯内存、无外部 IO，确保可快速编写单元测试；进行重构或行为调整前先确认/补充对应测试，修改后运行 `pytest` 验证再提交。

---

## 二、当前系统架构说明

### 2.1 分层拓扑与依赖方向

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  应用编排与交互层 (Orchestration & UI)                                       │
│  backtest/runner.py  │  live/engine.py  │  evolution/*  │  dashboard/*     │
└──────────────┬───────────────┬──────────────────┬──────────────┬───────────┘
               │ 组装与驱动     │                  │              │
               ▼               ▼                  ▼              ▼
┌────────────────────────────────────────────────────────┐  ┌────────────────┐
│  核心领域层 (Pure Domain · Zero IO · Decimal)            │  │ 基础设施适配层  │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  │  │ adapters/*     │
│  │ strategy/    │─▶│ risk/        │─▶│ oms/         │  │  │  - binance_ws  │
│  │  - registry  │  │  - Portfolio │  │  - Position  │  │  │  - binance_demo│
│  │  - ports     │  │    RiskGate  │  │    Manager   │  │  │  - binance_hist│
│  │  - resampler │  │    (6-stage) │  │  - Reconcile │  │  │  - paper_exec  │
│  │  - pa_v1/2/21│  └──────────────┘  └──────▲───────┘  │  │  - notifier    │
│  └──────┬───────┘                           │          │  │ storage/*      │
│         │   PositionAdvisor / OpposingLevel │          │  │  - sqlite_store│
│         └───────────────(Ports)─────────────┘          │  │  - parquet     │
│  ┌──────────────────────────────────────────────────┐  │  └────────────────┘
│  │ domain/ (enums.py, models.py) · config.py        │  │
│  └──────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────┘
```

### 2.2 核心模块职责清单

| 目录 / 模块 | 核心类 / 文件 | 职责说明 |
|---|---|---|
| `src/quant_engine/domain/` | `enums.py`, `models.py`, `event_models.py` | 不可变领域契约：`Bar`、`InstrumentSpec`、`FeeProfile`、`PriceZone`、`EntrySpec`、`ExitPolicySpec`、`TradePlan`、`PlanRationale`、`OrderSpec`、`FillEvent`、`TradeRecord`、`RunRecord`、`ExperimentRecord`、`ParamVersionRecord`，以及事件合约契约 `RichBar`、`GateEventFeeModel`、`EventOrderBookQuote`、`EventSignalPlan`、`EventTradeRecord` 等。 |
| `src/quant_engine/config.py` | `AppConfig`, `StrategyProfileConfig`, `StrategyEntryConfig`, `RiskConfig`, `StorageConfig`, `ProxyConfig` | 配置优先级：`init > OS Env (QE_*) > .env > YAML`。采用 **策略中心化分块结构（风控 : 策略 : 个股 = 1 : 1 : N）**：在 `strategy.strategies.<strategy_id>` 下统一分块维护 `risk`（1:1 策略风控，含凯利与回撤降仓配置）、`params`（策略参数）、`profiles`（三档预设）与 `symbols`（1:N 个股配置，支持 `exec_tfs` 多周期列表、`tf_params` 周期级参数覆盖、`risk`/`params`），内置 `BTCUSDT`/`ETHUSDT`（`CRYPTO_MAJOR`）与 `XAUUSDT`/`XAGUSDT`（`PRECIOUS_METAL`）合约规格。 |
| `src/quant_engine/strategy/` | `registry.py`, `ports.py`, `multi_resampler.py`, `resampler.py`, `indicators.py`, `htf_context.py`, `scenarios/`, `pa_v2/`, `pa_v2_1/`, `event_contract/` | 策略注册表、策略-风控/OMS 端口协议、多周期无前视偏差重采样器、滚动 EMA/ATR、三大价格行为策略及 `ec_v1` 多因子概率事件合约引擎。 |
| `src/quant_engine/risk/` | `portfolio_gate.py` (`PortfolioRiskGate`), `event_gate.py` (`EventRiskGate`) | **6 阶段永续合约硬风控门控**（去重、熔断、费损比、阻力空间、仓位计算——支持 `fixed` / `fractional_kelly` / `adaptive_kelly` 经验贝叶斯凯利与回撤阶梯降仓；支持 `max_positions_per_symbol=0` 与 `max_positions_per_tf=0` 取消单品种/单周期单仓限制，实现单品种跨周期与同周期多单并发，由 `max_portfolio_risk_pct` 与 `max_correlated_risk_pct` 统一兜底）；以及**事件合约风控门控 `EventRiskGate`**（支持固定比例/分数凯利/硬封顶≤2阶受控阶梯仓位、同窗口相关性并发锁、回撤自动半仓与日内熔断）。 |
| `src/quant_engine/oms/` | `position_sm.py` (`PositionManager`), `reconciliation.py` (`ReconciliationEngine`) | 多持仓状态机（`IDLE -> PENDING_ENTRY -> OPEN_INITIAL -> OPEN_TRAILING -> CLOSING -> CLOSED`），支持 `timeframe_filter` 实现单品种多周期与多单并发轨道隔离，管理入场 TTL/失位撤单、原生止损/止盈单、保本（BE）与分批止盈、结构跟踪止损、MFE/MAE 统计，并支持每根收盘 K 线回调策略侧 `PositionAdvisor`；`ReconciliationEngine` 负责启动与 WS 断线重连时的 4 类账本对账（Cases A/B/C/D：策略驱动接管已有仓位并绑定/补挂 SL 与 TP、离线平仓补结算、同品种多持仓逐笔校验缺失止损并补挂、陈旧挂单清理）。 |
| `src/quant_engine/backtest/` | `runner.py` (`BacktestRunner`, `BacktestReport`), `event_runner.py` (`EventBacktestRunner`, `MultiHorizonEventRunner`) | 永续历史事件回放引擎（支持单品种多周期 `exec_tfs` 独立轨道并发、保守同 K 线撮合、资金费率及 `profit_factor`/`payoff_ratio` 指标），以及**事件合约单周期/双周期（`5m+15m`）因果回测引擎**（精确模拟 Gate `0% Maker / 0.07·p·(1-p) Taker` 费率、BSM 公允盘口报价、Phase 1 入场与 Phase 2 到期结算隔离、裸等额 EV 与千次蒙特卡洛 MC95 审计）。 |
| `src/quant_engine/live/` | `engine.py` (`LiveTradingEngine`) | 实盘/模拟盘运行主循环（与 `BacktestRunner` 多周期同构）：按品种多周期历史预热 -> 启动对账 -> 订阅 Binance Mainnet 5m K 线 WS -> 重采样驱动各 `(symbol, tf)` 独立策略实例 -> 风控与 `timeframe_filter` 隔离 OMS -> 执行器下单（支持 `dry_run`）。 |
| `src/quant_engine/adapters/` | `execution_base.py`, `paper_executor.py`, `binance_demo.py`, `binance_history.py`, `binance_ws.py`, `event_ws.py`, `rich_kline_fetcher.py`, `gate_event.py`, `connectivity.py`, `network.py`, `notifier.py` | 交易所与模拟撮合适配器。包含永续合约适配、事件合约双源 1m 富 K 线流式订阅器 `BinanceDual1mWSFeed`（现货 `:9443/stream` + 永续 `/market/stream` 新路由）、Keep-Alive 并发批拉取器 `RichKlineFetcher`（HTTP 418 封禁立即全局熔断不重试）、统一全链路网络诊断与启动预检门禁 `connectivity.py`（覆盖出口 IP、币安现货/永续/WS/模拟合约时钟与鉴权、Gate 测试网/主网与鉴权，解码 `-1003` 解封北京时间并输出修复建议），以及 Gate 事件合约 Shadow Dry-Run 与 API v4 HMAC-SHA512 签名执行器 `GateEventExecutor`。 |
| `src/quant_engine/storage/` | `sqlite_store.py` (`SQLiteStore`), `event_sqlite_store.py` (`EventSQLiteStore`), `parquet_store.py` (`ParquetStore`), `event_parquet_store.py` (`EventParquetStore`, `RollingEvent1mCache`) | **环境与产品线双重物理隔离**：永续合约分库存储 `data/backtest.db`、`data/demo.db`、`data/mainnet.db`；事件合约独立分库存储 `data/event_backtest.db`（按 `run_id` 会话隔离，支持历史倒退重放）、`data/event_demo.db` 与 `data/event_mainnet.db`（连续单调实录，不按会话隔离，自然键幂等去重）；`ParquetStore` 缓存 5m 历史 K 线，`EventParquetStore` 缓存 `data/parquet/event_1m/` 下的 1m 现货/永续富微观结构数据，`RollingEvent1mCache` 为实时事件循环提供只读预热种子与 `.live_cache/` 滚动增量缓存。 |
| `src/quant_engine/evolution/` | `curator.py`, `optimizer.py`, `gates.py`, `drift_monitor.py` | 自动演化与防过拟合闭环：`DatasetCurator`（7 天滚动窗口 4 态行情切片：`RECENT_ADAPTIVE` / `REGIME_BALANCED` / `CUSTOM_SLICE`）-> `EvolutionOptimizer`（Stage 1 Setup 消融 + Stage 2 Optuna TPE 滚动 WFO，支持多进程并行）-> `PromotionGate`（4 关晋级门禁：OOS 最小交易笔数、OOS/IS 衰减比、参数高原稳定性扰动、1000 次蒙特卡洛 95 分位最大回撤）-> `DriftMonitor`（滚动期望 R、负向 CUSUM、MFE 捕获率、回撤与 Regime Shift 监控，输出 GREEN/YELLOW/RED）。 |
| `src/quant_engine/dashboard/` | `app.py`, `schemas.py`, `tasks.py`, `event_tasks.py`, `static/*` | FastAPI + TradingView Lightweight Charts 构成的 **Quant Engine Studio（双产品线工作台）**：顶栏支持 `永续合约 (PA)` 与 `事件合约 (EC)` 独立切换，共享异步任务/SSE 日志抽屉与主题系统；PA 侧覆盖图表复盘、策略联动回测（含 `BTCUSDT`/`ETHUSDT`/`XAUUSDT`/`XAGUSDT` 与多周期支持）、自动演进与 Binance 模拟盘守护进程（自动过滤 `ec_v1`）；EC 侧独立提供事件复盘（回测按会话 / Shadow 与 Gate 实盘连续实录）、5m+15m 双周期回测、Purged WFO 演进与独立 Gate 守护进程（可与 PA 模拟盘并行运行）。 |

### 2.3 核心事件主链路（回测与实盘同构）

```text
Base 5m Bar (Parquet / Binance WS)
  │
  ▼
MultiTimeframeResampler (按所有 (symbol, exec_tf) 所需的唯一周期集合合成 exec_tf / ctx_tf)
  │
  ├─(ctx_tf 收盘)──▶ StrategyEngine.on_context_bar(ctx_bar)   [仅多周期策略]
  │
  └─(exec_tf 收盘)─▶ 1. PaperExecutor / 交易所回报先处理挂单撮合 -> OMS.on_fill()
                     2. OMS.on_bar(exec_bar, timeframe_filter=tf) -> 按周期轨道隔离更新 MFE/MAE、TTL、保本/利润棘轮/追踪止损、回调 PositionAdvisor
                     3. StrategyEngine[tf].on_exec_bar(exec_bar, instrument, snapshot_id) -> 0..N TradePlan
                     4. PortfolioRiskGate.evaluate(plan, account, active_positions, opposing_level_provider) [含凯利仓位/回撤降仓/MAX_POSITIONS_PER_TF]
                     5. 若 APPROVED -> OMS.submit_plan() -> 生成 OrderSpec -> ExecutionAdapter.place_order()
                     6. 审计落库 SQLiteStore (signals / orders / fills / trades / context_snapshots)
```

---

## 三、策略体系与扩展契约

### 3.1 统一契约与注册表

- **策略引擎协议**（`src/quant_engine/strategy/registry.py`）：所有策略均实现 `StrategyEngineProtocol`，暴露 `strategy_id`、`strategy_version`、`exec_tf`、`ctx_tf`、`required_timeframes()`、`on_context_bar()`、`on_exec_bar()`、`build_snapshot()`，以及两个可选端口属性：
  - `opposing_level_provider: OpposingLevelProvider | None`（供 `PortfolioRiskGate` Stage 4 测量前方阻力空间）
  - `position_advisor: PositionAdvisor | None`（供 `PositionManager` 在每根执行 K 线收盘时获取策略侧主动持仓管理指令：`TIGHTEN_STOP` / `EXIT_NOW` / `MOVE_TO_BE` / `TRAIL_TO`）
- **全局注册表**：`default_strategy_registry` 当前已注册 4 套策略引擎，支持无缝共存与 A/B 对比。

### 3.2 已实现策略总览对比

| Strategy ID | 实现类与路径 | 周期架构 | 上下文 / 市场周期模型 | 子策略 / Setup 数量 | 主动持仓顾问 (`PositionAdvisor`) | 当前定位 |
|---|---|---|---|---|---|---|
| `pa_v1_mvp` | `PaV1MvpEngine` (`strategy/registry.py` + `htf_context.py` + `scenarios/`) | 多周期（默认 `5m+1h`） | 1H `KeyZoneRegistry`（Swing + S/R Flip）+ 4 态 `MarketRegime` | **3** 个 Scenario | 无（依赖 OMS 默认规则） | MVP 零回归基准策略 |
| `pa_v2` | `PaV2Engine` (`strategy/pa_v2/`) | 多周期（默认 `15m+1h`） | HTF `StructureTracker`（BOS/CHoCH）+ 4 态 `MarketCycle` + 增强关键区（Swing/PDH-PDL/PWH-PWL）+ L3 `SignalBarScorer` | **4** 个 Setup | 无（使用 OMS Phase 2 结构跟踪止损与限价分批止盈） | Phase 2 多周期结构化 PA 引擎 |
| `pa_v2.1` | `PaV21Engine` (`strategy/pa_v2_1/`) | **纯单周期轨道 · 支持分品种多周期并行**（每轨道 `ctx_tf=None`，按品种配置 `exec_tfs` 与 `tf_params`，覆盖 `BTC/ETH/XAU/XAG`） | L0 K 线解剖 + L1 单周期上下文（含慢 EMA、`prev_tr` 防前视快照）+ L2 Always-In（含单根爆发翻转与慢均线护旗）& 5 态 `BrooksCycle` + L3 `BarCounter` (H1-H3/L1-L3) + L5 净交易者方程与可配置入场/出场/对向封顶模式 | **12** 个 Brooks Setup（含 `COMPRESSION_BREAKOUT`） | **有**（`PaV21PositionAdvisor`，L6 主动管理，含利润棘轮 `ADVISOR_PROFIT_LOCK` 与 Minor Swing / ATR / EMA 追踪） | **永续合约主力策略**（Al Brooks 纯单周期跨品种重构版） |
| `ec_v1` | `EventContractEngine` (`strategy/event_contract/`) | **1m 基准 -> `5m+15m` 双周期事件窗**（`AssetClass.CRYPTO_EVENT`） | 4 大正交簇 20 因子无前视微观结构特征 + 跨品种池化滚动 Purged WFO 校准概率集成（L2 Logistic / Gated / GBDT + Platt）+ BSM 数字期权公允定价 | **4** 套可热切换冗余执行模式（`ANCHOR_5050_HOLD` 等） | 独立 `EventRiskGate`（固定/凯利/≤2阶受控阶梯 + 日熔断 + 回撤半仓） | **加密货币事件合约主力策略**（面向 Gate 5m/15m 订单簿二元事件合约） |

> 各策略与全部子策略（Scenario / Setup）的触发条件、风控规则与激活快照已拆分至独立规则文档：`.agents/rules/strategy-catalog.md`。

---

## 四、新会话快速定位与验证指南

- **常用 CLI 入口（`scripts/`）**：
  - `scripts/run_backtest.py`：运行指定策略、标的与周期组合的历史回测并写入 `data/backtest.db`。
  - `scripts/run_live_demo.py`：启动 Binance Demo/Mainnet 实盘或 `--dry-run` 引擎。
  - `scripts/run_evolution.py` / `scripts/auto_optimize_pa_v2_1.py` / `scripts/optimize_pa_v2_1_btc.py`：运行两阶段自动演化（消融 + Optuna WFO + PromotionGate）及 BTCUSDT 分阶段防过拟合寻优与封存 Holdout 验收。
  - `scripts/diagnose_pa_v2_1.py`：输出 `pa_v2.1` 全链路信号漏斗与离线 ZigZag 错失行情覆盖率诊断（仅离线分析，不作为策略输入）。
  - `scripts/run_dashboard.py`：启动 Quant Engine Studio Web 工作台（默认端口 `8000`）。
  - `scripts/compare_branches.py` / `scripts/smoke_demo_order.py`：策略/分支对比报告与 Demo 下单冒烟测试。
  - `scripts/manage_champion_versions.py`：同步当前 YAML 冠军参数至独立 SQLite `param_versions`（晋升新冠军时自动归档旧冠军并记录精确 CST 时间与简介），支持导出/导入 Git 跟踪历史镜像 `config/champion_history.json`。
  - `scripts/sync_event_data.py` / `scripts/run_event_backtest.py` / `scripts/evolve_event_strategy.py` / `scripts/evolve_dual_horizon.py` / `scripts/run_event_live.py`：事件合约 1m 双源数据同步、单/双周期因果回测、Optuna Purged WFO 进化验收与实时 Shadow Dry-Run / Gate API v4 引擎。
- **测试套件（`tests/`）**：涵盖基础设施、重采样、HTF 上下文、风控门控、OMS 状态机与对账、存储隔离、PA v2、PA v2.1（L0-L6、演化与修复回归）、回测引擎、Binance 适配、DriftMonitor 与 Workbench API。每次代码修改后均应运行 `pytest` 确保全量通过。
