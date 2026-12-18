import { expect, test } from "@playwright/test";

import { COMPOSER, sendMessage, waitForIdle, watchPageErrors } from "./helpers";

test.describe("移动端布局", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("侧栏抽屉、对话、审批与运行状态面板在窄屏可用且无横向溢出", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await expect(page.locator(COMPOSER)).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);

    await page.getByRole("button", { name: "打开会话列表" }).click();
    const sidebarDialog = page.getByRole("dialog");
    await expect(sidebarDialog).toBeVisible();
    await expect(sidebarDialog.getByText("Local Harness")).toBeVisible();
    await sidebarDialog.getByRole("button", { name: "新对话" }).click();
    await expect(sidebarDialog).toBeHidden();
    await expect(page.getByRole("heading", { name: /把复杂任务/ })).toBeVisible();

    await sendMessage(page, "请保存一条笔记");
    const allow = page.getByRole("button", { name: "允许一次" });
    await expect(allow).toBeVisible({ timeout: 15_000 });
    await expect(page.locator(".approval-dock")).toContainText("save_note");
    await allow.scrollIntoViewIfNeeded();
    await allow.click();
    await expect(page.locator("article.message.assistant").last()).toContainText("已保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);

    await page.getByRole("button", { name: "打开运行状态" }).click();
    const inspector = page.getByRole("dialog");
    await expect(inspector).toBeVisible();
    await expect(inspector.getByRole("heading", { name: "运行状态" }).last()).toBeVisible();
    await expect(inspector.getByRole("tab", { name: /概览/ })).toBeVisible();
    await inspector.getByRole("tab", { name: /子代理/ }).click();
    await expect(inspector.getByText(/并行运行/)).toBeVisible();
    await inspector.getByRole("tab", { name: /任务/ }).click();
    await expect(inspector.getByText(/后台任务未启用/)).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    await inspector.getByRole("button", { name: "关闭运行状态" }).click();
    await expect(inspector).toBeHidden();
    expect(errors).toEqual([]);
  });
});
