import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  currentSessionId,
  sendMessage,
  startNewChat,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

test.describe("对话、Markdown 与错误恢复", () => {
  test("首条消息创建会话，渲染 GFM/代码块并复制，刷新后恢复", async ({ page }) => {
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
    const user = page.locator("article.message.user").last();
    await expect(user).toContainText("第一行");
    await expect(user).toContainText("第二行");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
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
    await assistant.getByRole("button", { name: "复制代码" }).click();
    await expect(assistant.getByRole("button", { name: "已复制代码" })).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toContain("def greet");
    await expect(page.locator('.sidebar-canvas .session-item[aria-current="page"]')).toContainText(
      "第一行",
    );
    expect(errors).toEqual([]);
    await page.reload();
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await expect(page.locator("article.message.user")).toContainText("第一行");
    await expect(page.locator("article.message.assistant")).toContainText("本地工作台示例回复");
    await expect(page.locator('.sidebar-canvas .session-item[aria-current="page"]')).toContainText(
      "第一行",
    );
    expect(errors).toEqual([]);
  });

  test("发送脚本失败保留草稿并可重试；运行错误 toast 后可继续", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    const input = page.locator(COMPOSER);
    await input.fill("请模拟发送失败");
    await input.press("Enter");
    const sendToast = page.locator(".toast").filter({ hasText: "发送消息失败" });
    await expect(sendToast).toBeVisible({ timeout: 15_000 });
    await expect(sendToast).toContainText("fixture 模拟发送错误");
    await expect(sendToast).toContainText("E2E_SEND_FAILED");
    await expect(sendToast).toContainText("可重试");
    await expect(input).toHaveValue("请模拟发送失败");
    await expect(page.locator("article.message.user")).toHaveCount(0);
    await expect(page.locator(".topbar")).toHaveAttribute("data-thread-state", "idle");
    await input.press("Enter");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await expect(page.locator("article.message.user").last()).toContainText("请模拟发送失败");
    await waitForIdle(page);
    await expect(page.locator("article.message.assistant")).toHaveCount(1);
    await sendMessage(page, "请触发运行错误");
    const runToast = page.locator(".toast").filter({ hasText: "运行出错" });
    await expect(runToast).toBeVisible({ timeout: 15_000 });
    await expect(runToast).toContainText("fixture 模拟服务错误");
    await expect(runToast).toContainText("SERVER");
    await waitForIdle(page);
    await expect(input).toBeEnabled();
    await sendMessage(page, "后续正常消息");
    await expect(page.locator("article.message.assistant")).toHaveCount(2, { timeout: 15_000 });
    await expect(page.locator("article.message.assistant").last()).toContainText(
      "本地工作台示例回复",
    );
    await waitForIdle(page);
    expect(errors.filter((entry) => !/Failed to load resource.* 500 /.test(entry))).toEqual([]);
  });
});
