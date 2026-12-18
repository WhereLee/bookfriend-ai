import { expect, test } from "@playwright/test";

import {
  currentSessionId,
  sendMessage,
  startNewChat,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

test.describe("工具审批", () => {
  test("允许一次：审批区展示参数与风险，执行后可查看工具结果", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请保存一条笔记");

    const dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await expect(dock.getByRole("heading", { name: "需要审批" })).toBeVisible();
    await expect(dock).toContainText("save_note");
    await expect(dock).toContainText("非只读");
    await expect(dock).toContainText("幂等");
    await expect(dock).toContainText("E2E 笔记");
    await expect(dock.locator(".approval-args")).toContainText('"text": "E2E 笔记"');
    await expect(page.locator(".topbar [role=status]")).toContainText("等待审批");
    await expect(page.getByTestId("streaming-message")).toHaveCount(0);
    const toolCard = page.locator(".tool-card").last();
    await expect(toolCard).toContainText("等待审批");
    await expect(toolCard).toContainText("等待审批后执行。");

    await dock.getByRole("button", { name: "允许一次" }).click();
    await expect(dock).toHaveCount(0);
    await expect(page.locator("article.message.assistant").last()).toContainText("已保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);
    await expect(page.locator('.session-item[aria-current="page"]')).not.toContainText("生成中");
    const finishedCard = page.locator(".tool-card").last();
    await expect(finishedCard).toContainText("完成");
    await finishedCard.getByRole("button", { name: /保存笔记/ }).click();
    await expect(finishedCard).toContainText("saved: E2E 笔记");
    await expect(finishedCard).toContainText("调用");
    await expect(finishedCard).toContainText("结果");
    await expect(finishedCard).toContainText("元数据");
    const sessionId = await currentSessionId(page);
    expect(page.url()).toContain(`#${sessionId}`);
    expect(errors).toEqual([]);
  });

  test("拒绝：不执行工具，模型收到错误结果并继续回复", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请保存一条笔记");
    const dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await dock.getByRole("button", { name: "拒绝" }).click();
    await expect(dock).toHaveCount(0);
    await expect(page.locator("article.message.assistant").last()).toContainText("已拒绝保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);

    const card = page.locator(".tool-card").last();
    await expect(card).toContainText("失败");
    await expect(card).toContainText("APPROVAL_REJECTED");
    await expect(card).toContainText("approval was rejected");
    await expect(card).not.toContainText("saved: E2E 笔记");
    await expect(page.getByText("已保存。", { exact: true })).toHaveCount(0);
    expect(errors).toEqual([]);
  });
});
