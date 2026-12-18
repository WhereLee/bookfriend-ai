import { expect, test } from "@playwright/test";

import { COMPOSER, sendMessage, startNewChat, waitForIdle, watchPageErrors } from "./helpers";

test.describe("界面基调", () => {
  test("首屏不是营销着陆页，壳层不常驻遥测与口号", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);

    // A plain empty state: one short heading and three task rows, no hero,
    // feature grid, runtime card, logo tiles or slogan.
    const welcome = page.getByTestId("welcome");
    await expect(welcome.getByRole("heading", { name: "开始对话" })).toBeVisible();
    await expect(welcome.getByRole("button")).toHaveCount(3);
    const headingSize = await welcome
      .locator("h1")
      .evaluate((element) => Number.parseFloat(getComputedStyle(element).fontSize));
    expect(headingSize).toBeLessThan(24);
    for (const banned of [
      "把复杂任务",
      "LOCAL HARNESS",
      "本地单用户工作台",
      "工具审批",
      "可恢复会话",
      "本机私有",
      "当前运行环境",
      "已就绪",
      "无账号",
      "无配额",
      "数据不离开",
    ]) {
      await expect(page.locator("body")).not.toContainText(banned);
    }
    expect(await page.locator(".brand-mark, .welcome-grid").count()).toBe(0);
    expect(
      await page.locator(".chat-canvas").evaluate((el) => getComputedStyle(el).backgroundImage),
    ).toBe("none");
    expect(
      await page
        .locator(".sidebar-canvas")
        .first()
        .evaluate((el) => getComputedStyle(el).backgroundImage),
    ).toBe("none");
    const accent = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--accent").trim().toLowerCase(),
    );
    expect(accent).not.toBe("#d6b276");

    // Idle chrome is quiet: no persistent status badge, event counter or
    // context meter; no repeated security/approval slogans in the composer.
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    await expect(page.locator(".topbar")).not.toContainText("空闲");
    await expect(page.locator(".topbar")).not.toContainText("事件");
    await expect(page.locator(".topbar")).not.toContainText("上下文");
    await expect(page.locator(".composer-dock")).not.toContainText("审批");
    await expect(page.locator(".sidebar-canvas").first()).not.toContainText("事件");
    await expect(page.locator(".sidebar-canvas").first()).not.toContainText("无账号");

    // After a normal turn the completed state stays quiet and message rows
    // carry only the model label, not a repeated brand tile or char counter.
    await sendMessage(page, "请用 Markdown 介绍一下这个工作台");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    await waitForIdle(page);
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    await expect(page.locator(".topbar")).not.toContainText("空闲");
    const assistant = page.locator("article.message.assistant").last();
    await expect(assistant.locator("header")).not.toContainText("Harness");
    await expect(assistant).not.toContainText("字符");
    expect(await page.locator("article.message .brand-mark").count()).toBe(0);
    await expect(page.locator(COMPOSER)).toBeVisible();
    expect(errors).toEqual([]);
  });
});
