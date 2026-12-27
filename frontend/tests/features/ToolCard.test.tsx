import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ToolCard } from "@/components/tool/ToolCard";

import { makePresentation } from "../support/factories";

describe("ToolCard", () => {
  it("renders completed calls as quiet collapsed rows with a call summary", () => {
    const rendered = render(
      <ToolCard
        presentation={makePresentation({
          name: "search_text",
          arguments: { query: "郭靖 帮助" },
          sideEffects: { readOnly: true, idempotent: true },
          callView: { title: "搜索正文" },
          status: "done",
        })}
      />,
    );
    const row = rendered.container.querySelector(".tool-card");
    expect(row).toHaveAttribute("data-status", "done");
    expect(screen.getByRole("button", { name: /搜索正文/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByText("搜索正文")).toBeInTheDocument();
    expect(screen.getByText("郭靖 帮助")).toBeInTheDocument();
    expect(screen.queryByText("只读")).toBeNull();
    expect(screen.queryByText("调用")).toBeNull();
  });

  it("keeps running rows collapsed until asked and expands errors automatically", () => {
    const rendered = render(
      <ToolCard
        presentation={makePresentation({
          status: "running",
          arguments: { query: "郭靖" },
          callView: { title: "搜索正文" },
        })}
      />,
    );
    expect(screen.getByRole("button", { name: /搜索正文/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByText("运行中")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /搜索正文/ }));
    expect(screen.getByRole("button", { name: /搜索正文/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByText("等待工具结果…")).toBeInTheDocument();

    rendered.rerender(
      <ToolCard
        presentation={makePresentation({
          status: "error",
          arguments: { query: "郭靖" },
          callView: { title: "搜索正文" },
          error: { code: "TOOL_FAILED", message: "搜索失败" },
        })}
      />,
    );
    expect(screen.getByRole("button", { name: /搜索正文/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByText("搜索失败")).toBeInTheDocument();
  });

  it("renders aborted tools as a quiet stopped row without raw error codes", () => {
    const rendered = render(
      <ToolCard
        presentation={makePresentation({
          name: "search_text",
          arguments: { query: "弹指神通" },
          sideEffects: { readOnly: true, idempotent: true },
          callView: { title: "搜索正文" },
          status: "error",
          error: { code: "TOOL_ABORTED", message: 'tool "search_text" was aborted' },
          resultText: 'Error: tool "search_text" was aborted',
        })}
      />,
    );
    const row = rendered.container.querySelector(".tool-card");
    expect(row).toHaveAttribute("data-status", "aborted");
    expect(screen.getByRole("button", { name: /搜索正文/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByText("已停止")).toBeInTheDocument();
    expect(rendered.container.textContent).not.toContain("TOOL_ABORTED");
    expect(rendered.container.textContent).not.toContain("was aborted");
    fireEvent.click(screen.getByRole("button", { name: /搜索正文/ }));
    expect(screen.getByText("已手动停止，本轮没有执行完这次工具调用。")).toBeInTheDocument();
    expect(screen.queryByText("失败")).toBeNull();
    expect(screen.queryByText("调用")).toBeNull();
    expect(screen.queryByText("结果")).toBeNull();
  });

  it("auto-opens approvals and folds smoothly when the call completes", () => {
    const base = makePresentation({
      status: "running",
      arguments: { text: "E2E 笔记" },
      callView: { title: "保存笔记" },
      sideEffects: { readOnly: false, idempotent: true },
    });
    const rendered = render(<ToolCard presentation={base} approvalPending />);
    expect(screen.getByRole("button", { name: /保存笔记/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByText("等待审批后执行。")).toBeInTheDocument();

    rendered.rerender(
      <ToolCard presentation={{ ...base, status: "done", resultText: "saved: E2E 笔记" }} />,
    );
    const toggle = screen.getByRole("button", { name: /保存笔记/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    const body = rendered.container.querySelector(".tool-card-body");
    expect(body).toHaveAttribute("data-open", "false");
    expect(body).toHaveTextContent("saved: E2E 笔记");
  });

  it("renders approval rejection as a quiet decision without technical error details", () => {
    const rendered = render(
      <ToolCard
        presentation={makePresentation({
          name: "save_note",
          arguments: { text: "E2E 笔记" },
          sideEffects: { readOnly: false, idempotent: true },
          status: "error",
          error: {
            name: "ApprovalError",
            code: "APPROVAL_REJECTED",
            message: 'tool "save_note" approval was rejected',
          },
          resultText: 'Error: tool "save_note" approval was rejected',
        })}
      />,
    );
    const card = rendered.container.querySelector(".tool-card") as HTMLElement;
    expect(card).toHaveAttribute("data-status", "rejected");
    expect(card).toHaveClass("tool-rejected");
    expect(card).not.toHaveClass("tool-error");
    expect(card).not.toHaveClass("tool-awaiting");
    expect(card.querySelector(".text-danger")).toBeNull();
    expect(screen.getByText("已拒绝")).toBeVisible();
    expect(screen.queryByText("失败")).toBeNull();
    expect(card.textContent).not.toContain("APPROVAL_REJECTED");
    expect(card.textContent).not.toMatch(/approval\s+(was\s+)?rejected/i);
    const toggle = screen.getByRole("button", { name: /save_note/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("已拒绝本次工具调用，未执行。")).toBeInTheDocument();
    expect(screen.queryByText("失败")).toBeNull();
    expect(screen.queryByText("调用")).toBeNull();
    expect(screen.queryByText("结果")).toBeNull();
    expect(card.textContent).not.toContain("APPROVAL_REJECTED");
    expect(card.textContent).not.toMatch(/approval\s+(was\s+)?rejected/i);
    rendered.unmount();

    // 调用方显式 defaultOpen 时按既有约定展开，但内容仍只有中文说明。
    const explicit = render(
      <ToolCard
        presentation={makePresentation({
          status: "error",
          error: { code: "APPROVAL_REJECTED", message: "approval rejected" },
          resultText: "approval rejected",
        })}
        defaultOpen
      />,
    );
    expect(explicit.getByRole("button", { name: /save_note/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(explicit.getByText("已拒绝本次工具调用，未执行。")).toBeInTheDocument();
    expect(explicit.container.textContent).not.toContain("approval rejected");
    expect(explicit.container.textContent).not.toContain("失败");
  });

  it("keeps ordinary tool errors loud with failure status, code and message", () => {
    const message = "工具执行出错，请查看日志。";
    for (const code of ["TOOL_ERROR", "INVALID_ARGS", "APPROVAL_UNAVAILABLE", "TIMEOUT"]) {
      const rendered = render(
        <ToolCard
          presentation={makePresentation({
            name: "search_text",
            arguments: { query: "郭靖" },
            sideEffects: { readOnly: true, idempotent: true },
            callView: { title: "搜索正文" },
            status: "error",
            error: { name: "ToolError", code, message },
            resultText: message,
          })}
        />,
      );
      const card = rendered.container.querySelector(".tool-card") as HTMLElement;
      expect(card).toHaveAttribute("data-status", "error");
      expect(card).toHaveClass("tool-error");
      expect(card).not.toHaveClass("tool-rejected");
      expect(screen.getByRole("button", { name: /搜索正文/ })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
      const status = card.querySelector(".tool-status") as HTMLElement;
      expect(status).toHaveTextContent("失败");
      expect(status).toHaveClass("text-danger");
      expect(card).toHaveTextContent(code);
      expect(card).toHaveTextContent(message);
      expect(screen.getByText(code)).toBeInTheDocument();
      rendered.unmount();
    }
  });
});
