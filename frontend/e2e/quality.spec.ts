import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  expectNoSeriousAxe,
  sendMessage,
  startNewChat,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

test.describe("质量门禁：axe 与界面基调", () => {
  test("欢迎/对话/审批/运行状态 axe 无 serious/critical，空闲壳层保持安静", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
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
    await expectNoSeriousAxe(page);
    await page.getByRole("button", { name: "切换到浅色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expectNoSeriousAxe(page);
    await page.getByRole("button", { name: "切换到深色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    for (const quiet of ["空闲", "事件", "上下文"]) {
      await expect(page.locator(".topbar")).not.toContainText(quiet);
    }
    await expect(page.locator(".composer-dock")).not.toContainText("审批");
    await expect(page.locator(".sidebar-canvas").first()).not.toContainText("事件");
    await expect(page.locator(".sidebar-canvas").first()).not.toContainText("无账号");
    await sendMessage(page, "请用 Markdown 介绍一下这个工作台");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await waitForIdle(page);
    await expect(page.locator('.sidebar-canvas .session-item[aria-current="page"]')).toBeVisible();
    await expectNoSeriousAxe(page);
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    await expect(page.locator(".topbar")).not.toContainText("空闲");
    const assistant = page.locator("article.message.assistant").last();
    await expect(assistant.locator("header")).not.toContainText("Harness");
    await expect(assistant).not.toContainText("字符");
    expect(await page.locator("article.message .brand-mark").count()).toBe(0);
    await page.getByRole("button", { name: "切换到浅色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expectNoSeriousAxe(page);
    await expect(page.locator(COMPOSER)).toBeVisible();
    await sendMessage(page, "请保存一条笔记");
    await expect(page.locator(".approval-dock")).toBeVisible({ timeout: 15_000 });
    await expectNoSeriousAxe(page);
    await page.getByRole("button", { name: "切换到深色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expectNoSeriousAxe(page);
    await page.getByRole("button", { name: "打开运行状态" }).click();
    await expect(page.getByRole("heading", { name: "运行状态" })).toBeVisible();
    await expectNoSeriousAxe(page);
    await page.locator("aside").last().getByRole("button", { name: "关闭运行状态" }).click();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(".approval-dock")).toBeVisible();
    await expectNoSeriousAxe(page);
    await page.getByRole("button", { name: "打开会话列表" }).click();
    const drawer = page.getByRole("dialog");
    await expect(drawer).toBeVisible();
    await expectNoSeriousAxe(page);
    await drawer.getByRole("button", { name: "关闭会话列表" }).click();
    await expect(drawer).toBeHidden();
    const allow = page.getByRole("button", { name: "允许一次" });
    await allow.scrollIntoViewIfNeeded();
    await allow.click();
    await expect(page.locator("article.message.assistant").last()).toContainText("已保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);
    await expect(page.locator(COMPOSER)).toBeVisible();
    await expectNoSeriousAxe(page);
    expect(errors).toEqual([]);
  });
});
