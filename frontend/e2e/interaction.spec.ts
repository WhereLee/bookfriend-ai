import { expect, test } from "@playwright/test";

import { COMPOSER, openBook, sendMessage, waitForIdle, watchPageErrors } from "./helpers";

const APPROVAL_BOOK = "Approval 审批测试书";
const INTERRUPT_BOOK = "Interrupt 中断测试书";

test.describe("书内审批与中断", () => {
  test("允许一次可查看结果；拒绝安静显示已拒绝并由模型续答", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await openBook(page, request, APPROVAL_BOOK);
    await expect(page.getByTestId("welcome")).toBeVisible();

    await sendMessage(page, "请保存一条笔记");
    let dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await expect(dock.getByRole("heading", { name: "需要审批" })).toBeVisible();
    await expect(dock.locator(".approval-tool")).toHaveText("save_note");
    await expect(dock).toContainText("E2E 笔记");
    await expect(dock).toContainText("非只读");
    await expect(dock).toContainText("幂等");
    await expect(dock.locator(".approval-args")).toContainText('"text": "E2E 笔记"');
    await expect(page.locator(".topbar [role=status]")).toContainText("等待审批");
    await expect(page.locator(".topbar")).toHaveAttribute("data-approval-pending", "true");
    await expect(page.getByTestId("streaming-message")).toHaveCount(0);
    await expect(page.locator(".tool-card").last()).toContainText("等待审批后执行。");
    await dock.getByRole("button", { name: "允许一次" }).click();
    await expect(dock).toHaveCount(0);
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "已保存。",
      { timeout: 15_000 },
    );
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
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "已拒绝保存。",
      { timeout: 15_000 },
    );
    await waitForIdle(page);
    const rejected = page.locator(".tool-card").last();
    // 契约：拒绝是用户的正常决定——默认折叠、安静显示“已拒绝”，不出现技术错误。
    await expect(rejected).toContainText("已拒绝");
    await expect(rejected).not.toContainText("失败");
    await expect(rejected).not.toContainText("APPROVAL_REJECTED");
    await expect(rejected).not.toContainText(/approval\s+(was\s+)?rejected/i);
    await expect(rejected).not.toContainText("saved: E2E 笔记");
    const rejectedHead = rejected.getByRole("button", { name: /E2E 笔记|save_note|保存笔记/ });
    await expect(rejectedHead).toHaveAttribute("aria-expanded", "false");
    await rejectedHead.click();
    await expect(rejectedHead).toHaveAttribute("aria-expanded", "true");
    await expect(rejected).toContainText("已拒绝本次工具调用，未执行。");
    await expect(rejected).not.toContainText("失败");
    await expect(rejected).not.toContainText("APPROVAL_REJECTED");
    await expect(rejected).not.toContainText(/approval\s+(was\s+)?rejected/i);
    await expect(page.locator("article.message.assistant").last()).not.toContainText("已保存。");
    expect(errors).toEqual([]);
  });

  test("慢流停止后保留中断回复，继续对话后仍可见", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await openBook(page, request, INTERRUPT_BOOK);
    await expect(page.getByTestId("welcome")).toBeVisible();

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
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "本地工作台示例回复",
      { timeout: 15_000 },
    );
    await waitForIdle(page);
    await expect(interrupted).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("发送失败保留草稿并可重试，思考过程实时展开后折叠", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await openBook(page, request, "SendFailure 发送失败与思考过程");
    await sendMessage(page, "请模拟发送失败");
    const toast = page.locator(".toast").filter({ hasText: "发送消息失败" });
    await expect(toast).toBeVisible({ timeout: 15_000 });
    await expect(toast).toContainText("fixture 模拟发送错误");
    await expect(toast).toContainText("E2E_SEND_FAILED");
    await expect(page.locator(COMPOSER)).toHaveValue("请模拟发送失败");
    await expect(page.locator("article.message.user")).toHaveCount(0);
    await page.locator(COMPOSER).press("Enter");
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    await waitForIdle(page);
    await page.waitForTimeout(250);
    await sendMessage(page, "请展示思考过程");
    const streaming = page.getByTestId("streaming-message");
    await expect(streaming).toBeVisible({ timeout: 15_000 });
    const liveToggle = streaming.getByRole("button", { name: /思考过程/ });
    await expect(liveToggle).toHaveAttribute("aria-expanded", "true");
    await expect(streaming).toContainText("先核对书目与章节线索");
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "思考完成后的回复",
      { timeout: 15_000 },
    );
    await waitForIdle(page);
    const finished = page.locator("article.message.assistant:not(.streaming)").last();
    const doneToggle = finished.getByRole("button", { name: /思考过程/ });
    await expect(doneToggle).toHaveAttribute("aria-expanded", "false");
    await doneToggle.click();
    await expect(finished).toContainText("先核对书目与章节线索");
    await expect(page.locator(COMPOSER)).toBeEnabled();
    expect(errors.filter((item) => !item.includes("500"))).toEqual([]);
  });
});
