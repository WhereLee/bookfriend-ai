import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  currentSessionId,
  importBook,
  openBook,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

const BROKEN_BOOK_ID = "bad-e2e-book";
const BROKEN_BOOK_MESSAGE = "书数据损坏（book.json 无法解析）。";

function e2eDataDir(): string {
  return process.env.E2E_DATA_DIR ?? join(tmpdir(), "bookfriend-e2e-data");
}

function writeBrokenBook(): () => void {
  const directory = join(e2eDataDir(), "novel", "library", BROKEN_BOOK_ID);
  mkdirSync(directory, { recursive: true });
  // 非法 JSON，且带一个绝不会由后端 message 暴露的路径探针。
  writeFileSync(
    join(directory, "book.json"),
    '{"schemaVersion":1,"secretPath":"C:\\Users\\secret\\library\\bad-e2e-book","payload":',
    "utf-8",
  );
  return () => rmSync(directory, { recursive: true, force: true });
}

test.describe("数据完整性与内部上下文", () => {
  test("坏书目录显示非阻塞警告，且不影响正常书打开、返回与上传入口", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    const cleanup = writeBrokenBook();
    try {
      await importBook(request, "坏书警告测试书");
      await page.goto("/");
      const warning = page.getByRole("status", { name: "部分小说无法显示（1 本）" });
      await expect(warning).toBeVisible({ timeout: 10_000 });
      await expect(warning).toContainText("部分小说无法显示（1 本）");
      await expect(warning).toContainText(BROKEN_BOOK_MESSAGE);
      await expect(warning).toContainText("损坏的条目已跳过，不影响其他小说的阅读、导入或移除。");
      await expect(page.locator("main#bookshelf-main")).not.toContainText("书架加载失败");
      await expect(page.getByRole("button", { name: "打开《坏书警告测试书》" })).toBeVisible();
      await expect(page.getByRole("button", { name: "上传小说" }).first()).toBeVisible();
      // 不泄漏原始 JSON / 路径 / 书 id。
      const bodyText = await page.locator("body").innerText();
      expect(bodyText).not.toContain("secretPath");
      expect(bodyText).not.toContain("secret");
      expect(bodyText).not.toContain(BROKEN_BOOK_ID);
      expect(bodyText).not.toContain("{");

      // 正常书仍可打开并返回书架，警告保持可见。
      await page.getByRole("button", { name: "打开《坏书警告测试书》" }).click();
      await expect(page.locator("main#conversation-region")).toBeVisible();
      await expect(page.getByTestId("welcome")).toBeVisible();
      await page.getByRole("button", { name: "返回书架" }).click();
      await expect(warning).toBeVisible();
      await expect(page.locator("main#bookshelf-main")).toBeVisible();

      // 上传入口仍可用。
      await page.getByRole("button", { name: "上传小说" }).first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog")).toHaveCount(0);
      expect(errors).toEqual([]);
    } finally {
      cleanup();
    }
  });

  test("真实注入的 tool-jobs 内部通知不出现在聊天与 Markdown 导出中", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await openBook(page, request, "ToolJobs 上下文隐藏测试书");
    await expect(page.getByTestId("welcome")).toBeVisible();
    const humanText = "请简单回答上下文问题";
    await page.locator(COMPOSER).fill(humanText);
    await page.locator(COMPOSER).press("Enter");
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "本地工作台示例回复",
      { timeout: 15_000 },
    );
    await waitForIdle(page);
    const sessionId = await currentSessionId(page);
    await expect(page.locator("article.message.user").last()).toContainText(humanText);
    // 让回合结束后的常规刷新先落定，避免把旧请求误当作注入后的 SSE 刷新。
    await page.waitForTimeout(400);

    const refreshAfterNotice = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        new URL(response.url()).pathname === `/api/sessions/${sessionId}`,
      { timeout: 10_000 },
    );
    const injected = await request.post(`/__e2e/sessions/${sessionId}/tool-jobs-notice`);
    expect(injected.ok()).toBe(true);
    const injection = (await injected.json()) as { appended: boolean; seq: number; text: string };
    expect(injection.appended).toBe(true);
    expect(injection.text).toContain("E2E_TOOL_JOBS_NOTICE");
    await refreshAfterNotice;
    await page.waitForTimeout(200);
    // SSE 触发的实时刷新后：刷新后的视图含通知，但聊天区不应渲染它。
    await expect(page.locator("body")).not.toContainText(injection.text);
    await expect(page.locator("body")).not.toContainText("E2E_TOOL_JOBS_NOTICE");

    // 后端真实会话视图确实包含这条 tool-jobs user/message（不是 route mock）。
    const viewResponse = await request.get(`/api/sessions/${sessionId}`);
    expect(viewResponse.ok()).toBe(true);
    const view = (await viewResponse.json()) as {
      messages: Array<{
        role?: string;
        content?: Array<{ type?: string; text?: string }>;
        source?: { kind?: string; form?: string };
      }>;
    };
    const notice = view.messages.find((message) => message.source?.kind === "tool-jobs");
    expect(notice).toBeTruthy();
    expect(notice?.role).toBe("user");
    expect(notice?.source?.form).toBe("notice");
    expect(notice?.content?.map((block) => block.text ?? "").join("")).toBe(injection.text);
    expect(
      view.messages.some(
        (message) =>
          message.role === "user" &&
          !message.source?.kind &&
          JSON.stringify(message.content).includes(humanText),
      ),
    ).toBe(true);

    // 刷新页面后：真实人类/助手消息可见，内部通知仍不可见。
    await page.reload();
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "本地工作台示例回复",
      { timeout: 15_000 },
    );
    await expect(page.locator("article.message.user").last()).toContainText(humanText);
    await expect(page.locator("body")).not.toContainText(injection.text);
    await waitForIdle(page);

    // Markdown 导出同样不包含内部通知，但保留真实人类/助手内容。
    await page.locator(".topbar").getByRole("button", { name: "更多操作" }).click();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("menuitem", { name: "导出会话 Markdown" }).click(),
    ]);
    const downloadPath = await download.path();
    expect(downloadPath).not.toBeNull();
    const markdown = readFileSync(downloadPath as string, "utf-8");
    expect(markdown).toContain(humanText);
    expect(markdown).toContain("本地工作台示例回复");
    expect(markdown).not.toContain(injection.text);
    expect(markdown).not.toContain("E2E_TOOL_JOBS_NOTICE");
    await expect(page.getByText("会话已导出。")).toBeVisible();
    expect(errors).toEqual([]);
  });
});
