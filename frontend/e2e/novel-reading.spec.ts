import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { COMPOSER, expectNoSeriousAxe, waitForIdle, watchPageErrors } from "./helpers";

const SAMPLE_BOOK = "射雕英雄传（阅读测试）";
const SAMPLE_FILE = new URL("./fixtures/shediao-mode.txt", import.meta.url);

async function openSampleBook(
  page: import("@playwright/test").Page,
  request: import("@playwright/test").APIRequestContext,
) {
  const params = new URLSearchParams({ filename: "shediao-mode.txt", title: SAMPLE_BOOK });
  const imported = await request.post(`/api/novel/import?${params.toString()}`, {
    data: readFileSync(SAMPLE_FILE),
    headers: { "Content-Type": "application/octet-stream" },
  });
  expect(imported.ok()).toBe(true);
  await page.goto("/");
  await page.getByRole("button", { name: `打开《${SAMPLE_BOOK}》` }).click();
  await expect(page.locator("main#conversation-region")).toBeVisible();
}

async function sessionIdFromUrl(page: import("@playwright/test").Page): Promise<string> {
  await expect
    .poll(() => decodeURIComponent(new URL(page.url()).hash.replace(/^#\/?/, "")))
    .toMatch(/^[0-9a-f]{16,}$/);
  return decodeURIComponent(new URL(page.url()).hash.replace(/^#\/?/, ""));
}

test.describe("书友阅读体验", () => {
  test("单一连续对话：无常规/调研切换，流式回答与会话持久化正常", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await openSampleBook(page, request);
    await expect(page.getByTestId("welcome")).toBeVisible();
    await expect(page.getByText(/围绕《射雕英雄传（阅读测试）》提问/)).toBeVisible();
    await expect(page.getByRole("radiogroup", { name: "讨论模式" })).toHaveCount(0);
    await expect(page.getByTestId("research-activity")).toHaveCount(0);
    await expectNoSeriousAxe(page);

    await page.locator(COMPOSER).fill("你好，书友");
    await page.locator(COMPOSER).press("Enter");
    await expect(page.locator("article.message.assistant").last()).toContainText(
      "本地工作台示例回复",
      {
        timeout: 15_000,
      },
    );
    await waitForIdle(page);
    const sessionId = await sessionIdFromUrl(page);
    const view = await (await request.get(`/api/sessions/${sessionId}`)).json();
    expect(view.bookId).toBeTruthy();
    expect(view).not.toHaveProperty("mode");
    await expect(page.locator(".topbar")).not.toContainText("调研");
    await expect(page.locator(".topbar")).not.toContainText("常规");
    await expect(page.getByTestId("research-activity")).toHaveCount(0);

    await page.reload();
    await expect(page.locator("article.message.assistant").last()).toContainText(
      "本地工作台示例回复",
      {
        timeout: 15_000,
      },
    );
    await expect(page.getByRole("radiogroup", { name: "讨论模式" })).toHaveCount(0);

    await page.getByRole("button", { name: "新对话" }).first().click();
    await expect(page.getByTestId("welcome")).toBeVisible();
    await expect(page.getByRole("radiogroup", { name: "讨论模式" })).toHaveCount(0);
    await expect(page.getByTestId("research-activity")).toHaveCount(0);
    expect(errors).toEqual([]);
  });
});
