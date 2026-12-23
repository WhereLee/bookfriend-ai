import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Topbar, type TopbarProps } from "@/features/sessions/Topbar";
import { makeApproval, makeHealth, makeView } from "../support/factories";
function topbarProps(overrides: Partial<TopbarProps> = {}): TopbarProps {
  return {
    sessionId: "session-1",
    view: makeView({ title: "会话标题" }),
    sessionTitle: "会话标题",
    health: makeHealth(),
    healthError: null,
    connection: "live",
    inspectorOpen: false,
    onOpenSidebar: vi.fn(),
    onToggleInspector: vi.fn(),
    onCancel: vi.fn(),
    cancelBusy: false,
    onCompact: vi.fn(),
    compactBusy: false,
    compactDisabledReason: null,
    onCopySessionId: vi.fn(),
    onDeleteSession: vi.fn(),
    onNewChat: vi.fn(),
    onExportMarkdown: vi.fn(),
    onExportJson: vi.fn(),
    ...overrides,
  };
}
function setup(overrides: Partial<TopbarProps> = {}) {
  const props = topbarProps(overrides);
  return { props, ...render(<Topbar {...props} />) };
}
describe("Topbar", () => {
  it("keeps idle quiet and renders only dynamic states, with running+busy before compacting", () => {
    const { props, rerender } = setup({ modeLabel: "调研" });
    expect(screen.getByRole("heading", { name: "会话标题" })).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByText("调研")).toBeInTheDocument();
    expect(document.querySelector(".topbar")).toHaveAttribute("data-thread-state", "idle");
    expect(screen.queryByRole("button", { name: "停止生成" })).toBeNull();
    rerender(<Topbar {...props} view={makeView({ status: "running", busy: true })} />);
    expect(screen.getByText("生成中")).toBeInTheDocument();
    expect(screen.queryByText("压缩中")).toBeNull();
    expect(document.querySelector(".topbar")).toHaveAttribute("data-thread-state", "running");
    expect(screen.getByRole("button", { name: "停止生成" })).toBeInTheDocument();
    rerender(<Topbar {...props} view={makeView({ status: "idle", busy: true })} />);
    expect(screen.getByText("压缩中")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "停止压缩" })).toBeInTheDocument();
    rerender(
      <Topbar
        {...props}
        view={makeView({
          status: "running",
          pendingApprovals: [makeApproval()],
          pendingInputs: [{ id: "p1", text: "排队" }],
        })}
      />,
    );
    expect(screen.getByText("等待审批")).toBeInTheDocument();
    expect(screen.getByText("排队 1")).toBeInTheDocument();
    expect(document.querySelector(".topbar")).toHaveAttribute(
      "data-thread-state",
      "awaiting-approval",
    );
    rerender(
      <Topbar
        {...props}
        view={makeView({ needsResume: true, pendingInputs: [{ text: "待恢复" }] })}
      />,
    );
    expect(screen.getByText("待恢复")).toBeInTheDocument();
  });
  it("acts on inspector/sidebar controls and shows model/connection problems only when true", async () => {
    const user = userEvent.setup();
    const { props, rerender } = setup();
    await user.click(screen.getByRole("button", { name: "打开运行状态" }));
    expect(props.onToggleInspector).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "打开会话列表" }));
    expect(props.onOpenSidebar).toHaveBeenCalled();
    rerender(
      <Topbar
        {...props}
        sessionId={null}
        view={null}
        sessionTitle="新对话"
        connection="idle"
        compactDisabledReason="当前没有会话"
      />,
    );
    expect(screen.getByRole("heading", { name: "新对话" })).toBeInTheDocument();
    expect(document.querySelector(".topbar")).toHaveAttribute("data-thread-state", "draft");
    rerender(
      <Topbar
        {...props}
        view={makeView()}
        health={makeHealth({ modelConfigured: false })}
        compactDisabledReason="模型未配置"
      />,
    );
    expect(screen.getByText("模型未配置")).toBeInTheDocument();
    rerender(<Topbar {...props} view={makeView()} connection="reconnecting" />);
    expect(screen.getByText("连接中断")).toBeInTheDocument();
  });
  it("runs compact/copy/delete/new-chat menu actions and explains disabled compaction", async () => {
    const user = userEvent.setup();
    const { props, unmount } = setup();
    for (const [item, expected] of [
      ["手动压缩上下文", "onCompact"],
      ["复制会话 ID", "onCopySessionId"],
      ["导出会话 Markdown", "onExportMarkdown"],
      ["导出会话 JSON", "onExportJson"],
      ["删除会话", "onDeleteSession"],
      ["新建对话", "onNewChat"],
    ] as const) {
      await user.click(screen.getByRole("button", { name: "更多操作" }));
      await user.click(await screen.findByRole("menuitem", { name: new RegExp(item) }));
      expect(props[expected]).toHaveBeenCalled();
    }
    unmount();
    const disabled = setup({ compactDisabledReason: "运行或压缩中不可手动压缩" });
    await user.click(disabled.getByRole("button", { name: "更多操作" }));
    const item = await disabled.findByRole("menuitem", { name: /手动压缩上下文/ });
    expect(item).toHaveAttribute("aria-disabled", "true");
    expect(disabled.getByText("运行或压缩中不可手动压缩")).toBeInTheDocument();
    await user.click(item);
    expect(disabled.props.onCompact).not.toHaveBeenCalled();
  });
});
