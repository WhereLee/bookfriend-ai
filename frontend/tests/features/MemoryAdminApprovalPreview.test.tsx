import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { PendingApproval } from "@/api/types";
import { ApprovalTray } from "@/components/tool/ApprovalTray";
import { makeApproval } from "../support/factories";

// 契约锚点：docs/memory-admin-architecture.md §2.4 / §6 记忆管理写操作审批预览。
function renderSingleApproval(overrides: Partial<PendingApproval>) {
  const onResolve = vi.fn();
  render(
    <ApprovalTray
      approvals={[makeApproval(overrides)]}
      presentations={[]}
      busyIds={new Set()}
      onResolve={onResolve}
    />,
  );
  return { onResolve };
}

function previewText(): string {
  const preview = screen.getByTestId("memory-approval-preview");
  const clone = preview.cloneNode(true) as HTMLElement;
  // 主视图文本：排除原始参数区与默认收起的 <details> 内容。
  clone
    .querySelectorAll(".approval-args, pre, details:not([open])")
    .forEach((node) => node.remove());
  return (clone.textContent ?? "").replace(/\s+/g, " ").trim();
}

function expectRawArgsCollapsed(): void {
  const rawArgs = document.querySelector(".approval-args");
  expect(rawArgs).not.toBeNull();
  const details = rawArgs?.closest("details");
  expect(details).not.toBeNull();
  expect(details).not.toHaveAttribute("open");
}

describe("memory admin approval preview", () => {
  it("shows a Chinese structured preview for update_memory_page", async () => {
    const user = userEvent.setup();
    const { onResolve } = renderSingleApproval({
      id: "apr_update",
      callId: "call-update",
      toolName: "update_memory_page",
      arguments: {
        page_id: "mem_x",
        base_version: 3,
        title: "新标题",
        summary: "新摘要",
        body_markdown: "新正文内容",
        importance: 4,
        reason: "记偏了",
      },
    });
    expect(document.querySelector(".approval-tool")).toHaveTextContent("修改记忆页");
    expect(document.querySelector(".tool-name")).toHaveTextContent("update_memory_page");
    expect(screen.getByTestId("memory-approval-preview")).toBeInTheDocument();
    const text = previewText();
    expect(text).toMatch(/[\u4e00-\u9fff]/);
    for (const value of ["mem_x", "新标题", "新摘要", "新正文内容", "记偏了"]) {
      expect(text).toContain(value);
    }
    expect(text).toMatch(/版本\D{0,6}3/);
    expect(text).toMatch(/重要度\D{0,6}4/);
    expect(text).toContain("原因");
    expect(text).not.toContain('"page_id"');
    expect(text).not.toContain('"base_version"');
    expect(text).not.toContain('"reason"');
    expectRawArgsCollapsed();

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_update", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_update", "reject");
  });

  it("shows a Chinese structured preview for merge_memory_pages", async () => {
    const user = userEvent.setup();
    const { onResolve } = renderSingleApproval({
      id: "apr_merge",
      callId: "call-merge",
      toolName: "merge_memory_pages",
      arguments: {
        target_page_id: "mem_t",
        page_ids: ["mem_t", "mem_s"],
        versions: [
          { pageId: "mem_t", version: 2 },
          { pageId: "mem_s", version: 4 },
        ],
        title: "合并后的标题",
        summary: "合并后的摘要",
        body_markdown: "合并后的正文",
        importance: 5,
        reason: "两条记忆重复了",
      },
    });
    expect(document.querySelector(".approval-tool")).toHaveTextContent("合并记忆页");
    expect(document.querySelector(".tool-name")).toHaveTextContent("merge_memory_pages");
    const text = previewText();
    for (const value of ["mem_t", "mem_s", "合并后的标题", "两条记忆重复了"]) {
      expect(text).toContain(value);
    }
    expect(text).toContain("原因");
    expect(text).toMatch(/可恢复|遗忘/);
    expect(text).not.toContain('"target_page_id"');
    expect(text).not.toContain('"page_ids"');
    expect(text).not.toContain('"versions"');

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_merge", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_merge", "reject");
  });

  it("shows a Chinese structured preview for retire_memory_page", async () => {
    const user = userEvent.setup();
    const { onResolve } = renderSingleApproval({
      id: "apr_retire",
      callId: "call-retire",
      toolName: "retire_memory_page",
      arguments: { page_id: "mem_x", base_version: 3, reason: "不想再提起这件事" },
    });
    expect(document.querySelector(".approval-tool")).toHaveTextContent("遗忘记忆页");
    expect(document.querySelector(".tool-name")).toHaveTextContent("retire_memory_page");
    const text = previewText();
    for (const value of ["mem_x", "不想再提起这件事"]) {
      expect(text).toContain(value);
    }
    expect(text).toMatch(/版本\D{0,6}3/);
    expect(text).toContain("原因");
    expect(text).toMatch(/可恢复|恢复/);
    expect(text).not.toContain('"page_id"');

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_retire", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_retire", "reject");
  });

  it("shows a Chinese structured preview for restore_memory_page", async () => {
    const user = userEvent.setup();
    const { onResolve } = renderSingleApproval({
      id: "apr_restore",
      callId: "call-restore",
      toolName: "restore_memory_page",
      arguments: { page_id: "mem_x", base_version: 2, reason: "又想起来了" },
    });
    expect(document.querySelector(".approval-tool")).toHaveTextContent("恢复记忆页");
    expect(document.querySelector(".tool-name")).toHaveTextContent("restore_memory_page");
    const text = previewText();
    for (const value of ["mem_x", "又想起来了"]) {
      expect(text).toContain(value);
    }
    expect(text).toMatch(/版本\D{0,6}2/);
    expect(text).toContain("原因");
    expect(text).not.toContain('"page_id"');

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_restore", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_restore", "reject");
  });

  it("shows a Chinese structured preview for revert_memory_page", async () => {
    const user = userEvent.setup();
    const { onResolve } = renderSingleApproval({
      id: "apr_revert",
      callId: "call-revert",
      toolName: "revert_memory_page",
      arguments: {
        page_id: "mem_x",
        base_version: 5,
        target_version: 2,
        reason: "改错了，回退",
      },
    });
    expect(document.querySelector(".approval-tool")).toHaveTextContent("回退记忆页");
    expect(document.querySelector(".tool-name")).toHaveTextContent("revert_memory_page");
    const text = previewText();
    for (const value of ["mem_x", "改错了，回退"]) {
      expect(text).toContain(value);
    }
    expect(text).toMatch(/版本\D{0,6}5/);
    expect(text).toMatch(/版本\D{0,6}2/);
    expect(text).toContain("原因");
    expect(text).toMatch(/恢复/);
    expect(text).toMatch(/标题.*摘要.*正文/);
    expect(text).not.toContain('"target_version"');

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_revert", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_revert", "reject");
  });

  it("shows Chinese structured previews for memory point write tools", () => {
    renderSingleApproval({
      id: "apr_pt_update",
      callId: "call-pt-update",
      toolName: "update_memory_point",
      arguments: {
        point_id: "pt_001",
        base_version: 2,
        content: "修改后的记忆点内容",
        importance: 4,
        reason: "记偏了",
      },
    });
    expect(document.querySelector(".approval-tool")).toHaveTextContent("修改记忆点");
    const updateText = previewText();
    for (const value of ["pt_001", "修改后的记忆点内容", "记偏了"]) {
      expect(updateText).toContain(value);
    }
    expect(updateText).toMatch(/版本\D{0,6}2/);
    expect(updateText).toMatch(/重要度\D{0,6}4/);
    expect(updateText).not.toContain('"point_id"');
  });

  it("shows Chinese structured previews for retire/restore/revert memory point", () => {
    for (const [toolName, title, extraArgs, expectedText] of [
      ["retire_memory_point", "遗忘记忆点", {}, /可恢复|恢复/],
      ["restore_memory_point", "恢复记忆点", {}, /恢复/],
      ["revert_memory_point", "回退记忆点", { target_version: 1 }, /内容|重要度/],
    ] as const) {
      const { unmount } = render(
        <ApprovalTray
          approvals={[
            makeApproval({
              id: `apr_${toolName}`,
              callId: `call-${toolName}`,
              toolName,
              arguments: {
                point_id: "pt_002",
                base_version: 3,
                reason: "读者要求",
                ...extraArgs,
              },
            }),
          ]}
          presentations={[]}
          busyIds={new Set()}
          onResolve={vi.fn()}
        />,
      );
      expect(document.querySelector(".approval-tool")).toHaveTextContent(title);
      const text = previewText();
      expect(text).toContain("pt_002");
      expect(text).toContain("读者要求");
      expect(text).toMatch(/版本\D{0,6}3/);
      expect(text).toMatch(expectedText);
      unmount();
    }
  });

  it("keeps save_note approval rendering unchanged", async () => {
    const user = userEvent.setup();
    const { onResolve } = renderSingleApproval({
      id: "apr_note",
      callId: "call-note",
      toolName: "save_note",
      arguments: { text: "E2E 笔记" },
    });
    expect(screen.queryByTestId("memory-approval-preview")).not.toBeInTheDocument();
    expect(document.querySelector(".approval-tool")).toHaveTextContent("save_note");
    const rawArgs = document.querySelector(".approval-args");
    expect(rawArgs).not.toBeNull();
    expect(rawArgs).toBeVisible();
    expect(rawArgs).toHaveTextContent("E2E 笔记");

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_note", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_note", "reject");
  });

  it("keeps save_memory approval rendering unchanged", () => {
    renderSingleApproval({
      id: "apr_memory",
      callId: "call-memory",
      toolName: "save_memory",
      arguments: {
        content: "我读武侠最看重人物动机自洽",
        scope: "user",
        title: "读武侠偏好",
      },
    });
    expect(screen.queryByTestId("memory-approval-preview")).not.toBeInTheDocument();
    expect(document.querySelector(".approval-tool")).toHaveTextContent("save_memory");
    const rawArgs = document.querySelector(".approval-args");
    expect(rawArgs).not.toBeNull();
    expect(rawArgs).toBeVisible();
    expect(rawArgs).toHaveTextContent("我读武侠最看重人物动机自洽");
  });
});
