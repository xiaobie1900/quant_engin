# 跨市场 PA 量化交易系统 — 架构设计蓝图（Specification）

> [!NOTE]
> 本文档为系统设计规格书，聚焦 **MVP（币安 U 本位合约模拟盘 + 本地回测）** 的工程落地，同时从架构层面严格保证后期无痛迁移至 **NautilusTrader**、平滑接入 **TradingView Webhook**、以及扩展 **IBKR 美股 / A 股**。
>
> **策略作用域提示**：文档中涉及「1H 大周期合成、1H `KeyZone Registry` 支撑阻力带、以 1H 方向/关键带驱动策略与风控第 4 道」的策略层设计**仅适用于 MVP 阶段策略（`pa_v1_mvp`）**，不得污染 `pa_v2`、`pa_v2.1`（纯单周期）以及后续所有 PA 新开发/升级策略。

---

## 1. 演进路线与核心目标

| 阶段 | 核心目标 | 覆盖市场 / 通道 | 运行环境 |
| :--- | :--- | :--- | :--- |
| **Phase 1（MVP 闭环）** | 跑通「主网行情 -> 1H/5m PA 引擎 -> 组合风控 -> 动态开平仓 -> 启动/重连对账 -> 全链路落盘」与历史回测验证 | 币安 U 本位永续合约（主网只读行情 + 本地仿真 / 合约 Demo API） | 本地 Windows 笔记本（带 HTTP/SOCKS5 代理） |
| **Phase 2（增强与复盘）** | 接入 TradingView Webhook 双信号源；搭建主流本地可视化复盘面板（FastAPI + React/Vite + `TradingView lightweight-charts`，或轻量 Streamlit）；接入飞书/TG 告警与远程控制 | 同上 + TradingView Webhook | 轻量海外 VPS（Docker 7×24） + 本地复盘 |
| **Phase 3（工业级多市场）** | 核心策略与风控模块迁移至 **NautilusTrader**；接入宏观财经日历/突发快讯风控；扩展美股与未来 A 股 | 币安 + **IBKR（美国主体）** / 复星 OpenAPI + 预留 A 股（MiniQMT） | 海外 VPS / 多节点部署 |

---

## 2. 总体六边形架构（Hexagonal + Event-Driven）

核心原则：**领域核心（Domain Brain）与外部基础设施（Infra Adapters）彻底隔离**。Python PA 策略引擎与 TradingView Webhook 作为平等的「信号生产者」，统一进入风控与订单管理中枢。

```mermaid
flowchart TB
    subgraph Producers["信号生产层 (Signal Producers)"]
        WS["Binance Mainnet WS (5m 实时流)"] --> AGG["单源多周期合成器 (5m -> 1H)"]
        AGG --> CTX["1H 上下文与关键位注册中心 (KeyZone Registry)"]
        AGG --> REG["市场状态机 (Market Regime)"]
        CTX --> PA["5m 可插拔 PA 场景引擎 (Pattern Plugins)"]
        REG --> PA
        TV["预留: TradingView Webhook (FastAPI + 鉴权/幂等/防过期)"]
    end

    PA --> SIG["标准交易意图事件 (TradeSignal / TradePlan)"]
    TV --> SIG

    subgraph Core["统一中枢层 (Domain Core)"]
        SIG --> RISK["组合风控门控 (PortfolioRiskGate)"]
        RISK --> PM["多持仓状态机与 OMS (PositionManager)"]
        REC["启动/重连自动对账引擎 (ReconciliationEngine)"] <--> PM
    end

    subgraph Infra["基础设施适配层 (可替换为 NautilusTrader)"]
        PM --> EXEC["ExecutionAdapter 接口"]
        EXEC --> PAPER["PaperExecutor (本地仿真 / 回测)"]
        EXEC --> BNDEMO["BinanceDemoExecutor (合约模拟盘 REST/WS)"]
        EXEC --> NT["未来: NautilusTrader (Binance / IBKR / A股)"]
        PROXY["统一网络代理层 (HTTP / SOCKS5 ProxyConfig)"] --- WS
        PROXY --- BNDEMO
    end

    subgraph Storage["可观测性与落盘层"]
        DB["SQLite / DuckDB (全链路 5 张核心表)"]
        PQ["Parquet (历史大批量 K 线回测库)"]
        UI["未来: 主流本地复盘面板 (FastAPI + React + lightweight-charts)"]
        NOTIFY["飞书 / Telegram 告警"]
    end

    CTX -.-> DB
    RISK -.-> DB
    PM -.-> DB
    DB -.-> UI
    PM -.-> NOTIFY
    REC -.-> NOTIFY
```

---

## 3. 如何为 NautilusTrader 平滑迁移铺路？

### 3.1 必须遵守的 3 条编码铁律
1. **严禁调用系统时钟**：策略、指标、状态机内禁止出现 `datetime.now()` 或 `time.time()`，所有时间判断（K 线收盘、挂单 TTL、时间止损、冷却期）必须严格读取事件携带的 `bar.ts_event`（UTC 毫秒/纳秒时间戳），确保回测与实盘完全确定性一致。
2. **增量滑窗状态计算**：禁止每来一根 5m Bar 就对全量 `pandas.DataFrame` 重算一遍。所有特征（ATR、EMA、Swing 分形点、KeyZones）必须以**有限滑窗（`deque`）增量更新**，天然对齐 NautilusTrader 的逐 Bar 事件推进模型。
3. **定点数精度（`Decimal`）**：所有价格、下单数量、风险敞口、保证金、手续费计算均采用 `Decimal` 并遵循交易所 `tickSize` / `stepSize` 舍入规范，杜绝 `float` 精度漂移导致的实盘拒单。

### 3.2 MVP 组件与 NautilusTrader 1:1 映射关系

| MVP 模块 | 职责与接口边界 | 迁移 NautilusTrader 后的去向 |
| :--- | :--- | :--- |
| `domain/models.py` | `Bar`, `PriceZone`, `TradePlan`, `OrderSpec`, `PositionContext` | 保留业务领域模型；极薄适配层对接 NT 原生类型 |
| `strategy/htf_context.py` | 1H 关键支撑阻力带（`KeyZone Registry`）与市场状态判定 | **100% 复用**，挂载至 NT `Strategy` |
| `strategy/scenarios/*` | 5m 各 PA 场景插件（输入 `Bar` + `Context` -> 输出 `TradePlan`） | **100% 复用**，在 NT `Strategy.on_bar()` 内触发 |
| `risk/portfolio_gate.py` | 以损定仓、R:R 校验、相关性组合风险上限、日内熔断 | **100% 复用** |
| `oms/position_sm.py` | `Buy Stop` TTL 管理、目标后追踪止盈、前提失效离场逻辑 | 复用状态决策逻辑；发单/改单动作委托给 NT `OrderFactory` |
| `adapters/binance_ws.py` | 主网 5m K 线 WebSocket + 代理 + 心跳检测 | 替换为 NT 原生 `BinanceDataClient` |
| `adapters/binance_demo.py` | 币安合约模拟盘 REST 下单、条件止损单、用户数据流 | 替换为 NT 原生 `BinanceExecutionClient`（及 `IBKRClient`） |
| `backtest/runner.py` | 单线程事件回放循环 + 真实费率/滑点模拟 | 替换为 NT Rust `BacktestEngine` |

---

## 4. 1H + 5m 场景化 PA 策略设计（仅适用于 MVP 阶段策略）

> [!WARNING]
> **严禁跨策略污染**：本节全部「将 1H 大周期带入策略上下文、1H 关键带（`KeyZone Registry`）与 1H 驱动的市场状态机」设计**仅适用于 MVP 阶段策略（`pa_v1_mvp`）**。`pa_v2`、`pa_v2.1`（纯单周期引擎，参见 [pa_v2_1_brooks_rebuild.md](../phase2/pa_v2_1_brooks_rebuild.md)）及后续新开发/升级的 PA 策略必须保持独立上下文与周期声明，**不得**被 MVP 的大周期强依赖污染。

### 4.1 单源多周期合成（严防未来函数）
* 系统仅订阅币安主网 **5m**（或 1m）单一 K 线源，在内存中严格按整点对齐合成 **1H** K 线。
* **防偷看铁律**：在 `14:35` 的 5m 收盘回调中，1H 上下文仅可见 `13:00–14:00` 及之前已收盘的完整 1H K 线，绝不可使用正在形成中的当前 1H 高低点作为已确认结构。

### 4.2 1H 支撑阻力建模：`KeyZone Registry`（解决“看情况”）
支撑阻力统一建模为**价格带（Zone）**而非细线，宽度默认按 `± 0.25 ~ 0.4 * ATR_1H` 动态自适应。多个独立插件向注册中心输出 `PriceZone(low, high, kind, role, strength, touch_count, flipped)`：
* **`SwingZoneProvider`**：1H 无未来函数确认的波段高低点（分形确认滞后 `k` 根 K 线）；内置 **S/R Flip 状态机**（强支撑被实体跌破后自动翻转为阻力带）。
* **`SessionLevelProvider`**：前日高低点（PDH / PDL）、前周高低点等客观流动性锚点。
* **`VolumeZoneProvider`（二期可选）**：滚动周期内的成交量密集区（POC / HVN）。
* **`ManualZoneProvider`（人机协同预留）**：支持人工录入 1H 重点关注区，交给系统自动在 5m 盯触发与风控执行。
* **共振合并（Confluence）**：多个来源的 Zone 发生价格重叠时自动合并并累加 `strength` 权重。

### 4.3 市场状态机与首批验证场景（用回测优胜劣汰）
1. **强突破 / Always-In 翻转（`BREAKOUT_AIL`）**：连续大实体 K 线强势突破 1H 关键区、极少重叠 -> **市价追单（`MARKET`）**，宽结构止损，到达 Measured Move 目标后切换 **追踪止盈**。
2. **趋势回调（`TREND_PULLBACK`）**：1H 明确方向，5m 回调至 EMA20 / 顶底转换区并出现反转信号 K -> 信号 K 极值外侧挂 **`STOP_MARKET`（Buy Stop / Sell Stop）**，带 `ttl_bars` 过期自动撤单。
3. **区间边缘假突破收回（`RANGE_SWEEP`）**：1H 震荡区间边缘，5m 刺破关键带后迅速收回 -> 信号 K `Buy Stop` 或回踩 `LIMIT`，出场优先 **提前挂 `LIMIT` 止盈**（区间中轴/对侧边缘）。
4. **窄幅无序震荡（`BARBWIRE_NO_TRADE`）**：K 线高度重叠、十字星密集、影线杂乱 -> **强制禁止开仓**，防止 5m 高频摩擦磨损。

> [!TIP]
> **科学筛选机制**：首批场景全部作为独立插件接入历史回测，严格计入币安合约 Maker/Taker 手续费、滑点与资金费率，采用 **70% 样本内研发 + 30% 样本外盲测**。每个场景独立输出胜率、盈亏比、期望值与最大回撤，仅保留统计显著正期望的场景进入模拟/实盘白名单。

---

## 5. 动态开平仓协议与多持仓状态机

### 5.1 统一 `TradePlan` 契约
* **`entry_spec`**：支持 `MARKET`（追单）、`STOP_MARKET`（Buy/Sell Stop 突破单）、`LIMIT`（回踩挂单），并包含 `ttl_bars`（最大等待 K 线数）与 `cancel_if_price_breaks`（触发前结构失效自动撤单价）。
* **`initial_stop_loss`**：开仓成交后**立即在交易所服务器端挂出原生条件止损单**，不依赖本地软件盯盘硬扛断网。
* **`exit_policy`（可组合）**：
  * `FixedLimitTP`：提前挂服务器端 `LIMIT` 止盈单。
  * `TargetThenTrail`：到达目标区（如 1.5R 或前高）后，可选先平部分仓位 + 止损移至保本，随后进入 `OPEN_TRAILING` 状态，按 5m 结构低点 / N 根 K 线极值不断更新服务器端追踪止损单。
  * `PremiseInvalidation`：开仓前提被强反向 K 线结构破坏时，提前主动市价离场。
  * `TimeStop`：持仓超过设定 5m K 线数仍无方向突破时，主动离场释放风险额度。

### 5.2 多持仓架构冗余设计
* **底层数据结构**：按独立 **`position_id`** 维度管理状态机（`Dict[PositionId, PositionContext]`），而非写死为 `Dict[Symbol, Position]`。
* **MVP 行为收敛**：通过配置项 `max_positions_per_symbol = 1` 与 `allow_hedge = False` 将 MVP 约束为最干净的单币种单仓模式；未来开启金字塔加仓、同币种多策略并行（如 5m 趋势单 + 15m 波段单）时，**底层状态机与数据库无需任何重构**。

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> PENDING_ENTRY : 风控通过 (挂 BuyStop / Limit)
    IDLE --> OPEN_INITIAL : 风控通过 (市价追单成交)

    PENDING_ENTRY --> OPEN_INITIAL : 入口单触发成交 (立刻挂原生 SL)
    PENDING_ENTRY --> IDLE : 超过 ttl_bars 或结构提前破坏 (自动撤单)

    OPEN_INITIAL --> OPEN_TRAILING : 触及目标位且策略为 TargetThenTrail
    OPEN_INITIAL --> CLOSING : 触发初始 SL / Limit TP / 前提失效 / 时间止损

    OPEN_TRAILING --> OPEN_TRAILING : 新 5m K线收盘 (动态上移服务器端 SL)
    OPEN_TRAILING --> CLOSING : 触发追踪 SL / 前提失效 / 人工强平

    CLOSING --> CLOSED : 撤销所有残余条件单并确认仓位归零
    CLOSED --> IDLE : 结算净盈亏与 MFE/MAE 落盘归档
```

---

## 6. 组合风控门控（`PortfolioRiskGate`）

所有来源（Python PA 与未来 TV Webhook）的 `TradePlan` 必须串行通过以下 6 道硬性检查，任何一条不通过直接拒单并写入审计日志：

1. **防重与时效检查**：`signal_id` 幂等去重；Webhook 信号延迟超过阈值（如 > 10s）或现价偏离 `ref_entry` 过大直接拦截。
2. **熔断状态检查**：单日已实现亏损达到上限（如 `-3%`）或连续亏损达到 N 笔，触发日内交易锁（`DAILY_HALT`）。
3. **最小止损与手续费保护**：过滤 5m 过窄止损（例如止损幅度 `< 0.4%`，防止双边 Taker 手续费 + 滑点吞噬过高比例的 R）。
4. **盈亏比（R:R）空间过滤**：校验入场价到最近反向关键阻力/支撑位的距离是否满足最低空间要求（如 `>= 1.5R`）。*（注：直接使用 1H 关键带仅适用于 MVP 阶段策略 `pa_v1_mvp`；`pa_v2`、`pa_v2.1` 及后续新策略通过 `OpposingLevelProvider` 端口由策略自身提供反向位或回退到计划止盈位，不受 1H 大周期污染。）*
5. **以损定仓计算**：
   $$\text{Quantity} = \frac{\text{AccountEquity} \times \text{risk\_per\_trade\_pct}}{|\text{EntryPrice} - \text{InitialStopLoss}|}$$
   并按交易所 `stepSize`、`minNotional` 及单笔最大名义杠杆上限裁剪。
6. **并发与总组合风险上限**：
   * 校验 `symbol` 当前持仓数 `< max_positions_per_symbol`；
   * 校验 **总组合在途风险敞口（所有活跃仓位距当前止损的潜在亏损之和 / 账户总权益）`<= max_portfolio_risk_pct`**（例如总上限 `2.5%`，且 `BTC + ETH` 同方向高相关性分组上限 `<= 1.5% ~ 2.0%`）；超限时可按配置拒单或等比缩减新仓位。

---

## 7. 网络代理、高可用与启动/重连自动对账（Reconciliation）

### 7.1 原生代理配置（`ProxyConfig`）
* 统一从 `.env` / YAML 配置文件读取：`enabled`, `http_proxy`, `socks5_proxy`, `ws_proxy`。
* 封装统一的 `HttpClientFactory` 和 `WsClientFactory`，**所有 REST 与 WebSocket 连接强制经过该工厂创建**，确保出差期 Windows 笔记本通过代理直连币安主网/模拟盘无阻，迁至海外 VPS 后一键将 `enabled=False` 即可直连。

### 7.2 启动与断线重连自动对账流程
系统内置独立 **Watchdog（心跳监控）**：若超过设定时间未收到新行情推送或用户数据流断连，立刻触发重连并进入 **`RECONCILING` 锁态**（期间暂停消费任何新开仓信号）。

```mermaid
sequenceDiagram
    participant SYS as 系统启动 / WS 重连
    participant REC as ReconciliationEngine
    participant DB as 本地 SQLite 状态
    participant EX as 币安 API (真实账本)
    participant AL as 告警通知

    SYS->>REC: 进入 RECONCILING 锁态 (暂停新开仓)
    REC->>DB: 读取本地 OPEN / PENDING 持仓与挂单
    REC->>EX: 查询交易所真实持仓 + 全部活跃挂单/条件单
    REC->>REC: 按 client_order_id 与 symbol 逐项比对

    alt 情况 A: 交易所有仓，本地无记录 (幽灵仓位)
        REC->>EX: 立刻补挂兜底应急止损单 (若无 SL)
        REC->>DB: 接管并重建 PositionContext
        REC->>AL: 发送高优先级告警
    else 情况 B: 本地有仓，交易所已平仓 (断网期间触发了 SL/TP)
        REC->>EX: 拉取断线期间成交历史 (userTrades)
        REC->>DB: 补全成交价/手续费，标记 CLOSED 并结算
    else 情况 C: 交易所有仓但原生止损单丢失
        REC->>EX: 立刻按原计划补挂 STOP_MARKET 止损单
        REC->>AL: 发送补单告警
    else 情况 D: 存在超时未成交的过期入口挂单
        REC->>EX: 撤销过期挂单
        REC->>DB: 更新状态为 CANCELED
    end

    REC->>SYS: 对账一致，解除锁态恢复 RUNNING
```

---

## 8. 预留扩展：TradingView Webhook 接入规范

当后续启用 TradingView Pine Script 信号时，仅需启动内置的 `WebhookAdapter`（FastAPI 轻量路由 + Cloudflare Tunnel / VPS HTTPS），通过以下标准契约转换为内部 `TradeSignal`：

```json
{
  "token": "ENV_WEBHOOK_SECRET",
  "signal_id": "tv_my_pa_v1_BTCUSDT_5m_1733472000000",
  "strategy_tag": "tv_manual_sr_breakout",
  "symbol": "BTCUSDT",
  "side": "LONG",
  "order_type": "STOP_MARKET",
  "ref_entry": 98500.0,
  "stop_loss": 97900.0,
  "take_profit": 99700.0,
  "exit_mode": "TARGET_THEN_TRAIL",
  "bar_close_ts": 1733472000000
}
```
所有安全鉴权、幂等防重、超时过期拒单与实价滑点校验全部由 `WebhookAdapter` 与 `PortfolioRiskGate` 兜底，Pine Script 端保持极简。

---

## 9. 全链路落盘设计（服务审计 + 本地可视化复盘）

采用 **Parquet（历史大批量 5m/1H 回测 K 线）+ SQLite（运行期单文件业务库）** 混合存储，由 Python 引擎统一写入、后续本地复盘面板（主流 `FastAPI` + `React/Vite` + `TradingView lightweight-charts`）只读查询：

| 表名 | 粒度 | 核心字段与设计目的 |
| :--- | :--- | :--- |
| **`bars_snapshot`** | 每根 5m / 1H K 线 | `symbol`, `timeframe`, `ts_open`, `ts_close`, `o/h/l/c/v`, `is_closed` |
| **`context_snapshots`** | 每次信号或关键事件 | `snapshot_id`, `ts_event`, `regime`, `htf_zones_json`（当时 1H 支撑阻力带快照）, `indicators_json`（EMA/ATR），用于复盘时**100% 还原程序眼里的图表结构** |
| **`signals`** | 每条策略/TV 信号 | `signal_id`, `source` (`PYTHON_PA`/`TV_WEBHOOK`), `scenario_tag`, `plan_json`, `risk_decision` (`APPROVED`/`REJECTED`), `reject_reason`（**留存被拦截信号用于策略调优**） |
| **`orders` & `fills`** | 每笔委托与成交 | `client_order_id`, `exchange_order_id`, `position_id`, `purpose` (`ENTRY`/`INITIAL_SL`/`TRAIL_SL`/`LIMIT_TP`/`CLOSE`), `order_type`, `expected_price`, `fill_price`, `slippage_bps`, `fee`, `fee_asset`, `status` |
| **`trades`** | 每笔完整闭环交易 | `position_id`, `symbol`, `side`, `open_scenario`, `open_ts`, `close_ts`, `close_reason`, `gross_pnl`, `total_fee`, `net_pnl`, `realized_r`, **`mfe_r`（最大浮盈 R）**, **`mae_r`（最大浮亏 R）** |

---

## 10. 建议的实施里程碑（待你确认后按需启动）

1. **Milestone 0 — 工程骨架与数据基建**：项目分层目录、强类型配置（含 `ProxyConfig`）、SQLite/Parquet 存储层、币安主网历史 5m K 线拉取器与单源 1H 合成器。
2. **Milestone 1 — PA 核心引擎与回测验证**：实现 `KeyZone Registry`、4 态 `MarketRegime`、首批 3 类 PA 场景插件、`PortfolioRiskGate`、持仓状态机与含真实费率/滑点的回测引擎，用 BTC/ETH 历史数据跑出分场景报告。
3. **Milestone 2 — 币安合约模拟盘实盘闭环**：接入币安主网 WS 实时流、合约模拟盘执行器（原生条件 SL/TP 与追踪改单）、心跳监控与 **启动/重连自动对账引擎**、可选飞书/TG 通知。
4. **Milestone 3 — 扩展阶段**：挂载 TV Webhook 路由、搭建主流本地复盘面板（`FastAPI + React/Vite + TradingView lightweight-charts`），以及按验证成熟的策略向 **NautilusTrader + IBKR 美股** 平滑迁移。
