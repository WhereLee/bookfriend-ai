import { expect, type Page } from "@playwright/test";

export const COMPOSER = "#composer-input";

export function watchPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(`console: ${message.text()}`);
  });
  page.on("pageerror", (error) => {
    errors.push(`pageerror: ${error.message}`);
  });
  return errors;
}

export async function startNewChat(page: Page): Promise<void> {
  const width = page.viewportSize()?.width ?? 1280;
  if (width < 1024) {
    await page.getByRole("button", { name: "打开会话列表" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "新对话" }).click();
    await expect(dialog).toBeHidden();
  } else {
    await page.getByRole("button", { name: "新对话" }).first().click();
  }
  await expect(page.locator(COMPOSER)).toBeVisible();
  await expect(page.getByRole("heading", { name: /把复杂任务/ })).toBeVisible();
}

export async function sendMessage(page: Page, text: string): Promise<void> {
  const composer = page.locator(COMPOSER);
  await composer.fill(text);
  await composer.press("Enter");
}

export async function currentSessionId(page: Page): Promise<string> {
  let id = "";
  await expect
    .poll(() => {
      const hash = new URL(page.url()).hash.replace(/^#\/?/, "");
      id = decodeURIComponent(hash);
      return /^[0-9a-f]{16,}$/.test(id);
    })
    .toBe(true);
  return id;
}

export async function waitForIdle(page: Page): Promise<void> {
  await expect(page.locator(".topbar [role=status]")).toContainText("空闲", {
    timeout: 15_000,
  });
}
