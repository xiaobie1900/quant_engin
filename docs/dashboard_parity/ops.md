# PA 模拟盘与运维视图（OpsView）功能对齐清单

- 旧版源码：`src/quant_engine/dashboard/static/js/view_ops.js`
- 新版入口：`dashboard_web/src/views/OpsView.tsx`
- 子模块目录：`dashboard_web/src/views/ops/`（`ParquetCacheCard.tsx`、`SmokeTestCard.tsx`、`LiveDaemonCard.tsx`、`EnvRiskCard.tsx`、`ops.css`）

## 功能 / 控件 / API / 文案逐项核对表

| 区域 | 旧版功能 / 控件 / API / 默认值 / 文案 | React 迁移位置 | 状态 |
|---|---|---|---|
| **视图布局与生命周期** | 2x2 `.ops-grid` 运维矩阵，≤768px 自动单列 | `OpsView.tsx` + `ops/ops.css` | [x] |
| | 进入视图刷新 `GET /api/workbench/meta`、`GET /api/live/status` 并同步顶栏「复制 CLI」 | `OpsView.tsx` (`useOnActivated`, `usePaMeta`, `useRefreshLiveStatus`, `setActiveCli`) | [x] |
| | 顶栏模拟盘状态胶囊共享（不重复渲染） | `OpsView.tsx` (`useLiveStatus("pa")`, `useRefreshLiveStatus()("pa")`) | [x] |
| **Card 1：本地 Parquet 行情缓存管理** | 标题 `📦 本地 Parquet 行情缓存管理` + `↻ 刷新状态` 按钮 | `ops/ParquetCacheCard.tsx` | [x] |
| | 重拉回溯天数输入（默认 `90`，范围 `1–365`，提交自动 clamp） | `ops/ParquetCacheCard.tsx` (`syncDays`) | [x] |
| | 批量操作按钮：`↻ 全量增量同步 (--update)`、`⬇ 全量重拉 (--refresh)` | `ops/ParquetCacheCard.tsx` (`triggerSync`) | [x] |
| | 缓存表格（交易对 / 5m K 线数 / 起始时间 CST / 最新时间 CST / 滞后 / 增量同步 & 重拉），手机自动转卡片 | `ops/ParquetCacheCard.tsx` (`DataTable`) | [x] |
| | 滞后格式化 `formatLag`（`<60m` 分钟 / `<48h` 小时 / 天 / `-`）与空状态 `无配置标的` | `ops/ParquetCacheCard.tsx` (`formatLag`) | [x] |
| | 提交 `POST /api/jobs/data-sync` `{ symbols, mode, days }` + `trackJob(snap, { onDone: refresh })` + 失败 toast | `ops/ParquetCacheCard.tsx` (`triggerSync`) | [x] |
| **Card 2：模拟盘 API 5 步冒烟测试** | 标题 `🩺 模拟盘 API 5 步冒烟测试` + 交易对下拉（来自 `meta.symbols`）+ `▶ 运行 5 步测试`（运行中禁用并显示 `⏳ 测试中...`） | `ops/SmokeTestCard.tsx` | [x] |
| | 5 步默认清单（鉴权与账户权益查询 / 持仓与挂单查询 / 挂 90% 现价安全限价单 / openOrders 挂单核验 / 自动撤单清理）与耗时 `ms` | `ops/SmokeTestCard.tsx` (`DEFAULT_STEPS`) | [x] |
| | 提交 `POST /api/jobs/smoke-test` `{ symbol }` + `trackJob` 完成回填步骤与失败 `.rationale-box.exit` 错误提示 | `ops/SmokeTestCard.tsx` (`handleRun`) | [x] |
| **Card 3：模拟盘实时引擎控制台** | 标题 `📡 模拟盘实时引擎控制台` + 状态徽标 `RUNNING (PID ...)` (`APPROVED`) / `STOPPED` (`ARCHIVED`) | `ops/LiveDaemonCard.tsx` | [x] |
| | `🏆 冠军预设` 按钮：一键恢复 `pa_v2.1` + 配置默认执行周期 + 默认风控/底层参数 + `meta.pa_champion.recommended_warmup_bars` + 成功 toast | `ops/LiveDaemonCard.tsx` (`handleLoadChampion`) | [x] |
| | `📈 查看实时 K 线` 按钮（无 `run_id` 时禁用），跨视图跳转 `requestChartJump` → `/pa/chart` | `ops/LiveDaemonCard.tsx` (`handleJumpToChart`) | [x] |
| | 运行模式下拉：`Dry-Run (仅监听主网行情不发单)`（默认）/ `正式连接模拟盘发单 (DEMO)` | `ops/LiveDaemonCard.tsx` (`mode`) | [x] |
| | 预热 5m K 线根数输入：默认 `meta.pa_champion.recommended_warmup_bars ?? 28800`，范围 `0–50000`（`0` = 自动） | `ops/LiveDaemonCard.tsx` (`warmupInput`) | [x] |
| | 策略下拉（`meta.strategies` & `meta.pa_strategy_meta`，默认 `meta.default_strategy`） | `ops/LiveDaemonCard.tsx` (`strategy`) | [x] |
| | 执行周期下拉（默认配置分品种多周期、`4h,1d`、`5m,15m`、`15m,1h` + `meta.exec_timeframes` 单周期）与切换策略自动联动 | `ops/LiveDaemonCard.tsx` (`execTf`, `handleStrategyChange`) | [x] |
| | 背景周期下拉（`meta.ctx_timeframes`，仅非单周期策略可见，单周期时隐藏并切换为 2 列布局） | `ops/LiveDaemonCard.tsx` (`ctxTf`, `isSingle`) | [x] |
| | 策略提示卡（`.risk-preview-card`）：策略简介 + `pa_v2.1` V2 冠军快照参数/分品种周期/风控摘要 + 实时 CLI 命令预览 | `ops/LiveDaemonCard.tsx` (`strategyHint`, `cliPreview`) | [x] |
| | 组合风控等级下拉（YAML 冠军默认 / 保守 / 稳健 / 激进）与 PA_V2.1 底层参数档位下拉（仅 `pa_v2.1` 显示） | `ops/LiveDaemonCard.tsx` (`riskLevel`, `strategyLevel`) | [x] |
| | 危险操作二次确认：启动 (`▶ 启动实时引擎`) 与停止 (`■ 停止引擎`) 在全视口均触发 `window.confirm` | `ops/LiveDaemonCard.tsx` (`handleStart`, `handleStop`) | [x] |
| | 启动调用 `POST /api/live/start`，停止调用 `POST /api/live/stop`，成功后 `refreshLiveStatus("pa")` 并同步顶栏 CLI | `ops/LiveDaemonCard.tsx` (`handleStart`, `handleStop`) | [x] |
| | 启动前网络体检失败（HTTP 503 / `PREFLIGHT_FAILED`）渲染 `<PreflightBanner error={startError} />` + 错误 toast | `ops/LiveDaemonCard.tsx` (`PreflightBanner`) | [x] |
| | `🌐 网络体检` 快捷入口，打开全局网络体检弹窗并自动执行检测 | `ops/LiveDaemonCard.tsx` (`openNetworkModal(true)`) | [x] |
| | 运行元信息行（模式 / 策略 / 周期 / 风控 / 参数档位 / `run_id` 或 `实时引擎未启动`） | `ops/LiveDaemonCard.tsx` (`metaLineText`) | [x] |
| | 实时日志框（`.live-log-box`）：预加载 `recent_logs`、订阅 SSE `GET /api/live/logs/stream` (`useEventSource`)、最多保留 250 行、自动滚动、捕获 `run_id=` 立即刷新状态 | `ops/LiveDaemonCard.tsx` (`useEventSource`, `MAX_LOG_LINES`) | [x] |
| **Card 4：环境与风控配置检视（只读脱敏）** | 标题 `🛡️ 环境与风控配置检视（只读脱敏）` + `零明文密钥` 徽标 | `ops/EnvRiskCard.tsx` | [x] |
| | 2x2 环境状态卡片：代理状态 (`QE_PROXY` 显式/跟随系统/直连)、币安合约模式 (`DEMO`/`MAINNET`)、API Key/Secret 脱敏状态、飞书/TG 通知就绪状态 | `ops/EnvRiskCard.tsx` | [x] |
| | 组合风控 6 道闸门生效参数表（8 项参数：仓位模型、总在途风险、同向相关性、回撤降仓、单品种/单周期并发、双向对冲、单日亏损熔断、最大杠杆/费损上限），手机端转为单列键值卡片无横向溢出 | `ops/EnvRiskCard.tsx` | [x] |

## 旧版缺陷修复记录

1. **刷新页面后运行中守护进程丢失实时日志流**：旧版仅在点击启动按钮时调用 `connectLiveLogStream()`，页面刷新或切换进来时虽有 `recent_logs` 但不再订阅 SSE。新版改为 `isRunning` 为真时自动连接 `/api/live/logs/stream`，并对历史回放与 `recent_logs` 做去重。
2. **预热 K 线填 `0` 在 CLI 预览中被误改为 `300`**：旧版 `Number(val) || 300` 会将 `0`（自动计算）回退为 `300`。新版严格区分空串与 `0`，预览与提交参数一致。
3. **「🏆 冠军预设」回退值与初始值不一致**：旧版初始值回退 `28800`，而冠军预设按钮写死 `|| 3000`。新版统一使用 `meta?.pa_champion?.recommended_warmup_bars ?? 28800`。
4. **切回视图覆盖用户当前 CLI 预览**：旧版 `onOpsViewActivated()` 在未运行时写死 `--dry-run` 简单命令覆盖表单预览。新版保留当前表单生成的完整 CLI 预览。
5. **空缓存列表触发全量同步导致后端 422 校验错误**：新版在无配置标的时禁用全量同步按钮并做前置保护。
6. **预热根数输入仅监听 `change` 不实时更新 CLI 预览**：新版通过 React 受控状态随输入即时刷新预览。
