# Quant Engine — 运行命令与配置说明

本文档提供 **环境配置**、**历史回测** 与 **币安合约模拟盘** 的常用命令、参数说明及配置项参考。所有命令均在项目根目录下使用 `.venv` 执行。

---

## 1. 环境与配置文件

### 1.1 环境变量（`.env`）
复制 [.env.example](../../.env.example) 为 `.env`，按需填写：

| 变量名 | 必填 | 默认值 | 说明 |
| :--- | :---: | :--- | :--- |
| `QE_PROXY__ENABLED` | 否 | `false` | 是否显式强制代理（本机已开启 VPN/系统代理时保持 `false` 即可自动跟随系统代理；仅需指定固定端口时设为 `true`，且 `.env` / 环境变量优先级高于 YAML） |
| `QE_PROXY__HTTP_PROXY` | 否 | `http://127.0.0.1:7890` | HTTP 代理地址 |
| `QE_PROXY__SOCKS5_PROXY` | 否 | `socks5://127.0.0.1:7891` | SOCKS5 代理地址（优先于 `HTTP_PROXY`） |
| `QE_PROXY__WS_PROXY` | 否 | `http://127.0.0.1:7890` | WebSocket 代理地址 |
| `QE_BINANCE__API_KEY` | 模拟盘必填 | 空 | 币安合约模拟盘（`demo-fapi.binance.com`）API Key |
| `QE_BINANCE__API_SECRET` | 模拟盘必填 | 空 | 币安合约模拟盘 Secret Key |
| `QE_BINANCE__USE_DEMO` | 否 | `true` | `true` 走模拟盘，`false` 走主网 |
| `QE_NOTIFIER__FEISHU_WEBHOOK_URL` | 否 | 空 | 飞书机器人 Webhook 地址 |
| `QE_NOTIFIER__TELEGRAM_BOT_TOKEN` | 否 | 空 | Telegram Bot Token |
| `QE_NOTIFIER__TELEGRAM_CHAT_ID` | 否 | 空 | Telegram 接收消息的 Chat ID |
| `QE_GATE__USE_TESTNET` | 否 | `true` | `true` 走 Gate Testnet 模拟盘（`api-testnet.gateapi.io`），`false` 走 Gate 主网（`api.gateio.ws`） |
| `QE_GATE__API_KEY` | Gate 实盘/Testnet 必填 | 空 | Gate.io API v4 Key（Dry-Run 模拟盘可留空） |
| `QE_GATE__API_SECRET` | Gate 实盘/Testnet 必填 | 空 | Gate.io API v4 Secret |

> [!NOTE]
> 币安合约接口（`fapi.binance.com` / `demo-fapi.binance.com`）需使用 **台湾 / 日本 / 韩国** 等非受限地区节点。

### 1.2 策略与风控配置（`config/settings.example.yaml`）
核心配置位于 [settings.example.yaml](../../config/settings.example.yaml)：

- **`storage`**：
  - `backtest_db_path`：永续回测专用 SQLite 库（默认 `data/backtest.db`，库内按 `run_id` 隔离多轮回测）
  - `demo_db_path`：永续模拟盘专用 SQLite 库（默认 `data/demo.db`）
  - `mainnet_db_path`：永续实盘专用 SQLite 库（默认 `data/mainnet.db`）
  - `event_backtest_db_path`：事件合约回测专用 SQLite 库（默认 `data/event_backtest.db`，按 `run_id` 会话隔离）
  - `event_demo_db_path`：事件合约 Shadow 模拟盘专用 SQLite 库（默认 `data/event_demo.db`，连续实录不按会话隔离）
  - `event_mainnet_db_path`：事件合约 Gate 实盘专用 SQLite 库（默认 `data/event_mainnet.db`，连续实录不按会话隔离）
  - `parquet_dir`：历史 5m K 线与 `event_1m/` 双源 1m 数据缓存目录（默认 `data/parquet`）
  - `log_dir` / `log_max_bytes` / `log_backup_count`：本地运行日志根目录（默认 `logs`）、单文件容量上限（默认 `10MB`，满即自动切换新文件）与最大保留备份数（默认 `10`）。文件以第一条日志写入的本地时间命名（`<YYYYMMDD_HHMMSS>_demo.log` / `mainnet.log`），永续合约落盘至 `logs/perpetual/`，事件合约独立落盘至 `logs/event_contract/`
- **`risk` 与 `risk_presets`**：
  - `risk_per_trade_pct`：单笔止损风险占权益比例（默认 `0.01`，即 `1%`）
  - `max_portfolio_risk_pct`：全账户总在途风险上限（默认 `0.025`，即 `2.5%`）
  - `max_correlated_risk_pct`：同向高相关性分组风险上限（默认 `0.018`，即 `1.8%`）
  - `max_positions_per_symbol`：单币种最大同时持仓数（默认 `1`）
  - `allow_hedge`：是否允许同币种多空对冲（默认 `false`）
  - `min_stop_loss_pct`：最小止损幅度保护（默认 `0.0025`，即 `0.25%`）
  - `min_rr_ratio`：距最近反向关键位（由策略 `OpposingLevelProvider` 提供，如 `pa_v1_mvp`/`pa_v2` 为 1H 关键带、`pa_v2.1` 为单周期大波段/区间边沿）的最小盈亏比要求（默认 `1.5`）
  - `daily_loss_limit_pct`：单日最大亏损熔断阈值（默认 `0.03`，即 `-3%`）
  - `max_consecutive_losses`：连续亏损熔断笔数（默认 `5`）
  - `max_leverage`：单笔最大名义杠杆（默认 `5`）
  - `max_signal_staleness_ms`：外部信号最大允许延迟毫秒数（默认 `10000`）
  - `max_fee_to_risk_ratio`：预估双边手续费+滑点占 1R 上限（默认 `0.15`，超过则拒单）
  - `risk_presets`：针对 `pa_v2.1` 实证寻优的三档预设——`conservative`（单笔 `0.5%` / `3x` / 相关性 `0.8%` / 最小止损 `0.35%` / 费损≤`14%` / 日熔断 `-1.5%` / `3` 连亏）、`moderate`（单笔 `1.0%` / `5x` / 相关性 `1.8%` / 费损≤`15%` / 日熔断 `-3.0%` / `5` 连亏）、`aggressive`（单笔 `2.0%` / `8x` / 组合 `6.0%` / 相关性 `4.0%` / 费损≤`15%` / 日熔断 `-4.0%` / `6` 连亏）
- **`strategy`**：3 层参数继承与按策略隔离配置（Global → AssetClassProfile → SymbolOverride → ActiveParamSnapshot）：
  - `default_strategy_id`：默认策略 ID（`pa_v2.1` / `pa_v2` / `pa_v1_mvp`，`settings.example.yaml` 默认 `pa_v2.1`）
  - `exec_tf` / `ctx_tf`：通用执行周期与大周期背景（如 `15m` + `1h`；`pa_v2.1` 为纯单周期引擎，忽略 `ctx_tf`）
  - `strategy_exec_tfs`：按 `strategy_id:symbol` 作用域固化的默认执行周期映射（如 `pa_v2.1:BTCUSDT: "1h"`、`pa_v2.1:ETHUSDT: "30m"`），未传 `--exec-tf` 时自动生效且不污染其他策略
  - `strategy_profiles`：针对 `pa_v2.1` 底层 `PaV21Config` 经 4 折 WFO + 联合组合寻优的三档预设——`conservative`（6 核心 Setup，实体≥`0.60` / CLV≥`0.62` / `sl_buffer=0.15` / `partial=70%` / `be=1.40R` / `time_stop=16`）、`moderate`（6 核心 Setup，实体≥`0.60` / CLV≥`0.58` / `sl_buffer=0.15` / `partial=60%` / `be=1.60R` / `time_stop=20`）、`aggressive`（8 Setup 含 `TR_FADE` 与双顶底，实体≥`0.48` / CLV≥`0.52` / `sl_buffer=0.20` / `swing=2.60R` / `time_stop=28`）
  - `active_snapshots`：按 `strategy_id:symbol` 作用域固化的专属参数快照，包含 `pa_v2.1` 的 9 类 Setup 开关（`enable_h2_l2_ema`、`enable_h1_l1_tight`、`enable_first_ema_gap`、`enable_breakout_pullback`、`enable_failed_breakout`、`enable_tr_fade`、`enable_wedge_reversal`、`enable_double_top_bottom`、`enable_mtr`）、信号 K 与方程参数（`signal_bar_clv_min`、`sl_buffer_atr`、`scalp_target_r`、`swing_target_r`、`partial_close_pct`）及 L6 持仓顾问参数（`be_trigger_r`、`trail_buffer_atr`、`time_stop_bars`、`enable_strong_reversal_exit`、`enable_weak_ft_tighten`）
- **`symbols`**：配置交易对的 `symbol`、`tick_size`、`step_size`、`min_notional`、`correlation_group`、`asset_class`。

---

## 2. 历史回测（`scripts/run_backtest.py`）

### 2.1 常用命令

```powershell
# 1. 默认离线回测（直接读取 data/parquet/ 本地缓存，不请求网络）
.\.venv\Scripts\python.exe scripts/run_backtest.py

# 2. 使用 PA_V2.1 纯单周期回测（省略 --exec-tf 时自动按币种加载固化最优周期，可选风控等级与 PA_V2.1 底层参数等级）
.\.venv\Scripts\python.exe scripts/run_backtest.py --strategy pa_v2.1 --risk-level moderate --strategy-level moderate

# 3. 同场 A/B 对比 pa_v2 (15m+1h) 与 pa_v2.1（分币种单周期）并输出 close_reason 归因
.\.venv\Scripts\python.exe scripts/run_backtest.py --compare pa_v2 pa_v2.1 --ctx-tf 1h

# 4. 从本地最后一根 K 线增量补齐最新数据后回测
.\.venv\Scripts\python.exe scripts/run_backtest.py --update

# 5. 强制全量重新拉取最近 90 天数据并覆盖缓存
.\.venv\Scripts\python.exe scripts/run_backtest.py --refresh --days 90
```

### 2.2 参数说明

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str[]` | `BTCUSDT ETHUSDT` | 要回测的交易对列表，空格分隔 |
| `--strategy` | `str` | `pa_v1_mvp` | 策略 ID（`pa_v1_mvp`、`pa_v2` 或 `pa_v2.1`） |
| `--compare` | `str[]` | 空 | 同场 A/B 对比多个策略（支持混合单周期与周期对，如 `--compare pa_v2 pa_v2.1`） |
| `--exec-tf` | `str` | 空（`pa_v2.1` 自动按币种读取 `strategy_exec_tfs`，旧策略默认 `5m`/`15m`） | 执行周期（`5m` / `15m` / `30m` / `1h`） |
| `--ctx-tf` | `str` | 空（旧策略默认 `1h`） | 大周期背景（`1h` / `4h` / `1d`；纯单周期 `pa_v2.1` 无需传参） |
| `--days` | `int` | 空（缓存默认全量；冷启动/`--refresh` 默认 `90`） | 本地缓存/增量模式下截取最近 N 天数据；冷启动或 `--refresh` 时向前回溯的天数 |
| `--update` | `flag` | `false` | 增量拉取自缓存最后一根 K 线之后的新数据 |
| `--refresh` | `flag` | `false` | 强制重新拉取全量 `--days` 天数据并覆盖缓存 |
| `--no-save-db` | `flag` | `false` | 不将本轮回测记录写入 SQLite（默认每轮自动以独立 `run_id` 落盘供看板复盘） |
| `--risk-level` | `str` | 空（使用 YAML `risk`） | 选择账户风控预设等级（`conservative` 保守 / `moderate` 中等 / `aggressive` 激进） |
| `--strategy-level` | `str` | 空（使用 `active_snapshots`） | 选择 `pa_v2.1` 底层参数预设等级（`conservative` 保守 / `moderate` 中等 / `aggressive` 激进） |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |

---

## 2.3 自动化策略演进（`scripts/run_evolution.py`）

执行 Stage 1（周期/模块消融）+ Stage 2（Optuna TPE Rolling WFO）+ 4 道防过拟合晋升闸门，并将 Top-K 候选落盘至 `backtest.db` 供复盘看板审查：

```powershell
# 默认近期自适应模式演进 BTCUSDT
.\.venv\Scripts\python.exe scripts/run_evolution.py --symbols BTCUSDT --n-trials 20 --workers 4

# 纯单周期 PA_V2.1 演进（自动使用 5m/15m/30m/1h 单周期池）
.\.venv\Scripts\python.exe scripts/run_evolution.py --strategy pa_v2.1 --symbols BTCUSDT --tf-pairs 5m 15m 30m 1h --n-trials 20 --workers 4

# 跨行情均衡模式演进 BTCUSDT 与 ETHUSDT
.\.venv\Scripts\python.exe scripts/run_evolution.py --symbols BTCUSDT ETHUSDT --slice-mode REGIME_BALANCED --days 90
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbols` | `str[]` | `BTCUSDT` | 目标交易对列表 |
| `--strategy` | `str` | `pa_v2` | 目标策略 ID（`pa_v2` / `pa_v2.1` / `pa_v1_mvp`） |
| `--slice-mode` | `str` | `RECENT_ADAPTIVE` | 市场背景切片模式（`RECENT_ADAPTIVE` / `REGIME_BALANCED` / `CUSTOM_SLICE`） |
| `--days` | `int` | `90` | 背景筛选回溯天数 |
| `--tf-pairs` | `str[]` | `pa_v2.1` 默认 `5m 15m 30m 1h`，旧策略默认 `5m+1h 15m+1h 15m+4h` | Stage 1 消融周期池（支持单周期或周期对） |
| `--n-trials` | `int` | `20` | Stage 2 Optuna TPE 试验轮数 |
| `--n-folds` | `int` | `3` | Rolling WFO 折数 |
| `--top-k` | `int` | `2` | 全量落盘至 `backtest.db` 供复盘的 Top-K 候选数 |
| `--workers` | `int` | `1` | Stage 1 消融多进程数 |
| `--min-oos-trades` | `int` | `25` | 晋升闸门 OOS 最小闭环交易数 |
| `--no-save-db` | `flag` | `false` | 跳过写入 SQLite |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |

---

## 2.4 跨分支基准对比报告（`scripts/compare_branches.py`）

使用同一套指标计算器（含确定性 Bootstrap 95% 置信区间与专业术语速查表）对比 `master.db` 与 `branch.db`：

```powershell
.\.venv\Scripts\python.exe scripts/compare_branches.py --master-db data/compare/master.db --branch-db data/compare/branch.db --output docs/phase2/pa_v2_1_compare_report.md
```

## 2.5 分币种闭环寻优与盲测验证（`scripts/auto_optimize_pa_v2_1.py`）

严格隔离前 70% Dev-WFO（4 折滚动前进开发验证）与后 30% 密封盲测区：

```powershell
# 仅使用前 70% 数据执行原子消融 + 分币种 Optuna TPE 寻优 + PromotionGate 高原验真
.\.venv\Scripts\python.exe scripts/auto_optimize_pa_v2_1.py --phase dev --n-trials 60

# 固化配置后解锁后 30% 盲测区 + 全年 4 折 WFO，生成 branch.db 与元数据
.\.venv\Scripts\python.exe scripts/auto_optimize_pa_v2_1.py --phase holdout
```

## 2.6 PA_V2.1 信号漏斗诊断与 BTC 专项多阶段防过拟合寻优

- **信号漏斗与错失行情离线诊断**（`scripts/diagnose_pa_v2_1.py`，仅用于离线分析，不作为策略输入）：

```powershell
.\.venv\Scripts\python.exe scripts/diagnose_pa_v2_1.py --symbol BTCUSDT --exec-tf 15m 30m 1h --slice dev --output data/compare/diag/baseline_dev_diag.json
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--symbol` | `str` | `BTCUSDT` | 目标诊断品种 |
| `--exec-tf` | `str[]` | `15m` | 要诊断的一个或多个单周期 |
| `--slice` | `str` | `dev` | `dev`（仅前 75% 开发集）或 `full`（全量） |
| `--params-json` / `--risk-json` | `str` | 空 | 可选 JSON 覆盖策略/风控参数 |
| `--output` | `str` | `data/compare/diag/baseline_diag.json` | 诊断报告 JSON 输出路径 |

- **BTC 专项多阶段寻优与封存 Holdout 验收**（`scripts/optimize_pa_v2_1_btc.py`，前 75% 5 折 Dev-WFO 与后 25% 封存盲测硬隔离，含保守同 K 线撮合与 0.01%/8h 资金费率，Holdout 最多允许评估 2 次）：

```powershell
# 1. 多周期 x 11 Setup x 特性消融（仅 75% Dev）
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase ablation --jobs 12

# 2. 分阶段 Optuna TPE 寻优（B1 入场 -> B2 止损出场 -> B3 联合微调）
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase opt --tfs 30m 1h --n-trials 320 --jobs 12

# 3. 参数高原（±10%/±20%）、费率压测、2000 次 MC 与分季度稳健性筛选
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase robust --jobs 12

# 4. MC95 ≤ 25% 权益回撤约束下的风险仓位标定
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase risk --jobs 12

# 5. 封存 25% Holdout 一次性验收（受 holdout_audit.jsonl 最多 2 次硬锁约束）
.\.venv\Scripts\python.exe scripts/optimize_pa_v2_1_btc.py --phase holdout
```

## 2.7 加密货币事件合约策略（`ec_v1` · Gate `5m+15m` 双周期）

覆盖 1m 现货/永续富微观结构数据同步、单周期回测、Optuna Purged WFO 演进、双周期冠军封存盲测与实时 Shadow Dry-Run / Gate API v4 运行：

```powershell
# 1. 同步 6 币种 150 天 1m 现货+永续双源数据至 data/parquet/event_1m/
.\.venv\Scripts\python.exe scripts/sync_event_data.py --days 150 --concurrency 4

# 2. 单周期事件合约回测（支持 --taker / --maker、--track SPOT_INDEX|TWAP_60S、--mode 4 套冗余模式）
.\.venv\Scripts\python.exe scripts/run_event_backtest.py --taker --track SPOT_INDEX --mode anchor_5050_hold --days 30

# 3. 单周期 20 因子诊断与 Optuna Purged WFO 演进 + 封存 30 天盲测
.\.venv\Scripts\python.exe scripts/evolve_event_strategy.py --window-minutes 5 --track SPOT_INDEX --trials 60

# 4. 5m+15m 双周期冠军组合 DEV 筛选与封存 30 天盲测验收（输出 data/compare/event_opt/dual_horizon_champion_report.json）
.\.venv\Scripts\python.exe scripts/evolve_dual_horizon.py

# 5. 启动实时 Shadow Dry-Run 模拟盘与飞书/Telegram 信号推送（不传 --live 默认零资金模拟；传入 --live 且配置 QE_GATE__API_KEY/SECRET 后切换 Gate API v4）
.\.venv\Scripts\python.exe scripts/run_event_live.py --once
```

| 脚本与核心参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `sync_event_data.py --symbols / --days / --markets / --concurrency` | `ETH,BTC,SOL,BNB,XRP,DOGE` / `150` / `spot,perp` / `8` | 拉取含 `taker_buy_base_vol` 与 `trade_count` 的 1m 现货/永续数据 |
| `run_event_backtest.py --window-minutes / --track / --mode / --sizing / --taker / --days / --no-save-db` | `15` / `SPOT_INDEX` / `anchor_5050_hold` / `controlled_ladder` / `false` / `30` / `false` | 运行单周期事件合约回测、默认按 `run_id` 写入 `event_backtest.db` 并输出裸等额 EV、胜率、MaxDD 与 MC95 |
| `evolve_event_strategy.py --window-minutes / --track / --trials / --holdout-days` | `5` / `SPOT_INDEX` / `80` / `30` | 严格隔离前 120 天 DEV 与后 30 天封存 Holdout 的 4 阶段演进脚本 |
| `run_event_live.py --horizon / --params-json / --equity / --live / --testnet / --mainnet / --once` | `dual_5m_15m` / 空（读 YAML 冠军） / `1000` / `false` / 跟随配置 / `false` / `false` | 默认加载 `settings.example.yaml` 冠军 `DUAL_FIX_11_20_c3b` 参数同步运行 `5m+15m` 双周期（支持单周期 `5m`/`15m`），写入连续实录库并提交 Gate API v4 指令 |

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

# 2. 使用 PA_V2 在 15m+1h 周期上连接模拟盘下单 + 自动对账 + SQLite 落盘
.\.venv\Scripts\python.exe scripts/run_live_demo.py --strategy pa_v2 --exec-tf 15m --ctx-tf 1h

# 3. 使用 PA_V2.1 纯单周期在 15m 上启动模拟盘实时闭环（支持 --risk-level 与 --strategy-level）
.\.venv\Scripts\python.exe scripts/run_live_demo.py --strategy pa_v2.1 --exec-tf 15m --risk-level moderate --strategy-level moderate
```

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `--config` | `str` | `config/settings.example.yaml` | YAML 配置文件路径 |
| `--dry-run` | `flag` | `false` | 仅监听行情并输出信号/风控日志，不向交易所下单或撤单 |
| `--warmup-bars` | `int` | `300` | 启动时从本地 Parquet 读取用于预热指标的 5m K 线根数 |
| `--strategy` | `str` | 空（默认读取 YAML `default_strategy_id`，即 `pa_v2.1`） | 实时引擎使用的策略 ID（`pa_v1_mvp` / `pa_v2` / `pa_v2.1`） |
| `--exec-tf` | `str` | 空（按币种读取 YAML 固化最优周期，如 BTC `1h` / ETH `30m`） | 执行周期（`5m` / `15m` / `30m` / `1h`） |
| `--ctx-tf` | `str` | 空（旧策略默认 `1h`） | 大周期背景（`1h` / `4h` / `1d`；`pa_v2.1` 无需传参） |
| `--risk-level` | `str` | 空（使用配置文件 `risk` 默认值） | 账户风控档位（`conservative` / `moderate` / `aggressive`） |
| `--strategy-level` | `str` | 空（使用 `active_snapshots` 分币种快照） | `pa_v2.1` 底层参数档位（`conservative` / `moderate` / `aggressive`） |

---

## 4. 启动本地量化工作台 Quant Engine Studio（`scripts/run_dashboard.py`）

启动本地 Web 工作台（`FastAPI + TradingView lightweight-charts + 零构建原生 ES Modules`），支持 **Obsidian Pro 深色 / Crisp Studio 浅色 / 跟随系统** 双主题实时换肤，并在顶栏提供 **`📊 永续合约 (PA)` | `🎯 事件合约 (EC)`** 双产品线独立切换（共享底部异步任务/SSE 日志终端，两套实时引擎守护进程互不干扰、可并行运行）：

- **永续合约 (PA) 工作区**（自动排除 `ec_v1`，切换 `pa_v1_mvp` / `pa_v2` / `pa_v2.1` 时动态联动策略专属周期与参数面板）：
  - **📈 图表复盘（Chart & Audit）**：按回测 / 模拟盘 / 实盘及独立 `run_id` 隔离复盘，支持可拖拽分栏、图表全屏、1H KeyZones 价格带（`pa_v2.1` 展示单周期 EMA20、TR 区间上下沿、Always-In 方向与 5 态 `BrooksCycle` 色带）、结构化中文决策检查器与可排序搜索审计表。
  - **🧪 回测实验台（Backtest Lab）**：可视化配置单策略回测或同场 A/B 对比（`--compare`），切策略自动更新推荐周期与架构说明（`pa_v2.1` 隐藏大周期并显示底层参数等级），支持三档风控预设或 YAML 配置默认、初始资金设置与等效 CLI 预览。
  - **🧬 自动演进（Evolution Studio）**：可视化触发 Stage 1 消融（随策略自动切换单周期池或周期对池）+ Stage 2 Optuna TPE Rolling WFO + 4 道防过拟合闸门体检，并支持 `param_versions` 人工审批。
  - **⚡ 模拟盘与运维（Live & Ops Center）**：2×2 运维矩阵，涵盖 5m Parquet 缓存同步、模拟盘 API 5 步冒烟测试、模拟盘实时引擎（随策略联动周期/参数与 CLI 预览）网页启停及脱敏环境/风控检视。
- **事件合约 (EC · `ec_v1`) 独立工作区**：
  - **📊 事件复盘**：`回测` 按 `run_id` 会话隔离（`event_backtest.db`），`Shadow 模拟盘` 与 `Gate 实盘` 走连续实录（`event_demo.db` / `event_mainnet.db`，不按会话割裂）；展示资金曲线、5m/15m × 6 币种拆解、Brier/ECE 校准度与点击交易行定位单窗 1m 现货 K 线。
  - **🧪 双周期回测**：支持 `5m+15m` 双周期与单周期因果回测、一键加载冠军预设 `DUAL_FIX_11_20_c3b`、Maker/Taker/滑点压力测试与 4 项验收红线体检。
  - **🧬 WFO 演进**：触发双周期联合验收或单周期 Purged WFO，展示 DEV vs Sealed Holdout 对比与 `event_param_versions` 审批台。
  - **⚡ Gate 运维与实盘**：1m 现货+永续双源缓存管理与增量同步、Gate API v4 & 1m 连通性 3 步检测、独立 `ec_v1` Shadow/Gate 守护进程启停与 SSE 日志流，以及事件独立三库与共享风控护栏检视。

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
