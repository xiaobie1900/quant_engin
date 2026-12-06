# Quant Engine — 运行指南与原理解析（Runbook）

本文档说明如何在本地 Windows 环境运行 **历史回测** 与 **币安 U 本位合约模拟盘**，以及它们背后的运行原理。

---

## 1. 环境与代理准备

1. **虚拟环境**：项目依赖已安装在 `.venv` 中，所有命令均通过 `.\.venv\Scripts\python.exe` 执行。
2. **地区与网络代理**：
   - 币安合约接口（`fapi.binance.com`）需使用 **日本 / 台湾 / 韩国** 等非受限地区节点（美国、新加坡、香港等会返回 HTTP `451`）。
   - 如果系统已开启全局/环境变量代理（`HTTP_PROXY` / `HTTPS_PROXY`），`httpx` 会自动走该代理；如需在配置中显式指定代理，可在 `.env` 中设置：
     ```env
     QE_PROXY__ENABLED=true
     QE_PROXY__HTTP_PROXY=http://127.0.0.1:7897
     QE_PROXY__WS_PROXY=http://127.0.0.1:7897
     ```

---

## 2. 如何运行历史回测（`scripts/run_backtest.py`）

### 2.1 常用命令

- **默认离线回测（秒跑，直接读本地 Parquet 缓存，不发网络请求）**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_backtest.py
  ```
- **只跑单个币种**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_backtest.py --symbols BTCUSDT
  ```
- **增量更新最新 K 线后再回测（从缓存最后一根往后补齐）**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_backtest.py --update
  ```
- **全量重新拉取最近 N 天数据并覆盖缓存（例如 90 天）**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_backtest.py --refresh --days 90
  ```

### 2.2 回测是如何跑起来的？（底层原理）

执行 `scripts/run_backtest.py` 时，系统严格按 **单线程事件驱动** 逐根回放历史 `5m` K 线（代码位于 [runner.py](file:///e:/Files/quant/quant_engine/src/quant_engine/backtest/runner.py)）：

1. **数据加载与缓存**：优先从 `data/parquet/<SYMBOL>_5m.parquet` 读取历史 `Bar`（仅在无缓存或传入 `--update` / `--refresh` 时通过 `BinanceHistoryFetcher` 请求币安 `/fapi/v1/klines`）。
2. **撮合先行（防偷看）**：每推进一根 `5m` K 线，[PaperExecutor](file:///e:/Files/quant/quant_engine/src/quant_engine/adapters/paper_executor.py) 先用该 K 线的高低开收撮合上一周期挂出的 `STOP_MARKET` / `LIMIT` 挂单；若同一根 K 线内止损与止盈都有可能触及，**强制优先触发止损**（保守撮合），并计入双边手续费（Maker `0.02%` / Taker `0.05%`）与 `2 bps` 滑点。
3. **仓位状态机更新**：[PositionManager](file:///e:/Files/quant/quant_engine/src/quant_engine/oms/position_sm.py) 检查挂单 `TTL` 是否超时、更新持仓期间 `MFE_R` / `MAE_R`、判断是否触发 `TargetThenTrail`（保本/追踪止损）、`PremiseInvalidation` 或 `TimeStop`。
4. **单源多周期合成**：[SingleSourceResampler](file:///e:/Files/quant/quant_engine/src/quant_engine/strategy/resampler.py) 仅在整点最后一根 `5m` K 线（`xx:55`）收盘时才吐出已闭合的 `1H` K 线，绝不使用未收盘 `1H` 高低点（杜绝未来函数）。
5. **策略评估与 6 道风控**：[HTFContextEngine](file:///e:/Files/quant/quant_engine/src/quant_engine/strategy/htf_context.py) 更新 1H 支撑阻力带与 4 态 `MarketRegime`，由 3 个 PA 插件产出 `TradePlan`，再经 [PortfolioRiskGate](file:///e:/Files/quant/quant_engine/src/quant_engine/risk/portfolio_gate.py) 进行 6 道硬性检查与以损定仓后才生成委托。
6. **70% / 30% 样本内外切分**：前 `70%` K 线作为样本内（IS），后 `30%` 作为样本外（OOS），分别输出胜率、期望值 `Exp(R)`、净盈亏、`MaxDD(R)`、`AvgMFE(R)`、`AvgMAE(R)` 以及风控拒单分布。

---

## 3. 如何跑通币安合约模拟盘下单

### 3.1 第一步：申请模拟盘 API Key 并配置 `.env`

1. 登录币安网页版，进入 **合约 -> 模拟交易（Futures Demo Trading）**（对应接口 `https://demo-fapi.binance.com`）。
2. 在模拟交易页面的 **API 管理** 中生成一对 **API Key** 与 **Secret Key**（勾选期货合约交易权限）。
3. 在项目根目录复制 `.env.example` 为 `.env`，填入密钥：
   ```env
   QE_BINANCE__API_KEY=你的模拟盘API_KEY
   QE_BINANCE__API_SECRET=你的模拟盘API_SECRET
   QE_BINANCE__USE_DEMO=true
   ```

### 3.2 第二步：3 秒验证模拟盘下单/查单/撤单闭环

运行专用冒烟测试脚本 [smoke_demo_order.py](file:///e:/Files/quant/quant_engine/scripts/smoke_demo_order.py)：

```powershell
.\.venv\Scripts\python.exe scripts/smoke_demo_order.py
```

**脚本会依次验证**：
1. 查询模拟盘账户权益（`/fapi/v2/account`）；
2. 查询当前持仓（`/fapi/v2/positionRisk`）与活动挂单（`/fapi/v1/openOrders`）；
3. 拉取最新 `BTCUSDT` 价格，并在**现价 50% 处**挂一笔绝对不会成交的安全 `LIMIT BUY` 测试单（`0.002 BTC`）；
4. 查询 `openOrders` 确认该挂单已在交易所账本生效；
5. 自动撤销该测试单，完成全链路闭环验证。

### 3.3 第三步：启动实盘闭环引擎（`scripts/run_live_demo.py`）

- **先用 `--dry-run` 只听行情不发单（无需 API Key 也可跑）**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_live_demo.py --dry-run
  ```
  系统会先用本地 Parquet 缓存的最近 300 根 `5m` K 线热启动 1H/5m 指标与支撑阻力带，随后通过 WebSocket（`wss://fstream.binance.com/stream`）实时接收币安主网 `5m` 收盘 K 线并打印风控与信号日志。

- **正式接入模拟盘自动下单与对账**：
  ```powershell
  .\.venv\Scripts\python.exe scripts/run_live_demo.py
  ```
  **运行原理**：
  - 每次 WS 连接/断线重连时，[ReconciliationEngine](file:///e:/Files/quant/quant_engine/src/quant_engine/oms/reconciliation.py) 会先锁定新开仓，向 `demo-fapi.binance.com` 查询真实持仓与挂单，自动处理幽灵仓位补止损、断线期间平仓结算、丢失止损单恢复与过期挂单清理；
  - 每当主网 `5m` K 线收盘，触发 `HTFContext` -> PA 场景 -> `PortfolioRiskGate` -> `BinanceDemoExecutor` 下单并落盘到 `data/quant_engine.db`（SQLite）。
