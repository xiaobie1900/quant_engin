# Quant Engine — 运行命令与配置说明

> 本文档按 **「全局配置 → 永续合约（PA） → 事件合约（EC） → 本地工作台 → 单元测试」** 组织，每种合约类型内部均按 **「数据同步 / 回测 / 自动演进 / 模拟盘与实盘」** 递进编排。所有命令均在项目根目录下使用 `.venv` 执行。
>
> - 架构原则与模块边界见 [.agents/rules/architecture-principles.md](../../.agents/rules/architecture-principles.md)
> - 全策略术语与参数字典见 [glossary_and_strategy_params.md](../glossary_and_strategy_params.md)
> - 事件合约策略原理与冠军参数详解见 [ec_v1_strategy_and_champion_guide.md](../event_contract/ec_v1_strategy_and_champion_guide.md)

---

## 一、全局环境与核心配置（永续 / 事件共用）

### 1.1 环境变量（`.env`）

复制 [.env.example](../../.env.example) 为 `.env`，按需填写：

| 变量名 | 必填 | 默认值 | 说明 |
| :--- | :---: | :--- | :--- |
| `QE_PROXY__ENABLED` | 否 | `false` | 是否显式强制代理（本机已开启 VPN/系统代理时保持 `false` 即可自动跟随；仅需固定端口时设为 `true`） |
| `QE_PROXY__HTTP_PROXY` | 否 | `http://127.0.0.1:7890` | HTTP 代理地址 |
| `QE_PROXY__SOCKS5_PROXY` | 否 | `socks5://127.0.0.1:7891` | SOCKS5 代理地址（优先于 `HTTP_PROXY`） |
| `QE_PROXY__WS_PROXY` | 否 | `http://127.0.0.1:7890` | WebSocket 代理地址 |
| `QE_BINANCE__API_KEY` | 永续模拟/实盘必填 | 空 | 币安合约（`demo-fapi.binance.com` / `fapi.binance.com`）API Key |
| `QE_BINANCE__API_SECRET` | 永续模拟/实盘必填 | 空 | 币安合约 Secret Key |
| `QE_BINANCE__USE_DEMO` | 否 | `true` | `true` 走币安模拟盘，`false` 走币安主网 |
| `QE_GATE__USE_TESTNET` | 否 | `true` | `true` 走 Gate 测试网（`api-testnet.gateapi.io`），`false` 走 Gate 主网（`api.gateio.ws`） |
| `QE_GATE__API_KEY` | Gate 实盘必填 | 空 | Gate.io API v4 Key（本地 Shadow 模拟盘可留空） |
| `QE_GATE__API_SECRET` | Gate 实盘必填 | 空 | Gate.io API v4 Secret |
| `QE_NOTIFIER__FEISHU_WEBHOOK_URL` | 否 | 空 | 飞书机器人 Webhook 地址 |
| `QE_NOTIFIER__TELEGRAM_BOT_TOKEN` | 否 | 空 | Telegram Bot Token |
| `QE_NOTIFIER__TELEGRAM_CHAT_ID` | 否 | 空 | Telegram 接收消息的 Chat ID |

> [!NOTE]
> 币安合约接口（`fapi.binance.com` / `demo-fapi.binance.com`）需使用 **台湾 / 日本 / 韩国** 等非受限地区节点。

### 1.2 核心配置（`config/settings.example.yaml`）

核心配置位于 [settings.example.yaml](../../config/settings.example.yaml)：

- **`storage`（物理隔离三库 + 本地按容量轮转日志）**：
  - 永续合约库：`backtest_db_path`（`data/backtest.db`，按 `run_id` 会话隔离）、`demo_db_path`（`data/demo.db`）、`mainnet_db_path`（`data/mainnet.db`）
  - 事件合约库：`event_backtest_db_path`（`data/event_backtest.db`，按 `run_id` 会话隔离）、`event_demo_db_path`（`data/event_demo.db`，连续实录不按会话隔离）、`event_mainnet_db_path`（`data/event_mainnet.db`，连续实录不按会话隔离）
  - 行情缓存：`parquet_dir`（默认 `data/parquet`，永续 5m K 线与事件合约 `event_1m/` 双源 1m 数据）
  - 轮转日志：`log_dir`（默认 `logs`）、`log_max_bytes`（默认 `10MB`，**优先追加当前未满文件，写满自动切换新文件**）、`log_backup_count`（默认保留 `10` 个备份）。文件以 `<NNN>_<YYYYMMDD_HHMMSS>_demo.log` / `mainnet.log` 命名（`NNN` 为 `001`~`999` 循环自增序号，经 `.log_seq_<env>` 持久化，1000 内循环），永续落盘至 `logs/perpetual/`，事件落盘至 `logs/event_contract/`
- **`risk` 与 `risk_presets`**：账户级 6 道硬风控与 `conservative` / `moderate` / `aggressive` 三档预设（详细字段见 [glossary_and_strategy_params.md](../glossary_and_strategy_params.md)）
- **`strategy`**：策略中心化分块结构（`strategy.strategies.<strategy_id>` 下统一维护 `risk`、`params`、`profiles`、`symbols`），包含 `pa_v2.1`（主力）、`pa_v2`、`pa_v1_mvp` 与 `ec_v1` 冠军参数快照
- **`symbols`**：永续交易对合约规格（`tick_size`、`step_size`、`min_notional`、`correlation_group`、`asset_class`）

---

## 二、永续合约（Binance USDS-M · `pa_v2.1` / `pa_v2` / `pa_v1_mvp`）

### 2.1 历史回测（`scripts/run_backtest.py`）

#### 按策略常用命令

```powershell
# 1. PA_V2.1（主力纯单周期/单品种多周期并行，省略 --exec-tf 自动按币种加载固化最优周期列表与冠军快照）
.\.venv\Scripts\python.exe scripts/run_backtest.py --strategy pa_v2.1

# 2. PA_V2.1 显式指定多周期逗号分隔覆盖（如 BTC/ETH/XAU/XAG 跑 1h,4h）
.\.venv\Scripts\python.exe scripts/run_backtest.py --strategy pa_v2.1 --symbols BTCUSDT ETHUSDT XAUUSDT XAGUSDT --exec-tf 1h,4h

# 3. PA_V2.1 指定风控档位与底层参数档位对比
.\.venv\Scripts\python.exe scripts/run_backtest.py --strategy pa_v2.1 --risk-level moderate --strategy-level moderate

# 4. PA_V2（多周期结构化策略，推荐 15m+1h）
.\.venv\Scripts\python.exe scripts/run_backtest.py --strategy pa_v2 --exec-tf 15m --ctx-tf 1h

# 5. PA_V1_MVP（MVP 基准策略，推荐 5m+1h）
.\.venv\Scripts\python.exe scripts/run_backtest.py --strategy pa_v1_mvp --exec-tf 5m --ctx-tf 1h

# 6. 多策略同场 A/B 对比（支持混合单周期与周期对）
.\.venv\Scripts\python.exe scripts/run_backtest.py --compare pa_v2 pa_v2.1 --ctx-tf 1h

# 7. 增量补齐最新 5m K 线后回测 / 全量重拉最近 90 天
.\.venv\Scripts\python.exe scripts/run_backtest.py --update
.\.venv\Scripts\python.exe scripts/run_backtest.py --refresh --days 90
```

#### 参数说明

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str[]` | YAML 中注册的全部永续标的（`BTCUSDT ETHUSDT XAUUSDT XAGUSDT`） | 要回测的交易对列表，空格分隔 |
| `--strategy` | `str` | `pa_v1_mvp` | 策略 ID（`pa_v1_mvp` / `pa_v2` / `pa_v2.1`） |
| `--compare` | `str[]` | 空 | 同场 A/B 对比多个策略（如 `--compare pa_v2 pa_v2.1`） |
| `--exec-tf` | `str` | 空（`pa_v2.1` 按币种读 `exec_tfs` 多周期配置，旧策略默认 `5m`/`15m`） | 执行周期（支持单周期如 `1h`/`4h`，或逗号分隔多周期如 `1h,4h` / `30m,1h,4h`） |
| `--ctx-tf` | `str` | 空（旧策略默认 `1h`） | 大周期背景（`1h` / `4h` / `1d`；纯单周期 `pa_v2.1` 无需传参） |
| `--days` | `int` | 空（缓存默认全量；冷启动/`--refresh` 默认 `90`） | 截取最近 N 天数据，或冷启动/`--refresh` 时向前回溯天数 |
| `--update` | `flag` | `false` | 增量拉取自本地缓存最后一根 5m K 线之后的新数据 |
| `--refresh` | `flag` | `false` | 强制重新拉取全量 `--days` 天 5m 数据并覆盖本地缓存 |
| `--risk-level` | `str` | 空（使用 YAML 策略级与分品种风控，含凯利仓位与回撤降仓） | 账户风控预设档位（`conservative` / `moderate` / `aggressive`） |
| `--strategy-level` | `str` | 空（使用分币种与分周期冠军快照） | `pa_v2.1` 底层参数预设档位（`conservative` / `moderate` / `aggressive`） |
| `--no-save-db` | `flag` | `false` | 不写入 `data/backtest.db`（默认以独立 `run_id` 落盘供复盘） |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |

---

### 2.2 自动演进与专项寻优

#### 2.2.1 通用多策略自动演进（`scripts/run_evolution.py`）

执行 Stage 1（周期/模块消融）→ Stage 2（Optuna TPE Rolling WFO）→ 4 道防过拟合晋升闸门，并将 Top-K 候选落盘至 `backtest.db`：

```powershell
# PA_V2.1 纯单周期演进（使用 5m/15m/30m/1h/4h 单周期池）
.\.venv\Scripts\python.exe scripts/run_evolution.py --strategy pa_v2.1 --symbols BTCUSDT --tf-pairs 15m 30m 1h 4h --n-trials 20 --workers 4

# PA_V2 多周期演进（跨行情均衡切片）
.\.venv\Scripts\python.exe scripts/run_evolution.py --strategy pa_v2 --symbols BTCUSDT ETHUSDT --slice-mode REGIME_BALANCED --days 90
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str[]` | `BTCUSDT` | 目标交易对列表 |
| `--strategy` | `str` | `pa_v2` | 目标策略 ID（`pa_v2.1` / `pa_v2` / `pa_v1_mvp`） |
| `--slice-mode` | `str` | `RECENT_ADAPTIVE` | 市场背景切片模式（`RECENT_ADAPTIVE` / `REGIME_BALANCED` / `CUSTOM_SLICE`） |
| `--days` | `int` | `90` | 背景筛选回溯天数 |
| `--tf-pairs` | `str[]` | `pa_v2.1` 默认 `5m 15m 30m 1h`；旧策略默认 `5m+1h 15m+1h 15m+4h` | Stage 1 消融周期池（支持单周期或周期对） |
| `--n-trials` | `int` | `20` | Stage 2 Optuna TPE 试验轮数 |
| `--n-folds` | `int` | `3` | Rolling WFO 折数 |
| `--top-k` | `int` | `2` | 全量落盘至 `backtest.db` 供复盘的 Top-K 候选数 |
| `--workers` | `int` | `1` | Stage 1 消融多进程并发数 |
| `--min-oos-trades` | `int` | `25` | 晋升闸门 OOS 最小闭环交易笔数 |
| `--no-save-db` | `flag` | `false` | 跳过写入 SQLite |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |

#### 2.2.2 `pa_v2.1` 专项诊断、分阶段寻优与分支对比工具

- **信号漏斗与错失行情离线诊断**（`scripts/diagnose_pa_v2_1.py`）：

```powershell
.\.venv\Scripts\python.exe scripts/diagnose_pa_v2_1.py --symbol BTCUSDT --exec-tf 15m 30m 1h 4h --slice dev --output data/compare/diag/baseline_dev_diag.json
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbol` | `str` | `BTCUSDT` | 目标诊断品种 |
| `--exec-tf` | `str[]` | `15m` | 要诊断的一个或多个单周期 |
| `--slice` | `str` | `dev` | `dev`（仅前 75% 开发集）或 `full`（全量） |
| `--params-json` / `--risk-json` | `str` | 空 | 可选 JSON 覆盖策略/风控参数 |
| `--output` | `str` | `data/compare/diag/baseline_diag.json` | 诊断报告 JSON 输出路径 |

- **分币种闭环寻优（`scripts/auto_optimize_pa_v2_1.py`）与 BTC 5 阶段防过拟合寻优（`scripts/optimize_pa_v2_1_btc.py`）**：

```powershell
# 分币种 70/30 Dev-WFO 与盲测
.\.venv\Scripts\python.exe scripts/auto_optimize_pa_v2_1.py --phase dev --n-trials 60
.\.venv\Scripts\python.exe scripts/auto_optimize_pa_v2_1.py --phase holdout

# BTC 专项 5 阶段寻优（ablation -> opt -> robust -> risk -> holdout）
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase ablation --jobs 12
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase opt --tfs 30m 1h --n-trials 320 --jobs 12
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase robust --jobs 12
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase risk --jobs 12
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase holdout

# 跨分支基准对比报告（Bootstrap 95% 置信区间）
.\.venv\Scripts\python.exe scripts/compare_branches.py --master-db data/compare/master.db --branch-db data/compare/branch.db --output docs/phase2/pa_v2_1_compare_report.md
```

---

### 2.3 模拟盘与实盘运维

#### 2.3.1 币安模拟盘 5 步冒烟测试（`scripts/smoke_demo_order.py`）

验证模拟盘 API 鉴权、账户权益查询、挂安全限价单与自动撤单（无命令行参数，读取 `.env` 与 `config/settings.example.yaml`）：

```powershell
.\.venv\Scripts\python.exe scripts/smoke_demo_order.py
```

#### 2.3.2 模拟盘 / 实盘实时闭环（`scripts/run_live_demo.py`）

```powershell
# 1. 默认加载 YAML 主力策略（pa_v2.1）与全部 4 品种（BTC/ETH/XAU/XAG）多周期冠军快照（Dry-Run 仅监听行情不发单）
.\.venv\Scripts\python.exe scripts/run_live_demo.py --dry-run

# 2. PA_V2.1 连接币安模拟盘下单 + 自动对账 + SQLite 连续实录 + logs/perpetual/ 轮转日志
.\.venv\Scripts\python.exe scripts/run_live_demo.py --strategy pa_v2.1

# 3. PA_V2 在 15m+1h 上运行模拟盘
.\.venv\Scripts\python.exe scripts/run_live_demo.py --strategy pa_v2 --exec-tf 15m --ctx-tf 1h
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |
| `--dry-run` | `flag` | `false` | 仅监听行情并输出信号/风控日志，不向交易所下单或撤单 |
| `--warmup-bars` | `int` | `3000` | 启动时用于预热指标的 5m K 线根数（自动按所配周期与 `tf_params` 最大慢均线向上取安全下限，并在预热前自动通过 REST 增量补齐本地 Parquet 尾部断档；传 `0` 完全由系统自动计算） |
| `--strategy` | `str` | 空（默认读取 YAML `default_strategy_id`，即 `pa_v2.1`） | 实时引擎策略 ID（`pa_v2.1` / `pa_v2` / `pa_v1_mvp`） |
| `--exec-tf` | `str` | 空（按币种读取 YAML `exec_tfs` 多周期列表） | 执行周期（支持单周期如 `1h`/`4h`，或逗号分隔多周期如 `1h,4h`） |
| `--ctx-tf` | `str` | 空（旧策略默认 `1h`） | 大周期背景（`1h` / `4h` / `1d`；`pa_v2.1` 无需传参） |
| `--risk-level` | `str` | 空（使用 YAML 策略级与分品种凯利风控） | 账户风控档位（`conservative` / `moderate` / `aggressive`） |
| `--strategy-level` | `str` | 空（使用分币种与分周期固化冠军快照） | `pa_v2.1` 底层参数档位（`conservative` / `moderate` / `aggressive`） |
| `--skip-preflight` | `flag` | `false` | 跳过启动前网络与行情连通性体检（默认强制预检，失败自动阻止启动） |

---

## 三、事件合约（Gate.io `5m + 15m` · `ec_v1`）

### 3.1 1m 双源微观结构数据同步（`scripts/sync_event_data.py`）

拉取含真实 `taker_buy_base_vol` 与 `trade_count` 的 1m 现货 + 永续双源数据至 `data/parquet/event_1m/`：

```powershell
.\.venv\Scripts\python.exe scripts/sync_event_data.py --days 150 --concurrency 4
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str` | `ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT` | 逗号分隔的同步标的列表 |
| `--days` | `int` | `150` | 向前回溯同步的历史天数 |
| `--markets` | `str` | `spot,perp` | 逗号分隔的同步市场类型（`spot` 现货、`perp` 永续） |
| `--concurrency` | `int` | `8` | 并发 HTTP 请求数（代理环境下建议 `4`） |
| `--config` | `str` | 空 | 可选 YAML 配置文件路径（用于读取代理与目录配置） |

---

### 3.2 历史回测（`scripts/run_event_backtest.py`）

运行单周期（`5m` / `15m`）或双周期（`dual_5m_15m`）严格因果回测，默认按 `run_id` 写入 `data/event_backtest.db` 并输出 30 日等效收益、裸等额 EV、胜率、MaxDD、MC95 与 Brier/ECE：

```powershell
# 使用保守 Taker + 1tick 滑点压力在 SPOT_INDEX 轨道回测 5m+15m 双周期冠军预设（最近 30 天）
.\.venv\Scripts\python.exe scripts/run_event_backtest.py --horizon dual_5m_15m --taker --taker-half-spread 0.01 --sizing fixed_pct --champion-preset --days 30
# 单周期（15m / 5m）兼容写法
.\.venv\Scripts\python.exe scripts/run_event_backtest.py --window-minutes 15 --taker --track SPOT_INDEX --mode anchor_5050_hold --days 30
.\.venv\Scripts\python.exe scripts/run_event_backtest.py --window-minutes 5 --taker --sizing fixed_pct --days 30
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--horizon` | `str` | 空（回退至 `--window-minutes`） | 回测周期模式（`dual_5m_15m` / `5m` / `15m`），传入时覆盖 `--window-minutes` |
| `--symbols` | `str` | `ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT` | 逗号分隔的回测标的列表 |
| `--window-minutes` | `int` | `15` | 单周期事件合约窗口（`5` 或 `15` 分钟；仅未传 `--horizon` 时生效） |
| `--track` | `str` | `SPOT_INDEX` | 结算基准轨道（`SPOT_INDEX` 现货中间价 / `TWAP_60S` 60 秒 TWAP） |
| `--mode` | `str` | `anchor_5050_hold` | 执行策略模式（`anchor_5050_hold` / `dynamic_edge_hold` / `intra_window_swing` / `hybrid_ensemble`） |
| `--sizing` | `str` | `controlled_ladder` | 仓位管理模式（`fixed_pct` / `fractional_kelly` / `controlled_ladder`） |
| `--maker` | `flag` | `true` | 按 Maker 限价挂单（`0%` 费率）模拟入场 |
| `--taker` | `flag` | `false` | 强制按 Gate Taker 吃单费率 `0.07·p·(1-p)` 模拟入场（覆盖 `--maker`） |
| `--taker-half-spread` | `str` | `0.01` | Taker 入场半点差压力缓冲（`0.01` ≈ `$0.5275/份`；`0.0` ≈ `$0.5175/份`） |
| `--days` | `int` | `30` | 评估末尾最近 N 天数据 |
| `--initial-equity` | `str` | `1000` | 初始账户权益（USDT） |
| `--min-prob` | `str` | `0.56` | 单周期默认最小模型校准胜率门槛（未传 `--horizon` 时生效） |
| `--min-prob-5m` / `--min-prob-15m` | `str` | `0.585` / `0.605` | `5m` 与 `15m` 最小校准胜率门槛 |
| `--stake-pct-5m` / `--stake-pct-15m` | `str` | `0.008` / `0.022` | `5m` 与 `15m` 单笔基础仓位比例（V3 冠军默认配比） |
| `--max-concurrent-5m` / `--max-concurrent-15m` | `int` | `1` / `2` | `5m` 与 `15m` 同窗口相关性并发上限 |
| `--daily-loss-limit` | `str` | `0.05` | UTC 日内亏损硬熔断比例 |
| `--dd-half-size` | `str` | `0.09` | 触发自动半仓保护的回撤阈值 |
| `--min-ev` | `str` | `0.01` | 最小每股净数学期望门槛 |
| `--chronological-cal-split` / `--no-chronological-cal-split` | `flag` | `true` | 是否按时间戳全局排序后再切分 80/20 样本外 Platt 校准（V4 默认开启） |
| `--center-prior-bias` / `--no-center-prior-bias` | `flag` | `true` | 是否将逻辑回归/GBDT/Platt 截距锚定至 `50/50` 中性先验（V4 默认开启，消除单边方向偏置） |
| `--champion-preset` / `--no-champion-preset` | `flag` | `false` | 是否启用已验证 V4 `DUAL_V4_CHR_CTR_W7_20261227_1250` 冠军因子子集与模型权重（含 7 天周频重训） |
| `--no-save-db` | `flag` | `false` | 跳过写入 `data/event_backtest.db` |
| `--params-json` | `str` | 空 | 可选 `EventStrategyConfig` JSON 快照路径（仅单周期模式，传入时覆盖命令行策略参数） |
| `--config` | `str` | 空 | 可选 YAML 配置文件路径 |

---

### 3.3 Purged WFO 演进与双周期冠军验收

#### 3.3.1 单周期 20 因子诊断与 Optuna WFO（`scripts/evolve_event_strategy.py`）

严格隔离前 120 天 DEV 滚动 Purged WFO 与后 30 天封存 Holdout 盲测，输出报告与冠军配置快照至 `data/compare/event_opt/`：

```powershell
.\.venv\Scripts\python.exe scripts/evolve_event_strategy.py --window-minutes 5 --track SPOT_INDEX --trials 60
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str` | `ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT` | 逗号分隔的演进标的池 |
| `--window-minutes` | `int` | `5` | 目标事件合约窗口周期（`5` 或 `15` 分钟） |
| `--track` | `str` | `SPOT_INDEX` | 结算轨道（`SPOT_INDEX` / `TWAP_60S`） |
| `--holdout-days` | `int` | `30` | 末尾封存盲测集天数（严禁参与 Optuna 调参） |
| `--trials` | `int` | `80` | 每个候选模型的 Optuna DEV 试验轮数 |
| `--out-dir` | `str` | `data/compare/event_opt` | 演进报告与冠军配置 JSON 输出目录 |
| `--diagnose-only` | `flag` | `false` | 仅在 DEV 上执行 20 因子单变量 IC / 尾部胜率诊断并退出 |

#### 3.3.2 `5m + 15m` 双周期冠军联合验收（`scripts/evolve_dual_horizon.py`）

在单一共享账户时钟上联合验证 `5m` + `15m` 双周期冠军组合（`DUAL_FIX_11_20_c3b`）的 DEV 与封存 30 天盲测表现（无命令行参数，输出 `data/compare/event_opt/dual_horizon_champion_report.json`）：

```powershell
.\.venv\Scripts\python.exe scripts/evolve_dual_horizon.py
```

---

### 3.4 模拟盘（Shadow / Testnet）与 Gate 实盘（`scripts/run_event_live.py`）

默认加载 `config/settings.example.yaml` 中的冠军 `DUAL_V4_CHR_CTR_W7_20261227_1250` 参数同步运行 `5m + 15m` 双周期（支持单周期 `5m`/`15m`）。**行情采用双源 `kline_1m` WebSocket 流式优先**（现货 `stream.binance.com:9443/stream` + 永续 `fstream.binance.com/market/stream`），断线/缺口自动降级至 Keep-Alive 并发 REST 批拉取补齐（5s 短超时、2 次重试、HTTP 418 立即全局熔断）；同时内置 `RollingEvent1mCache`（`.live_cache/` 持久化 10 天滚动窗口并在重训前只追加归档回主库防断层）与**固定 UTC 日历槽位模型磁盘缓存**（`.model_cache/` 持久化 7 天周频重训权重，重启秒级热加载无漂移）。Shadow 模拟盘自动执行到期结算、连续权益恢复并写入 `data/event_demo.db`；运行日志独立轮转落盘至 `logs/event_contract/`：

```powershell
# 1. Shadow 模拟盘（默认冠军 5m+15m 双周期，零资金 + 到期自动结算 + 写入 event_demo.db）
.\.venv\Scripts\python.exe scripts/run_event_live.py --horizon dual_5m_15m --equity 1000

# 2. 单次评估当前最新整点窗口后退出（适合冒烟验证）
.\.venv\Scripts\python.exe scripts/run_event_live.py --once

# 3. Gate 主网实盘（需在 .env 配置主网 QE_GATE__API_KEY / SECRET 且建议先用小资金校验）
.\.venv\Scripts\python.exe scripts/run_event_live.py --horizon dual_5m_15m --equity 100 --live --mainnet
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径（默认从中读取 `ec_v1` 冠军参数） |
| `--horizon` | `str` | `dual_5m_15m` | 运行周期模式：`dual_5m_15m`（双周期冠军）/ `5m` / `15m` |
| `--window-minutes` | `int` | 空 | 兼容旧版的单周期覆盖参数（`5` 或 `15`，优先级低于 `--horizon`） |
| `--equity` | `str` | `1000` | 仓位与风控计算的参考初始权益（USDT；连续库已有结算记录时自动延续最新权益） |
| `--live` | `flag` | `false` | 开启 Gate API v4 真实发单（不传则运行 Shadow Dry-Run 到期自动结算） |
| `--testnet` | `flag` | `false` | 配合 `--live` 强制路由至 Gate 测试网（`api-testnet.gateapi.io`，写入 `event_demo.db`） |
| `--mainnet` | `flag` | `false` | 配合 `--live` 强制路由至 Gate 主网（`api.gateio.ws`，写入 `event_mainnet.db`） |
| `--params-json` | `str` | 空 | 可选外部 `EventStrategyConfig` JSON 快照路径（覆盖 YAML 冠军参数） |
| `--no-ws` | `flag` | `false` | 禁用双源 `kline_1m` WebSocket 流，仅使用 Keep-Alive 并发 REST 轮询兜底模式 |
| `--once` | `flag` | `false` | 仅评估当前最新完成的一个整点窗口并退出 |
| `--skip-preflight` | `flag` | `false` | 跳过启动前网络与行情连通性体检（默认强制预检，失败自动阻止启动） |
| `--max-entry-delay-s` | `float` | `45.0` | 窗口开盘延迟保护阈值（秒；超过则仅同步行情与预热模型、跳过陈旧窗口开仓，传 `0` 关闭，`--once` 不生效） |
| `--notify-horizons` | `str` | 空 | 覆盖 YAML/env 的通知周期筛选（逗号分隔，如 `15m` 或 `5m,15m`） |
| `--notify-symbols` | `str` | 空 | 覆盖 YAML/env 的通知标的筛选（逗号分隔，如 `BTCUSDT,ETHUSDT`） |

#### 通知连通性测试（`scripts/test_notifier.py`）

在 `.env` 配置 `QE_NOTIFIER__FEISHU_WEBHOOK_URL`（若机器人开启签名校验，同时填写 `QE_NOTIFIER__FEISHU_SECRET`）后，可单独验证飞书/Telegram 推送及 `notifier.event_contract` 筛选规则：

```powershell
.\.venv\Scripts\python.exe scripts/test_notifier.py
.\.venv\Scripts\python.exe scripts/test_notifier.py --title "测试标题" --message "测试内容"
```

---

## 四、本地量化工作台 Quant Engine Studio（`scripts/run_dashboard.py`）

启动本地 Web 工作台（`FastAPI + React/TypeScript/Tailwind/PWA + TradingView lightweight-charts`，支持桌面/平板/手机多端自适应与深色/浅色/跟随系统换肤），并在顶栏提供 **`📊 永续合约 (PA)` | `🎯 事件合约 (EC)`** 双产品线独立切换（共享底部异步任务/SSE 日志终端，两套实时引擎守护进程可并行运行）：

- **永续合约 (PA) 工作区**（自动过滤 `ec_v1`，切策略动态联动推荐周期与参数面板）：
  - **📈 图表复盘**：回测按 `run_id` 隔离 / 模拟盘与实盘连续实录、K 线与关键区/Brooks 周期叠加、中文决策检查器与审计表。
  - **🧪 回测实验台**：单策略与 A/B 对比，默认启用 YAML 冠军风控与 `pa_v2.1` 分币种冠军快照，支持三档预设切换与等效 CLI 预览。
  - **🧬 自动演进**：可视化运行 Stage 1 消融 + Stage 2 Optuna WFO + 4 道闸门体检及 `param_versions` 人工审批。
  - **⚡ 模拟盘与运维**：5m Parquet 缓存同步、币安模拟盘 5 步冒烟测试、PA 实时引擎启停与 SSE 日志、脱敏环境/风控检视。
- **事件合约 (EC · `ec_v1`) 工作区**：
  - **📊 事件复盘**：回测按 `run_id` 隔离（`event_backtest.db`）/ Shadow 与 Gate 实盘连续实录（`event_demo.db` / `event_mainnet.db`），展示资金曲线、5m/15m × 6 币种拆解、Brier/ECE 校准度与单窗 1m 现货 K 线定位。
  - **🧪 双周期回测**：支持 `5m+15m` 双周期与单周期因果回测、一键加载冠军预设 `DUAL_FIX_11_20_c3b`、Maker/Taker/滑点压测与 4 项验收红线体检。
  - **🧬 WFO 演进**：双周期联合验收 / 单周期 Purged WFO、DEV vs Sealed Holdout 对比与 `event_param_versions` 审批台。
  - **⚡ Gate 运维与实盘**：1m 现货+永续双源缓存管理与同步、PA+EC 全链路 9 项网络与行情连通性检测（含出口 IP、HTTP 418 封禁解码、时钟偏差与修复建议）、独立 `ec_v1` 守护进程启停（启动前强制预检）与共享风控护栏检视。
- **全局顶栏 `🌐 网络体检`**：任意页面一键弹窗运行 PA + EC 全链路连通性体检并查看就绪矩阵；永续/事件实时引擎启动前均强制执行预检，失败即阻止启动并提示原因与修复建议。

独立 CLI 体检命令（`scripts/check_network.py`）：

```powershell
# 运行 PA + EC 全链路体检
.\.venv\Scripts\python.exe scripts/check_network.py

# 针对指定运行模式执行预检（JSON 输出，失败返回退出码 2）
.\.venv\Scripts\python.exe scripts/check_network.py --target ec_shadow --json
```

```powershell
# 首次使用或更新前端后构建(需 Node >= 20，产物 dashboard_web/dist 不提交入库)
.\.venv\Scripts\python.exe scripts/build_dashboard.py

# 本机启动(默认仅监听 127.0.0.1，无需令牌)
.\.venv\Scripts\python.exe scripts/run_dashboard.py

# 局域网 / 手机内网访问(绑定非回环地址必须设置令牌，否则拒绝启动)
.\.venv\Scripts\python.exe scripts/run_dashboard.py --host 0.0.0.0 --token <自定义访问令牌>
```

> 提示：若未构建 `dashboard_web/dist/`，访问工作台会返回 503 并提示运行 `python scripts/build_dashboard.py`。访问令牌是你自定义的任意密码字符串（通过 `--token` 或 `.env` 中 `QE_DASHBOARD_TOKEN` 配置，浏览器输入一次后免登录 30 天）。局域网 HTTP 访问下网页可正常使用；如需手机 PWA「添加到主屏幕」安装能力，可配合 Tailscale HTTPS（`tailscale serve`）。前端开发热更新可在 `dashboard_web/` 下运行 `npm run dev`（自动代理 `/api` 至本地 `8000`）。

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--host` | `str` | `127.0.0.1` | 监听地址（手机内网访问设 `0.0.0.0`） |
| `--port` | `int` | `8000` | Web 服务端口（浏览器访问 `http://127.0.0.1:8000`） |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |
| `--token` | `str` | `None` | 访问令牌（也可通过环境变量 `QE_DASHBOARD_TOKEN` 配置；非回环绑定时必填） |

### Termux 手机后台守护运行（`scripts/termux/dashboard.sh`）

使用 `setsid nohup` 脱离 SSH 会话（退出 SSH 不影响运行），自动适配 Termux 原生 shell（通过 `proot-distro login debian` 调起 Debian 内的 `.venv`）与已进入 `proot` / 普通 Linux 环境，并自动申请 `termux-wake-lock` 降低 Android 杀后台概率；PID 与日志位于 `logs/dashboard/`：

```bash
./scripts/termux/dashboard.sh           # 后台启动（等同 start）
./scripts/termux/dashboard.sh status    # 查看工作台及下挂引擎运行状态
./scripts/termux/dashboard.sh logs      # 实时跟踪日志（Ctrl+C 仅退出查看）
./scripts/termux/dashboard.sh restart   # 优雅重启工作台
./scripts/termux/dashboard.sh stop      # 优雅停止工作台及其子进程并释放唤醒锁
```

可选环境变量：`QE_HOST`（默认 `0.0.0.0`）、`QE_PORT`（默认 `8000`）、`QE_WAKE_LOCK`（默认 `1`，设 `0` 禁用唤醒锁）、`QE_PROOT_DISTRO`（默认 `debian`）。脚本调用受保护的 `/api/*` 时会自动从环境变量或 `.env` 读取 `QE_DASHBOARD_TOKEN`。

### 开发机一键构建并同步前端至 Termux（`scripts/deploy_dashboard_termux.py`）

`dashboard_web/dist/` 不提交入库。修改前端源码后，可在开发机秒级构建并通过 SSH/SCP 同步到 Termux（避免在手机 proot 内运行 `npm ci`）：

```powershell
# 在 .env 配置 QE_TERMUX_SSH / QE_TERMUX_PORT / QE_TERMUX_DIR 后一键执行
.\.venv\Scripts\python.exe scripts/deploy_dashboard_termux.py

# 或显式指定目标并顺带在 Termux 执行 git pull 后重启
.\.venv\Scripts\python.exe scripts/deploy_dashboard_termux.py --target <user@host> --port 8022 --remote-dir ~/project/quant_engine --pull
```

常用参数：`--target`（回退 `QE_TERMUX_SSH`）、`--port`（回退 `QE_TERMUX_PORT`，默认 `8022`）、`--remote-dir`（回退 `QE_TERMUX_DIR`）、`--skip-build`（跳过本机构建直接同步）、`--install`（强制 `npm ci`）、`--pull`（远端先 `git pull`）、`--no-restart`（仅同步不重启）。

---

## 五、冠军参数版本归档与运行单元测试

### 5.1 冠军参数版本归档与查询（`scripts/manage_champion_versions.py`）

将当前 YAML 冠军参数（含多周期 `exec_tfs`/`tf_params`、风控参数与策略参数）按策略绑定并附带精确保存时间（CST）写入各自独立数据库（永续写 `data/backtest.db`，事件写 `data/event_backtest.db`）；晋升新冠军时自动把同策略旧冠军归档为 `ARCHIVED`（保留原保存时间、归档时间与归档原因，绝不删除），同时支持导出/导入 Git 跟踪镜像 `config/champion_history.json`：

```powershell
# 同步当前 YAML 冠军参数、导出历史镜像并列出全部 ACTIVE / ARCHIVED 版本
.\.venv\Scripts\python.exe scripts/manage_champion_versions.py --sync-current --export-history --list --note "版本简介" --archive-reason "晋升原因"

# 在新环境中从 config/champion_history.json 一键恢复全部历史冠军版本到 data/backtest.db
.\.venv\Scripts\python.exe scripts/manage_champion_versions.py --import-history --list
```

### 5.2 运行单元测试

```powershell
.\.venv\Scripts\pytest.exe -v
```

### 5.3 TradingView 1:1 回测（`pa_v2.1`）

- 将 [pa_v2_1_strategy.pine](../../tradingview/pa_v2_1_strategy.pine) 粘贴至 TradingView Pine Editor 并加入图表即可在任意周期回测，详细参数与模拟撮合差异说明见 [tradingview/README.md](../../tradingview/README.md)。
- 运行 Pine 配置同步与 1:1 一致性测试：

```powershell
.\.venv\Scripts\pytest.exe tests/test_tradingview_pa_v2_1_parity.py -v
```
