import { expect, test } from "@playwright/test";

import { sendMessage, startNewChat, waitForIdle, watchPageErrors } from "./helpers";

test.describe("工具审批", () => {
  test("允许一次可查看结果；拒绝显示 APPROVAL_REJECTED 并由模型续答", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请保存一条笔记");
    let dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await expect(dock.getByRole("heading", { name: "需要审批" })).toBeVisible();
    await expect(dock).toContainText("save_note");
    await expect(dock).toContainText("非只读");
    await expect(dock).toContainText("幂等");
    await expect(dock.locator(".approval-args")).toContainText('"text": "E2E 笔记"');
    await expect(page.locator(".topbar [role=status]")).toContainText("等待审批");
    await expect(page.getByTestId("streaming-message")).toHaveCount(0);
    await expect(page.locator(".tool-card").last()).toContainText("等待审批后执行。");
    await dock.getByRole("button", { name: "允许一次" }).click();
    await expect(dock).toHaveCount(0);
    await expect(page.locator("article.message.assistant").last()).toContainText("已保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);
    const finished = page.locator(".tool-card").last();
    await expect(finished).toContainText("完成");
    await finished.getByRole("button", { name: /保存笔记/ }).click();
    await expect(finished).toContainText("saved: E2E 笔记");
    await expect(finished).toContainText("调用");
    await expect(finished).toContainText("结果");
    await expect(finished).toContainText("元数据");
    await sendMessage(page, "请再保存一条笔记");
    dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await dock.getByRole("button", { name: "拒绝" }).click();
    await expect(dock).toHaveCount(0);
    await expect(page.locator("article.message.assistant").last()).toContainText("已拒绝保存。", {
      timeout: 15_000,
    });
    await waitForIdle(page);
    const rejected = page.locator(".tool-card").last();
    await expect(rejected).toContainText("失败");
    await expect(rejected).toContainText("APPROVAL_REJECTED");
    await expect(rejected).toContainText("approval was rejected");
    await expect(rejected).not.toContainText("saved: E2E 笔记");
    await expect(page.locator("article.message.assistant").last()).not.toContainText("已保存。");
    expect(errors).toEqual([]);
  });
});
