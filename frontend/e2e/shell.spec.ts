import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { expectNoSeriousAxe, watchPageErrors } from "./helpers";

const CUSTOM_FORMAT = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n";
const SAMPLE_FILE = new URL("./fixtures/shediao-mode.txt", import.meta.url);

test.describe("壳层与旧会话", () => {
  test("书架上传自定义格式、复用规则、移除规则并保持 axe 与移动端", async ({ page }) => {
    const errors = watchPageErrors(page);
    await page.goto("/");
    await expect(page.locator("#bookshelf-main")).toBeVisible();
    await expectNoSeriousAxe(page);

    const uploadBook = async (title: string, expectFormatStep: boolean) => {
      await page.getByRole("button", { name: "上传小说" }).first().click();
      const dialog = page.getByRole("dialog");
      await expect(dialog).toBeVisible();
      await page.setInputFiles('[data-testid="novel-file-input"]', {
        name: "custom-format.txt",
        mimeType: "text/plain",
        buffer: Buffer.from(CUSTOM_FORMAT, "utf-8"),
      });
      await page.locator("#novel-title").fill(title);
      await page.getByRole("button", { name: "上传并识别" }).click();
      if (expectFormatStep) {
        await expect(dialog).toContainText("需要第一章标题写法");
        await page.locator("#novel-sample").fill("【第一话】初遇");
        await page.getByRole("button", { name: "识别并导入" }).click();
      }
      await expect(dialog).toHaveCount(0);
      await expect(page.getByRole("button", { name: `打开《${title}》` })).toBeVisible();
    };

    await uploadBook("自定义格式测试", true);
    await page.getByRole("button", { name: "打开《自定义格式测试》" }).click();
    await expect(page.locator("main#conversation-region")).toBeVisible();
    await expect(page.getByTestId("welcome")).toBeVisible();
    await expectNoSeriousAxe(page);

    const regular = page.getByRole("radio", { name: /常规/ });
    await regular.focus();
    await regular.press("ArrowRight");
    await expect(page.getByRole("radio", { name: /调研/ })).toHaveAttribute("aria-checked", "true");
    await expect(page.getByTestId("mode-selector").getByRole("radio")).toHaveCount(2);

    await page.getByRole("button", { name: "返回书架" }).click();
    await expect(page.locator("#bookshelf-main")).toBeVisible();
    await page.getByRole("button", { name: "规则库" }).click();
    await expect(page.getByRole("dialog")).toContainText("【第一话】初遇");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);

    await uploadBook("规则复用测试", false);
    await page.getByRole("button", { name: "规则库" }).click();
    const rulesDialog = page.getByRole("dialog");
    await expect(rulesDialog).toContainText("【第一话】初遇");
    await page.getByRole("button", { name: "移除规则：【第一话】初遇" }).click();
    const confirm = page.getByRole("alertdialog");
    await confirm.getByRole("button", { name: "移除规则" }).click();
    await expect(confirm).toHaveCount(0);
    await expect(rulesDialog).toContainText("还没有学习规则");
    await page.keyboard.press("Escape");

    await page.getByRole("button", { name: "小说操作：规则复用测试" }).click();
    await page.getByRole("menuitem", { name: "移除小说" }).click();
    const removeConfirm = page.getByRole("alertdialog");
    await expect(removeConfirm).toContainText("《规则复用测试》");
    await expectNoSeriousAxe(page);
    await removeConfirm.getByRole("button", { name: "移除小说" }).click();
    await expect(removeConfirm).toHaveCount(0);
    await expect(page.getByRole("button", { name: "打开《规则复用测试》" })).toHaveCount(0);
    await expect(page.getByText("已移除小说", { exact: true }).first()).toBeVisible();

    await page.setViewportSize({ width: 390, height: 844 });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
    expect(errors.filter((item) => !item.includes("422 (Unprocessable Content)"))).toEqual([]);
  });

  test("有书深链自动定位；无书旧会话只读可查看并可删除", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    const params = new URLSearchParams({
      filename: "shediao-shell.txt",
      title: "深链壳层测试书",
    });
    const imported = await request.post(`/api/novel/import?${params.toString()}`, {
      data: readFileSync(SAMPLE_FILE),
      headers: { "Content-Type": "application/octet-stream" },
    });
    expect(imported.ok()).toBe(true);
    const bookId = ((await imported.json()) as { book: { id: string } }).book.id;

    const legacyResponse = await request.post("/api/sessions", {
      data: { title: "旧格式会话" },
    });
    expect(legacyResponse.ok()).toBe(true);
    const legacyId = ((await legacyResponse.json()) as { id: string }).id;

    const bookSessionResponse = await request.post("/api/sessions", {
      data: {
        title: "书内深链",
        metadata: { bookId, mode: "research" },
      },
    });
    expect(bookSessionResponse.ok()).toBe(true);
    const bookSessionId = ((await bookSessionResponse.json()) as { id: string }).id;

    await page.goto(`/#${bookSessionId}`);
    await expect(page.locator("main#conversation-region")).toBeVisible();
    await expect.poll(() => new URL(page.url()).searchParams.get("book")).toBe(bookId);
    await expect(page.locator(".topbar")).toContainText("调研");
    await expect(page.getByTestId("mode-selector")).toHaveCount(0);

    await page.goto(`/#${legacyId}`);
    await expect(page.locator("main#conversation-region")).toBeVisible();
    await expect(page.locator("aside.sidebar-canvas")).toContainText("旧会话");
    await expect(page.locator("#composer-input")).toBeDisabled();
    await expect(page.getByTestId("mode-selector")).toHaveCount(0);
    await expect(page.getByTestId("research-activity")).toHaveCount(0);
    await expectNoSeriousAxe(page);

    await page.locator(".topbar").getByRole("button", { name: "更多操作" }).click();
    await page.getByRole("menuitem", { name: "删除会话" }).click();
    const confirm = page.getByRole("alertdialog");
    await confirm.getByRole("button", { name: "删除会话" }).click();
    await expect(confirm).toHaveCount(0);
    await expect(page.locator("#bookshelf-main")).toBeVisible();
    await expect
      .poll(async () => (await request.get(`/api/sessions/${legacyId}`)).status())
      .toBe(404);
    expect(errors).toEqual([]);
  });
});
