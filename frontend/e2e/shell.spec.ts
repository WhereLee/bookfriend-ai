import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  currentSessionId,
  expectAxeRulesClean,
  sendMessage,
  startNewChat,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

const LONG_PROMPT =
  "请帮我梳理一份非常长的本地材料，这一步只用于验证超长会话标题不会撑破侧栏或遮挡主区域：" +
  "背景、目标、约束、风险、里程碑、验收标准与后续行动建议都要覆盖。";

test.describe("壳层、深链、主题与移动端", () => {
  test("深链/非法 hash、Ctrl+K、长标题、浅色持久化、移动抽屉/审批/Inspector", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.locator("main#conversation-region")).toBeVisible();
    await expect(page.locator('nav[aria-label="会话列表"]')).toHaveCount(1);
    await page.keyboard.press("Tab");
    const skipLink = page.getByRole("link", { name: "跳到对话内容" });
    await expect(skipLink).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator("main#conversation-region")).toBeFocused();
    await startNewChat(page);
    await expectAxeRulesClean(page, ["bypass", "landmark-one-main", "page-has-heading-one"]);
    await sendMessage(page, LONG_PROMPT);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await waitForIdle(page);
    const sessionId = await currentSessionId(page);
    const search = page.getByPlaceholder("搜索会话标题或 ID…");
    await page.keyboard.press("Control+K");
    await expect(search).toBeFocused();
    await search.press("Escape");
    await page.goto(`/#${sessionId}`);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.sidebar-canvas .session-item[aria-current="page"]')).toContainText(
      "请帮我梳理",
    );
    await page.goto("/#not-a-real-session");
    await expect(page.locator(".toast").filter({ hasText: "未找到该会话" })).toBeVisible({
      timeout: 10_000,
    });
    await expect(page.locator(COMPOSER)).toBeVisible();
    await waitForIdle(page);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "切换到浅色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe(
      "rgb(250, 250, 249)",
    );
    await expect(page.locator(".code-block")).toBeVisible();
    const codeBackground = await page
      .locator(".code-block")
      .evaluate((element) => getComputedStyle(element).backgroundColor);
    expect(codeBackground).not.toBe("rgb(250, 250, 249)");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    const aside = page.locator("aside.sidebar-canvas");
    const asideBox = await aside.boundingBox();
    const newChat = page.getByRole("button", { name: "新对话" }).first();
    const newChatBox = await newChat.boundingBox();
    expect(asideBox).not.toBeNull();
    expect(newChatBox).not.toBeNull();
    if (asideBox && newChatBox) {
      expect(newChatBox.x + newChatBox.width).toBeLessThanOrEqual(asideBox.x + asideBox.width - 4);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(COMPOSER)).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    await page.getByRole("button", { name: "打开会话列表" }).click();
    let dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("Local Harness")).toBeVisible();
    await expect(dialog.locator('nav[aria-label="会话列表"]')).toHaveCount(1);
    await expect(page.locator("main#conversation-region")).toHaveCount(1);
    await expect(dialog.getByRole("button", { name: "关闭会话列表" })).toBeFocused();
    await expect(dialog.getByPlaceholder("搜索会话标题或 ID…")).not.toBeFocused();
    await dialog.getByRole("button", { name: "关闭会话列表" }).click();
    await expect(dialog).toBeHidden();
    await page.keyboard.press("Control+K");
    dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(page.getByPlaceholder("搜索会话标题或 ID…")).toBeFocused();
    await dialog.getByRole("button", { name: "关闭会话列表" }).click();
    await expect(dialog).toBeHidden();
    await sendMessage(page, "请保存一条笔记");
    await expect(page.locator(".approval-dock")).toBeVisible({ timeout: 15_000 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    const allow = page.getByRole("button", { name: "允许一次" });
    await allow.scrollIntoViewIfNeeded();
    await allow.click();
    await expect(page.locator("article.message.assistant").last()).toContainText("已保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);
    await page.getByRole("button", { name: "打开运行状态" }).click();
    dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("heading", { name: "运行状态" }).last()).toBeVisible();
    await expect(dialog.getByRole("tab", { name: /概览/ })).toBeVisible();
    await dialog.getByRole("tab", { name: /任务/ }).click();
    await expect(dialog.getByText(/后台任务未启用/)).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    await dialog.getByRole("button", { name: "关闭运行状态" }).click();
    await expect(dialog).toBeHidden();
    expect(errors).toEqual([]);
  });
});
