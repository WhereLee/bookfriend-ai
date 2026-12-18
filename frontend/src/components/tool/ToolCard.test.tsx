import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makePresentation } from "@/test/factories";

import { ToolCard } from "./ToolCard";

describe("ToolCard", () => {
  it("keeps completed cards collapsed and expands to reveal call, result and meta", async () => {
    const user = userEvent.setup();
    render(
      <ToolCard
        presentation={makePresentation({
          callView: {
            title: "保存笔记",
            card: "generic",
            raw_input: { text: "hello" },
            locations: [{ path: "notes.md", line: 3 }],
          },
          resultView: {
            title: "已保存",
            card: "generic",
            content: [{ type: "text", text: "saved: hello" }],
          },
          resultText: "saved: hello",
          meta: { fixture: true },
        })}
      />,
    );
    expect(screen.getByText("保存笔记")).toBeInTheDocument();
    expect(screen.getByText("完成")).toBeInTheDocument();
    expect(screen.queryByText("已保存")).toBeNull();
    const header = screen.getByRole("button", { name: /保存笔记/ });
    expect(header).toHaveAttribute("aria-expanded", "false");
    await user.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("已保存")).toBeInTheDocument();
    expect(screen.getByText("saved: hello")).toBeInTheDocument();
    expect(screen.getByText("notes.md:3")).toBeInTheDocument();
    expect(screen.getByText("元数据")).toBeInTheDocument();
  });

  it("auto-expands running, awaiting-approval and error states", () => {
    const { rerender } = render(
      <ToolCard
        presentation={makePresentation({
          status: "running",
          callView: { title: "读取文件", raw_input: { path: "a.md" } },
        })}
      />,
    );
    expect(screen.getByText("运行中")).toBeInTheDocument();
    expect(screen.getByText("等待工具结果…")).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={makePresentation({
          status: "running",
          callView: { title: "保存笔记" },
          resultText: "",
        })}
        approvalPending
      />,
    );
    expect(screen.getByText("等待审批")).toBeInTheDocument();
    expect(screen.getByText(/该调用正在等待你的审批/)).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={makePresentation({
          status: "error",
          name: "save_note",
          callView: null,
          resultView: null,
          error: { name: "ApprovalError", code: "APPROVAL_REJECTED", message: "approval rejected" },
          resultText: "approval rejected",
        })}
      />,
    );
    expect(screen.getAllByText("失败").length).toBeGreaterThan(0);
    expect(screen.getByText("APPROVAL_REJECTED")).toBeInTheDocument();
    expect(screen.getAllByText("approval rejected").length).toBeGreaterThan(0);
    expect(screen.getAllByText("save_note")).toHaveLength(1);
  });

  it("collapses when a running tool completes and re-expands if it fails", () => {
    const running = makePresentation({
      status: "running",
      callView: { title: "保存笔记" },
    });
    const { rerender } = render(<ToolCard presentation={running} />);
    expect(screen.getByText("等待工具结果…")).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={{
          ...running,
          status: "done",
          resultView: { card: "generic", content: [{ type: "text", text: "saved" }] },
          resultText: "saved",
        }}
      />,
    );
    expect(screen.queryByText("等待工具结果…")).toBeNull();
    expect(screen.queryByText("saved")).toBeNull();

    rerender(
      <ToolCard
        presentation={{
          ...running,
          status: "error",
          error: { code: "FAILED", message: "执行失败" },
        }}
      />,
    );
    expect(screen.getByText("执行失败")).toBeInTheDocument();
  });

  it("renders custom diff, terminal, read, search and web result views", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const { rerender } = render(
      <ToolCard
        presentation={makePresentation({
          callView: {
            title: "编辑文件",
            card: "diff",
            diffs: [{ path: "a.txt", old_text: "old", new_text: "new" }],
          },
          resultView: {
            card: "diff",
            title: "已修改",
            diffs: [{ path: "a.txt", old_text: "old", new_text: "new" }],
          },
        })}
        defaultOpen
      />,
    );
    expect(screen.getAllByText("a.txt", { selector: ".diff-path" })).toHaveLength(2);
    expect(screen.getAllByText("- old")).toHaveLength(2);
    expect(screen.getAllByText("+ new")).toHaveLength(2);

    rerender(
      <ToolCard
        presentation={makePresentation({
          callView: { title: "运行命令", card: "terminal", description: "pytest -q", cwd: "/repo" },
          resultView: { card: "terminal", output: "3 passed", exit_code: 0 },
        })}
        defaultOpen
      />,
    );
    expect(screen.getByText("pytest -q")).toBeInTheDocument();
    expect(screen.getByText("cwd: /repo")).toBeInTheDocument();
    expect(screen.getByText("3 passed")).toBeInTheDocument();
    expect(screen.getByText("exit 0")).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={makePresentation({
          callView: { title: "读取文件", card: "read", raw_input: { path: "notes.md" } },
          resultView: {
            card: "read",
            path: "notes.md",
            lines: [
              { number: 1, text: "第一行" },
              { number: 10, text: "第十行" },
            ],
          },
        })}
        defaultOpen
      />,
    );
    expect(screen.getByText(/1\s+第一行/)).toBeInTheDocument();
    expect(screen.getByText(/10\s+第十行/)).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={makePresentation({
          callView: { title: "搜索", card: "search", raw_input: { query: "todo" } },
          resultView: {
            card: "search",
            shape: "matches",
            matches: [{ path: "src/a.ts", matches: [{ line_number: 2, line: "// todo" }] }],
          },
        })}
        defaultOpen
      />,
    );
    expect(screen.getByText("src/a.ts")).toBeInTheDocument();
    expect(screen.getByText("2: // todo")).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={makePresentation({
          callView: { title: "打开网页", card: "web", raw_input: { url: "https://example.com" } },
          resultView: {
            card: "web",
            url: "https://example.com",
            content: [{ type: "text", text: "页面正文" }],
          },
        })}
        defaultOpen
      />,
    );
    const link = screen.getByRole("link", { name: /https:\/\/example\.com/ });
    expect(link).toHaveAttribute("href", "https://example.com");
    expect(screen.getByText("页面正文")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /复制工具结果/ }));
    expect(writeText).toHaveBeenCalled();
  });

  it("shows truncation, spill path and unsafe web URLs safely", () => {
    const { rerender } = render(
      <ToolCard
        presentation={makePresentation({
          callView: { title: "读取大文件", card: "generic", raw_input: { path: "big.txt" } },
          resultView: { card: "generic", content: [{ type: "text", text: "截断后的内容" }] },
          truncated: true,
          originalTokens: 5000,
          omittedChars: 12_345,
          spillPath: "data/artifacts/big.txt",
        })}
        defaultOpen
      />,
    );
    expect(screen.getByText(/输出超出内联预算，已截断/)).toBeInTheDocument();
    expect(screen.getByText(/原始约 5000 tokens/)).toBeInTheDocument();
    expect(screen.getByText(/省略 12345 字符/)).toBeInTheDocument();
    expect(screen.getByText(/完整输出：data\/artifacts\/big\.txt/)).toBeInTheDocument();

    rerender(
      <ToolCard
        presentation={makePresentation({
          callView: { title: "网页", card: "web" },
          resultView: { card: "web", url: "javascript:alert(1)" },
        })}
        defaultOpen
      />,
    );
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("javascript:alert(1)")).toBeInTheDocument();
  });
});
