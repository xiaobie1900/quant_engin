# 工作台多端适配方案(定稿 · 待执行)

> 状态:**已实施完成**（前端源码 `dashboard_web/`，功能对齐总清单见 [dashboard_parity_checklist.md](dashboard_parity_checklist.md)）。
> 已确认决策:① 技术栈采用 Vite + React + TypeScript + Tailwind + PWA;② 手机经**内网(局域网/私网)**访问;③ 构建产物**不提交仓库**(见 §6,体积评估后的结论)。

## 1. 背景与现状

| 项 | 现状 |
|---|---|
| 后端 | FastAPI:`src/quant_engine/dashboard/app.py`、`tasks.py`、`event_tasks.py`、`schemas.py`(约 3.9k 行),约 37 个路由,2 条 SSE(任务日志、实盘日志) |
| 前端 | `static/` 下原生 HTML + ES Module,共 11 个 JS(约 250KB)、`tokens.css`、`workbench.css`;无构建、无类型;`innerHTML` 拼接 86 处 |
| 图表 | Lightweight Charts(本地 vendored,约 160KB) |
| 响应式 | 仅 4 个 `@media`,手机体验差 |
| 测试 | 工作台无任何自动化测试 |

## 2. 目标

1. 桌面(≥1024px)与手机(<640px)、平板(640–1023px)同一套代码,均可完整使用。
2. **功能 100% 对齐旧版,不遗漏**;迁移中发现的旧问题直接在新站修复。
3. 保持"一条命令启动"(`scripts/run_dashboard.py`),后端接口基本不动。

## 3. 技术栈

- 构建:Vite + React 18 + TypeScript(strict)
- 样式/组件:Tailwind CSS + shadcn/ui(Radix);`tokens.css` 的深/浅色令牌映射为 Tailwind theme
- 数据:TanStack Query(轮询/缓存);SSE 封装 `useEventSource`
- 路由:React Router(每个视图独立 URL)
- 状态:Zustand(产品线 PA/EC、主题、任务抽屉)
- 图表:Lightweight Charts 封装为 `<KlineChart>`(触摸缩放、长按十字线)
- 类型:FastAPI OpenAPI → `openapi-typescript` 生成,脚本化,CI 校验无漂移
- PWA:`vite-plugin-pwa`(manifest + 应用壳缓存;**API 与 SSE 不缓存**)
- 测试:Vitest + Testing Library;Playwright 双视口(1440×900、390×844)E2E + 截图

目录:前端源码 `dashboard_web/`(仓库根);构建输出 `dashboard_web/dist/`(git 忽略),FastAPI 优先托管 dist,缺失时回退旧 `static/` 并提示构建命令。旧前端验收通过前保留(`/legacy` 路径可访问)。

## 4. 多端交互设计

| 区域 | 桌面 | 平板 | 手机 |
|---|---|---|---|
| 导航 | 左侧可折叠侧栏 | 图标窄侧栏 | 底部 Tab(常用 4–5 项)+「更多」抽屉 |
| 顶栏状态胶囊(任务/PA 实盘/EC 实盘/网络) | 全展开 | 图标+状态点 | 合并为一个入口,点开底部面板 |
| 表格 | 完整表格 | 隐藏次要列 | 卡片列表(关键指标+展开详情) |
| 表单/参数 | 多列 | 双列 | 单列、分组折叠、触控目标≥44px、底部固定"运行"按钮 |
| 图表 | 并排 | 堆叠 | 全宽,工具栏收为浮层 |
| 日志/任务抽屉 | 侧抽屉 | 侧抽屉 | 全屏 Sheet |
| 弹窗 | Modal | Modal | 底部 Sheet |

细节:`100dvh`、`env(safe-area-inset-*)`、输入框字号≥16px(防 iOS 自动缩放)、深/浅/跟随系统主题保持。

## 5. 内网访问与安全(决策 ②)

- 新增配置:`dashboard.host`(默认 `127.0.0.1`;手机访问时设为 `0.0.0.0` 或内网 IP)、`dashboard.access_token`(环境变量 `QE_DASHBOARD_TOKEN`)。`run_dashboard.py` 增加 `--host`/`--token` 参数;启动时打印局域网访问地址(可选二维码)。
- **绑定非回环地址时必须设置 token,否则拒绝启动。**
- FastAPI 中间件校验 `Authorization: Bearer` 或 Cookie;前端提供"输入令牌"页面,令牌存 localStorage;SSE 通过 Cookie/查询参数携带(EventSource 不能自定义 Header)。
- 启动/停止实盘、下单类危险操作在手机端增加二次确认。
- 仅限内网,**严禁直接暴露公网**;不启用 CORS 通配。
- 注意:内网 HTTP 下 PWA 的 Service Worker 要求 HTTPS 或 localhost,手机上"安装为应用"可能不可用;**不影响网页访问**。如需安装能力,可选用 Tailscale HTTPS 证书(`tailscale serve`)。执行会话需在 Phase 5 验证并在 runbook 说明。
- 同步 `.env.example`、`config/settings.example.yaml`、`docs/mvp/runbook.md`。

## 6. 构建产物体积评估(决策 ③)

预估(React + Router + Query + Zustand + Tailwind + Lightweight Charts,代码分割后):

| 项 | 原始 | gzip |
|---|---|---|
| JS(按视图分包) | 约 0.6–0.9 MB | 约 200–280 KB |
| CSS | 约 40–80 KB | 约 10 KB |
| 图标/manifest | 约 50–150 KB | — |
| **dist 合计** | **约 1 MB 左右** | |

- 单次不大,但**文件名带哈希,每次构建几乎全部变化**,提交进 git 后每次改前端都新增约 0.3–1 MB 历史(压缩后),长期累积并造成大量二进制/压缩 diff 噪声。
- **结论:不提交产物。** `dashboard_web/dist/` 加入 `.gitignore`;提供 `scripts/build_dashboard.py`(调用 `npm ci && npm run build`)与 runbook 说明;`run_dashboard.py` 检测到 dist 缺失时给出清晰提示并回退旧前端。仅开发/构建机需要 Node ≥20。

## 7. 功能完整性保障

1. **Phase 0 产出 `docs/dashboard_parity_checklist.md`**,逐项列出:
   - 全部视图:PA(图表复盘、回测、演进、运维/实盘)、EC(复盘、回测、演进、运维);顶栏(任务抽屉、PA/EC 实盘胶囊、网络体检弹窗、复制 CLI、主题切换)、侧栏折叠、产品线切换;
   - 约 37 个路由 + 2 条 SSE 各自对应的界面入口(grep `apiGet/apiPost/fetch/EventSource` 与 `app.py` 路由表交叉核对;未被前端使用的路由也标注);
   - 每个视图的表单字段、默认值、冠军一键预设、校验边界、CLI 命令预览、提示文案。
2. 每迁完一个视图,清单中打勾并附桌面+手机截图。
3. Playwright 冒烟:每个视图无控制台报错、关键请求 2xx、手机视口无横向滚动。
4. 默认值/冠军预设**从后端接口读取,前端不硬编码**(符合 `development-standards.md` §4,杜绝与 YAML 漂移);如缺接口则新增只读接口并补 pytest。
5. 迁移中发现的旧版问题:前端问题直接在新组件修复;后端问题小改直接修并补 pytest;均在清单备注"旧缺陷 → 新修复",单独中文 commit。

## 8. 分阶段计划

| 阶段 | 内容 | 验收 |
|---|---|---|
| 0 | 盘点清单;确认当前绑定地址/鉴权现状;OpenAPI 类型生成;Vite 脚手架、令牌、Playwright 双视口 | 清单文档完成,脚手架可构建 |
| 1 | App Shell:顶栏、侧栏/底部 Tab、主题、任务抽屉、网络体检弹窗、复制 CLI、PA/EC 切换;后端 host/token 鉴权 | 双视口导航可用,无 token 拒绝访问 |
| 2 | 公共组件:`DataTable`(自动转卡片)、`ParamForm`、`Sheet/Modal`、`KlineChart`、`LogStream`、`StatusPill` | 组件测试通过 |
| 3 | 迁移 PA:图表复盘 → 回测 → 演进 → 运维 | 清单对应项全部打勾 |
| 4 | 迁移 EC:复盘 → 回测 → 演进 → 运维 | 同上 |
| 5 | PWA、性能(分包、图表懒加载)、真机(iOS Safari / Android Chrome)内网实测 | 移动端 Lighthouse ≥90;真机可用 |
| 6 | 切换:FastAPI 默认托管新前端,旧前端归档;文档/规则同步 | 全量 `pytest` + Playwright 通过 |

每阶段完成后 `git commit`(中文 Conventional Commits),并运行全量 `pytest`。

## 9. 文档同步清单

- `.agents/rules/architecture-principles.md`:工作台技术栈、目录、鉴权说明
- `docs/mvp/runbook.md`:前端开发/构建命令、`--host`/`--token`、手机访问步骤
- `.env.example`、`config/settings.example.yaml`:新增配置项
- `docs/glossary_and_strategy_params.md`:仅当策略参数变动时
- 文档与代码中一律使用相对路径

## 10. 风险与对策

| 风险 | 对策 |
|---|---|
| 重写遗漏功能 | 功能清单 + 双视口 E2E + 新旧并存 |
| 内网暴露导致越权操作实盘 | 非回环必须 token;危险操作二次确认;禁止公网 |
| HTTP 下 PWA 不可安装 | 网页访问不受影响;可选 Tailscale HTTPS |
| 引入 Node 工具链 | 仅构建期需要;运行期不依赖 |
| 前后端字段漂移 | OpenAPI 自动生成类型 |
