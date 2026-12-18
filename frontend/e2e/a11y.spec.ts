import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { COMPOSER, sendMessage, startNewChat } from "./helpers";

test.describe("可访问性与键盘操作", () => {
  test("欢迎页与对话页通过 axe 扫描，跳过链接和快捷键可用", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator(COMPOSER)).toBeVisible();

    const skipLink = page.getByRole("link", { name: "跳到对话内容" });
    await page.keyboard.press("Tab");
    await expect(skipLink).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator("#conversation-region")).toBeFocused();

    await startNewChat(page);

    const welcomeScan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(
      welcomeScan.violations.filter((violation) =>
        ["serious", "critical"].includes(violation.impact ?? ""),
      ),
    ).toEqual([]);

    // Suggestion fills the composer without auto-sending.
    await page.getByRole("button", { name: "把这份长文档整理成要点和待办" }).click();
    await expect(page.locator(COMPOSER)).toBeFocused();
    await expect(page.locator(COMPOSER)).toHaveValue("把这份长文档整理成要点和待办");
    await expect(page.locator("article.message.user")).toHaveCount(0);

    await sendMessage(page, "可访问性验收");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    const chatScan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(
      chatScan.violations.filter((violation) =>
        ["serious", "critical"].includes(violation.impact ?? ""),
      ),
    ).toEqual([]);
  });

  test("审批等待与运行状态面板通过 axe 扫描", async ({ page }) => {
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请保存一条笔记");
    await expect(page.locator(".approval-dock")).toBeVisible({ timeout: 15_000 });
    const approvalScan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(
      approvalScan.violations.filter((violation) =>
        ["serious", "critical"].includes(violation.impact ?? ""),
      ),
    ).toEqual([]);

    await page.getByRole("button", { name: "打开运行状态" }).click();
    await expect(page.getByRole("heading", { name: "运行状态" })).toBeVisible();
    const inspectorScan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(
      inspectorScan.violations.filter((violation) =>
        ["serious", "critical"].includes(violation.impact ?? ""),
      ),
    ).toEqual([]);
    await page.locator("aside").last().getByRole("button", { name: "关闭运行状态" }).click();
    await page.getByRole("button", { name: "允许一次" }).click();
    await expect(page.locator("article.message.assistant").last()).toContainText("已保存。", {
      timeout: 15_000,
    });
  });
});
