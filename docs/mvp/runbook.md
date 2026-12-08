# Quant Engine — 运行命令与配置说明

本文档提供 **环境配置**、**历史回测** 与 **币安合约模拟盘** 的常用命令、参数说明及配置项参考。所有命令均在项目根目录下使用 `.venv` 执行。

---

## 1. 环境与配置文件

### 1.1 环境变量（`.env`）
复制 [.env.example](file:///e:/Files/quant/quant_engine/.env.example) 为 `.env`，按需填写：

| 变量名 | 必填 | 默认值 | 说明 |
| :--- | :---: | :--- | :--- |
| `QE_PROXY__ENABLED` | 否 | `false` | 是否显式启用代理（若系统已配全局 `HTTP_PROXY` 可保持 `false`） |
| `QE_PROXY__HTTP_PROXY` | 否 | `http://127.0.0.1:7890` | HTTP 代理地址 |
| `QE_PROXY__SOCKS5_PROXY` | 否 | `socks5://127.0.0.1:7891` | SOCKS5 代理地址（优先于 `HTTP_PROXY`） |
| `QE_PROXY__WS_PROXY` | 否 | `http://127.0.0.1:7890` | WebSocket 代理地址 |
| `QE_BINANCE__API_KEY` | 模拟盘必填 | 空 | 币安合约模拟盘（`demo-fapi.binance.com`）API Key |
| `QE_BINANCE__API_SECRET` | 模拟盘必填 | 空 | 币安合约模拟盘 Secret Key |
| `QE_BINANCE__USE_DEMO` | 否 | `true` | `true` 走模拟盘，`false` 走主网 |
| `QE_NOTIFIER__FEISHU_WEBHOOK_URL` | 否 | 空 | 飞书机器人 Webhook 地址 |
| `QE_NOTIFIER__TELEGRAM_BOT_TOKEN` | 否 | 空 | Telegram Bot Token |
| `QE_NOTIFIER__TELEGRAM_CHAT_ID` | 否 | 空 | Telegram 接收消息的 Chat ID |

> [!NOTE]
> 币安合约接口（`fapi.binance.com` / `demo-fapi.binance.com`）需使用 **台湾 / 日本 / 韩国** 等非受限地区节点。

### 1.2 策略与风控配置（`config/settings.example.yaml`）
核心配置位于 [settings.example.yaml](file:///e:/Files/quant/quant_engine/config/settings.example.yaml)：

- **`storage`**：
  - `backtest_db_path`：回测专用 SQLite 库（默认 `data/backtest.db`，库内按 `run_id` 隔离多轮回测）
  - `demo_db_path`：模拟盘专用 SQLite 库（默认 `data/demo.db`）
  - `mainnet_db_path`：实盘专用 SQLite 库（默认 `data/mainnet.db`）
  - `parquet_dir`：历史 5m K 线缓存目录（默认 `data/parquet`）
- **`risk`**：
  - `risk_per_trade_pct`：单笔止损风险占权益比例（默认 `0.01`，即 `1%`）
  - `max_portfolio_risk_pct`：全账户总在途风险上限（默认 `0.025`，即 `2.5%`）
  - `max_correlated_risk_pct`：同向高相关性分组风险上限（默认 `0.018`，即 `1.8%`）
  - `max_positions_per_symbol`：单币种最大同时持仓数（默认 `1`）
  - `allow_hedge`：是否允许同币种多空对冲（默认 `false`）
  - `min_stop_loss_pct`：最小止损幅度保护（默认 `0.0025`，即 `0.25%`）
  - `min_rr_ratio`：距最近反向 1H 关键带的最小盈亏比要求（默认 `1.5`）
  - `daily_loss_limit_pct`：单日最大亏损熔断阈值（默认 `0.03`，即 `-3%`）
  - `max_consecutive_losses`：连续亏损熔断笔数（默认 `5`）
  - `max_leverage`：单笔最大名义杠杆（默认 `5`）
  - `max_signal_staleness_ms`：外部信号最大允许延迟毫秒数（默认 `10000`）
- **`symbols`**：配置交易对的 `symbol`、`tick_size`、`step_size`、`min_notional`、`correlation_group`。

---

## 2. 历史回测（`scripts/run_backtest.py`）

### 2.1 常用命令

```powershell
# 1. 默认离线回测（直接读取 data/parquet/ 本地缓存，不请求网络）
.\.venv\Scripts\python.exe scripts/run_backtest.py

# 2. 只回测指定币种
.\.venv\Scripts\python.exe scripts/run_backtest.py --symbols BTCUSDT

# 3. 从本地最后一根 K 线增量补齐最新数据后回测
.\.venv\Scripts\python.exe scripts/run_backtest.py --update

# 4. 强制全量重新拉取最近 90 天数据并覆盖缓存
.\.venv\Scripts\python.exe scripts/run_backtest.py --refresh --days 90
```

### 2.2 参数说明

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str[]` | `BTCUSDT ETHUSDT` | 要回测的交易对列表，空格分隔 |
| `--days` | `int` | `90` | 冷启动或 `--refresh` 时向前回溯的天数 |
| `--update` | `flag` | `false` | 增量拉取自缓存最后一根 K 线之后的新数据 |
| `--refresh` | `flag` | `false` | 强制重新拉取全量 `--days` 天数据并覆盖缓存 |
| `--no-save-db` | `flag` | `false` | 不将本轮回测记录写入 SQLite（默认每轮自动以独立 `run_id` 落盘供看板复盘） |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |

---

## 3. 币安合约模拟盘下单测试

### 3.1 下单/查单/撤单冒烟测试（`scripts/smoke_demo_order.py`）
验证模拟盘 API 鉴权、账户权益查询、挂安全限价单（现价 50% 处 `0.002 BTC`）与撤单是否正常（无命令行参数，读取 `.env` 与 `config/settings.example.yaml`）：

```powershell
.\.venv\Scripts\python.exe scripts/smoke_demo_order.py
```

### 3.2 启动模拟盘实时闭环（`scripts/run_live_demo.py`）

```powershell
# 1. 只连接主网 5m WS 实时流、不发单（无需 API Key）
.\.venv\Scripts\python.exe scripts/run_live_demo.py --dry-run

# 2. 正式连接模拟盘下单 + 自动对账 + SQLite 落盘
.\.venv\Scripts\python.exe scripts/run_live_demo.py
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |
| `--dry-run` | `flag` | `false` | 仅监听行情并输出信号/风控日志，不向交易所下单或撤单 |
| `--warmup-bars` | `int` | `300` | 启动时从本地 Parquet 读取用于预热指标的 5m K 线根数 |

---

## 4. 启动本地复盘看板（`scripts/run_dashboard.py`）

启动本地 Web 服务（`FastAPI + TradingView lightweight-charts`），按 **回测 / 模拟盘 / 实盘** 及独立 `run_id` 隔离展示各轮历史记录：

```powershell
.\.venv\Scripts\python.exe scripts/run_dashboard.py
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--host` | `str` | `127.0.0.1` | 监听地址 |
| `--port` | `int` | `8000` | Web 服务端口（浏览器访问 `http://127.0.0.1:8000`） |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |

---

## 5. 运行单元测试

```powershell
.\.venv\Scripts\pytest.exe -v
```
