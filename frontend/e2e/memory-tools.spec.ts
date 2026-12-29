import { expect, test, type Locator } from "@playwright/test";

import { openBook, sendMessage, waitForIdle, watchPageErrors } from "./helpers";

const SEARCH_BOOK = "MemorySearch 记忆检索测试书";
const SAVE_BOOK = "MemorySave 记忆审批测试书";

async function expandCard(card: Locator): Promise<Locator> {
  const head = card.locator("button").first();
  if ((await head.getAttribute("aria-expanded")) === "false") {
    await head.click();
  }
  return head;
}

test.describe("记忆工具界面", () => {
  test("search_wiki 准备态中文标题、只读免审批、结构化浏览结果卡与记忆文本渲染", async ({
    page,
    request,
  }) => {
    const errors = watchPageErrors(page);
    await openBook(page, request, SEARCH_BOOK);
    await expect(page.getByTestId("welcome")).toBeVisible();

    await sendMessage(page, "请检索长期记忆");
    const preparing = page.getByTestId("preparing-tools");
    await expect(preparing).toBeVisible({ timeout: 10_000 });
    const row = page.getByTestId("preparing-tool").first();
    await expect(row).toContainText("正在准备检索长期记忆");
    await expect(row).not.toContainText("正在准备调用");
    await expect(page.locator(".approval-dock")).toHaveCount(0);

    await expect(preparing).toHaveCount(0, { timeout: 15_000 });
    const card = page.locator(".tool-card").last();
    await expect(card).toBeVisible({ timeout: 15_000 });
    await expandCard(card);
    await expect(card).toContainText("浏览记忆页");
    await expect(card).toContainText("按结构化条件列出记忆页（status=active）");
    await expect(card).toContainText("本页 2 条 / 共 2 条");
    await expect(card).toContainText("mem_fixture_001");
    await expect(card).toContainText("对郭靖的看法");
    await expect(card).toContainText("跨书通用");

    await waitForIdle(page);
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "已检索长期记忆。",
      { timeout: 15_000 },
    );
    await expect(page.locator(".approval-dock")).toHaveCount(0);
    expect(errors).toEqual([]);
  });

  test("save_memory 触发本地审批，允许后展示写入长期记忆结果", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    await openBook(page, request, SAVE_BOOK);
    await expect(page.getByTestId("welcome")).toBeVisible();

    await sendMessage(page, "请记住我的偏好");
    const dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await expect(dock.locator(".approval-tool")).toHaveText("save_memory");
    await expect(dock).toContainText("我读武侠最看重人物动机自洽");
    await dock.getByRole("button", { name: "允许一次" }).click();
    await expect(dock).toHaveCount(0);

    const card = page.locator(".tool-card").last();
    await expect(card).toBeVisible({ timeout: 15_000 });
    await expandCard(card);
    await expect(card).toContainText("写入长期记忆");
    await expect(card).toContainText("已保存记忆页");
    await expect(card).toContainText("读武侠偏好");
    await expect(card).toContainText("后续自动整理不会改动它");

    await waitForIdle(page);
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "已记住。",
      { timeout: 15_000 },
    );
    expect(errors).toEqual([]);
  });
});
