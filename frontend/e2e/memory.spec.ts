import { expect, test } from "@playwright/test";

import { expectNoSeriousAxe, watchPageErrors } from "./helpers";

test.describe("书友记忆管理", () => {
  test("从书架打开记忆管理，查看并确认一条记忆", async ({ page, request }) => {
    const errors = watchPageErrors(page);
    const created = await request.post("/api/memory/items", {
      data: {
        kind: "prospective",
        scopeKind: "global",
        content: "下次继续聊郭靖的选择",
        title: "待续话题",
      },
    });
    expect(created.ok()).toBe(true);
    const createdBody = (await created.json()) as { item: { id: string; status: string } };
    expect(createdBody.item.status).toBe("active");

    await page.goto("/");
    await expect(page.locator("#bookshelf-main")).toBeVisible();
    await page.getByRole("button", { name: "记忆", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("记忆管理")).toBeVisible();
    const row = dialog.getByRole("button", { name: /下次继续聊郭靖的选择/ });
    await expect(row).toBeVisible();
    await row.click();
    await expect(dialog.getByLabel("记忆正文")).toHaveValue("下次继续聊郭靖的选择");
    await expectNoSeriousAxe(page);
    await dialog.getByRole("button", { name: "确认", exact: true }).click();
    await expect(page.getByText("已确认这条记忆")).toBeVisible();
    await expect
      .poll(async () => {
        const response = await request.get(`/api/memory/items/${createdBody.item.id}`);
        return ((await response.json()) as { item: { status: string } }).item.status;
      })
      .toBe("confirmed");
    await expect(dialog.getByRole("button", { name: "确认", exact: true })).toHaveCount(0);
    expect(errors).toEqual([]);
  });
});
