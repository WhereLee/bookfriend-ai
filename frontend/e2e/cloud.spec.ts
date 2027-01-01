import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { sendMessage, watchPageErrors } from "./helpers";

// A dedicated fixture (different bytes from shediao-mode.txt) so this spec owns a private book
// id: book ids are slug(title)+sha8 and every spec that imports the same bytes shares one book,
// which would make later specs open this spec's cloud chat session instead of the welcome view.
const SAMPLE_BOOK = "云端面板测试";
const SAMPLE_FILE = new URL("./fixtures/cloud-panel.txt", import.meta.url);

async function openSampleBook(
  page: import("@playwright/test").Page,
  request: import("@playwright/test").APIRequestContext,
) {
  const params = new URLSearchParams({ filename: "cloud-panel.txt", title: SAMPLE_BOOK });
  const imported = await request.post(`/api/novel/import?${params.toString()}`, {
    data: readFileSync(SAMPLE_FILE),
    headers: { "Content-Type": "application/octet-stream" },
  });
  expect(imported.ok()).toBe(true);
  await page.goto("/");
  await page.getByRole("button", { name: `打开《${SAMPLE_BOOK}》` }).click();
  await expect(page.locator("main#conversation-region")).toBeVisible();
}

/**
 * Cloud subscription panel end-to-end: a real browser talks to the real local server, which in
 * turn talks to a loopback gateway stub (tests/support/cloud_stub.py) started by fixture_server
 * when E2E_CLOUD=1. Only the external gateway boundary is stubbed (no MySQL/Redis needed).
 *
 * Run: E2E_CLOUD=1 PLAYWRIGHT_BROWSER=chromium npx playwright test e2e/cloud.spec.ts
 */
test.describe("cloud panel against the loopback gateway stub", () => {
  test.skip(process.env.E2E_CLOUD !== "1", "set E2E_CLOUD=1 to start the gateway stub");

  test("device code login (SSE push), ticket thread and evidence attachment", async ({
    page,
    request,
  }) => {
    const errors = watchPageErrors(page);

    await openSampleBook(page, request);
    await expect(page.locator(".topbar")).toBeVisible({ timeout: 20_000 });
    await page.getByRole("button", { name: "打开云端服务面板" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name: "使用设备码连接" })).toBeVisible({
      timeout: 15_000,
    });

    // 1. Device code: the panel shows a pairing code, the stub approves it out of band, and the
    //    local server pushes the terminal state over SSE (no panel polling, no reload).
    await dialog.getByRole("button", { name: "使用设备码连接" }).click();
    await expect(dialog.getByText("等待授权")).toBeVisible({ timeout: 15_000 });
    const approve = await request.post("/__e2e/cloud/approve");
    expect(approve.ok()).toBe(true);
    await expect(dialog.getByText("reader@cloud.test")).toBeVisible({ timeout: 20_000 });
    await expect(dialog.getByText("设备码登录")).toBeVisible();
    await expect(dialog.getByText("可用模型 2 个")).toBeVisible();

    // 1b. Notices: the stub starts with two unread notices; marking all read clears badge + heading.
    await expect(dialog.getByText(/通知（2 未读）/)).toBeVisible();
    await expect(page.getByLabel("未读通知 2 条")).toBeVisible();
    await dialog.getByRole("button", { name: "全部已读" }).click();
    await expect(page.getByLabel("未读通知 2 条")).toHaveCount(0);
    await expect(dialog.getByText(/通知（2 未读）/)).toHaveCount(0);

    // 2. Dispute ticket: create from the panel, then append a reply in the same thread.
    const tickets = dialog.getByTestId("cloud-tickets");
    await expect(tickets).toBeVisible();
    await tickets.getByRole("button", { name: "新建工单" }).click();
    await tickets.getByLabel("工单标题").fill("这笔扣费看不懂");
    await tickets.getByLabel("问题描述").fill("这条回答为什么扣了两次？");
    await tickets.getByRole("button", { name: "提交工单" }).click();
    await expect(tickets.getByText(/btk_t\d{19}/)).toBeVisible({ timeout: 15_000 });
    await expect(tickets.getByText("这条回答为什么扣了两次？")).toBeVisible();
    await expect(tickets.getByText("暂无附件")).toBeVisible();

    // 3. Evidence attachment: upload through the local proxy, see it listed, download it back.
    await tickets.getByLabel("上传附件").setInputFiles({
      name: "扣费截图.png",
      mimeType: "image/png",
      buffer: Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    });
    await expect(tickets.getByText(/扣费截图\.png · 8 B/)).toBeVisible({ timeout: 15_000 });
    const [download] = await Promise.all([
      page.waitForEvent("download", { timeout: 15_000 }),
      tickets.getByRole("button", { name: "下载 扣费截图.png" }).click(),
    ]);
    expect(download.suggestedFilename()).toBe("扣费截图.png");

    await tickets.getByLabel("回复工单").fill("补充：是 12 月 31 日上午那条回复。");
    await tickets.getByRole("button", { name: "发送回复" }).click();
    await expect(tickets.getByText("补充：是 12 月 31 日上午那条回复。")).toBeVisible({
      timeout: 15_000,
    });
    await expect(dialog.getByRole("alert")).toHaveCount(0);

    // 4. Cloud chat: switch to the cloud model, send a message, open its cost detail.
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await page.getByRole("button", { name: /^选择模型，当前/ }).click();
    await page.getByRole("radio", { name: /bookfriend-cloud \/ cloud-flash/ }).click();
    await expect(
      page.getByRole("button", { name: /选择模型，当前 bookfriend-cloud \/ cloud-flash/ }),
    ).toBeVisible({ timeout: 15_000 });
    await sendMessage(page, "请用云端模型简单回答一句");
    const costButton = page.getByRole("button", {
      name: /查看此回复的费用（请求 bfreq_stub_chat_/,
    });
    await expect(costButton).toBeVisible({ timeout: 20_000 });
    await costButton.click();
    await expect(page.getByText("实扣")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/请求编号/)).toBeVisible();

    // 5. Top-up order from the panel: the stub pays it and polling flips the order to PAID.
    await page.getByRole("button", { name: "打开云端服务面板" }).click();
    const panel = page.getByRole("dialog");
    await expect(panel.getByText("充值 / 套餐")).toBeVisible({ timeout: 15_000 });
    await panel.getByRole("button", { name: "购买" }).first().click();
    const orderState = panel.getByTestId("cloud-order-state");
    await expect(orderState).toBeVisible({ timeout: 15_000 });
    const orderNo = /BFP\d+/.exec(await orderState.innerText())?.[0];
    expect(orderNo).toBeTruthy();
    const paid = await request.post(`/__e2e/cloud/pay-order/${orderNo}`);
    expect(paid.ok()).toBe(true);
    await expect(orderState).toContainText("PAID", { timeout: 25_000 });

    // 6. Leave the shared E2E server the way this spec found it: the cloud model selection and
    //    the stub connection are global runtime state, and later specs expect the local fixture
    //    model and no cloud account.
    await page.keyboard.press("Escape");
    await expect(panel).toBeHidden();
    await page
      .getByRole("button", { name: /^选择模型，当前 bookfriend-cloud \/ cloud-flash/ })
      .click();
    await page.getByRole("radio", { name: "切换模型到 fixture / fixture-markdown" }).click();
    await expect(
      page.getByRole("button", { name: /选择模型，当前 fixture \/ fixture-markdown/ }),
    ).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "打开云端服务面板" }).click();
    const closingPanel = page.getByRole("dialog");
    await closingPanel.getByRole("button", { name: "断开连接" }).click();
    await expect(closingPanel.getByRole("button", { name: "使用设备码连接" })).toBeVisible({
      timeout: 15_000,
    });

    expect(errors).toEqual([]);
  });
});
