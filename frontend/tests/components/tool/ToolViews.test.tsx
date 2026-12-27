import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ToolCallView, ToolResultView } from "@/api/types";
import { ApprovalTray } from "@/components/tool/ApprovalTray";
import { ToolCard } from "@/components/tool/ToolCard";
import { CallViewBody, ResultViewBody } from "@/components/tool/ToolViews";
import { makeApproval, makePresentation } from "../../support/factories";
const asCall = (view: Record<string, unknown>) => view as unknown as ToolCallView;
const asResult = (view: Record<string, unknown>) => view as unknown as ToolResultView;
const presentation = (overrides: Parameters<typeof makePresentation>[0] = {}) =>
  makePresentation({ callId: "c-default", status: "done", ...overrides });
describe("F2 tool views and approval UI", () => {
  it("ResultViewBody renders every card kind, folds unknown and never injects raw HTML", () => {
    const kinds: Array<[Record<string, unknown>, string]> = [
      [
        {
          card: "diff",
          diffs: [{ path: "a.ts", old_text: "old", new_text: "new" }],
          locations: [{ path: "a.ts", line: 2 }],
        },
        "- old",
      ],
      [
        { card: "terminal", output: "hello out", exit_code: 0, signal: "SIGTERM" },
        "exit 0 · signal SIGTERM",
      ],
      [{ card: "read", path: "x.md", lines: [{ number: 12, text: "twelve" }] }, "12  twelve"],
      [
        {
          card: "search",
          shape: "matches",
          matches: [{ path: "src/a.ts", matches: [{ line_number: 3, line: "hit" }] }],
        },
        "3: hit",
      ],
      [
        {
          card: "web",
          url: "https://example.com/doc",
          content: [{ type: "text", text: "page body" }],
        },
        "page body",
      ],
    ];
    for (const [view, expected] of kinds) {
      const rendered = render(<ResultViewBody view={asResult(view)} />);
      expect(rendered.container.textContent).toContain(expected);
      rendered.unmount();
    }
    const web = render(<ResultViewBody view={asResult(kinds[4]![0])} />);
    const link = web.getByRole("link", { name: /https:\/\/example\.com\/doc/ });
    expect([
      link.getAttribute("href"),
      link.getAttribute("target"),
      link.getAttribute("rel"),
    ]).toEqual(["https://example.com/doc", "_blank", "noopener noreferrer"]);
    web.unmount();
    const unsafe = render(
      <ResultViewBody view={asResult({ card: "web", url: "javascript:alert(1)" })} />,
    );
    expect(unsafe.container.querySelector("a")).toBeNull();
    expect(unsafe.getByText("javascript:alert(1)")).toBeInTheDocument();
    unsafe.unmount();
    const html = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
    const raw = render(
      <ResultViewBody
        view={asResult({
          card: "custom",
          content: [{ type: "text", text: html }],
          locations: [{ path: "notes.md", line: null }],
        })}
      />,
    );
    expect(raw.container.querySelector("img,script")).toBeNull();
    expect(raw.container.querySelector("pre.tool-pre")?.textContent).toBe(html);
    raw.unmount();
    expect(render(<ResultViewBody view={asResult({ card: "weird" })} />).container.innerHTML).toBe(
      "",
    );
  });
  it("CallViewBody renders diff/terminal/generic, folds unknown and falls back to args", () => {
    const diff = render(
      <CallViewBody
        callView={asCall({
          card: "diff",
          diffs: [{ path: "f.ts", old_text: "a", new_text: "b" }],
          locations: [{ path: "f.ts", line: 3 }],
        })}
        args={{}}
      />,
    );
    expect(diff.container.textContent).toContain("- a");
    diff.unmount();
    const terminal = render(
      <CallViewBody
        callView={asCall({ card: "terminal", description: "echo hi", cwd: "/work" })}
        args={{}}
      />,
    );
    expect(terminal.container.textContent).toContain("echo hi");
    terminal.unmount();
    const html = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
    const raw = render(
      <CallViewBody
        callView={asCall({
          card: "custom",
          raw_input: { p: 1 },
          content: [{ type: "text", text: html }],
        })}
        args={{}}
      />,
    );
    expect(raw.container.querySelectorAll("pre.tool-pre")[0]?.textContent).toContain('"p": 1');
    expect(raw.container.querySelectorAll("pre.tool-pre")[1]?.textContent).toBe(html);
    expect(raw.container.querySelector("img,script")).toBeNull();
    raw.unmount();
    expect(
      render(<CallViewBody callView={null} args={{ x: 1 }} />).container.textContent,
    ).toContain('"x": 1');
    expect(
      render(<CallViewBody callView={undefined} args="plain args" />).container.textContent,
    ).toContain("plain args");
  });
  it("ToolCard expands for details, auto-reveals states, truncates safely and copies results", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const first = render(
      <ToolCard
        presentation={presentation({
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
    expect(first.queryByText("已保存")).toBeNull();
    const header = first.getByRole("button", { name: /保存笔记/ });
    await user.click(header);
    expect(first.getByText("已保存")).toBeInTheDocument();
    await user.click(first.getByRole("button", { name: /复制工具结果/ }));
    expect(writeText).toHaveBeenCalledWith("saved: hello");
    first.unmount();
    // 契约：审批拒绝是用户的正常决定，默认折叠、状态安静显示“已拒绝”，不暴露技术错误。
    const rejected = render(
      <ToolCard
        presentation={presentation({
          status: "error",
          callView: { title: "保存笔记", card: "generic", raw_input: { text: "E2E 笔记" } },
          resultView: null,
          error: {
            name: "ApprovalError",
            code: "APPROVAL_REJECTED",
            message: 'tool "save_note" approval was rejected',
          },
          resultText: 'Error: tool "save_note" approval was rejected',
        })}
      />,
    );
    const rejectedCard = rejected.container.querySelector(".tool-card") as HTMLElement;
    expect(rejectedCard).toHaveAttribute("data-status", "rejected");
    expect(rejectedCard).not.toHaveClass("tool-error");
    expect(rejectedCard).not.toHaveClass("tool-awaiting");
    expect(rejectedCard.querySelector(".text-danger")).toBeNull();
    expect(rejected.getByText("已拒绝")).toBeVisible();
    expect(rejected.queryByText("失败")).toBeNull();
    expect(rejectedCard.textContent).not.toContain("APPROVAL_REJECTED");
    expect(rejectedCard.textContent).not.toMatch(/approval\s+(was\s+)?rejected/i);
    const rejectedToggle = rejected.getByRole("button", { name: /保存笔记/ });
    expect(rejectedToggle).toHaveAttribute("aria-expanded", "false");
    await user.click(rejectedToggle);
    expect(rejectedToggle).toHaveAttribute("aria-expanded", "true");
    expect(rejected.getByText("已拒绝本次工具调用，未执行。")).toBeInTheDocument();
    expect(rejected.queryByText("失败")).toBeNull();
    expect(rejected.queryByText("调用")).toBeNull();
    expect(rejected.queryByText("结果")).toBeNull();
    expect(rejectedCard.textContent).not.toContain("APPROVAL_REJECTED");
    expect(rejectedCard.textContent).not.toMatch(/approval\s+(was\s+)?rejected/i);
    expect(rejectedCard.textContent).not.toContain("失败");
    rejected.unmount();

    const waiting = render(
      <ToolCard presentation={presentation({ status: "running" })} approvalPending />,
    );
    expect(waiting.getByText("等待审批后执行。")).toBeInTheDocument();
    waiting.unmount();
    const truncated = render(
      <ToolCard
        presentation={presentation({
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
    expect(truncated.container.textContent).toContain("完整输出：data/artifacts/big.txt");
    truncated.unmount();
    const unsafe = render(
      <ToolCard
        presentation={presentation({
          callView: { title: "网页", card: "web" },
          resultView: { card: "web", url: "javascript:alert(1)" },
        })}
        defaultOpen
      />,
    );
    expect(unsafe.queryByRole("link")).toBeNull();
    expect(unsafe.getByText("javascript:alert(1)")).toBeInTheDocument();
  });
  it("ApprovalTray shows arguments/risk text, resolves allow/reject, disables busy and hides empty", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn();
    const first = render(
      <ApprovalTray
        approvals={[
          makeApproval({
            id: "apr_1",
            callId: "call-1",
            toolName: "save_note",
            arguments: { text: "E2E 笔记" },
          }),
        ]}
        presentations={[
          makePresentation({
            callId: "call-1",
            status: "running",
            callView: { title: "保存笔记" },
          }),
        ]}
        busyIds={new Set()}
        onResolve={onResolve}
      />,
    );
    expect(first.getByText("保存笔记")).toBeInTheDocument();
    expect(first.getByText("E2E 笔记")).toBeInTheDocument();
    expect(first.getByText("非只读")).toBeInTheDocument();
    await user.click(first.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_1", "allow");
    await user.click(first.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_1", "reject");
    first.unmount();
    const busy = render(
      <ApprovalTray
        approvals={[makeApproval({ id: "apr_1" })]}
        presentations={[]}
        busyIds={new Set(["apr_1"])}
        onResolve={vi.fn()}
      />,
    );
    expect(busy.getByRole("button", { name: "拒绝" })).toBeDisabled();
    busy.unmount();
    expect(
      render(
        <ApprovalTray approvals={[]} presentations={[]} busyIds={new Set()} onResolve={vi.fn()} />,
      ).container,
    ).toBeEmptyDOMElement();
  });
});
