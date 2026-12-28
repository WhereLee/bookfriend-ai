import { expect, test, type Locator } from "@playwright/test";

import { importBook, sendMessage, waitForIdle, watchPageErrors } from "./helpers";

const LIST_BOOK = "MemoryAdmin 记忆管理测试书";
const UPDATE_BOOK = "MemoryAdmin 记忆更新测试书";

async function expandCard(card: Locator): Promise<Locator> {
  const head = card.locator("button").first();
  if ((await head.getAttribute("aria-expanded")) === "false") {
    await head.click();
  }
  return head;
}

// 契约锚点：docs/memory-admin-architecture.md §2.4 / §6（记忆管理员 E2E 场景）。
test.describe("记忆管理员界面", () => {
  test("落地页范围选择、只读查看记忆列表与书内会话隔离", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await importBook(request, LIST_BOOK);

    await page.goto("/");
    await page.getByRole("button", { name: "记忆", exact: true }).click();
    await expect(page).toHaveURL(/[?&]memory=1(?:&|#|$)/);

    const landing = page.getByTestId("memory-admin-landing");
    await expect(landing).toBeVisible({ timeout: 15_000 });
    await expect(landing.getByRole("heading", { name: "记忆管理员" })).toBeVisible();
    const scopeSelect = landing.getByRole("combobox", { name: "管理范围" });
    await expect(scopeSelect).toBeVisible();
    await expect(scopeSelect.getByRole("option", { name: "跨书通用" })).toBeAttached();
    await expect(scopeSelect.getByRole("option", { name: `《${LIST_BOOK}》` })).toBeAttached();
    await scopeSelect.selectOption({ label: `《${LIST_BOOK}》` });
    await landing.getByRole("button", { name: "开始新的记忆对话" }).click();

    const scopeHint = page.getByTestId("memory-admin-scope");
    await expect(scopeHint).toBeVisible({ timeout: 15_000 });
    await expect(scopeHint).toContainText(`当前管理范围：《${LIST_BOOK}》`);
    await expect(page.getByTestId("welcome")).toBeVisible();
    await expect.poll(() => new URL(page.url()).hash.length).toBeGreaterThan(1);

    await sendMessage(page, "请看看你记得我什么");
    const card = page.locator(".tool-card").last();
    await expect(card).toBeVisible({ timeout: 15_000 });
    await expandCard(card);
    await expect(card).toContainText("查看记忆列表");
    await expect(card).toContainText("共 1 页");
    await expect(card).toContainText("阅读偏好");
    await expect(card).toContainText("mem_fixture_001");
    await expect(page.locator(".approval-dock")).toHaveCount(0);

    await waitForIdle(page);
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "这是我现在记得的内容。",
      { timeout: 15_000 },
    );
    await expect(page.locator(".approval-dock")).toHaveCount(0);
    expect(errors).toEqual([]);
  });

  test("修改记忆页审批预览、允许写入与返回书架隔离", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await importBook(request, UPDATE_BOOK);

    await page.goto("/?memory=1");
    const landing = page.getByTestId("memory-admin-landing");
    await expect(landing).toBeVisible({ timeout: 15_000 });
    const scopeSelect = landing.getByRole("combobox", { name: "管理范围" });
    await expect(scopeSelect.getByRole("option", { name: "跨书通用" })).toBeAttached();
    await scopeSelect.selectOption({ label: "跨书通用" });
    await landing.getByRole("button", { name: "开始新的记忆对话" }).click();

    const scopeHint = page.getByTestId("memory-admin-scope");
    await expect(scopeHint).toBeVisible({ timeout: 15_000 });
    await expect(scopeHint).toContainText("当前管理范围：跨书通用");
    await expect(page.getByTestId("welcome")).toBeVisible();

    await sendMessage(page, "请改掉那条偏好");
    const dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await expect(dock.locator(".approval-tool")).toContainText("修改记忆页");
    await expect(dock.locator(".tool-name")).toHaveText("update_memory_page");
    const preview = dock.getByTestId("memory-approval-preview");
    await expect(preview).toBeVisible();
    await expect(preview).toContainText("mem_fixture_001");
    await expect(preview).toContainText("阅读偏好（修订）");
    await expect(preview).toContainText("读武侠最看重人物动机前后自洽");
    await expect(preview).toContainText("读者说这条记偏了");
    await dock.getByRole("button", { name: "允许一次" }).click();
    await expect(dock).toHaveCount(0);

    const card = page.locator(".tool-card").last();
    await expect(card).toBeVisible({ timeout: 15_000 });
    await expandCard(card);
    await expect(card).toContainText("已更新记忆页");
    await expect(card).toContainText("阅读偏好（修订）");

    await waitForIdle(page);
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "已更新那条记忆。",
      { timeout: 15_000 },
    );
    expect(errors).toEqual([]);

    await page.getByRole("button", { name: "返回书架" }).click();
    await expect(page.getByRole("heading", { name: "书架" })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole("heading", { name: "旧会话" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /打开旧会话/ })).toHaveCount(0);
    await expect(page.getByText("请看看你记得我什么")).toHaveCount(0);
    await expect(page.getByText("请改掉那条偏好")).toHaveCount(0);

    // 管理员会话在服务端存在并带 agentKind/memoryScope，但绝不作为书架旧会话展示。
    const sessionsResp = await request.get("/api/sessions");
    expect(sessionsResp.ok()).toBe(true);
    const payload = (await sessionsResp.json()) as {
      sessions?: Array<Record<string, unknown>>;
    };
    const adminSessions = (payload.sessions ?? []).filter(
      (item) => item.agentKind === "memory_admin",
    );
    expect(adminSessions.length).toBeGreaterThanOrEqual(1);
    const userScoped = adminSessions.find((item) => item.memoryScope === "user");
    expect(userScoped).toBeTruthy();
    expect(typeof userScoped?.id).toBe("string");
    const viewResp = await request.get(
      `/api/sessions/${encodeURIComponent(String(userScoped?.id ?? ""))}`,
    );
    expect(viewResp.ok()).toBe(true);
    const view = (await viewResp.json()) as Record<string, unknown>;
    expect(view.agentKind).toBe("memory_admin");
    expect(view.memoryScope).toBe("user");
    expect(view.bookId ?? null).toBeNull();
  });
});
