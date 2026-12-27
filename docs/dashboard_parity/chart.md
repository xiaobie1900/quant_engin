# PA 图表复盘 (`ChartView`) 迁移对齐清单

> 对应旧版：`src/quant_engine/dashboard/static/js/view_chart.js` 与 `src/quant_engine/dashboard/static/index.html` (`#view-chart`)
> 新版实现：`dashboard_web/src/views/ChartView.tsx` 及 `dashboard_web/src/views/chart/*`

## 1. 功能与控件对齐表

| 类别 | 旧版功能 / 控件 / 默认值 / 文案 / API | React 实现位置 | 状态 |
|---|---|---|---|
| **工具栏 · 环境筛选** | `#chart-env-seg` 分段器：`全部` (`""`, 默认)、`回测` (`BACKTEST`)、`模拟盘` (`DEMO`)、`实盘` (`MAINNET`) | `ChartView.tsx` (`ENV_OPTIONS` + `Segmented`) | [x] |
| **工具栏 · 运行记录选择器** | `#run-select` (`[env_mode] name (N笔 · X U)` / `(M单 · K信号)`)；无记录显示 `暂无运行记录 (先在回测实验台或模拟盘运行)`；`DEMO`/`MAINNET` 时隐藏 | `ChartView.tsx` (`#run-select`) | [x] |
| **工具栏 · 运行记录排序** | `#run-sort-select`：`按运行时间` (`created_at`, 默认，同时间戳 OOS 优先)、`按行情区间` (`started_at`)；`DEMO`/`MAINNET` 时隐藏 | `ChartView.tsx` + `chart/types.ts` (`getSortedRuns`) | [x] |
| **工具栏 · 连续实录徽标** | `#env-continuous-badge`：`模拟盘 · 连续实录` / `实盘 · 连续实录`（仅 `DEMO`/`MAINNET` 显示） | `ChartView.tsx` (`#env-continuous-badge`) | [x] |
| **工具栏 · 标的筛选** | `#symbol-select`，由 `detail.available_symbols` 动态填充并选中 `detail.symbol` | `ChartView.tsx` (`#symbol-select`) | [x] |
| **工具栏 · K线周期** | `#chart-tf-seg` 分段器：`5m` (默认)、`15m`、`1H` (`1h`)、`4H` (`4h`) | `ChartView.tsx` (`TF_OPTIONS` + `Segmented`) | [x] |
| **工具栏 · 图层开关** | `#toggle-zones` (`1H 关键区`, 默认关)、`#toggle-plan-lines` (`入场/止损线`, 默认开)、`#toggle-rejects` (`被拒信号`, 默认关) | `ChartView.tsx` + `chart/PaKlineChart.tsx` | [x] |
| **工具栏 · 刷新与全屏** | `#refresh-btn` (`↻ 刷新`)、`#btn-chart-fullscreen` (`⛶ 全屏` / `✕ 退出全屏`，支持 `Escape` 退出及全屏内浮层退出按钮) | `ChartView.tsx` + `chart/PaKlineChart.tsx` | [x] |
| **KPI 条 (6 卡片)** | ① 净盈亏 / 收益率 (`±X.XX U`, `±X.XX%`, `initial_equity` 默认 `10000`)；② 闭环交易笔数 (`N`, `M 根 K 线`)；③ 胜率 (`X.X%`, `W 胜 / L 负`)；④ 实现 R 均值 (`±X.XXXR`, `env_mode` 徽标 + `风控:保守/中等/激进 Nx` + `策略:保守/中等/激进`)；⑤ MFE / MAE 均值 (`+X.XXR / X.XXR`, `N 笔委托`)；⑥ 信号审批通过率 (`X.X%`, `A/S 信号通过`) | `chart/KpiStrip.tsx` | [x] |
| **K 线主图** | `lightweight-charts@4` `addCandlestickSeries`；`ResizeObserver` 自适应；卸载调用 `chart.remove()`；`useChartPalette()` 实时深/浅色同步；`makeCstChartTimeOptions` 北京时间坐标轴与十字线；触摸缩放与平移；无 K 线遮罩 `当前运行记录暂无所选周期的 K 线快照` | `chart/PaKlineChart.tsx` | [x] |
| **K 线标记 (Markers)** | 平仓交易开/平仓箭头与圆点 (`LONG`/`SHORT` + 场景、平仓原因 + 实现 R)；无平仓交易时回退显示委托单标记；开启「被拒信号」时显示 `拒:<reject_reason>`；按对齐后时间升序排列 | `chart/PaKlineChart.tsx` + `chart/types.ts` (`alignBarTime`) | [x] |
| **K 线价格线 (PriceLines)** | ① 单周期 `tr_active==="true"` 时绘制 `TR上沿`/`TR下沿` 点线；② 开启「1H 关键区」时绘制 `1H`/`单周期` 支撑/阻力上下沿虚线；③ 开启「入场/止损线」时绘制选中行的 `Entry`/`Init SL`/`TP`、`计划入场`/`计划止损`、委托价格实线 | `chart/PaKlineChart.tsx` | [x] |
| **图表自动定位** | 点击交易/信号/委托行时调用 `timeScale().setVisibleRange` 定位到 `[start - 2h, end + 2h]`；加载新数据时 `fitContent()` | `chart/PaKlineChart.tsx` (`focusRange`) | [x] |
| **右侧决策检查器** | 默认提示文案；交易详情卡片（`position_id`、方向/场景、策略/周期、实现 R/盈亏/手续费 R、保证金收益率及占用保证金/杠杆、MFE/MAE、信号评分/市场状态、开仓决策理由+止损/止盈摘要、平仓归因）；信号详情卡片（`signal_id`、审批徽标、策略/周期、场景/状态、拒绝原因、触发理由/止损规划/止盈规划）；委托详情卡片（委托 ID、用途/类型、数量 U/币本位、触发码、订单理由）；实验详情卡片（实验 ID、策略/周期、闸门状态、4 道防过拟合闸门明细、核心参数快照） | `chart/DecisionInspector.tsx` | [x] |
| **1H KeyZones / 单周期快照** | 单周期 `brooks_cycle` 状态条 (`Always-In | 周期 | EMA20 | H/L`)；`htf_zones` 支撑/阻力胶囊（含 `[low - high]`、`强度`、`(S/R翻转)`）；无关键区提示 `当前快照无 1H 关键区` | `chart/DecisionInspector.tsx` | [x] |
| **底部审计表 · Tab 与搜索** | 4 个 Tab：`已平仓交易 (N)`、`信号审计 (N)`、`委托单 (N)`、`演进实验 (N)`；关键字搜索 `#audit-search-input` (`过滤关键字 (场景/原因/ID)...`，全字段匹配) | `chart/AuditTables.tsx` | [x] |
| **底部审计表 · 列与响应式** | 完整迁移 4 张表全量列（交易 13 列、信号 9 列、委托 10 列、实验 10 列）、列点击排序、行选中高亮与联动检查器；基于 `DataTable` 在手机端（≤768px）自动切换卡片模式 | `chart/AuditTables.tsx` | [x] |
| **桌面双向拖拽分栏** | `#split-handle-x` 调整检查器宽度 (`250px–620px`)；`#split-handle-y` 调整审计表高度 (`140px–wrapH-220px`)；手机端由 `mobile.css` 隐藏 | `ChartView.tsx` | [x] |
| **跨视图跳转与激活生命周期** | 消费 `useUiStore.chartJump` (`{ runId, symbol }`) 并清空，`demo_`/`mainnet_` 前缀自动切至连续实录环境；`useOnActivated` 同步顶栏 CLI (`.\\.venv\\Scripts\\python.exe scripts/run_dashboard.py`) 并刷新数据 | `ChartView.tsx` | [x] |
| **后端 API 调用** | `GET /api/runs` (`env_mode`)、`GET /api/runs/{run_id}/detail` (`timeframe`, `symbol`)、`GET /api/env/{env_mode}/detail` (`timeframe`, `symbol`)、`GET /api/experiments` | `ChartView.tsx` | [x] |

## 2. 旧版缺陷 → 新版修复记录

1. **图表时间轴未格式化为北京时间（CST）**：旧版 `view_chart.js` 创建图表时未应用 `makeCstChartTimeOptions`，导致 K 线坐标轴/十字线显示 UTC 而审计表显示 CST。新版统一使用 `makeCstChartTimeOptions` 对齐为北京时间。
2. **切换运行/环境/标的/周期后检查器残留旧记录**：旧版切换后未重置 `#inspector-detail`，且无运行记录时（`runs.length === 0`）未清零 KPI、Tab 计数与历史价格线。新版所有展示均由 `detail` 派生，切换或置空时自动重置。
3. **快速切换引发异步竞态覆写**：旧版 `loadRunDetail`/`refreshChartView` 无请求序号保护，慢请求可能覆盖新选择。新版引入递增请求序号 `reqSeqRef` 丢弃过期响应。
4. **图表与观察者未在卸载时释放**：旧版未断开 `ResizeObserver` 也未调用 `chart.remove()`。新版在 `useEffect` cleanup 中完整释放。
5. **切换主题后计划线未同步配色**：旧版 `extraLines` 缓存硬编码色值，切主题时未更新。新版改用语义色键（`accent`/`bear`/`bull`/`warn`）随 `useChartPalette()` 实时重绘。
6. **排序切换重复请求详情**：旧版修改「按运行时间 / 按行情区间」排序时会触发多余的 `loadRunDetail` 请求。新版通过 `useMemo` 本地重排下拉列表，零多余请求。
7. **全屏模式体验增强**：新增 `Escape` 快捷键退出全屏，并在全屏图表右上角提供退出按钮（解决手机端全屏遮挡工具栏按钮的问题）。
8. **异常静默失败**：旧版 `/api/runs` 或详情加载失败时无用户提示。新版统一通过 `showToast(..., "error")` 提示。
