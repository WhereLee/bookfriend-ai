import { readFileSync } from "node:fs";

import AxeBuilder from "@axe-core/playwright";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const COMPOSER = "#composer-input";

export function watchPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(`console: ${message.text()}`);
  });
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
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
  await expect(page.getByTestId("welcome")).toBeVisible();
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
      id = decodeURIComponent(new URL(page.url()).hash.replace(/^#\/?/, ""));
      return /^[0-9a-f]{16,}$/.test(id);
    })
    .toBe(true);
  return id;
}

export async function waitForIdle(page: Page): Promise<void> {
  await expect(page.locator(".topbar")).toHaveAttribute("data-thread-state", "idle", {
    timeout: 15_000,
  });
}

async function settleAnimations(page: Page): Promise<void> {
  await page.waitForFunction(() =>
    document
      .getAnimations()
      .every(
        (animation) =>
          animation.playState !== "running" ||
          (animation.effect?.getComputedTiming().iterations ?? 1) === Infinity,
      ),
  );
}

export async function expectNoSeriousAxe(page: Page): Promise<void> {
  await settleAnimations(page);
  const scan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(
    scan.violations.filter((violation) => ["serious", "critical"].includes(violation.impact ?? "")),
  ).toEqual([]);
}

export async function expectAxeRulesClean(page: Page, rules: string[]): Promise<void> {
  await settleAnimations(page);
  const scan = await new AxeBuilder({ page }).withRules(rules).analyze();
  expect(scan.violations).toEqual([]);
}

export async function importBook(
  request: APIRequestContext,
  title: string,
  sample = "shediao-mode.txt",
): Promise<void> {
  const params = new URLSearchParams({ filename: sample, title });
  const imported = await request.post(`/api/novel/import?${params.toString()}`, {
    data: readFileSync(new URL(`./fixtures/${sample}`, import.meta.url)),
    headers: { "Content-Type": "application/octet-stream" },
  });
  expect(imported.ok()).toBe(true);
}

export async function openBook(
  page: Page,
  request: APIRequestContext,
  title: string,
): Promise<void> {
  await importBook(request, title);
  await page.goto("/");
  await page.getByRole("button", { name: `打开《${title}》` }).click();
  await expect(page.locator("main#conversation-region")).toBeVisible();
}

export async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}
