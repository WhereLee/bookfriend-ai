import { expect, test } from "@playwright/test";

import { sendMessage, startNewChat, watchPageErrors } from "./helpers";

test("浅色主题可切换、刷新后保持，Markdown 代码块在浅色下仍可读", async ({ page }) => {
  const errors = watchPageErrors(page);
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("button", { name: "切换到浅色主题" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  const background = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(background).toBe("rgb(250, 250, 249)");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await startNewChat(page);
  await sendMessage(page, "浅色主题验收");
  await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.locator(".code-block")).toBeVisible();
  const codeBackground = await page
    .locator(".code-block")
    .evaluate((element) => getComputedStyle(element).backgroundColor);
  expect(codeBackground).not.toBe("rgb(250, 250, 249)");
  expect(errors).toEqual([]);
});
