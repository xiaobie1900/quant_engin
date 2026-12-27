# EC 双周期回测实验台（EventBacktestView）迁移对齐清单

> 对应旧版源码：`src/quant_engine/dashboard/static/js/view_event_backtest.js`  
> 新版入口：`dashboard_web/src/views/EventBacktestView.tsx`（及子模块 `dashboard_web/src/views/ecbacktest/*`）

## 1. API 与数据流

| 旧版功能 / 接口 | 新版位置 | 状态 | 说明 |
|---|---|---|---|
| `GET /api/event/meta`（默认 6 币种、冠军预设 `preset_id` / `description` / `shared_risk`） | `EventBacktestView.tsx` (`useEcMeta()`) | [x] | 首次加载自动同步币种与共享风控参数，不硬编码冠军预设名称与说明 |
| `POST /api/event/jobs/backtest`（提交单/双周期事件合约因果回测任务） | `EventBacktestView.tsx` (`handleSubmit`) | [x] | 请求体字段 100% 对齐 `EventBacktestJobRequest` |
| `GET /api/jobs/{job_id}/stream` + 终态回退 `GET /api/jobs/{job_id}` | `EventBacktestView.tsx` → `trackJob()` (`lib/jobs.ts`) | [x] | 复用全局任务抽屉 SSE 跟踪，完成时渲染报告 |
| 顶栏等效 CLI 同步（视图激活 + 参数变更） | `EventBacktestView.tsx` (`useOnActivated` + `setActiveCli`) | [x] | 替代旧版 `onEventBacktestActivated()` |
| 跨视图跳转事件深度复盘 | `EventBacktestView.tsx` (`requestReviewJump` + `navigate("/ec/review")`) | [x] | 携带 `{ runId, envMode: "BACKTEST" }` |

## 2. 左侧参数配置表单（`EventBacktestConfigForm.tsx`）

| 旧版控件 / 字段 / 默认值 / 文案 | 新版位置 | 状态 | 说明 |
|---|---|---|---|
| 卡片标题 `🧪 事件合约因果回测配置` | `EventBacktestConfigForm.tsx` | [x] | 沿用 `.card-title` |
| `🏆 冠军预设` 一键按钮（`#ec-bt-load-champ`） | `EventBacktestConfigForm.tsx` + `EventBacktestView.tsx` (`handleLoadChampion`) | [x] | 动态读取 `meta.champion_preset.preset_id` 作为按钮提示与成功 Toast 文案，一键恢复双周期冠军参数与全量池化币种 |
| 冠军预设说明卡（`.risk-preview-card`） | `EventBacktestConfigForm.tsx` | [x] | 展示 `meta.champion_preset.description` |
| 事件周期模式分段器（`#ec-bt-horizon-seg`）：`5m + 15m 双周期` (`dual_5m_15m`) / `仅 5m` (`5m`) / `仅 15m` (`15m`) | `EventBacktestConfigForm.tsx` (`Segmented`) | [x] | 联动显示/隐藏 5m 与 15m 阈值仓位行，并联动 CLI 参数 |
| 交易币种多选（`交易币种（N 币种跨品种池化）` / `.ec-bt-sym`） | `EventBacktestConfigForm.tsx` | [x] | 列表来自 `meta.symbols`，默认全选 |
| 结算轨道（`#ec-bt-track`）：`SPOT_INDEX` / `TWAP_60S` | `EventBacktestConfigForm.tsx` | [x] | 默认 `SPOT_INDEX` |
| 执行模式（`#ec-bt-mode`）：`anchor_5050_hold` / `dynamic_edge_hold` / `intra_window_swing` / `hybrid_ensemble` | `EventBacktestConfigForm.tsx` | [x] | 默认 `anchor_5050_hold` |
| 仓位模式（`#ec-bt-sizing`）：`fixed_pct` / `fractional_kelly` / `controlled_ladder` | `EventBacktestConfigForm.tsx` | [x] | 默认 `fixed_pct` |
| 成交费率压力（`#ec-bt-fee-mode`）：`taker_stress` / `taker_live` / `maker` | `EventBacktestConfigForm.tsx` (`deriveFeeMode`) | [x] | 映射为 `use_maker_entry` 与 `taker_half_spread`（`0.01` / `0.0`） |
| 评估窗口天数（`#ec-bt-days`，`3..365`，默认 `30`）与初始资金（`#ec-bt-equity`，`100..10000000`，`step=100`，默认 `1000`） | `EventBacktestConfigForm.tsx` | [x] | 本地草稿输入支持清空重输，失焦回填，提交前按后端 Schema 校验 |
| 5m 胜率门槛（`#ec-bt-p5`，默认 `0.585`）与 5m 单笔仓位比例（`#ec-bt-s5`，默认 `0.008`） | `EventBacktestConfigForm.tsx` | [x] | 仅在 `dual_5m_15m` / `5m` 时显示 |
| 15m 胜率门槛（`#ec-bt-p15`，默认 `0.605`）与 15m 单笔仓位比例（`#ec-bt-s15`，默认 `0.022`） | `EventBacktestConfigForm.tsx` | [x] | 仅在 `dual_5m_15m` / `15m` 时显示 |
| 勾选开关：`使用冠军因子簇与权重`（`#ec-bt-champ-factors`）与 `写入 event_backtest.db`（`#ec-bt-save-db`） | `EventBacktestConfigForm.tsx` | [x] | 均默认勾选 |
| 等效 CLI 命令预览（`#ec-bt-cli-preview`）+ `复制` 按钮（`#ec-bt-copy-cli`） | `EventBacktestConfigForm.tsx` + `cli.ts` (`computeEventBacktestCli`) | [x] | 含 `--horizon` / `--symbols` / `--track` / `--mode` / `--sizing` / `--days` / `--initial-equity` / `--min-ev` / `--min-prob-*` / `--stake-pct-*` / `--maker` 或 `--taker --taker-half-spread` / `--[no-]champion-preset` / `--[no-]chronological-cal-split` / `--[no-]center-prior-bias` / `--no-save-db` |
| 主提交按钮（`#ec-bt-submit`）：`▶ 开始运行事件合约回测` / `⏳ 事件合约回测运行中...` | `EventBacktestConfigForm.tsx` + `EventBacktestView.tsx` | [x] | 手机端（≤768px）单列表单 + 吸底主按钮 |

## 3. 右侧报告渲染区（`EventBacktestReportPanel.tsx`）

| 旧版功能 / 元素 | 新版位置 | 状态 | 说明 |
|---|---|---|---|
| 空状态引导卡片 | `EventBacktestReportPanel.tsx` | [x] | 保持原文案引导 |
| 报告卡片顶栏：标题 `🎯 事件合约回测报告` + 周期天数徽标 + `4/4 红线通过` / `未全部通过` 徽标 + `📊 打开事件深度复盘` 按钮 / `未落盘` 提示 | `EventBacktestReportPanel.tsx` | [x] | `save_db && run_id` 时可跳转至 `/ec/review` |
| 6 项核心指标网格（`.metric-grid`，手机端 2 列）：期末权益、30日等效收益、交易笔数/胜率、裸等额 EV、MaxDD/MC95、Brier/ECE | `EventBacktestReportPanel.tsx` | [x] | 带安全空值/非有限数格式化防御 |
| `4 项实盘验收红线体检` 列表（`PASS` / `FAIL` 徽标 + 项名 + 明细） | `EventBacktestReportPanel.tsx` | [x] | 窄屏支持自动换行 |
| `分周期统计 (5m / 15m)` 表格 | `EventBacktestReportPanel.tsx` (`DataTable`) | [x] | 桌面可排序表格，手机端自动卡片化 |
| `N 币种绩效明细` 表格 | `EventBacktestReportPanel.tsx` (`DataTable`) | [x] | 桌面可排序表格，手机端自动卡片化；双表区在手机端纵向堆叠 |

## 4. 迁移中修复的旧版缺陷

1. **旧版硬编码冠军预设名称与币种数量**：旧版在 `🏆 冠军预设` 按钮 `title` 与加载 Toast 中写死 `DUAL_V4_CHR_CTR_W7_20261227_1250`，在标签中写死 `6 币种`；新版全部动态读取 `/api/event/meta` 的 `champion_preset` 与 `symbols`。
2. **旧版「冠军预设」未同步 `shared_risk` 与池化币种**：新版从 `meta.champion_preset.shared_risk` 读取 `daily_loss_limit_pct`、`dd_half_size_pct`、`max_concurrent_5m`、`max_concurrent_15m`，并在一键加载冠军预设时同步恢复全量池化币种。
3. **旧版数值输入缺少提交前范围校验且清空重输体验差**：旧版对越界输入直接发送请求触发后端 422；新版使用本地草稿态允许清空编辑，并在提交前按 `EventBacktestJobRequest` 边界校验并给出中文 Toast 提示。
4. **旧版报告双表内联 `1fr 1fr` 栅格在手机端挤压溢出**：新版抽离 `.ec-bt-tables-grid` 在 ≤768px 自动单列堆叠，且表格改用 `DataTable` 在手机端切换为卡片列表；表单 `.form-row-2` 在 ≤768px 同步单列化，主提交按钮吸底展示。
5. **旧版报告渲染缺少空值保护**：旧版对 `ending_equity`、`brier_score` 等字段直接调用 `.toFixed()`；新版封装 `fmtNum` / `fmtSigned` 防御 `null`/`undefined`/`NaN`。
