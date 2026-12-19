import { expect, test } from "@playwright/test";

import { sendMessage, startNewChat, waitForIdle, watchPageErrors } from "./helpers";

test.describe("中断与继续", () => {
  test("慢流停止后保留中断回复，继续对话后仍可见", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await startNewChat(page);
    await sendMessage(page, "请慢一点");
    const streaming = page.getByTestId("streaming-message");
    await expect(streaming).toBeVisible({ timeout: 15_000 });
    await expect(streaming).toContainText("正在慢慢起草");
    await page.getByRole("button", { name: "停止生成" }).click();
    await expect(streaming).toHaveCount(0);
    await waitForIdle(page);
    const interrupted = page.locator(
      'article.message.assistant[aria-label="已中断的回复（未完成）"]',
    );
    await expect(interrupted).toBeVisible({ timeout: 15_000 });
    await expect(interrupted).toContainText("已中断的回复（未完成）");
    await expect(interrupted).toContainText("正在慢慢起草");
    await sendMessage(page, "继续推进");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await waitForIdle(page);
    await expect(interrupted).toBeVisible();
    expect(errors).toEqual([]);
  });
});
