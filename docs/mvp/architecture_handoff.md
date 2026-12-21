# Quant Engine — 架构设计上下文交接包（Architecture Handoff）

> [!NOTE]
> 本文档打包了前序会话的所有架构共识、技术决策（ADR）、已落地工程现状以及实测暴露的待演进架构议题，供新会话零损耗接力进行深度架构设计与迭代。

---

## 1. 项目愿景、背景约束与演进路线

- **用户与环境背景**：
  - 4 年 TypeScript + Java 工程背景（熟悉强类型、六边形分层、状态机与异步事件驱动）；
  - 拥有 **TradingView Premium** 订阅、**币安账户**、**美股 IBKR（美国主体）** 与 **复星证券** 账户；
  - 开发期使用本地 Windows 笔记本（需通过本地代理连接币安，部署期将迁移至海外轻量 VPS）。
- **三阶段演进规划**：
  1. **Phase 1（MVP — 已完成底座与模拟盘闭环）**：基于 Python 跑通币安 U 本位永续合约（`BTCUSDT` / `ETHUSDT`）历史回测、实时行情流、PA 策略、6 道组合风控、多持仓状态机、启动/重连自动对账、三库物理隔离存储与本地可视化复盘看板。
  2. **Phase 2（策略打磨与增强协同）**：消融优化 PA 策略将样本外期望拉正；补齐模拟盘/实盘实时成交回报闭环；接入 **TradingView Webhook + `ManualZoneProvider`** 双信号源与人机协同；海外 VPS Docker 7×24 部署。
  3. **Phase 3（跨市场工业级底座）**：将验证成熟的领域大脑（`strategy/` + `risk/` + `oms/`）平滑迁移至 **NautilusTrader**，扩展接入 **IBKR 美股 / 复星 OpenAPI** 及未来 **A 股（MiniQMT / PTrade）**，并叠加宏观日历/突发事件风控。

---

## 2. 核心架构设计决策记录（ADR 汇总）

### ADR-01：六边形架构（Ports & Adapters）与 NautilusTrader 迁移三铁律
- **核心边界**：`domain/`、`strategy/`、`risk/`、`oms/` 构成**纯领域核心（Pure Brain）**，严禁引入任何交易所 SDK、网络 IO 或数据库依赖；所有外部交互通过 `adapters/` 与 `storage/` 适配。
- **三条编码铁律**：
  1. **零系统时钟依赖**：领域与策略层严禁调用 `datetime.now()` / `time.time()`，所有时间推进（整点合成、挂单 TTL、跨 UTC 自然日熔断重置、时间止损）一律基于事件携带的 `bar.ts_event`（UTC 毫秒）。
  2. **增量滑窗计算**：禁止逐 Bar 对全量 `DataFrame` 重算，所有指标（`RollingEMA`、`RollingATR`、分形波段点）基于有界 `deque` 增量更新。
  3. **定点数精度**：所有价格、数量、保证金、手续费、盈亏与风险比例统一采用 `Decimal`，严格按 `tick_size` / `step_size` 规整。

### ADR-02：单源多周期合成与 1H + 5m 场景化 PA 建模（仅限 MVP 策略 `pa_v1_mvp`）

> [!WARNING]
> **作用域边界声明**：本节中「将 1H 大周期带入策略决策、以 1H `KeyZoneRegistry` 主导支撑阻力与市场状态判定」的设计**仅适用于 MVP 阶段策略（`pa_v1_mvp`）**。**严禁**将其作为强制约束污染 `pa_v2`、`pa_v2.1`（纯单周期引擎，参见 [pa_v2_1_brooks_rebuild.md](../phase2/pa_v2_1_brooks_rebuild.md)）及后续任何 PA 新开发/升级策略；新策略可按需通过 `required_timeframes()` 独立声明所需周期（包括纯单周期）。

- **防未来函数铁律**：`SingleSourceResampler` 仅订阅 `5m` 已收盘 K 线，严格在整点最后一根 `5m`（`xx:55`）闭合时才发出 `1H` K 线，杜绝偷看未收盘大周期高低点。
- **1H 支撑阻力建模（`KeyZoneRegistry`，仅限 MVP 策略）**：
  - 统一建模为动态宽度价格带 `PriceZone`（`±0.25~0.3 * ATR_1H`），而非单根细线；
  - 内置 `SwingZoneProvider`（滞后确认分形高低点 + **S/R Flip 顶底转换状态机**）、`SessionLevelProvider`（前日高低点 PDH/PDL）、预留 `ManualZoneProvider`；重叠价格带自动合并并累加 `strength` 共振权重。
- **4 态互斥市场状态机（`MarketRegime`）**：
  - `BARBWIRE_NO_TRADE`（窄幅十字星密集重叠，强制禁入）
  - `BREAKOUT_AIL`（连续大实体突破前区间极值，进入 Always-In 顺势追单）
  - `TREND_PULLBACK`（1H 偏离 `EMA20_1H >= 0.35 * ATR_1H` 明确趋势下的 5m 回踩反转信号 K `STOP_MARKET` 突破入场）
  - `RANGE_SWEEP`（1H 震荡区间内对 1H 关键带的 5m 刺破收回假突破，配固定限价止盈）

### ADR-03：6 道串行组合风控门控（`PortfolioRiskGate`）
无论信号来自本地 Python PA 还是未来的 TradingView Webhook，均须串行通过：
1. `signal_id` 幂等去重与外部信号超时校验；
2. 单日亏损上限（`-3%`）与连亏笔数（`5` 笔）熔断检查（跨 UTC 自然日自动清零恢复）；
3. 最小止损幅度保护（默认 `0.25%`，防止 5m 双边手续费与滑点吞噬过高 R 比例）；
4. 到最近反向关键位的空间盈亏比过滤（`>= 1.5R`）——*注：以 1H 关键带作为反向位仅适用于 MVP 阶段策略（`pa_v1_mvp`）；风控门第 4 道已通过 `OpposingLevelProvider` 端口解耦，`pa_v2` / `pa_v2.1` 及后续新策略按自身策略端口提供反向位或使用计划自身止盈位，严禁被 MVP 的 1H 关键带污染*；
5. 以损定仓计算（默认单笔 `1%` 权益风险，受 `max_leverage` 与交易所 `min_notional` 约束）；
6. 单币种并发持仓上限、全组合总在途风险上限（`2.5%`）及高相关性同向分组（如 `BTC+ETH`）风险上限（`1.8%`）。

### ADR-04：多持仓冗余状态机（`PositionManager`）
- **数据结构冗余**：底层按独立 `position_id` 维护 `Dict[PositionId, PositionContext]`，MVP 通过配置 `max_positions_per_symbol = 1` 收敛为最简状态；未来扩展金字塔加仓或同币种多周期并行无需重构状态机与表结构。
- **动态生命周期**：覆盖 `PENDING_ENTRY`（`ttl_bars` 超时或结构破坏自动撤单）-> `OPEN_INITIAL`（成交挂原生止损）-> `OPEN_TRAILING`（触及目标 R 后可选分批止盈 + 移损保本 + N 根极值追踪）-> `CLOSING` / `CLOSED`（含 `PremiseInvalidation`、`TimeStop` 及每笔 `MFE_R` / `MAE_R` 记录）。

### ADR-05：高可用行情双通道、币安 Algo Order 适配与自动对账
- **代理与双通道行情**：统一 `ProxyConfig`（支持 HTTP / SOCKS5）；Binance U 本位合约拆分了 WS 路由，K 线流必须使用 `wss://fstream.binance.com/market/stream`（旧 `/stream` 会握手成功但静默不推送）。`LiveTradingEngine` 仍保留 **WS 实时流 + 5m REST 收盘兜底轮询** 双通道（按 `(symbol, ts_open)` 严格去重，WS 零帧超时后优雅停用重试避免异常刷屏）。
- **币安新规 Algo Order 适配**：币安 U 本位合约已将 `STOP_MARKET` 等条件单迁移出 `/fapi/v1/order`（旧接口报 `-4120`）；`BinanceDemoExecutor` 已完整适配 `POST /fapi/v1/algoOrder`、`GET /fapi/v1/openAlgoOrders` 与 `DELETE /fapi/v1/algoOrder`。
- **启动/重连自动对账（`ReconciliationEngine`）**：对账期进入 `RECONCILING` 锁态暂停新开仓，自动处理 **幽灵仓位接管与应急补止损（A）**、**断线期间平仓拉取 `userTrades` 补结算（B）**、**在途仓位丢失原生止损单自动补挂（C）**、**孤儿入口挂单清理（D）**。

### ADR-06：三库物理隔离存储（方案 C）与离线本地复盘看板
- **三库物理隔离 + 库内 `run_id`**：
  - `Parquet`（`data/parquet/`）：缓存大批量历史 5m K 线（支持离线秒级回测与 `--update` 增量拉取）；
  - `SQLite` 按环境拆分为 3 个独立物理文件：**`data/backtest.db`**、**`data/demo.db`**、**`data/mainnet.db`**（消除回测高频写入与实盘之间的 SQLite 文件锁竞争，清理回测可直接删库文件）；
  - 每个库内部通过 `runs` 元数据表 + 6 张业务表（`bars_snapshot`、`context_snapshots`、`signals`、`orders`、`fills`、`trades`）的 **`run_id` 复合主键** 隔离多轮回测与多次实盘会话，永不互相覆盖。
- **本地复盘看板**：采用 `FastAPI + TradingView lightweight-charts`（静态 JS 本地内置，零外部 CDN 依赖），同时挂载三库，支持按环境/轮次切换、K 线买卖点渲染、1H `KeyZones` 快照还原与被拒信号叠加审计。

---

## 3. 当前已落地代码模块索引

- **架构与运行文档**：
  - 设计蓝图：[architecture_blueprint.md](./architecture_blueprint.md)
  - 命令与配置手册：[runbook.md](./runbook.md)
  - 工作区约定：`.agents/rules/`（中文 Git 提交、命令变更同步维护 `runbook.md`、关键代码适当注释）
- **核心源码（`src/quant_engine/`）**：
  - `config.py`：全局配置、`ProxyConfig`、三库路径 `StorageConfig`、`RiskConfig`
  - `domain/`：`enums.py`、`models.py`（全 `Decimal` 领域模型）
  - `strategy/`：`resampler.py`、`indicators.py`、`htf_context.py`、`scenarios/`（`breakout_ail.py`、`trend_pullback.py`、`range_sweep.py`）
  - `risk/portfolio_gate.py`：6 道组合风控门控
  - `oms/`：`position_sm.py`（多持仓状态机）、`reconciliation.py`（4 场景自动对账）
  - `adapters/`：`network.py`、`binance_history.py`、`binance_ws.py`、`binance_demo.py`、`paper_executor.py`、`notifier.py`
  - `storage/`：`parquet_store.py`、`sqlite_store.py`
  - `backtest/runner.py`：事件驱动回测与 `70% / 30%` IS/OOS 评估器
  - `live/engine.py`：实时交易引擎
  - `dashboard/`：`app.py` + `static/index.html`（本地可视化复盘看板）
- **测试套件（`tests/`）**：共 **20 项单元测试全部通过**。

---

## 4. 待新会话接力深挖的架构议题（Open Architecture Topics）

1. **模拟盘/实盘的「成交回报闭环（Execution Fill Loop）」架构补齐**
   - **现状缺口**：回测中 `PaperExecutor` 会同步产生 `FillEvent` 驱动 `PositionManager.on_fill()` 立刻挂出 `INITIAL_SL` / `LIMIT_TP` 并落盘 `fills` & `trades`；但实时 `LiveTradingEngine` 目前仅完成发单落盘 `orders` 和启动对账，**缺少运行期实时成交监听（User Data Stream WS 或高频 `userTrades` / `openOrders` 状态同步器）** 来驱动 `on_fill()` 自动挂止损与平仓结算。
2. **「主网行情算信号 + 模拟盘独立盘口执行」的跨源价差保护架构**
   - **实测现象**：`fapi.binance.com`（主网）与 `demo-fapi.binance.com`（模拟盘）是两套独立撮合盘口（实测 `BTCUSDT` 常有几十美金价差）。需设计执行层的价格偏离校验或模拟盘盘口对齐策略，防止条件单因跨盘口价差意外秒触发或踏空。
3. **PA 策略研究与正期望迭代架构**
   - **90 天（25,920 根/币种）真实回测诊断**：`TREND_PULLBACK` 在 OOS 上 `AvgMFE` 达 `+1.39R ~ +1.46R`（`AvgMAE` 仅 `-0.50R`），但因 5m 双边 Taker 摩擦、`PremiseInvalidation` 过早砍仓及 `trail_lookback_bars=3` 紧追踪导致净期望为负。
   - **待设计**：参数化消融实验框架（按 `close_reason` 归因）、多周期配置化扩展（如 `15m + 1H/4H`）、回踩 `LIMIT`（Maker 费率）挂单机制，以及 **TradingView Webhook + `ManualZoneProvider` 人机协同架构**。
4. **向 Phase 3（NautilusTrader + IBKR 美股 / 复星证券）演进的端口细节对齐**
   - 审视当前 `ExecutionAdapter`、`TradePlan` 与 `PositionManager` 接口是否需要进一步抽象，以兼容美股交易时段（非 7×24、盘前盘后、隔夜跳空风控）与券商原生括号单（Bracket Orders）。
