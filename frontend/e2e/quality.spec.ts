import { expect, test } from "@playwright/test";

import {
  COMPOSER,
  expectNoHorizontalOverflow,
  expectNoSeriousAxe,
  importBook,
  sendMessage,
  waitForIdle,
  watchPageErrors,
} from "./helpers";

const LONG_BOOK_TITLE =
  "LongTitle 长标题回归测试：用来验证超长书名在书架、侧栏、欢迎页与移动端都不会撑破布局" +
  "或遮挡操作，也不会产生横向滚动条，同时保持标题可读与按钮可点击。" +
  "这本书的标题会继续加长，直到明显超过书架与侧栏的可用宽度，确保截断与省略号生效。";

const LONG_PROMPT =
  "请帮我梳理一份非常长的本地材料，这一步只用于验证超长会话标题不会撑破侧栏或遮挡主区域：" +
  "背景、目标、约束、风险、里程碑、验收标准与后续行动建议都要覆盖，并说明每一步的取舍与依据。";

const BANNED_COPY = [
  "把复杂任务",
  "LOCAL HARNESS",
  "本地单用户工作台",
  "工具审批",
  "可恢复会话",
  "本机私有",
  "当前运行环境",
  "已就绪",
  "无账号",
  "无配额",
  "数据不离开",
];

test.describe("质量门禁：主题、长标题、移动端与 axe", () => {
  // 12 axe passes on one page are heavy; a loaded Windows CI/desktop can exceed the default 45s timeout.
  test.setTimeout(120_000);
  // 12 axe passes on one page are heavy; a loaded Windows CI/desktop can exceed the default 45s timeout.
  test.setTimeout(120_000);
  test("书架/欢迎/对话/审批/Inspector/移动端 12 次 axe 稳态；浅深主题、长标题与界面基调", async ({
    page,
    request,
  }) => {
    const errors = watchPageErrors(page);
    await importBook(request, LONG_BOOK_TITLE);
    await page.goto("/");
    await expect(page.locator("#bookshelf-main")).toBeVisible();
    await expectNoHorizontalOverflow(page);
    const shelfBook = page.getByRole("button", { name: `打开《${LONG_BOOK_TITLE}》` });
    await expect(shelfBook).toBeVisible();
    const shelfTitle = shelfBook.locator("span.truncate").first();
    await expect(shelfTitle).toHaveText(LONG_BOOK_TITLE);
    expect(await shelfTitle.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expectNoSeriousAxe(page); // 1 书架（深色）
    await page.getByRole("button", { name: "切换到浅色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe(
      "rgb(250, 250, 249)",
    );
    await expectNoSeriousAxe(page); // 2 书架（浅色）
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect(shelfBook).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    await expectNoHorizontalOverflow(page);
    expect(await shelfTitle.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
    await page.setViewportSize({ width: 1280, height: 720 });

    await shelfBook.click();
    const welcome = page.getByTestId("welcome");
    await expect(welcome).toBeVisible();
    const brand = page.locator("aside.sidebar-canvas").getByTitle(LONG_BOOK_TITLE);
    await expect(brand).toBeVisible();
    expect(await brand.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
    await expect(welcome.getByRole("heading", { name: "开始对话" })).toBeVisible();
    await expect(welcome.getByRole("button")).toHaveCount(3);
    const headingSize = await welcome
      .locator("h1")
      .evaluate((element) => Number.parseFloat(getComputedStyle(element).fontSize));
    expect(headingSize).toBeLessThan(24);
    for (const banned of BANNED_COPY) {
      await expect(page.locator("body")).not.toContainText(banned);
    }
    expect(await page.locator(".brand-mark, .welcome-grid").count()).toBe(0);
    expect(
      await page.locator(".chat-canvas").evaluate((el) => getComputedStyle(el).backgroundImage),
    ).toBe("none");
    expect(
      await page
        .locator(".sidebar-canvas")
        .first()
        .evaluate((el) => getComputedStyle(el).backgroundImage),
    ).toBe("none");
    const accent = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--accent").trim().toLowerCase(),
    );
    expect(accent).not.toBe("#d6b276");
    await expectNoSeriousAxe(page); // 3 书内欢迎（浅色）

    await page.getByRole("button", { name: "切换到深色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    for (const quiet of ["空闲", "事件", "上下文"]) {
      await expect(page.locator(".topbar")).not.toContainText(quiet);
    }
    await expect(page.locator(".composer-dock")).not.toContainText("审批");
    await expect(page.locator(".sidebar-canvas").first()).not.toContainText("事件");
    await expect(page.locator(".sidebar-canvas").first()).not.toContainText("无账号");
    await expectNoSeriousAxe(page); // 4 书内欢迎（深色）

    await sendMessage(page, LONG_PROMPT);
    await expect(page.getByRole("heading", { name: "已收到" })).toBeVisible({ timeout: 15_000 });
    const assistant = page.locator("article.message.assistant:not(.streaming)").last();
    await expect(assistant).toContainText("本地工作台示例回复", { timeout: 15_000 });
    await waitForIdle(page);
    const topbarTitle = page.locator(".topbar h1");
    await expect(topbarTitle).toHaveAttribute("title", /^请帮我梳理一份非常长的本地材料/);
    const sessionTitle = (await topbarTitle.getAttribute("title")) ?? "";
    expect(sessionTitle.endsWith("…")).toBe(true);
    expect(LONG_PROMPT.startsWith(sessionTitle.slice(0, -1))).toBe(true);
    expect(await topbarTitle.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
    const activeRow = page.locator('.sidebar-canvas .session-item[aria-current="page"]');
    await expect(activeRow).toBeVisible();
    const sidebarTitle = activeRow.locator(".session-title");
    await expect(sidebarTitle).toHaveText(sessionTitle);
    expect(await sidebarTitle.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
    await expectNoHorizontalOverflow(page);
    await expect(assistant.locator(".code-block")).toBeVisible();
    await expect(assistant.locator(".code-block-lang")).toHaveText("python");
    await expect(assistant.locator(".md-table-wrap table")).toBeVisible();
    await expect(assistant.locator("blockquote")).toContainText("以上内容由本地示例模型生成");
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    await expect(page.locator(".topbar")).not.toContainText("空闲");
    await expect(assistant.locator("header")).not.toContainText("Harness");
    await expect(assistant).not.toContainText("字符");
    expect(await page.locator("article.message .brand-mark").count()).toBe(0);
    await expectNoSeriousAxe(page); // 5 对话（深色）

    await page.getByRole("button", { name: "选择模型，当前 fixture / fixture-markdown" }).click();
    await expect(
      page.getByRole("radio", { name: "当前模型 fixture / fixture-markdown" }),
    ).toHaveAttribute("aria-checked", "true");
    await page.getByRole("radio", { name: "切换模型到 fixture-alt / fixture-backup" }).click();
    await expect(
      page.getByRole("button", { name: "选择模型，当前 fixture-alt / fixture-backup" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "切换到浅色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    const codeBackground = await page
      .locator(".code-block")
      .first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(codeBackground).not.toBe("rgb(250, 250, 249)");
    await expectNoSeriousAxe(page); // 6 对话（浅色）

    await sendMessage(page, "请保存一条笔记");
    const dock = page.locator(".approval-dock");
    await expect(dock).toBeVisible({ timeout: 15_000 });
    await expect(dock).toContainText("非只读");
    await expect(dock).toContainText("幂等");
    await expectNoSeriousAxe(page); // 7 审批（浅色）

    await page.getByRole("button", { name: "切换到深色主题" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expectNoSeriousAxe(page); // 8 审批（深色）

    await page.getByRole("button", { name: "打开运行状态" }).click();
    const inspector = page.getByTestId("inspector-panel");
    await expect(inspector.getByRole("heading", { name: "运行状态" })).toBeVisible();
    await expect(inspector).toContainText("网页审批");
    await expectNoSeriousAxe(page); // 9 Inspector（深色）
    await inspector.getByRole("button", { name: "关闭运行状态" }).click();
    await expect(inspector).toHaveCount(0);

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(dock).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await expectNoSeriousAxe(page); // 10 移动端审批（深色）
    await page.getByRole("button", { name: "打开会话列表" }).click();
    const drawer = page.getByRole("dialog");
    await expect(drawer).toBeVisible();
    await expectNoSeriousAxe(page); // 11 移动端抽屉（深色）
    await drawer.getByRole("button", { name: "关闭会话列表" }).click();
    await expect(drawer).toBeHidden();

    const allow = page.getByRole("button", { name: "允许一次" });
    await allow.scrollIntoViewIfNeeded();
    await allow.click();
    await expect(page.locator("article.message.assistant:not(.streaming)").last()).toContainText(
      "已保存。",
      { timeout: 15_000 },
    );
    await waitForIdle(page);
    await expect(page.locator(".topbar [role=status]")).toHaveCount(0);
    await expect(page.locator(".topbar")).not.toContainText("空闲");
    await expect(page.locator(COMPOSER)).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await expectNoSeriousAxe(page); // 12 允许后空闲（移动端，深色）
    await page.getByRole("button", { name: "打开会话列表" }).click();
    await expect(drawer).toBeVisible();
    await drawer.getByRole("button", { name: "新对话" }).click();
    await expect(drawer).toBeHidden();
    await expect(welcome).toBeVisible();
    await expect(welcome).toContainText(LONG_BOOK_TITLE);
    await expectNoHorizontalOverflow(page);
    expect(errors).toEqual([]);
  });
});
