import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  currentSessionId,
  sendMessage,
  startNewChat,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

test.describe("会话管理、搜索与深链", () => {
  test("搜索、复制 ID、删除确认与哈希深链", async ({ page }) => {
    const errors = watchPageErrors(page);
    const suffix = Date.now().toString(36);
    const title = `会话管理-${suffix}`;
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, title);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    const sessionId = await currentSessionId(page);

    // Ctrl+K focuses search and filters by title / ID; Escape clears.
    const search = page.getByPlaceholder("搜索会话标题或 ID…");
    await page.keyboard.press("Control+K");
    await expect(search).toBeFocused();
    await search.fill(suffix);
    const rows = page.locator("nav[aria-label='会话列表'] .session-item");
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText(title);
    await search.fill(sessionId.slice(0, 8));
    await expect(rows).toHaveCount(1);
    await search.fill("不存在的会话-zzz");
    await expect(page.getByText("没有匹配的会话")).toBeVisible();
    await page.getByRole("button", { name: "清除搜索" }).last().click();
    await expect(rows.first()).toBeVisible();
    await search.fill("不存在的会话-zzz");
    await search.press("Escape");
    await expect(search).toHaveValue("");

    // Copy session ID via the row action menu.
    await search.fill(suffix);
    const row = page.locator("nav[aria-label='会话列表'] .session-row").filter({ hasText: title });
    await row.hover();
    await row.getByRole("button", { name: `会话操作：${title}` }).click();
    await page.getByRole("menuitem", { name: /复制会话 ID/ }).click();
    await expect(page.locator(".toast").filter({ hasText: "已复制会话 ID" })).toBeVisible();
    const clipboard = await page.evaluate(() => navigator.clipboard.readText());
    expect(clipboard).toBe(sessionId);

    // Cancel delete first, then confirm; the session disappears.
    await row.getByRole("button", { name: `会话操作：${title}` }).click();
    await page.getByRole("menuitem", { name: /删除会话/ }).click();
    let dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText("删除这个会话？");
    await dialog.getByRole("button", { name: "取消" }).click();
    await expect(dialog).toBeHidden();
    await expect(row).toContainText(title);

    await row.getByRole("button", { name: `会话操作：${title}` }).click();
    await page.getByRole("menuitem", { name: /删除会话/ }).click();
    dialog = page.getByRole("alertdialog");
    await dialog.getByRole("button", { name: "删除会话" }).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator(".session-row").filter({ hasText: title })).toHaveCount(0);
    await expect(page.locator(".toast").filter({ hasText: "会话已删除" })).toBeVisible();

    // Deep link to the removed session reports it and falls back safely.
    await page.goto(`/#${sessionId}`);
    await expect(page.locator(".toast").filter({ hasText: "未找到该会话" })).toBeVisible({
      timeout: 10_000,
    });
    await expect(page.locator(COMPOSER)).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("非法哈希不会泄露错误，新对话清空哈希，复制 ID 可从顶栏菜单触发", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, `顶栏菜单-${Date.now().toString(36)}`);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    const sessionId = await currentSessionId(page);

    await page.getByRole("button", { name: "更多操作" }).click();
    await page.getByRole("menuitem", { name: /复制会话 ID/ }).click();
    await expect(page.locator(".toast").filter({ hasText: "已复制会话 ID" })).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(sessionId);

    await page.getByRole("button", { name: "更多操作" }).click();
    await page.getByRole("menuitem", { name: /新建对话/ }).click();
    await expect(page.getByRole("heading", { name: /把复杂任务/ })).toBeVisible();
    expect(new URL(page.url()).hash).toBe("");
    await expect(page.locator(COMPOSER)).toBeFocused();
    expect(errors).toEqual([]);
  });

  test("超长会话标题不会撑破侧栏或遮挡主区域交互", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    const longPrompt =
      "请帮我梳理一份非常长的本地材料，这一步只用于验证超长会话标题不会撑破侧栏或遮挡主区域：" +
      "背景、目标、约束、风险、里程碑、验收标准与后续行动建议都要覆盖。";
    await sendMessage(page, longPrompt);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    await waitForIdle(page);
    const aside = page.locator("aside.sidebar-canvas");
    const asideBox = await aside.boundingBox();
    const newChat = page.getByRole("button", { name: "新对话" }).first();
    const newChatBox = await newChat.boundingBox();
    expect(asideBox).not.toBeNull();
    expect(newChatBox).not.toBeNull();
    if (asideBox && newChatBox) {
      expect(newChatBox.x + newChatBox.width).toBeLessThanOrEqual(asideBox.x + asideBox.width - 4);
    }
    // The click would be intercepted by <main> if the sidebar content overflowed.
    await newChat.click();
    await expect(page.getByRole("heading", { name: /把复杂任务/ })).toBeVisible();
    await expect(page.locator(COMPOSER)).toBeVisible();
    expect(errors).toEqual([]);
  });
});
