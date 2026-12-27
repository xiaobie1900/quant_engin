# EC WFO 演进（EventEvolutionView）迁移功能对齐清单

> 对应旧版源码：`src/quant_engine/dashboard/static/js/view_event_evolution.js`
> 对应新版入口：`dashboard_web/src/views/EventEvolutionView.tsx` 及 `dashboard_web/src/views/ecevolution/*`
> 对应后端路由：`src/quant_engine/dashboard/app.py`、`src/quant_engine/dashboard/schemas.py`、`src/quant_engine/dashboard/event_tasks.py`

## 1. 表单控件、默认值与校验对齐

| 分类 | 旧版功能 / 控件 / 字段 / 文案 | 默认值来源 | React 位置 | 状态 |
|---|---|---|---|---|
| 卡片头 | `🧬 事件合约 Purged WFO 演进` + 策略徽标 `ec_v1` | `/api/event/meta` `strategy_id`（兜底 `ec_v1`）；同时展示 `champion_preset.label` 基准提示 | `EventEvolutionView.tsx` | [x] |
| 演进流水线模式 | 分段器 `#ec-evo-mode-seg`：`5m+15m 双周期联合验收` (`dual_horizon`) / `单周期 Optuna WFO` (`single_horizon`) | `dual_horizon`（对齐 `EventEvolutionJobRequest.mode`） | `EventEvolutionView.tsx`（复用 `Segmented`） | [x] |
| 单周期条件展开区 | `#ec-evo-single-opts`，仅当 `mode === "single_horizon"` 显示 | 条件渲染 | `EventEvolutionView.tsx` | [x] |
| 事件窗口 | 下拉 `#ec-evo-win`：`5m 事件合约` (`5`) / `15m 事件合约` (`15`) | `5` | `EventEvolutionView.tsx` | [x] |
| 结算轨道 | 下拉 `#ec-evo-track`：`SPOT_INDEX` / `TWAP_60S` | `SPOT_INDEX` | `EventEvolutionView.tsx` | [x] |
| Optuna 试验轮数 | 数字输入 `#ec-evo-trials`（`min=5, max=200`） | `60` | `EventEvolutionView.tsx` + `ecevolution/types.ts` (`validateEventEvolutionForm`) | [x] |
| 封存盲测天数 | 数字输入 `#ec-evo-holdout`（`min=7, max=90`） | `30` | `EventEvolutionView.tsx` + `ecevolution/types.ts` (`validateEventEvolutionForm`) | [x] |
| 落盘开关 | 勾选 `#ec-evo-save-db`：`实验与通过版本写入 event_backtest.db` | `true` | `EventEvolutionView.tsx` | [x] |
| 等效 CLI 预览 | `#ec-evo-cli-preview` + `#ec-evo-copy-cli` 复制按钮；仅激活态同步全局顶栏 `setActiveCli` | `computeEventEvolutionCli(form)` 实时计算（与后端 `build_event_evolution_cli` 一致） | `EventEvolutionView.tsx` + `ecevolution/types.ts` | [x] |
| 启动按钮 | `#ec-evo-submit`：`🧬 启动事件合约 WFO 演进` / 运行中禁用并显示 `⏳ WFO 演进运行中...` | 表单受控 + Pydantic 边界校验 | `EventEvolutionView.tsx` (`handleSubmit`) | [x] |

## 2. 演进验收结果面板对齐

| 分类 | 旧版功能 / 控件 / 字段 / 文案 | React 位置 | 状态 |
|---|---|---|---|
| 初始空状态 | 提示文案：`严格隔离前 120 天 DEV 滚动 Purged WFO 与最后 30 天封存盲测，100% 保证成交 Taker 费率压测，结果实时流式输出至底部任务终端。` | `ecevolution/EventEvolutionResultCard.tsx` | [x] |
| 结果卡片头 | `🧬 事件合约演进验收结果` + 徽标 `PASS -> SHADOW` / `CHECK REPORT` + 右侧 `experiment_id` | `ecevolution/EventEvolutionResultCard.tsx` | [x] |
| 4 项核心指标盒 | `.metric-grid`：`DEV 30日收益`、`Holdout 30日收益`、`Holdout 裸EV / 胜率`、`Holdout MaxDD / MC95` | `ecevolution/EventEvolutionResultCard.tsx` | [x] |
| 4 项封存盲测红线 | 标题 `封存盲测 4 项验收红线`，逐行展示 `PASS`/`FAIL` 徽标、名称与明细；无红线时回退展示 `raw_report_path` | `ecevolution/EventEvolutionResultCard.tsx` | [x] |

## 3. 参数版本审批台与历史实验记录对齐

| 分类 | 旧版功能 / 控件 / 文案 | React 位置 | 状态 |
|---|---|---|---|
| 参数版本审批台卡片 | `📋 事件合约参数版本审批台 (event_param_versions)` + `↻ 刷新` (`#ec-evo-refresh-pv`) | `ecevolution/EventParamVersionsCard.tsx` | [x] |
| 参数版本表格 | 列：保存时间（`saved_at_iso \|\| fmtTs(created_at)`）、版本 ID、策略、周期模式、状态、备注、审批；空态与加载失败态文案对齐 | `ecevolution/EventParamVersionsCard.tsx`（基于 `DataTable`） | [x] |
| 状态审批操作 | 非 ACTIVE 显示 `批准 ACTIVE` (`btn-success`)，非 ARCHIVED 显示 `归档`；提交 `{ status, notes: "Event Studio updated to <STATUS>" }`，成功后 Toast 并刷新列表 | `ecevolution/EventParamVersionsCard.tsx` (`handleStatusChange`) | [x] |
| 历史演进实验记录（补齐旧版遗漏） | `🧪 历史演进实验记录 (event_experiments)` + `↻ 刷新` (`#ec-evo-refresh-exp`)；展示创建时间、实验 ID、周期/轨道、DEV/Holdout 收益、裸EV/MaxDD、盲测红线、状态；点击行可在上方结果面板回看详情 | `ecevolution/EventExperimentsCard.tsx`（基于 `DataTable`） | [x] |
| 视图激活刷新 | 切回 `/ec/evolution` 时同步顶栏 CLI 并刷新参数版本与实验列表 | `EventEvolutionView.tsx` (`useOnActivated`) | [x] |

## 4. API 调用对齐

| 接口 | 方法 | 触发时机 | React 位置 | 状态 |
|---|---|---|---|---|
| `/api/event/meta` | `GET` | 视图初始化（复用共享 `useEcMeta()` 缓存） | `EventEvolutionView.tsx` | [x] |
| `/api/event/jobs/evolution` | `POST` | 点击「启动事件合约 WFO 演进」，返回 `JobSnapshot` 后交由 `trackJob` 订阅 SSE (`/api/jobs/{id}/stream`) | `EventEvolutionView.tsx` (`handleSubmit`) | [x] |
| `/api/event/param-versions` | `GET` | 首次挂载、视图激活、点击刷新、演进完成、审批完成后 | `EventEvolutionView.tsx` (`useQuery`) | [x] |
| `/api/event/param-versions/{version_id}/status` | `POST` | 点击「批准 ACTIVE」或「归档」并二次确认后 | `ecevolution/EventParamVersionsCard.tsx` | [x] |
| `/api/event/experiments` | `GET` | 首次挂载、视图激活、点击刷新、演进完成后 | `EventEvolutionView.tsx` (`useQuery`) | [x] |

## 5. 移动端适配（≤768px）

| 适配项 | 实现方式 | 状态 |
|---|---|---|
| 单列布局 | 复用 `.lab-grid` 全局 ≤768px 单列规则 | [x] |
| 表格卡片化 | 参数版本审批台与历史实验记录均接入 `DataTable`（配置 `cardTitle` / `cardBadge` / `hideOnMobile`） | [x] |
| 底部固定主操作 | `.ec-evo-submit-bar` 在 ≤768px 下 `position: sticky; bottom: 0` 吸附，避免长表单来回滚动 | [x] |
| 红线行与卡片头防溢出 | `.ec-evo-redline-row` / `.ec-evo-card-header` 允许换行 | [x] |

## 6. 旧版缺陷 → 新版修复记录

1. **负数指标拼接双符号且配色写死**：旧版 `renderEvoResult` 对 `Holdout 30日收益` 与 `Holdout 裸EV` 无条件拼接 `+` 并写死 `pos` 样式，负值会显示为 `+-5.2%` 且呈绿色；新版通过 `fmtSignedPct` 按正负号格式化并动态切换 `pos`/`neg`。
2. **数字输入失焦才更新 CLI 且缺少边界校验**：旧版监听 `change` 且未校验 `trials` (`5..200`) 与 `holdout_days` (`7..90`) 范围，容易直接触发后端 422；新版使用受控输入实时更新 CLI，并在提交前按 `EventEvolutionJobRequest` 边界校验。
3. **遗漏 `/api/event/experiments` 历史实验展示**：后端已持久化 `event_experiments` 并提供 `GET /api/event/experiments`，但旧版 `view_event_evolution.js` 未消费该接口；新版补齐 `EventExperimentsCard`，并支持点击实验行在验收结果面板回看。
4. **参数版本晋升/归档缺少二次确认**：新版在批准 `ACTIVE` / 归档 `ARCHIVED` 前增加 `window.confirm` 二次确认，并按行锁定按钮防误触重复提交。
5. **保活视图后台覆盖顶栏 CLI**：旧版在初始化时无条件写 `setActiveCli`；新版仅在 `useViewActive()` 为真或 `useOnActivated` 时同步顶栏 CLI。
6. **`CANDIDATE` 状态徽标缺少配色**：后端实验记录的 `CANDIDATE` 状态在旧版样式中无对应规则，新版在 `ecevolution.css` 补充 `.badge.CANDIDATE` 样式。
