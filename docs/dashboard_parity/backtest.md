# PA 回测实验台（BacktestView）迁移对齐清单

> 对应旧版源码：`src/quant_engine/dashboard/static/js/view_backtest.js`  
> 新版入口：`dashboard_web/src/views/BacktestView.tsx`（及子模块 `dashboard_web/src/views/backtest/*`）

## 1. API 与数据流

| 旧版功能 / 接口 | 新版位置 | 状态 | 说明 |
|---|---|---|---|
| `GET /api/workbench/meta`（策略列表、默认策略、单周期列表、标的列表、执行/背景周期、分品种多周期映射、风控默认与三档预设、PA_V2.1 三档参数与 V2 冠军快照） | `BacktestView.tsx` (`usePaMeta()`) | [x] | 首次加载自动同步默认值，前端不硬编码预设 |
| `POST /api/jobs/backtest`（提交单策略或 A/B 对比异步回测任务） | `BacktestView.tsx` (`handleSubmit`) | [x] | 请求体字段 100% 对齐 `BacktestJobRequest` |
| `GET /api/jobs/{job_id}/stream` + 终态回退 `GET /api/jobs/{job_id}` | `BacktestView.tsx` → `trackJob()` (`lib/jobs.ts`) | [x] | 复用全局任务抽屉 SSE 跟踪，完成时渲染报告 |
| 顶栏等效 CLI 同步（视图激活 + 参数变更） | `BacktestView.tsx` (`useOnActivated` + `setActiveCli`) | [x] | 替代旧版 `onBacktestViewActivated()` |
| 跨视图跳转图表复盘 | `BacktestView.tsx` (`requestChartJump` + `navigate("/pa/chart")`) | [x] | 携带 `{ runId, symbol }` |

## 2. 左侧参数配置表单（`BacktestConfigForm.tsx`）

| 旧版控件 / 字段 / 默认值 / 文案 | 新版位置 | 状态 | 说明 |
|---|---|---|---|
| 卡片标题 `🧪 回测实验参数配置` | `BacktestConfigForm.tsx` | [x] | 沿用 `.card-title` |
| `🏆 冠军预设` 一键按钮（`#bt-load-champ`） | `BacktestConfigForm.tsx` + `BacktestView.tsx` (`handleLoadChampion`) | [x] | 重置为 `single` + `pa_v2.1` + 冠军标的 + 默认多周期 + 冠军风控 + V2 冠军快照 + `cache` + 全部缓存 + `save_db=true` 并弹成功 Toast |
| 运行模式分段器（`#bt-mode-seg`）：`单策略回测` (`single`) / `同场 A/B 对比` (`compare`) | `BacktestConfigForm.tsx` (`Segmented`) | [x] | 默认 `single` |
| 单策略下拉框（`#bt-strategy-sel`）+ 策略摘要预览卡（`#bt-strategy-summary`） | `BacktestConfigForm.tsx` | [x] | 默认取 `meta.default_strategy`；切换策略联动更新 `exec_tf`/`ctx_tf` |
| A/B 对比策略多选芯片（`#bt-compare-strategy-group` / `.bt-cmp-strat`） | `BacktestConfigForm.tsx` | [x] | 默认取 `["pa_v2", "pa_v2.1"]`（与 `meta.strategies` 取交集） |
| 交易对多选（`交易对多选（含加密 + 贵金属）`）+ `全选 N 标的` 按钮（`#bt-sym-all`） | `BacktestConfigForm.tsx` | [x] | 默认全选 `meta.symbols`；动态显示标的数 |
| 周期对配置（`needsCtxTf=true`）：执行周期下拉（`#bt-exec-tf`）+ 背景周期下拉（`#bt-ctx-tf`）+ 快捷预设 `15m+1h` / `15m+4h` / `5m+1h` | `BacktestConfigForm.tsx` | [x] | `ctx_tf` 列表来自 `meta.ctx_timeframes`（默认 `1h`） |
| 单周期多轨配置（`needsCtxTf=false`，如 `pa_v2.1`）：多周期复选芯片（`#bt-multi-tf-chips`）+ YAML 冠军多周期提示（`#bt-tf-hint`）+ 快捷预设 `🏆 配置默认(多周期)` / `4h+1d` / `5m+15m` / `15m+1h` / `4h` / `1h` / `15m` | `BacktestConfigForm.tsx` | [x] | 读取 `strategy_exec_tfs_multi` / `strategy_exec_tfs` |
| 账户风控等级（`#bt-risk-seg`）：`🏆 冠军风控` / `🛡️ 保守` / `⚖️ 中等` / `🔥 激进` + 右侧徽标（`#bt-risk-badge`）+ 6 项风控参数预览卡（`#bt-risk-preview`） | `BacktestConfigForm.tsx` | [x] | 仓位模型（凯利/固定）、最大杠杆、组合/同向、单品种/周期、回撤降仓/对冲、日熔断/费损 |
| 初始资金输入框（`#bt-initial-equity`，默认 `10000`，`100..10000000`，`step=100`） | `BacktestConfigForm.tsx` | [x] | 实时输入 + 提交前范围校验 |
| PA_V2.1 底层参数等级（`#bt-pa-profile-group` / `#bt-pa-seg`，仅含 `pa_v2.1` 时显示）：`🏆 V2冠军快照` / `🛡️ 保守` / `⚖️ 中等` / `🔥 激进` + 右侧徽标（`#bt-pa-badge`）+ 6 项参数预览卡（`#bt-pa-preview`） | `BacktestConfigForm.tsx` | [x] | 冠军快照显示启用 Setup、入场模式、大势慢均线、止盈/棘轮、最小SL/缓冲、冷却/TTL 及已入库/归档版本信息；三档预设显示启用 Setup、实体/CLV、SL缓冲/EV、目标 Scalp/Sw、分批/保本、时间停/TTL |
| 行情数据策略（`#bt-data-mode`）：`cache`（本地缓存）/ `update`（`--update`）/ `refresh`（`--refresh`） | `BacktestConfigForm.tsx` | [x] | 切至 `refresh` 且天数为 null 时自动设为 `90` |
| 回测时间范围（`#bt-days-input` + 动态标签 `#bt-days-label` + 快捷按钮 `全部缓存` / `7天` / `30天` / `60天` / `90天` / `180天` / `365天`） | `BacktestConfigForm.tsx` | [x] | `refresh` 模式下禁用 `全部缓存` |
| 落盘开关（`#bt-save-db`）：`写入 backtest.db 供图表复盘` | `BacktestConfigForm.tsx` | [x] | 默认勾选；取消时 CLI 追加 `--no-save-db` |
| 等效 CLI 命令预览（`#bt-cli-preview`）+ `复制` 按钮（`#bt-copy-cli`） | `BacktestConfigForm.tsx` + `cli.ts` (`computeBacktestCli`) | [x] | 与后端 `build_backtest_cli()` 完全对齐 |
| 主提交按钮（`#bt-submit-btn`）：`▶ 开始运行回测` / 运行中 `⏳ 回测任务运行中...` | `BacktestConfigForm.tsx` + `BacktestView.tsx` | [x] | 校验交易对非空、对比至少 2 策略、初始资金与天数范围；手机端吸底于表单卡片底部 |

## 3. 右侧报告渲染区（`BacktestReportPanel.tsx`）

| 旧版功能 / 元素 | 新版位置 | 状态 | 说明 |
|---|---|---|---|
| 空状态引导卡片 | `BacktestReportPanel.tsx` | [x] | 保持原文案引导 |
| 顶部本次运行生效的账户风控 + PA_V2.1 底层参数摘要卡片 | `BacktestReportPanel.tsx` | [x] | 含 `risk-tier-pill`、凯利/固定标签、杠杆/组合/同向/并发/对冲/日熔断、PA_V2.1 底层参数摘要 |
| A/B 对比模式汇总表（`🏆 同场 A/B 对比汇总 · {symbol} ({bar_count} 根 5m K 线)`） | `BacktestReportPanel.tsx` (`CompareSummaryCard` + `DataTable`) | [x] | 10 列可排序；加粗高亮最优 OOS Exp(R) 与 OOS 收益%；手机端自动卡片化 |
| IS (70%) / OOS (30%) 双栏报告卡片（`.is-oos-grid`） | `BacktestReportPanel.tsx` (`ReportCard`) | [x] | 6 项核心指标（期末权益、收益率、闭环交易/胜率、期望收益/盈亏比、利润因子 PF/回撤、MFE 捕获率）；手机端 2 列网格 |
| `📈 打开图表深度复盘` 跳转按钮 / `未落盘` 提示 | `BacktestReportPanel.tsx` (`ReportCard`) | [x] | `save_db && run_id` 时可一键跳至 `/pa/chart` |
| 风控拒单原因分布条（`.dist-bar` + `.dist-legend`） | `BacktestReportPanel.tsx` (`ReportCard`) | [x] | 按原因着色并展示次数与悬停占比 |
| 分场景 (`by_scenario`) 绩效明细表 / 无交易提示（信号/通过/拒绝统计） | `BacktestReportPanel.tsx` (`DataTable`) | [x] | 桌面可排序表格，手机端自动切换为卡片 |
| 平仓原因 (`by_close_reason`) 归因表 | `BacktestReportPanel.tsx` (`DataTable`) | [x] | 桌面可排序表格，手机端自动切换为卡片 |

## 4. 迁移中修复的旧版缺陷

1. **旧版硬编码冠军名称与标的数**：旧版 `全选 4 标的`、冠军加载 Toast 及预览兜底文案硬编码了 `4` 与 `20261225_2305`；新版全部动态读取 `/api/workbench/meta` 的 `symbols.length` 与 `pa_champion.label`，杜绝与 YAML 漂移。
2. **旧版 `--refresh` 天数输入框无法清空重输**：旧版在 `input` 事件中若输入为空立即强制回填 `90`，导致用户退格清空重输受阻；新版改为本地输入态，允许清空编辑并在失焦或提交时兜底 `90`。
3. **旧版初始资金缺少提交前校验与实时同步**：旧版仅监听 `change` 且无效值静默保留旧值；新版支持实时输入并在提交前按后端 `BacktestJobRequest` 范围（`1..10,000,000`）校验并给出 Toast 提示。
4. **旧版从多周期切换回需 `ctx_tf` 模式时下拉框失步**：旧版 `exec_tf` 含逗号（如 `"4h,1d"`）切到 A/B 对比含多周期策略时，`<select>` 显示为空但 `state.exec_tf` 仍保留逗号串；新版切换时自动归一为首个周期，保证 UI 与提交参数一致。
5. **旧版 `null` 指标格式化潜在异常**：旧版 `payoff_ratio !== undefined` / `profit_factor !== undefined` 在值为 `null` 时调用 `.toFixed(2)` 会抛错；新版改用 `!= null && Number.isFinite(...)` 防御。
6. **旧版 `ctx_tf` 下拉选项硬编码**：新版优先读取 `meta.ctx_timeframes`。
