import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeApproval, makeHealth, makeView } from "@/test/factories";

import { Topbar, type TopbarProps } from "./Topbar";

function setup(overrides: Partial<TopbarProps> = {}) {
  const props: TopbarProps = {
    sessionId: "session-1",
    view: makeView({ title: "会话标题", contextTokens: 110_000 }),
    sessionTitle: "会话标题",
    health: makeHealth(),
    healthError: null,
    connection: "live",
    inspectorOpen: false,
    onOpenSidebar: vi.fn(),
    onToggleInspector: vi.fn(),
    onOpenInspectorOverview: vi.fn(),
    onCancel: vi.fn(),
    cancelBusy: false,
    onCompact: vi.fn(),
    compactBusy: false,
    compactDisabledReason: null,
    onCopySessionId: vi.fn(),
    onDeleteSession: vi.fn(),
    onNewChat: vi.fn(),
    ...overrides,
  };
  render(<Topbar {...props} />);
  return props;
}

describe("Topbar", () => {
  it("renders title, status, context meter and inspector controls", async () => {
    const user = userEvent.setup();
    const props = setup();
    expect(screen.getByRole("heading", { name: "会话标题" })).toBeInTheDocument();
    expect(screen.getByText("空闲")).toBeInTheDocument();
    const context = screen.getByRole("button", {
      name: "上下文占用 86%，已超过压缩阈值",
    });
    await user.click(context);
    expect(props.onOpenInspectorOverview).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "打开运行状态" }));
    expect(props.onToggleInspector).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "打开会话列表" }));
    expect(props.onOpenSidebar).toHaveBeenCalled();
  });

  it("shows running, approval and resume statuses with a stop control", async () => {
    const { rerender } = render(
      <Topbar
        sessionId="session-1"
        view={makeView({ status: "running", eventCount: 12 })}
        health={makeHealth()}
        healthError={null}
        connection="live"
        inspectorOpen
        onOpenSidebar={vi.fn()}
        onToggleInspector={vi.fn()}
        onOpenInspectorOverview={vi.fn()}
        onCancel={vi.fn()}
        cancelBusy={false}
        onCompact={vi.fn()}
        compactBusy={false}
        compactDisabledReason={null}
        onCopySessionId={vi.fn()}
        onDeleteSession={vi.fn()}
        onNewChat={vi.fn()}
      />,
    );
    expect(screen.getByText("生成中")).toBeInTheDocument();
    expect(screen.getByText("12 事件")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "收起运行状态" })).toBeInTheDocument();

    rerender(
      <Topbar
        sessionId="session-1"
        view={makeView({
          status: "running",
          pendingApprovals: [makeApproval()],
        })}
        health={makeHealth()}
        healthError={null}
        connection="live"
        inspectorOpen={false}
        onOpenSidebar={vi.fn()}
        onToggleInspector={vi.fn()}
        onOpenInspectorOverview={vi.fn()}
        onCancel={vi.fn()}
        cancelBusy={false}
        onCompact={vi.fn()}
        compactBusy={false}
        compactDisabledReason={null}
        onCopySessionId={vi.fn()}
        onDeleteSession={vi.fn()}
        onNewChat={vi.fn()}
      />,
    );
    expect(screen.getByText("等待审批")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "停止生成" })).toBeInTheDocument();

    rerender(
      <Topbar
        sessionId="session-1"
        view={makeView({ needsResume: true, status: "running" })}
        health={makeHealth({ modelConfigured: false })}
        healthError={null}
        connection="reconnecting"
        inspectorOpen={false}
        onOpenSidebar={vi.fn()}
        onToggleInspector={vi.fn()}
        onOpenInspectorOverview={vi.fn()}
        onCancel={vi.fn()}
        cancelBusy={false}
        onCompact={vi.fn()}
        compactBusy={false}
        compactDisabledReason="运行或压缩中不可手动压缩"
        onCopySessionId={vi.fn()}
        onDeleteSession={vi.fn()}
        onNewChat={vi.fn()}
      />,
    );
    expect(screen.getByText("待恢复")).toBeInTheDocument();
  });

  it("shows status edge states for draft, model errors and maintenance", () => {
    const { rerender } = render(
      <Topbar
        sessionId={null}
        view={null}
        health={makeHealth()}
        healthError={null}
        connection="idle"
        inspectorOpen={false}
        onOpenSidebar={vi.fn()}
        onToggleInspector={vi.fn()}
        onOpenInspectorOverview={vi.fn()}
        onCancel={vi.fn()}
        cancelBusy={false}
        onCompact={vi.fn()}
        compactBusy={false}
        compactDisabledReason="当前没有会话"
        onCopySessionId={vi.fn()}
        onDeleteSession={vi.fn()}
        onNewChat={vi.fn()}
      />,
    );
    expect(screen.getByRole("heading", { name: "新对话" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /上下文占用/ })).toBeNull();

    rerender(
      <Topbar
        sessionId="session-1"
        view={makeView({ busy: true, status: "idle" })}
        health={makeHealth({ modelConfigured: false })}
        healthError={null}
        connection="live"
        inspectorOpen={false}
        onOpenSidebar={vi.fn()}
        onToggleInspector={vi.fn()}
        onOpenInspectorOverview={vi.fn()}
        onCancel={vi.fn()}
        cancelBusy={false}
        onCompact={vi.fn()}
        compactBusy={false}
        compactDisabledReason={null}
        onCopySessionId={vi.fn()}
        onDeleteSession={vi.fn()}
        onNewChat={vi.fn()}
      />,
    );
    expect(screen.getByText("压缩中")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "停止压缩" })).toBeInTheDocument();

    rerender(
      <Topbar
        sessionId="session-1"
        view={makeView({ status: "idle" })}
        health={makeHealth({ modelConfigured: false })}
        healthError={null}
        connection="live"
        inspectorOpen={false}
        onOpenSidebar={vi.fn()}
        onToggleInspector={vi.fn()}
        onOpenInspectorOverview={vi.fn()}
        onCancel={vi.fn()}
        cancelBusy={false}
        onCompact={vi.fn()}
        compactBusy={false}
        compactDisabledReason="模型未配置"
        onCopySessionId={vi.fn()}
        onDeleteSession={vi.fn()}
        onNewChat={vi.fn()}
      />,
    );
    expect(screen.getByText("模型未配置")).toBeInTheDocument();
  });

  it("runs compact, copy, delete and new-chat menu actions with disabled handling", async () => {
    const user = userEvent.setup();
    const props = setup();
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    expect(await screen.findByRole("menuitem", { name: /复制会话 ID/ })).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: /手动压缩上下文/ }));
    expect(props.onCompact).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /复制会话 ID/ }));
    expect(props.onCopySessionId).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /删除会话/ }));
    expect(props.onDeleteSession).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /新建对话/ }));
    expect(props.onNewChat).toHaveBeenCalled();
  });

  it("disables manual compaction and explains why", async () => {
    const user = userEvent.setup();
    const props = setup({
      compactDisabledReason: "运行或压缩中不可手动压缩",
    });
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    const item = await screen.findByRole("menuitem", {
      name: /手动压缩上下文/,
    });
    expect(item).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("运行或压缩中不可手动压缩")).toBeInTheDocument();
    await user.click(item);
    expect(props.onCompact).not.toHaveBeenCalled();
  });
});
