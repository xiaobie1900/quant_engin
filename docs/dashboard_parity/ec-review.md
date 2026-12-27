# EC 事件复盘 (`EventReviewView`) 迁移对齐清单

> 对应旧版：`src/quant_engine/dashboard/static/js/view_event_review.js`
> 新版实现：`dashboard_web/src/views/EventReviewView.tsx` 及 `dashboard_web/src/views/ecreview/*`

## 1. 功能与控件对齐表

| 类别 | 旧版功能 / 控件 / 默认值 / 文案 / API | React 实现位置 | 状态 |
|---|---|---|---|
| **工具栏 · 环境筛选** | `#ec-rev-env-seg` 分段器：`回测 (按会话)` (`BACKTEST`, 默认)、`Shadow 模拟盘 (连续)` (`DEMO`)、`Gate 实盘 (连续)` (`MAINNET`)；切换环境时清空币种筛选并重新加载 | `EventReviewView.tsx` (`ENV_OPTIONS` + `Segmented`) | [x] |
| **工具栏 · 回测会话选择器** | `#ec-rev-run-select`（仅 `BACKTEST` 显示）：选项 `[horizon_mode] name · N笔 · WR X%`；空态 `暂无事件回测记录（请先在双周期回测页运行）`；自动回退选中首条记录 | `EventReviewView.tsx` (`#ec-rev-run-select`) | [x] |
| **工具栏 · 连续实录徽标** | `#ec-rev-cont-badge`（仅 `DEMO`/`MAINNET` 显示）：`Shadow 模拟盘 · 连续实录 (不按会话隔离)` / `Gate 实盘 · 连续实录 (不按会话隔离)` | `EventReviewView.tsx` (`#ec-rev-cont-badge`) | [x] |
| **工具栏 · 币种筛选** | `#ec-rev-symbol`：默认 `全部币种 (N)`，选项由 `detail.available_symbols` 动态填充 | `EventReviewView.tsx` (`#ec-rev-symbol`) | [x] |
| **工具栏 · 周期筛选** | `#ec-rev-horizon-seg` 分段器：`全周期` (`""`, 默认)、`5m`、`15m` | `EventReviewView.tsx` (`HORIZON_OPTIONS` + `Segmented`) | [x] |
| **工具栏 · 刷新按钮** | `#ec-rev-refresh` (`↻ 刷新`) | `EventReviewView.tsx` (`#ec-rev-refresh`) | [x] |
| **KPI 条 (6 卡片)** | ① 净盈亏 / 期末权益 (`#ec-kpi-pnl` `±X.XX U`, `#ec-kpi-eq` `期末 X.XX U`)；② 30日等效收益 (`#ec-kpi-ret30` `±X.X%`, `#ec-kpi-ret-sub` `区间 X.X%`)；③ 事件胜率 (`#ec-kpi-wr` `X.XX%`, `#ec-kpi-wl` `W 胜 / L 负 (N 笔)`)；④ 裸等额 EV (`#ec-kpi-ev` `±X.XX%`, `#ec-kpi-fee` `手续费 X.XX U`)；⑤ 最大回撤 MaxDD (`#ec-kpi-dd` `X.XX%`, `#ec-kpi-mc95` `MC95: X.XX%`)；⑥ 概率校准 Brier (`#ec-kpi-brier` `0.XXXX`, `#ec-kpi-ece` `ECE: 0.XXXX`) | `ecreview/EcKpiStrip.tsx` | [x] |
| **账户权益曲线图** | `📈 账户权益曲线 (Equity Curve)` + `北京时间 (UTC+8)`；`lightweight-charts@4` `addAreaSeries`；`ResizeObserver` 自适应；卸载调用 `chart.remove()`；`useChartPalette()` 深/浅色同步；`makeCstChartTimeOptions` 北京时间坐标轴与十字线；触摸缩放与平移；空态 `暂无资金曲线数据` | `ecreview/EcEquityChart.tsx` | [x] |
| **单窗 1m 现货 K 线检查器** | 标题默认 `🔍 单窗 1m 现货 K 线定位（点击下方交易行）`，选中后 `symbol · horizon_tag · outcome (close_reason)`；3 项指标卡（`预测胜率 / 预期EV`、`买入价 / 结算价`、`净盈亏 / ROI`）；窗口元信息行（`窗口: CST ~ CST · 投入 X U (Y张) · 手续费 Z U · Maker 0%/Taker`） | `ecreview/EcWindowInspector.tsx` | [x] |
| **单窗 1m K 线图与标记** | `lightweight-charts@4` `addCandlestickSeries`；前后扩展 15 分钟窗口 (`window_start_ts - 15m ~ window_end_ts + 15m`)；开仓方向箭头 (`UP @entry` / `DOWN @entry`) 与结算圆点 (`close_reason`)；`ResizeObserver` + `chart.remove()` + `useChartPalette()` + `makeCstChartTimeOptions`；无缓存提示 `本地 event_1m 无该时间段 1m 现货 K 线缓存`，错误提示 `加载 1m K 线失败: ...` | `ecreview/EcWindowInspector.tsx` | [x] |
| **分层拆解卡片** | `🧩 分层拆解 (5m/15m × 6币种)`：子表① `按周期拆分 (5m / 15m)`（周期、笔数、胜率、裸EV、净盈亏）；子表② `按 6 币种拆分`（币种、笔数、胜率、裸EV、净盈亏）；支持列排序 | `ecreview/EcBreakdownCard.tsx` | [x] |
| **审计表 · Tab 与搜索** | `#ec-rev-tab-seg` 分段器：`已结算事件 (N)` (`trades`, 默认)、`信号审计 (N)` (`signals`)；搜索框 `#ec-rev-search` (`过滤币种/周期/方向/原因...`) | `ecreview/EcAuditCard.tsx` | [x] |
| **已结算事件表 (13 列)** | 窗口开始 (北京时间 + UTC tooltip)、币种、周期、方向、预测胜率、买入价、结算价、投入 (U)、手续费、净盈亏、ROI、结算原因、权益；默认最新倒序；点击行高亮并加载单窗 1m K 线；空态 `当前条件下暂无事件合约交易记录`；手机端 via `DataTable` 自动转卡片 | `ecreview/EcAuditCard.tsx` | [x] |
| **信号审计表 (9 列)** | 时间 (北京时间 + UTC tooltip)、币种、周期、方向、模型胜率、盘口隐含、净EV、决策、原因 / 摘要；空态 `暂无信号审计记录（Shadow/Live 实时运行时自动记录每次窗口评估）`；手机端 via `DataTable` 自动转卡片 | `ecreview/EcAuditCard.tsx` | [x] |
| **跨视图跳转与激活生命周期** | `useOnActivated` 同步顶栏 CLI 并刷新；消费 `useUiStore.reviewJump` (`{ runId, envMode }`) 后立即清空并切换至对应环境/会话 | `EventReviewView.tsx` | [x] |
| **移动端适配 (≤768px)** | 工具栏自动换行；图表高度约 `46vh` 全宽可触摸缩放；检查器与拆解/审计卡片纵向堆叠；交易与信号表自动转为 `DataTable` 卡片，无横向溢出 | `ecreview/ecreview.css` + `EcAuditCard.tsx` | [x] |
| **后端 API 调用** | `GET /api/event/runs`、`GET /api/event/runs/{run_id}/detail` (`symbol`, `horizon`)、`GET /api/event/env/{env_mode}/detail` (`symbol`, `horizon`)、`GET /api/event/bars` (`symbol`, `start_ts`, `end_ts`) | `EventReviewView.tsx` + `EcWindowInspector.tsx` | [x] |

## 2. 旧版缺陷 → 新版修复记录

1. **两张图表缺少 `ResizeObserver` 与卸载释放**：旧版 `equityChart` 与 `windowChart` 初始化后固定为首次 `clientWidth`，折叠侧栏或缩放窗口会出现裁剪/留白，且从未在卸载时释放。新版为两张图均接入 `ResizeObserver` 并在 `useEffect` cleanup 调用 `chart.remove()`。
2. **切换主题后图表配色不更新**：旧版仅在创建图表时读取一次 `data-theme`，切主题后图表仍保留旧配色。新版通过 `useChartPalette()` 实时同步深/浅主题（含 K 线与标记配色）。
3. **切换环境 / 会话 / 币种 / 周期后检查器残留旧交易**：旧版切换筛选条件后未重置 `#ec-rev-inspector-title`、`#ec-rev-inspector-detail` 与 `#ec-rev-window-chart`，导致仍显示上一个会话的交易和 K 线。新版在重新加载详情时同步清空选中交易状态。
4. **异步请求竞态覆写**：旧版快速切换环境/会话或连续点击多行交易时，较慢的旧请求会覆写最新状态。新版引入递增序号守卫（`reqSeqRef`），自动丢弃过期响应。
5. **跨视图跳转未重置币种筛选**：旧版 `openEventRunInReview` 跳转时保留旧的 `currentSymbol`，跨环境跳转可能出现空表。新版消费 `reviewJump` 时同步清空 `symbol` 筛选。
6. **点击行选中高亮类名不匹配**：旧版使用 `.selected` 类，与 `workbench.css` / `DataTable` 的 `.selected-row` 不一致。新版复用 `DataTable` 的 `selectedKey` 统一高亮。
7. **空值/非数值字段防御与移动端排版**：对后端返回的数值字段统一经 `toNum` 兜底防止 `.toFixed()` 抛错；替换旧版写死的内联双栏网格为响应式 CSS 类，手机端（≤768px）完全无横向溢出。
