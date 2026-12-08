# Quant Engine

基于**六边形架构 + 事件驱动**的跨市场价格行为（Price Action）量化交易引擎。  
当前处于 **MVP 阶段（币安 U 本位永续合约模拟盘 + 本地回测）**，并在领域层严格隔离基础设施，为后续迁移 **NautilusTrader**、接入 **TradingView Webhook** 以及扩展 **IBKR 美股 / A 股** 预留标准端口。

---

## 核心特性

- **严格防偷看 & 可迁移底座**：领域层/策略层全链路使用 `Decimal` 定点数、增量 `deque` 滑窗指标与 `bar.ts_event` 时间戳，禁止调用系统时钟。
- **1H + 5m 场景化 PA 引擎**：单源 `5m -> 1H` 合成器、`KeyZoneRegistry`（波段高低点 + 顶底转换 + PDH/PDL 共振合并）、4 态 `MarketRegime`（`BREAKOUT_AIL`、`TREND_PULLBACK`、`RANGE_SWEEP`、`BARBWIRE_NO_TRADE`）。
- **组合风控门控（`PortfolioRiskGate`）**：信号去重、跨 UTC 自然日熔断、最小止损幅度保护、1H 空间 `R:R` 过滤、以损定仓，以及同向相关性分组风险上限。
- **多持仓状态机 & 自动对账**：按 `position_id` 管理生命周期（`Buy/Sell Stop` TTL、保本/追踪止损、`PremiseInvalidation`、`TimeStop`、`MFE/MAE`）；支持启动/重连自动对账（`ReconciliationEngine`）。
- **双引擎数据通道**：支持主网 5m WebSocket 实时流，并在代理环境下自动降级/切换为 REST 5m 收盘轮询（严格去重）。
- **全链路持久化与物理隔离**：`Parquet`（历史 5m K 线缓存）+ 按环境物理分库（`data/backtest.db`、`data/demo.db`、`data/mainnet.db`），回测库内以 `run_id` 隔离多轮回测互不覆盖。

---

## 目录结构

```text
quant_engine/
├── config/
│   └── settings.example.yaml      # 风控、存储、代理与交易对精度配置示例
├── docs/mvp/
│   ├── architecture_blueprint.md  # MVP 架构设计蓝图
│   └── runbook.md                 # 命令行参数、环境变量与运行手册
├── scripts/
│   ├── run_backtest.py            # 70/30 样本内外回测（缓存优先 + 增量拉取）
│   ├── smoke_demo_order.py        # 币安合约模拟盘 3 秒下单/撤单冒烟测试
│   ├── run_live_demo.py           # 币安合约模拟盘实时闭环引擎
│   └── run_dashboard.py           # 本地复盘看板 Web 服务 (FastAPI + lightweight-charts)
├── src/quant_engine/
│   ├── domain/                    # 纯领域模型与枚举（Decimal + ts_event）
│   ├── strategy/                  # 单源合成器、增量指标、1H KeyZone 与 PA 插件
│   ├── risk/                      # 6 道组合风控门控
│   ├── oms/                       # 多持仓状态机与启动/重连自动对账引擎
│   ├── adapters/                  # 网络代理工厂、币安历史/模拟盘/WS、仿真撮合、告警
│   ├── storage/                   # Parquet 与 SQLite 持久化层
│   ├── backtest/                  # 事件驱动回测引擎与分场景期望统计
│   └── live/                      # 实时交易主循环（WS + REST 兜底）
└── tests/                         # 单元测试套件
```

---

## 快速开始

### 1. 安装依赖（Windows `.venv`）

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
```

### 2. 配置环境变量

复制 [.env.example](file:///e:/Files/quant/quant_engine/.env.example) 为 `.env`，按需填入币安模拟盘 API 密钥与代理设置。

### 3. 常用入口

- **运行历史回测**（默认离线读取 `data/parquet/` 缓存）：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_backtest.py
  ```
- **验证币安合约模拟盘下单/撤单**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/smoke_demo_order.py
  ```
- **启动模拟盘实时闭环**（支持 `--dry-run` 仅听行情不发单）：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_live_demo.py
  ```
- **启动本地复盘看板**（浏览器打开 `http://127.0.0.1:8000`）：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_dashboard.py
  ```
- **运行全部单元测试**：
  ```powershell
  .\.venv\Scripts\pytest.exe -v
  ```

详细命令行参数与配置项说明请查阅 [runbook.md](file:///e:/Files/quant/quant_engine/docs/mvp/runbook.md)，完整架构设计请查阅 [architecture_blueprint.md](file:///e:/Files/quant/quant_engine/docs/mvp/architecture_blueprint.md)。
