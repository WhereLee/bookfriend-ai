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
});
