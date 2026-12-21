import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { COMPOSER, expectNoSeriousAxe, waitForIdle, watchPageErrors } from "./helpers";

const SAMPLE_BOOK = "射雕英雄传（模式测试）";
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

test.describe("常规与调研模式", () => {
  test("默认常规边说边查并隐藏研究进展；调研模式创建子代理并持久化模式", async ({
    page,
    request,
  }) => {
    const errors = watchPageErrors(page);
    await openSampleBook(page, request);
    await expect(page.getByTestId("welcome")).toBeVisible();

    const selector = page.getByTestId("mode-selector");
    await expect(selector).toBeVisible();
    await expect(page.getByRole("radio", { name: /常规/ })).toHaveAttribute("aria-checked", "true");
    await expect(page.getByRole("radio", { name: /调研/ })).toHaveAttribute(
      "aria-checked",
      "false",
    );

    await page.locator(COMPOSER).fill("你好，书友");
    await page.locator(COMPOSER).press("Enter");
    await expect(page.locator("article.message.assistant").last()).toContainText(
      "本地工作台示例回复",
      {
        timeout: 15_000,
      },
    );
    await waitForIdle(page);
    const regularId = await sessionIdFromUrl(page);
    const regularView = await (await request.get(`/api/sessions/${regularId}`)).json();
    expect(regularView.mode).toBe("regular");
    await expect(page.locator(".topbar")).toContainText("常规");
    await expect(page.locator(".sidebar-canvas .session-item")).toContainText("常规");
    await expect(page.getByTestId("research-activity")).toHaveCount(0);
    await expect(page.getByTestId("mode-selector")).toHaveCount(0);

    await page.reload();
    await expect(page.locator("article.message.assistant").last()).toContainText(
      "本地工作台示例回复",
      {
        timeout: 15_000,
      },
    );
    await expect(page.locator(".topbar")).toContainText("常规");

    await page.getByRole("button", { name: "新对话" }).first().click();
    await expect(page.getByTestId("welcome")).toBeVisible();
    await expect(page.getByRole("radio", { name: /常规/ })).toHaveAttribute("aria-checked", "true");
    await page.getByRole("radio", { name: /调研/ }).click();
    await expect(page.getByRole("radio", { name: /调研/ })).toHaveAttribute("aria-checked", "true");
    await expect(page.getByText(/多路查证：/)).toBeVisible();
    await expectNoSeriousAxe(page);
    await page.locator(COMPOSER).fill("请派子代理调研");
    await page.locator(COMPOSER).press("Enter");
    await expect(page.getByTestId("research-activity")).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "打开运行状态" }).click();
    const inspector = page.getByTestId("inspector-panel");
    await inspector.getByRole("tab", { name: "子代理" }).click();
    await expectNoSeriousAxe(page);
    const researchId = await sessionIdFromUrl(page);
    const researchView = await (await request.get(`/api/sessions/${researchId}`)).json();
    expect(researchView.mode).toBe("research");
    await expect(page.locator(".topbar")).toContainText("调研");
    await expect(page.locator(".sidebar-canvas .session-item[aria-current='page']")).toContainText(
      "调研",
    );
    expect(errors).toEqual([]);
  });
});
