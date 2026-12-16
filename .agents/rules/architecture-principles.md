---
trigger: always_on
description: Quant Engine 核心架构原则、模块边界、事件主链路及全部已实现策略与子策略总览
---

# Quant Engine 架构指南与设计原则

> 本文档面向新会话与协作者，集中说明 `quant_engine` 的**设计理念、核心架构约束、当前系统分层与数据流、以及全部已实现策略与子策略（Scenario/Setup）**，便于快速建立全局上下文并安全开展开发、重构与策略迭代。
>
> 命令行参数、环境变量与运维步骤请另见 `docs/mvp/runbook.md`（修改脚本或配置时须同步维护该文档）；专业术语速查与全策略参数详解请见 `docs/glossary_and_strategy_params.md`（修改术语、风控或策略参数时须同步维护）。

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
| `src/quant_engine/domain/` | `enums.py`, `models.py` | 不可变领域契约：`Bar`、`InstrumentSpec`、`FeeProfile`、`PriceZone`、`EntrySpec`、`ExitPolicySpec`、`TradePlan`、`PlanRationale`、`OrderSpec`、`FillEvent`、`PositionContext`、`TradeRecord`、`RunRecord`、`ExperimentRecord`、`ParamVersionRecord` 等。 |
| `src/quant_engine/config.py` | `AppConfig`, `StrategyProfileConfig`, `RiskConfig`, `StorageConfig`, `ProxyConfig` | 配置优先级：`init > OS Env (QE_*) > .env > YAML`。策略参数采用 **4 层继承合并**：`Layer 0 Global -> Layer 1 AssetClassProfile -> Layer 2 SymbolOverride -> Layer 3 ActiveParamSnapshot`（或显式指定的 `strategy_profiles` 三档预设 `conservative` / `moderate` / `aggressive`）；支持按 `strategy_id:symbol` 独立解析执行周期（`strategy_exec_tfs`），并通过 `risk_presets`（`conservative` / `moderate` / `aggressive`）与 `resolve_risk_config()` 提供三档风控预设切换。 |
| `src/quant_engine/strategy/` | `registry.py`, `ports.py`, `multi_resampler.py`, `resampler.py`, `indicators.py`, `htf_context.py`, `scenarios/`, `pa_v2/`, `pa_v2_1/` | 策略注册表、策略-风控/OMS 端口协议、多周期无前视偏差重采样器（统一由 5m 基准 K 线合成目标周期）、滚动 EMA/ATR 及三大策略实现。 |
| `src/quant_engine/risk/` | `portfolio_gate.py` (`PortfolioRiskGate`) | **6 阶段硬风控门控**：1) 信号去重与 Webhook 过期校验；2) 账户权益与日内熔断（日亏上限/连亏熔断）；3) 最小止损距离 + Phase 2 摩擦成本比校验（`fee_to_risk_ratio <= max_fee_to_risk_ratio`）；4) 基于 `OpposingLevelProvider`（或计划 TP）的最小盈亏比空间校验；5) 基于单笔风险百分比与最大杠杆的仓位计算及 `step_size`/`min_notional` 规整；6) 单标的持仓数、禁对冲、组合总风险与相关性分组风险上限。 |
| `src/quant_engine/oms/` | `position_sm.py` (`PositionManager`), `reconciliation.py` (`ReconciliationEngine`) | 多持仓状态机（`IDLE -> PENDING_ENTRY -> OPEN_INITIAL -> OPEN_TRAILING -> CLOSING -> CLOSED`），管理入场 TTL/失位撤单、原生止损/止盈单、保本（BE）与分批止盈、结构跟踪止损、MFE/MAE 统计，并支持每根收盘 K 线回调策略侧 `PositionAdvisor`；`ReconciliationEngine` 负责启动与 WS 断线重连时的 4 类账本对账（Cases A/B/C/D：幽灵仓接管、离线平仓补结算、缺失止损补挂、陈旧挂单清理）。 |
| `src/quant_engine/backtest/` | `runner.py` (`BacktestRunner`, `BacktestReport`) | 历史事件回放引擎，输出按 `scenario` 与 `close_reason` 双维度归因的统计报告（胜率、期望 R、最大回撤 R、MFE 捕获率、同 K 线撮合歧义计数、资金费率成本等）。 |
| `src/quant_engine/live/` | `engine.py` (`LiveTradingEngine`) | 实盘/模拟盘运行主循环：历史预热 -> 启动对账 -> 订阅 Binance Mainnet 5m K 线 WS -> 重采样驱动策略 -> 风控与 OMS -> 执行器下单（支持 `dry_run`）。 |
| `src/quant_engine/adapters/` | `execution_base.py`, `paper_executor.py`, `binance_demo.py`, `binance_history.py`, `binance_ws.py`, `network.py`, `notifier.py` | 交易所与模拟撮合适配器。`PaperExecutor` 模拟 `MARKET`/`STOP_MARKET`/`LIMIT` 成交与 Maker/Taker 费率及滑点；`BinanceDemoExecutor` 对接 Binance Demo/Mainnet FAPI；`notifier` 支持控制台、飞书与 Telegram 告警。 |
| `src/quant_engine/storage/` | `sqlite_store.py` (`SQLiteStore`), `parquet_store.py` (`ParquetStore`) | **环境物理隔离**：`data/backtest.db`、`data/demo.db`、`data/mainnet.db` 分库存储，表内通过 `run_id` 与 `env_mode` 隔离（涵盖 `runs`, `bars_snapshot`, `context_snapshots`, `signals`, `orders`, `fills`, `trades`, `experiments`, `param_versions`）；`ParquetStore` 缓存历史原始 K 线。 |
| `src/quant_engine/evolution/` | `curator.py`, `optimizer.py`, `gates.py`, `drift_monitor.py` | 自动演化与防过拟合闭环：`DatasetCurator`（7 天滚动窗口 4 态行情切片：`RECENT_ADAPTIVE` / `REGIME_BALANCED` / `CUSTOM_SLICE`）-> `EvolutionOptimizer`（Stage 1 Setup 消融 + Stage 2 Optuna TPE 滚动 WFO，支持多进程并行）-> `PromotionGate`（4 关晋级门禁：OOS 最小交易笔数、OOS/IS 衰减比、参数高原稳定性扰动、1000 次蒙特卡洛 95 分位最大回撤）-> `DriftMonitor`（滚动期望 R、负向 CUSUM、MFE 捕获率、回撤与 Regime Shift 监控，输出 GREEN/YELLOW/RED）。 |
| `src/quant_engine/dashboard/` | `app.py`, `schemas.py`, `tasks.py`, `static/*` | FastAPI + TradingView Lightweight Charts 构成的 **Quant Engine Studio**：集 K 线/信号/交易/决策理由复盘、异步回测与数据同步、演化实验与参数版本管理（`CANDIDATE / SHADOW / ACTIVE / ARCHIVED`）、模拟盘守护进程启停于一体。 |

### 2.3 核心事件主链路（回测与实盘同构）

```text
Base 5m Bar (Parquet / Binance WS)
  │
  ▼
MultiTimeframeResampler (按 strategy.required_timeframes() 合成 exec_tf / ctx_tf)
  │
  ├─(ctx_tf 收盘)──▶ StrategyEngine.on_context_bar(ctx_bar)   [仅多周期策略]
  │
  └─(exec_tf 收盘)─▶ 1. PaperExecutor / 交易所回报先处理挂单撮合 -> OMS.on_fill()
                     2. OMS.on_bar(exec_bar) -> 更新 MFE/MAE、TTL、保本/移动止损、回调 PositionAdvisor
                     3. StrategyEngine.on_exec_bar(exec_bar, instrument, snapshot_id) -> 0..N TradePlan
                     4. PortfolioRiskGate.evaluate(plan, account, active_positions, opposing_level_provider)
                     5. 若 APPROVED -> OMS.submit_plan() -> 生成 OrderSpec -> ExecutionAdapter.place_order()
                     6. 审计落库 SQLiteStore (signals / orders / fills / trades / context_snapshots)
```

---

## 三、策略体系与扩展契约

### 3.1 统一契约与注册表

- **策略引擎协议**（`src/quant_engine/strategy/registry.py`）：所有策略均实现 `StrategyEngineProtocol`，暴露 `strategy_id`、`strategy_version`、`exec_tf`、`ctx_tf`、`required_timeframes()`、`on_context_bar()`、`on_exec_bar()`、`build_snapshot()`，以及两个可选端口属性：
  - `opposing_level_provider: OpposingLevelProvider | None`（供 `PortfolioRiskGate` Stage 4 测量前方阻力空间）
  - `position_advisor: PositionAdvisor | None`（供 `PositionManager` 在每根执行 K 线收盘时获取策略侧主动持仓管理指令：`TIGHTEN_STOP` / `EXIT_NOW` / `MOVE_TO_BE` / `TRAIL_TO`）
- **全局注册表**：`default_strategy_registry` 当前已注册 3 套策略引擎，支持无缝共存与 A/B 对比。

### 3.2 已实现策略总览对比

| Strategy ID | 实现类与路径 | 周期架构 | 上下文 / 市场周期模型 | 子策略 / Setup 数量 | 主动持仓顾问 (`PositionAdvisor`) | 当前定位 |
|---|---|---|---|---|---|---|
| `pa_v1_mvp` | `PaV1MvpEngine` (`strategy/registry.py` + `htf_context.py` + `scenarios/`) | 多周期（默认 `5m+1h`） | 1H `KeyZoneRegistry`（Swing + S/R Flip）+ 4 态 `MarketRegime` | **3** 个 Scenario | 无（依赖 OMS 默认规则） | MVP 零回归基准策略 |
| `pa_v2` | `PaV2Engine` (`strategy/pa_v2/`) | 多周期（默认 `15m+1h`） | HTF `StructureTracker`（BOS/CHoCH）+ 4 态 `MarketCycle` + 增强关键区（Swing/PDH-PDL/PWH-PWL）+ L3 `SignalBarScorer` | **4** 个 Setup | 无（使用 OMS Phase 2 结构跟踪止损与限价分批止盈） | Phase 2 多周期结构化 PA 引擎 |
| `pa_v2.1` | `PaV21Engine` (`strategy/pa_v2_1/`) | **纯单周期**（锁定 `ctx_tf=None`；配置快照默认 BTC `15m` / ETH `30m`） | L0 K 线解剖 + L1 单周期上下文 + L2 Always-In & 5 态 `BrooksCycle` + L3 `BarCounter` (H1-H3/L1-L3) + L5 净交易者方程 | **9** 个 Brooks Setup | **有**（`PaV21PositionAdvisor`，L6 主动管理） | **当前主力演化策略**（Al Brooks 纯单周期重构版） |

---

## 四、已实现策略与每个子策略的详细说明

### 4.1 `pa_v1_mvp`（v1.0 · 5m+1H MVP 基准策略）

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

### 4.2 `pa_v2`（v2.0 · 5 层多周期价格行为策略）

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

### 4.3 `pa_v2.1`（v2.1 · 纯单周期 Al Brooks 价格行为引擎 · 当前主力策略）

- **核心设计理念**：严格遵循 Al Brooks 原典，**强制纯单周期锁定**（`ctx_tf=None`，零 HTF K 线与零 HTF 阻力磁铁，避免跨周期噪音与过拟合）。同一根 K 线经由 **L0 → L6 七层流水线** 幂等分析：
  - **L0 `BarAnatomy`**（`anatomy.py`）：单次遍历提取不可变 `BarFeatures`（CLV、实体/影线比、ATR 比、前 K 重叠度、趋势 K / 十字星 / 内包 `ii` / `ioi` / 高潮 K / EMA 缺口 K）。
  - **L1 `ChartContext`**（`context.py` + `levels.py`）：维护单周期 EMA20（含斜率与连续缺口计数）、ATR14、无前视 Minor（lr=2）/ Major（lr=5）摆动点、交易区间 `TradingRangeState`（上/下 1/3 分位）、趋势线破坏与通道线过冲状态；`SingleTfOpposingLevelProvider` 为风控提供纯单周期对向摆动/区间边界。
  - **L2 `MarketCycleEngine`**（`cycle.py`）：维护 `AlwaysInDirection`（`AIL` / `AIS` / `NEUTRAL`）与 **5 态 `BrooksCycle`**（`BREAKOUT` / `TIGHT_CHANNEL` / `BROAD_CHANNEL` / `TRADING_RANGE` / `BARBWIRE`），其中 `BARBWIRE` 为硬禁交易状态，且对 TR 误清 Always-In 做结构保护。
  - **L3 `BarCounter`**（`bar_count.py`）：严格追踪 H1/H2/H3 与 L1/L2/L3 回调计数（含 `h2_setup_armed` / `l2_setup_armed` 预挂单状态）及三推楔形计数（`bull_push_count` / `bear_push_count`）。
  - **L4 9 个可插拔 Brooks Setup 检测器**（`setups/`）：按优先级竞争选优，统一受 `passes_brooks_discipline()` 约束（过滤高潮/过小/铁丝网/顺势纪律）。
  - **L5 `TradersEquationPlanner`**（`traders_equation.py`）：按 `(Setup × Cycle)` 匹配先验胜率 $P$，扣除双边手续费与滑点后校验净交易者方程 $P \cdot \text{Reward}_{\text{net}} - (1-P) \cdot \text{Risk}_{\text{net}} \ge \text{min\_ev\_r}$，区分 `SCALP`（快打目标）与 `SWING`（分批止盈 + 结构跟踪）构建 `TradePlan` 与中文 `PlanRationale`。
  - **L6 `PaV21PositionAdvisor`**（`advisor.py`）：实现 `PositionAdvisor` 端口，每根执行 K 线收盘向 OMS 提供主动管理建议——Always-In 反向翻转离场、入场早期连续 2 根强反向趋势 K 破信号极值离场、达 `time_stop_bars` 且 `MFE < 0.5R` 时间止损、可选弱延续收紧止损（默认关闭），以及基于 Major Swing 的结构跟踪与保本移损。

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

> **当前已落地的实盘/回测激活快照**（见 `config.py` `StrategyProfileConfig.active_snapshots` & `strategy_exec_tfs`）：
> - `pa_v2.1:BTCUSDT`：执行周期 `15m`，开启除 `TR_FADE` 外的 8 个 Setup，开启强反转离场。
> - `pa_v2.1:ETHUSDT`：执行周期 `30m`，开启 `H2_L2_EMA`、`FAILED_BREAKOUT`、`WEDGE_REVERSAL`、`DOUBLE_TOP_BOTTOM`、`MTR` 5 个 Setup。

---

## 五、新会话快速定位与验证指南

- **常用 CLI 入口（`scripts/`）**：
  - `scripts/run_backtest.py`：运行指定策略、标的与周期组合的历史回测并写入 `data/backtest.db`。
  - `scripts/run_live_demo.py`：启动 Binance Demo/Mainnet 实盘或 `--dry-run` 引擎。
  - `scripts/run_evolution.py` / `scripts/auto_optimize_pa_v2_1.py`：运行两阶段自动演化（消融 + Optuna WFO + PromotionGate）。
  - `scripts/run_dashboard.py`：启动 Quant Engine Studio Web 工作台（默认端口 `8000`）。
  - `scripts/compare_branches.py` / `scripts/smoke_demo_order.py`：策略/分支对比报告与 Demo 下单冒烟测试。
- **测试套件（`tests/`）**：涵盖基础设施、重采样、HTF 上下文、风控门控、OMS 状态机与对账、存储隔离、PA v2、PA v2.1（L0-L6、演化与修复回归）、回测引擎、Binance 适配、DriftMonitor 与 Workbench API。每次代码修改后均应运行 `pytest` 确保全量通过。
