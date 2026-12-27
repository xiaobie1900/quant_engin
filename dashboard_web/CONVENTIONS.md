# dashboard_web 开发约定(供 AI / 开发者共同遵守)

React 18+/TypeScript/Vite 单页应用，替代旧版 `src/quant_engine/dashboard/static/`(旧版保留为 `/legacy`，验收后下线)。

## 目录

```
src/
  lib/        api.ts(apiGet/apiPost/qs/ApiError) format.ts(fmtTs/fmtClock/图表时间) stores.ts(toast/ui/导航/CLI)
              jobs.ts(trackJob SSE 任务) queries.ts(useLiveStatus/usePaMeta/useEcMeta/useEventSource) theme.ts(主题/图表调色板)
  components/ DataTable(桌面表格/手机卡片) Modal(桌面弹窗/手机底部Sheet) Segmented Network(PreflightBanner/openNetworkModal) viewActive(useOnActivated)
  views/      每个视图一个文件，default 导出组件(8 个)
  styles/     tokens.css + workbench.css(沿用旧版类名) + mobile.css(响应式覆盖)
```

## 视图迁移规则

1. **沿用旧版 CSS 类名**(`card`、`btn`、`kpi-card`、`lab-grid`、`form-group`、`badge` ...)，DOM 结构尽量与旧版一致，样式不丢。新增样式写到 `styles/mobile.css` 或用 Tailwind utilities。
2. **功能零遗漏**：旧 JS 里的每个按钮、字段、默认值、校验、提示文案、CLI 预览、冠军预设、跨视图跳转都要迁移。
3. **不硬编码预设/默认值**：一律从 `/api/workbench/meta`、`/api/event/meta` 读取(与旧版一致)。
4. 禁止 `dangerouslySetInnerHTML`(React 默认转义，替代旧版 `escHtml`)。
5. 视图保活：切换视图不卸载。需要「每次进入视图刷新」用 `useOnActivated(() => ...)`(对应旧版 `onXxxActivated`)。
6. 提交异步任务：`apiPost` 拿到 `JobSnapshot` 后调用 `trackJob(snap, { onDone })`；CLI 预览同步 `setActiveCli(cmd)`(顶栏「复制 CLI」)。
7. 实盘守护进程状态：`useLiveStatus("pa"|"ec")`(10s 轮询，顶栏胶囊共享)；启停后 `useRefreshLiveStatus()("pa")`。日志流用 `useEventSource(url, { log: fn })`。
8. 启停实盘前网络体检失败(HTTP 4xx，`detail.code === "PREFLIGHT_FAILED"`)：用 `<PreflightBanner error={err} />`。
9. 跨视图跳转：`useUiStore.getState().requestChartJump({runId, symbol})` + `navigate("/pa/chart")`；EC 用 `requestReviewJump({runId, envMode})` + `navigate("/ec/review")`。目标视图在 `useOnActivated` 内消费并清空。
10. **危险操作**(启动/停止实盘守护进程、终止任务)：手机端沿用现有流程但需 `window.confirm` 二次确认(桌面亦可确认)。
11. 时间显示统一北京时间 `fmtTs`；图表坐标轴/十字线用 `makeCstChartTimeOptions`。
12. 图表固定 `lightweight-charts@4`(API：`chart.addCandlestickSeries`)。图表组件必须：`ResizeObserver` 自适应；卸载时 `chart.remove()`；主题切换用 `useChartPalette()` 重设调色板；手机端触摸可缩放/平移。

## 响应式规则

- 断点：≤1024 平板，≤768 手机(见 `mobile.css`)。
- 表格优先使用 `DataTable`(桌面表格 + 手机卡片自动切换)；列声明里用 `cardTitle` / `cardBadge` / `hideOnMobile` 控制卡片呈现。极宽、列语义复杂的表可 `mobileCards={false}` 退回横向滚动。
- 表单：手机端单列(`lab-grid` 已自动单列)，输入框字号 ≥16px(已全局处理)；主操作按钮建议放在表单底部。
- 手机端避免固定高度分栏(图表区用 `.chart-pane` 固定约 52vh，其余内容自然纵向滚动)。
- 不允许出现手机视口横向溢出页面(表格容器内部横向滚动除外)。

## 命令

```
npm run dev        # Vite 开发服务(代理 /api → 127.0.0.1:8000，需另启 scripts/run_dashboard.py)
npm run typecheck  # tsc --noEmit
npm run build      # 产物 dashboard_web/dist(git 忽略，由 FastAPI 托管)
npm test           # vitest 组件/工具测试
npm run test:e2e   # playwright 双视口冒烟
```
