import { test, expect } from "@playwright/test";

const ROUTES = [
  { path: "/pa/chart", name: "PA-图表复盘" },
  { path: "/pa/backtest", name: "PA-回测实验台" },
  { path: "/pa/evolution", name: "PA-自动演进" },
  { path: "/pa/ops", name: "PA-模拟盘与运维" },
  { path: "/ec/review", name: "EC-事件复盘" },
  { path: "/ec/backtest", name: "EC-双周期回测" },
  { path: "/ec/evolution", name: "EC-WFO演进" },
  { path: "/ec/ops", name: "EC-Gate运维与实盘" },
];

test.describe("Quant Engine Studio 双视口冒烟", () => {
  for (const r of ROUTES) {
    test(`${r.name} (${r.path}) 渲染无报错且无页面横向溢出`, async ({ page }, testInfo) => {
      const consoleErrors: string[] = [];
      const pageErrors: string[] = [];
      const failedApi: string[] = [];

      page.on("console", (msg) => {
        if (msg.type() === "error") consoleErrors.push(msg.text());
      });
      page.on("pageerror", (err) => pageErrors.push(err.message));
      page.on("response", (res) => {
        if (res.url().includes("/api/") && res.status() >= 500) {
          failedApi.push(`${res.status()} ${res.url()}`);
        }
      });

      await page.goto(r.path, { waitUntil: "networkidle" });
      await page.waitForTimeout(400);

      expect(pageErrors, "未捕获页面异常").toEqual([]);
      expect(failedApi, "后端 5xx 接口").toEqual([]);
      expect(consoleErrors, "控制台 error").toEqual([]);

      // 校验顶栏单行不撑爆（高度不超过 64px）
      const topbarHeight = await page.locator("header.topbar").evaluate((el) => el.getBoundingClientRect().height);
      expect(topbarHeight, `${r.path} 顶栏高度异常 (${topbarHeight}px)`).toBeLessThanOrEqual(64);

      // 手机视口检查顶层容器无横向溢出
      if (testInfo.project.name === "mobile") {
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        expect(overflow, `${r.path} 手机端存在横向溢出 (${overflow}px)`).toBeLessThanOrEqual(2);
        // 手机端底部 Tab 应可见
        await expect(page.locator(".bottom-tabs")).toBeVisible();
      } else {
        await expect(page.locator("#app-sidebar")).toBeVisible();
      }
    });
  }

  test("切换产品线、主题、任务抽屉与网络体检弹窗", async ({ page }, testInfo) => {
    await page.goto("/pa/chart", { waitUntil: "networkidle" });
    // 切换到 EC 产品线
    await page.locator("#product-line-seg button").nth(1).click();
    await expect(page).toHaveURL(/\/ec\//);

    if (testInfo.project.name === "mobile") {
      // 手机端通过底部更多打开状态面板
      await page.locator(".bottom-tabs button").last().click();
      await expect(page.locator(".modal-backdrop.open")).toBeVisible();
    } else {
      // 桌面端切换浅色主题
      await page.locator('[aria-label="主题切换"] button').nth(1).click();
      const theme = await page.evaluate(() => document.documentElement.dataset.theme);
      expect(theme).toBe("light");
    }
  });
});
