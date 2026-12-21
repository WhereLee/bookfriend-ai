import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { COMPOSER, waitForIdle, watchPageErrors } from "./helpers";

const SAMPLE_BOOK = "射雕英雄传（节选）";
const SAMPLE_FILE = new URL("./fixtures/shediao-excerpt.txt", import.meta.url);
const TRIGGER = "请慢速查证原文";

test.describe("工具调用准备进度", () => {
  test("慢速流式 tool-call 参数期间先显示准备中工具行，结算后由正式工具卡替换", async ({
    page,
    request,
  }, testInfo) => {
    const errors = watchPageErrors(page);
    const payload = readFileSync(SAMPLE_FILE);
    const params = new URLSearchParams({
      filename: "shediao-excerpt.txt",
      title: SAMPLE_BOOK,
    });
    const imported = await request.post(`/api/novel/import?${params.toString()}`, {
      data: payload,
      headers: { "Content-Type": "application/octet-stream" },
    });
    expect(imported.ok()).toBe(true);
    const importedBody = (await imported.json()) as { book?: { id?: string } };
    expect(importedBody.book?.id).toBeTruthy();

    await page.goto("/");
    await page.getByRole("button", { name: `打开《${SAMPLE_BOOK}》` }).click();
    await expect(page.locator("main#conversation-region")).toBeVisible();
    await expect(page.getByTestId("welcome")).toBeVisible();

    const startedAt = Date.now();
    const composer = page.locator(COMPOSER);
    await composer.fill(TRIGGER);
    await composer.press("Enter");

    const preparing = page.getByTestId("preparing-tools");
    await expect(preparing).toBeVisible({ timeout: 10_000 });
    const preparingAtMs = Date.now() - startedAt;
    const streaming = page.getByTestId("streaming-message");
    await expect(streaming).toContainText("正在准备调用");
    const row = page.getByTestId("preparing-tool").first();
    await expect(row).toContainText("正在准备搜索原文");
    await expect(row).toContainText("郭靖", { timeout: 10_000 });
    const partialAtDetailMs = Date.now() - startedAt;
    const partialRowText = (await row.innerText()).trim();
    const partialAssistantCount = await page
      .locator("article.message.assistant:not(.streaming)")
      .count();
    const partialToolCardCount = await page.locator(".tool-card").count();
    await expect(row).not.toContainText('{"');
    const partialSnapshot = (await preparing.innerText()).trim();
    const partialShot = testInfo.outputPath("tool-preparing.png");
    await page.screenshot({ path: partialShot });

    await expect(preparing).toHaveCount(0, { timeout: 15_000 });
    await expect(page.locator(".tool-card").first()).toBeVisible({ timeout: 15_000 });
    await waitForIdle(page);
    const settledAtMs = Date.now() - startedAt;
    const toolCardText = (await page.locator(".tool-card").first().innerText()).trim();
    const settledShot = testInfo.outputPath("tool-settled.png");
    await page.screenshot({ path: settledShot });

    const observation = {
      preparingAtMs,
      partialAtDetailMs,
      partialRowText,
      partialAssistantCount,
      partialToolCardCount,
      settledAtMs,
      partialSnapshot,
      toolCardText,
      partialShot,
      settledShot,
    };
    await testInfo.attach("tool-progress-observation.json", {
      body: JSON.stringify(observation, null, 2),
      contentType: "application/json",
    });
    console.log(`TOOL_PROGRESS_OBSERVATION ${JSON.stringify(observation)}`);
    await expect(preparing).toHaveCount(0);
    await expect(page.locator(".tool-card").first()).toContainText("搜索正文");
    expect(partialAssistantCount).toBe(0);
    expect(partialToolCardCount).toBe(0);
    expect(errors).toEqual([]);
  });
});
