# PA 自动演进（EvolutionView）迁移功能对齐清单

> 对应旧版源码：`src/quant_engine/dashboard/static/js/view_evolution.js`
> 对应新版入口：`dashboard_web/src/views/EvolutionView.tsx` 及 `dashboard_web/src/views/evolution/*`
> 对应后端路由：`src/quant_engine/dashboard/app.py`、`src/quant_engine/dashboard/schemas.py`、`src/quant_engine/dashboard/tasks.py`

## 1. 表单控件、默认值与校验对齐

| 分类 | 旧版功能 / 控件 / 字段 / 文案 | 默认值来源 | React 位置 | 状态 |
|---|---|---|---|---|
| 卡片头 | `🧬 自动演进流水线配置` + 徽标 `run_evolution.py` | 静态文案 | `EvolutionView.tsx` | [x] |
| 目标交易对 | 多选 `.check-chip`（`.evo-sym-chk`） | `/api/workbench/meta` `symbols`（默认勾选首个标的） | `EvolutionView.tsx` (`buildInitialForm` / `toggleSymbol`) | [x] |
| 目标策略 | 下拉 `#evo-strategy`，选项文案优先 `pa_strategy_meta[s].label` | `/api/workbench/meta` `strategies` + `default_strategy` | `EvolutionView.tsx` (`handleStrategyChange`) | [x] |
| 策略摘要卡片 | `.risk-preview-card`（`#evo-strategy-summary`）展示 `pa_strategy_meta[s].summary` | `/api/workbench/meta` `pa_strategy_meta` | `EvolutionView.tsx` | [x] |
| 背景切片模式 | 下拉 `#evo-slice-mode`：`RECENT_ADAPTIVE`（近期自适应）、`REGIME_BALANCED`（跨行情均衡）、`CUSTOM_SLICE`（自定义切片） | `/api/workbench/meta` `slice_modes`（默认 `RECENT_ADAPTIVE`） | `EvolutionView.tsx` + `evolution/types.ts` (`SLICE_MODE_LABELS`) | [x] |
| Stage 1 消融周期池 | 标签按单/多周期切换：`Stage 1 单周期消融池 (纯单周期，无大周期)` / `Stage 1 周期对消融池 (exec_tf+ctx_tf)`；多选 `.evo-tf-chk` | 单周期读 `meta.exec_timeframes`；默认勾选项读 `meta.pa_strategy_meta[s].default_evo_tfs`；切换策略自动重置 | `EvolutionView.tsx` + `evolution/types.ts` (`isSingleTfStrategy` / `getTfPoolOptions` / `getDefaultEvoTfs`) | [x] |
| 回溯天数 | 数字输入 `#evo-days`（`min=7, max=365`） | `90`（与 `EvolutionJobRequest` 一致） | `EvolutionView.tsx` | [x] |
| Optuna 试验轮数 | 数字输入 `#evo-trials`（`min=1, max=200`） | `20` | `EvolutionView.tsx` | [x] |
| WFO 折数 | 数字输入 `#evo-folds`（`min=1, max=10`） | `3` | `EvolutionView.tsx` | [x] |
| 并行进程数 | 数字输入 `#evo-workers`（`min=1, max=16`） | `2` | `EvolutionView.tsx` | [x] |
| 闸门最小 OOS 笔数 | 数字输入 `#evo-min-trades`（`min=1, max=500`） | `25` | `EvolutionView.tsx` | [x] |
| 落盘 Top-K 数量 | 数字输入 `#evo-topk`（`min=1, max=10`） | `2` | `EvolutionView.tsx` | [x] |
| 落盘开关 | 勾选 `#evo-save-db`：`实验与 Top-K 落盘至 backtest.db` | `true`（取消勾选时 CLI 追加 `--no-save-db`） | `EvolutionView.tsx` | [x] |
| 等效 CLI 预览 | `#evo-cli-preview` + `#evo-copy-cli` 复制按钮；同步全局顶栏 `setActiveCli` | `computeEvolutionCli(form)` 实时计算 | `EvolutionView.tsx` + `evolution/types.ts` | [x] |
| 启动按钮 | `#evo-submit-btn`：`🧬 启动自动演进流水线` / 运行中禁用并显示 `⏳ 自动演进运行中...` | 表单非空 + Pydantic 边界校验 | `EvolutionView.tsx` (`validateEvolutionForm` / `handleSubmit`) | [x] |

## 2. 演进结果渲染与跨视图跳转对齐

| 分类 | 旧版功能 / 控件 / 文案 | React 位置 | 状态 |
|---|---|---|---|
| 初始空状态 | 提示文案：`配置左侧参数并点击 「启动自动演进流水线」，后台将执行 Stage 1 周期/模块消融 → Stage 2 Optuna TPE Rolling WFO → 4 道防过拟合闸门体检。` | `evolution/EvolutionResults.tsx` | [x] |
| 市场背景切片分布 | 卡片头 `📊 {symbol} 市场背景切片分布 ({slice_mode})` + 徽标 `切片 {curated} / {total} 根`；`.dist-bar` + `.dist-legend` 四态配色（`TREND_UP`/`TREND_DOWN`/`HIGH_VOL_RANGE`/`LOW_VOL_CHOP`） | `evolution/EvolutionResults.tsx` + `evolution/types.ts` (`REGIME_COLORS`) | [x] |
| Stage 1 消融排行榜 | 卡片 `🔬 Stage 1 周期与模块消融排行榜 · {symbol}`；列：排名、执行周期/周期对、消融预设、笔数、胜率、Exp(R)、MaxDD、净盈亏；空态 `无消融结果` | `evolution/EvolutionResults.tsx`（基于 `DataTable`，桌面可排序、手机自动卡片化） | [x] |
| Stage 2 候选与闸门体检 | 标题 `🧬 Stage 2 Optuna WFO 候选与闸门体检 · {symbol}`；空态 `无候选参数产出`；每张候选卡含 `候选 #{idx+1}`、周期徽标、`PASS -> SHADOW` / `GATE FAIL`、`experiment_id`、IS/OOS 指标盒与 `4 道防过拟合晋升闸门逐项体检` 逐行 `OK`/`FAIL` 明细 | `evolution/EvolutionResults.tsx` | [x] |
| 看图复盘跳转 | 存在 `persisted_run_ids[idx]` 时显示 `📈 看图复盘` 按钮，调用 `useUiStore.getState().requestChartJump({ runId, symbol })` + `navigate("/pa/chart")` | `EvolutionView.tsx` (`handleJumpToChart`) + `evolution/EvolutionResults.tsx` | [x] |

## 3. 参数版本审批台与实验记录对齐

| 分类 | 旧版功能 / 控件 / 文案 | React 位置 | 状态 |
|---|---|---|---|
| 参数版本库卡片 | `📋 策略参数版本库 (param_versions) 人工审批台` + `↻ 刷新版本`（`#evo-refresh-pv`） | `evolution/ParamVersionsCard.tsx` | [x] |
| 参数版本表格 | 列：创建时间（北京时间 `fmtTs`）、版本 ID、策略、标的、周期、状态徽标、简介 / 归档说明、参数快照、人工审批；空态与错误提示文案完全对齐 | `evolution/ParamVersionsCard.tsx`（基于 `DataTable`） | [x] |
| 审批操作 | 非 ACTIVE 显示 `批准晋升 ACTIVE`（`btn-success`），非 ARCHIVED 显示 `归档`；提交 `{ status, notes: "Studio Web UI updated to <STATUS>" }`，成功/失败 Toast 并刷新列表 | `evolution/ParamVersionsCard.tsx` (`handleStatusChange`) | [x] |
| 历史演进实验记录 | 卡片 `🧪 历史演进实验记录 (experiments)` + `↻ 刷新实验`，展示历次 WFO 实验的 IS/OOS Exp(R)、闸门状态与状态徽标 | `evolution/ExperimentsCard.tsx`（基于 `DataTable`） | [x] |
| 视图激活刷新 | 切回 `/pa/evolution` 时同步顶栏 CLI 并刷新参数版本库与实验记录 | `EvolutionView.tsx` (`useOnActivated`) | [x] |

## 4. API 调用对齐

| 接口 | 方法 | 触发时机 | React 位置 | 状态 |
|---|---|---|---|---|
| `/api/workbench/meta` | `GET` | 视图初始化（通过公共 `usePaMeta()` 缓存共享） | `EvolutionView.tsx` | [x] |
| `/api/jobs/evolution` | `POST` | 点击「启动自动演进流水线」，返回 `JobSnapshot` 后交由 `trackJob` 订阅 SSE (`/api/jobs/{id}/stream`) | `EvolutionView.tsx` (`handleSubmit`) | [x] |
| `/api/param-versions` | `GET` | 首次挂载、视图激活、点击刷新、演进完成、审批完成后 | `EvolutionView.tsx` (`useQuery`) | [x] |
| `/api/param-versions/{version_id}/status` | `POST` | 点击「批准晋升 ACTIVE」或「归档」并二次确认后 | `evolution/ParamVersionsCard.tsx` | [x] |
| `/api/experiments` | `GET` | 首次挂载、视图激活、点击刷新、演进完成后 | `EvolutionView.tsx` (`useQuery`) | [x] |

## 5. 移动端适配（≤768px）

| 适配项 | 实现方式 | 状态 |
|---|---|---|
| 单列布局 | 复用 `.lab-grid` 全局 ≤768px 单列规则 | [x] |
| 表格卡片化 | Stage 1 消融榜、参数版本库、实验记录均接入 `DataTable`（含 `cardTitle` / `cardBadge` / `hideOnMobile`） | [x] |
| 底部固定主操作 | `.evo-submit-bar` 在 ≤768px 下 `position: sticky` 吸附于底部 Tab 上方 | [x] |
| 候选卡与闸门行防溢出 | `.evo-cand-header` / `.evo-gate-row` 允许换行与 `word-break: break-word` | [x] |

## 6. 旧版缺陷 → 新版修复记录

1. **周期池选项与初始默认值硬编码**：旧版 `state.tf_pairs` 初始写死 `["5m","15m","30m","1h"]` 且单周期选项数组硬编码；新版统一从 `/api/workbench/meta` 的 `exec_timeframes`、`slice_modes` 与 `pa_strategy_meta[s].default_evo_tfs` 动态读取。
2. **数字输入未实时联动 CLI 且缺少边界校验**：旧版监听 `change`（失焦才更新 CLI）且清空输入会变成 `Number("") === 0` 直接触发后端 422；新版使用受控输入实时更新 CLI，并在提交前按 `EvolutionJobRequest` 边界校验全部 6 个数字参数。
3. **单周期策略空选提示文案不准确**：旧版对单周期策略 `pa_v2.1` 仍提示「请至少选择一个交易对和一个周期对」；新版按单/多周期区分提示「执行周期」或「周期对」。
4. **数值格式化空值崩溃风险**：旧版直接对结果字段调用 `.toFixed()`；新版通过 `fmtFixed` 安全兜底，并补充展示后端已返回的 `oos_max_dd_r`（手机端构成 2×2 对称指标格）。
5. **参数版本晋升/归档缺少二次确认**：旧版点击即提交状态变更；新版在晋升 `ACTIVE` / 归档 `ARCHIVED` 前增加 `window.confirm` 二次确认，并按行锁定按钮防重复点击。
6. **保活视图后台覆盖顶栏 CLI**：新版仅在 `useViewActive()` 为真时调用 `setActiveCli(cli)`，避免后台保活视图加载 `meta` 时覆盖当前激活视图的 CLI。
