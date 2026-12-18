import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  currentSessionId,
  sendMessage,
  startNewChat,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

test.describe("对话、Markdown 与流式", () => {
  test("草稿输入支持换行，首条消息创建会话并渲染 GFM/代码块，刷新后恢复", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);

    const input = page.locator(COMPOSER);
    await input.fill("第一行");
    await input.press("Shift+Enter");
    await input.type("第二行");
    await expect(input).toHaveValue("第一行\n第二行");
    await expect(page.locator("article.message.user")).toHaveCount(0);

    await input.press("Enter");
    const userMessage = page.locator("article.message.user").last();
    await expect(userMessage).toContainText("第一行");
    await expect(userMessage).toContainText("第二行");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    await waitForIdle(page);
    const sessionId = await currentSessionId(page);
    expect(page.url()).toContain(`#${sessionId}`);

    const assistant = page.locator("article.message.assistant").last();
    await expect(assistant.locator(".code-block")).toBeVisible();
    await expect(assistant.locator(".code-block-lang")).toHaveText("python");
    await expect(assistant.locator(".hljs-keyword").first()).toBeVisible();
    await expect(assistant.locator(".md-table-wrap table")).toBeVisible();
    await expect(assistant.locator("blockquote")).toContainText("以上内容由本地示例模型生成");
    expect(await assistant.locator("img, script").count()).toBe(0);

    const copyButton = assistant.getByRole("button", { name: "复制代码" });
    await copyButton.click();
    await expect(assistant.getByRole("button", { name: "已复制代码" })).toBeVisible();

    const activeSession = page
      .locator(".sidebar-canvas .session-item")
      .filter({ hasText: "第一行" });
    await expect(activeSession).toHaveAttribute("aria-current", "page");
    await expect(activeSession).toContainText("事件");

    expect(errors).toEqual([]);
    await page.reload();
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.locator("article.message.user")).toContainText("第一行");
    await expect(page.locator("article.message.assistant")).toContainText("本地工作台示例回复");
    await expect(
      page.locator(".sidebar-canvas .session-item").filter({ hasText: "第一行" }),
    ).toHaveAttribute("aria-current", "page");
    expect(errors).toEqual([]);
  });

  test("运行错误显示可重试 toast，随后仍可继续发送", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请触发错误");

    const toast = page.locator(".toast").filter({ hasText: "运行出错" });
    await expect(toast).toBeVisible({ timeout: 15_000 });
    await expect(toast).toContainText("fixture 模拟服务错误");
    await expect(toast).toContainText("SERVER");
    await expect(page.locator("article.message.user").last()).toContainText("请触发错误");
    await expect(page.locator(".topbar [role=status]")).toContainText("空闲");
    await expect(page.locator(COMPOSER)).toBeEnabled();

    await sendMessage(page, "后续正常消息");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    await waitForIdle(page);
    expect(errors).toEqual([]);
  });

  test("流式生成中停止会保留中断回复，之后可以继续对话", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请慢一点");

    const streaming = page.getByTestId("streaming-message");
    await expect(streaming).toBeVisible({ timeout: 15_000 });
    await expect(streaming).toContainText("正在慢慢起草");

    await page.getByRole("button", { name: "停止生成" }).click();
    const interrupted = page.locator(
      'article.message.assistant[aria-label="已中断的回复（未完成）"]',
    );
    await expect(interrupted).toBeVisible({ timeout: 15_000 });
    await expect(interrupted).toContainText("已中断的回复（未完成）");
    await expect(interrupted).toContainText("正在慢慢起草");
    await expect(streaming).toHaveCount(0);

    await sendMessage(page, "继续推进");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
      timeout: 15_000,
    });
    await waitForIdle(page);
    await expect(interrupted).toBeVisible();
    expect(errors).toEqual([]);
  });
});
