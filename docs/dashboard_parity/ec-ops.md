# EC Gate 运维与实盘视图（EventOpsView）功能对齐清单

- 旧版源码：`src/quant_engine/dashboard/static/js/view_event_ops.js`
- 新版入口：`dashboard_web/src/views/EventOpsView.tsx`
- 子模块目录：`dashboard_web/src/views/ecops/`（`EventParquetCard.tsx`、`ConnectivityCard.tsx`、`EventLiveDaemonCard.tsx`、`EventEnvCard.tsx`、`ecops.css`）

## 功能 / 控件 / API / 文案逐项核对表

| 区域 | 旧版功能 / 控件 / API / 默认值 / 文案 | React 迁移位置 | 状态 |
|---|---|---|---|
| **视图布局与生命周期** | 2x2 `.ops-grid` 运维矩阵，≤1100px / ≤768px 自动单列 | `EventOpsView.tsx` + `ecops/ecops.css` | [x] |
| | 每次进入视图刷新 `GET /api/event/meta`、`GET /api/event/live/status` 并同步顶栏「复制 CLI」 | `EventOpsView.tsx` (`useOnActivated`, `useEcMeta`, `useRefreshLiveStatus`, `setActiveCli`) | [x] |
| | 顶栏 EC 事件盘状态胶囊共享（不重复操作 DOM） | `EventOpsView.tsx` (`useLiveStatus("ec")`, `useRefreshLiveStatus()("ec")`) | [x] |
| **Card 1：1m 现货+永续双源数据缓存** | 标题 `📦 1m 现货+永续双源数据缓存 (event_1m)` + `↻ 刷新状态` 按钮 | `ecops/EventParquetCard.tsx` | [x] |
| | 回溯天数输入（默认 `150`，范围 `1–365`，提交自动 clamp） | `ecops/EventParquetCard.tsx` (`syncDays`) | [x] |
| | 批量同步按钮 `↻ 增量同步 N 币种 1m 现货+永续`，提交 `POST /api/event/jobs/data-sync` `{ symbols, days, markets: ["spot", "perp"], concurrency: 4 }` + `trackJob(snap, { onDone: onRefresh })` + 失败 toast | `ecops/EventParquetCard.tsx` (`handleSyncAll`) | [x] |
| | 缓存表格（币种 / 1m 现货 / 1m 永续 / 最新时间 CST + `LIVE` 徽标 / 滞后），悬停主库与 `.live_cache` 双源明细 tooltip，手机自动转卡片 | `ecops/EventParquetCard.tsx` (`DataTable`, `buildCacheTooltip`, `formatLag`, `formatLagClass`) | [x] |
| | 存在 `.live_cache` 更新时展示 `.live_cache/` 10d 滚动窗口说明提示 | `ecops/EventParquetCard.tsx` (`anyLiveNewer`) | [x] |
| **Card 2：全链路网络与行情连通性检测** | 标题 `🌐 全链路网络与行情连通性检测（PA + EC）` + 9 项默认待检步骤列表 | `ecops/ConnectivityCard.tsx` (`DEFAULT_CONN_STEPS`) | [x] |
| | `▶ 运行全链路检测` 按钮：调用 `POST /api/network/check`，渲染 `<NetworkReportView>`，同步全局 `useNetworkStore` 与 CLI `scripts/check_network.py`，展示结果 toast | `ecops/ConnectivityCard.tsx` (`handleRunQuickCheck`) | [x] |
| | `📋 异步任务` 按钮：调用 `POST /api/event/jobs/connectivity` + `trackJob`，在任务抽屉输出诊断日志并在完成后回填报告 | `ecops/ConnectivityCard.tsx` (`handleRunConnectivityJob`) | [x] |
| **Card 3：事件合约实时引擎控制台** | 标题 `📡 事件合约实时引擎控制台 (ec_v1)` + 状态徽标 `RUNNING (PID ...)` (`APPROVED`) / `STOPPED` (`ARCHIVED`) | `ecops/EventLiveDaemonCard.tsx` | [x] |
| | `📊 查看连续实录` 按钮：跨视图跳转 `requestReviewJump({ runId: "", envMode })` → `/ec/review`（`mainnet` → `MAINNET`，其余 → `DEMO`） | `ecops/EventLiveDaemonCard.tsx` (`handleJumpToReview`) | [x] |
| | 模式下拉：`shadow`（默认）/ `testnet` / `mainnet` | `ecops/EventLiveDaemonCard.tsx` (`mode`) | [x] |
| | 周期下拉：`dual_5m_15m`（默认，动态读取 `meta.champion_preset.preset_id`）/ `5m` / `15m` | `ecops/EventLiveDaemonCard.tsx` (`horizonMode`) | [x] |
| | 冠军参数说明与等效 CLI 实时预览卡（`.risk-preview-card`），未运行时同步顶栏「复制 CLI」 | `ecops/EventLiveDaemonCard.tsx` (`horizonDesc`, `cliPreview`) | [x] |
| | 参考权益输入（默认 `1000`，`min=100`，`step=100`） | `ecops/EventLiveDaemonCard.tsx` (`equityInput`) | [x] |
| | 危险操作二次确认：启动 (`▶ 启动事件引擎`，主网附强警告文案) 与停止 (`■ 停止引擎`) 在全视口均触发 `window.confirm` | `ecops/EventLiveDaemonCard.tsx` (`handleStart`, `handleStop`) | [x] |
| | 启动调用 `POST /api/event/live/start` `{ mode, live, horizon_mode, equity }`，停止调用 `POST /api/event/live/stop`，启停后 `refreshLiveStatus("ec")` 并提示 toast | `ecops/EventLiveDaemonCard.tsx` (`handleStart`, `handleStop`) | [x] |
| | 启动前体检失败（HTTP 503 / `PREFLIGHT_FAILED`）渲染 `<PreflightBanner error={startError} />` 并可一键打开全局网络体检弹窗 | `ecops/EventLiveDaemonCard.tsx` (`PreflightBanner`) | [x] |
| | 运行状态元信息行（模式 / 周期 / 权益 / 连续实录库 或 未启动默认冠军提示） | `ecops/EventLiveDaemonCard.tsx` (`metaLineText`) | [x] |
| | 实时日志框（`.live-log-box`）：预加载 `recent_logs`、订阅 SSE `GET /api/event/live/logs/stream` (`useEventSource`)、去重、最多保留 250 行、自动滚动 | `ecops/EventLiveDaemonCard.tsx` (`useEventSource`, `MAX_LOG_LINES`) | [x] |
| **Card 4：Gate 环境、独立三库与风控护栏** | 标题 `🛡️ Gate 环境、独立三库与风控护栏` + `零明文密钥` 徽标 | `ecops/EventEnvCard.tsx` | [x] |
| | 2x2 环境信息卡片（手机端自动单列）：Gate 目标环境（`TESTNET 模拟盘`/`MAINNET 实盘` + endpoint）、Gate API Key/Secret 脱敏状态、飞书/Telegram 推送状态、事件独立三库路径 | `ecops/EventEnvCard.tsx` + `ecops/ecops.css` | [x] |
| | 事件合约共享风控护栏（零马丁 / 零倍投）：日内硬熔断、回撤自动半仓、全局在途风险上限、同窗并发 (5m / 15m)，全部从 `meta.champion_preset.shared_risk` 读取 | `ecops/EventEnvCard.tsx` | [x] |

## 旧版缺陷修复记录

1. **刷新页面后运行中的事件引擎丢失实时日志流**：旧版仅在点击「启动事件引擎」时调用 `connectEcLiveStream()`，刷新页面或切入视图后只显示静态 `recent_logs` 而不再接收新日志。新版改为 `isRunning` 为真时自动通过 `useEventSource` 订阅 `/api/event/live/logs/stream`，并对历史回放与 `recent_logs` 做去重。
2. **切回视图时 CLI 预览被硬编码 `--once` 覆盖**：旧版 `onEventOpsActivated()` 在未运行时将顶栏 CLI 覆盖为 `scripts/run_event_live.py --once`，丢失用户当前表单选中的模式/周期/权益命令。新版保留当前表单生成的完整 CLI 预览。
3. **参考权益输入仅监听 `change` 不实时刷新 CLI 预览**：旧版需失焦后才更新预览；新版通过 React 受控状态随输入即时刷新。
4. **冠军预设 ID 在旧版 JS 中硬编码多处**：新版统一从 `/api/event/meta` 的 `champion_preset.preset_id` / `description` / `shared_risk` 动态读取，避免与 YAML 漂移。
5. **空缓存列表触发同步导致后端 422 校验失败**：旧版直接取 `parquet_cache` 映射 `symbols`，空库时会发送空数组。新版回退 `meta.symbols` 并在无标的时禁用按钮。
6. **启动/停止实盘（尤其是 Gate Mainnet）缺少二次确认**：新版在所有视口对启动/停止增加 `window.confirm`，并对 `mainnet` 展示真实资金实盘强警告确认文案。
7. **环境卡片内联 `1fr 1fr` 栅格在窄屏手机上易挤压**：新版抽离 `.ecops-env-grid` 在 `≤768px` 自动切换为单列布局。
