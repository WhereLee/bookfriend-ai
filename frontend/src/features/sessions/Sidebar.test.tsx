import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeHealth, makeSessionSummary } from "@/test/factories";

import { SidebarContent, type SidebarProps } from "./Sidebar";

function renderSidebar(overrides: Partial<SidebarProps> = {}) {
  const props: SidebarProps = {
    sessions: [
      makeSessionSummary({
        id: "s-today",
        title: "今天的会话",
        updatedAt: Date.now() - 60_000,
        status: "running",
        eventCount: 18,
      }),
      makeSessionSummary({
        id: "s-yesterday",
        title: "昨天的会话",
        updatedAt: Date.now() - 24 * 3600 * 1000,
        eventCount: 4,
      }),
    ],
    sessionsLoading: false,
    sessionsError: null,
    activeSessionId: "s-today",
    health: makeHealth(),
    healthLoading: false,
    healthError: null,
    theme: "dark",
    onToggleTheme: vi.fn(),
    onNewChat: vi.fn(),
    onSelectSession: vi.fn(),
    onDeleteSession: vi.fn(),
    onCopySessionId: vi.fn(),
    onOpenInspector: vi.fn(),
    onRefreshSessions: vi.fn(),
    ...overrides,
  };
  render(<SidebarContent {...props} />);
  return props;
}

describe("Sidebar", () => {
  it("groups sessions, marks the active one and selects sessions", async () => {
    const user = userEvent.setup();
    const props = renderSidebar();
    expect(screen.getByText("Local Harness")).toBeInTheDocument();
    expect(screen.getByText("今天")).toBeInTheDocument();
    expect(screen.getAllByText("昨天").length).toBeGreaterThanOrEqual(1);
    const todayButton = screen.getByRole("button", { name: /^今天的会话/ });
    expect(todayButton).toHaveAttribute("aria-current", "page");
    expect(within(todayButton).getByText("生成中")).toBeInTheDocument();
    expect(within(todayButton).getByText("18 事件")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^昨天的会话/ }));
    expect(props.onSelectSession).toHaveBeenCalledWith("s-yesterday");
    await user.click(screen.getByRole("button", { name: /新对话/ }));
    expect(props.onNewChat).toHaveBeenCalled();
  });

  it("filters sessions by title and ID with an empty-results state", async () => {
    const user = userEvent.setup();
    renderSidebar();
    const search = screen.getByPlaceholderText("搜索会话标题或 ID…");
    await user.type(search, "昨天");
    expect(screen.getByText("昨天的会话")).toBeInTheDocument();
    expect(screen.queryByText("今天的会话")).toBeNull();
    await user.clear(search);
    await user.type(search, "s-today");
    expect(screen.getByText("今天的会话")).toBeInTheDocument();
    expect(screen.queryByText("昨天的会话")).toBeNull();
    await user.clear(search);
    await user.type(search, "不存在的会话");
    expect(screen.getByText("没有匹配的会话")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "清除搜索" })[0]!);
    expect(screen.getByText("今天的会话")).toBeInTheDocument();
  });

  it("opens session actions, copies IDs and requests deletion", async () => {
    const user = userEvent.setup();
    const props = renderSidebar();
    await user.click(screen.getByRole("button", { name: "会话操作：今天的会话" }));
    const copyItem = await screen.findByRole("menuitem", { name: /复制会话 ID/ });
    await user.click(copyItem);
    expect(props.onCopySessionId).toHaveBeenCalledWith(expect.objectContaining({ id: "s-today" }));

    await user.click(screen.getByRole("button", { name: "会话操作：今天的会话" }));
    const deleteItem = await screen.findByRole("menuitem", { name: /删除会话/ });
    await user.click(deleteItem);
    expect(props.onDeleteSession).toHaveBeenCalledWith(expect.objectContaining({ id: "s-today" }));
  });

  it("shows health, theme, refresh and inspector actions", async () => {
    const user = userEvent.setup();
    const props = renderSidebar();
    const healthButton = screen.getByRole("button", {
      name: /运行状态：fixture · fixture-markdown/,
    });
    await user.click(healthButton);
    expect(props.onOpenInspector).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "切换到浅色主题" }));
    expect(props.onToggleTheme).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "刷新会话列表" }));
    expect(props.onRefreshSessions).toHaveBeenCalled();
  });

  it("renders loading, error and empty states", () => {
    const { rerender } = render(
      <SidebarContent
        sessions={[]}
        sessionsLoading
        sessionsError={null}
        activeSessionId={null}
        health={null}
        healthLoading
        healthError={null}
        theme="dark"
        onToggleTheme={vi.fn()}
        onNewChat={vi.fn()}
        onSelectSession={vi.fn()}
        onDeleteSession={vi.fn()}
        onCopySessionId={vi.fn()}
        onOpenInspector={vi.fn()}
        onRefreshSessions={vi.fn()}
      />,
    );
    expect(screen.getByRole("status", { name: "正在加载会话" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /正在读取服务状态/ })).toBeInTheDocument();

    rerender(
      <SidebarContent
        sessions={[]}
        sessionsLoading={false}
        sessionsError="服务不可用"
        activeSessionId={null}
        health={null}
        healthLoading={false}
        healthError="连接失败"
        theme="dark"
        onToggleTheme={vi.fn()}
        onNewChat={vi.fn()}
        onSelectSession={vi.fn()}
        onDeleteSession={vi.fn()}
        onCopySessionId={vi.fn()}
        onOpenInspector={vi.fn()}
        onRefreshSessions={vi.fn()}
      />,
    );
    expect(screen.getByText("会话列表加载失败")).toBeInTheDocument();
    expect(screen.getByText("服务不可用")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /服务状态未知/ })).toBeInTheDocument();

    rerender(
      <SidebarContent
        sessions={[]}
        sessionsLoading={false}
        sessionsError={null}
        activeSessionId={null}
        health={makeHealth({ modelConfigured: false })}
        healthLoading={false}
        healthError={null}
        theme="light"
        onToggleTheme={vi.fn()}
        onNewChat={vi.fn()}
        onSelectSession={vi.fn()}
        onDeleteSession={vi.fn()}
        onCopySessionId={vi.fn()}
        onOpenInspector={vi.fn()}
        onRefreshSessions={vi.fn()}
      />,
    );
    expect(screen.getByText("还没有会话")).toBeInTheDocument();
    expect(screen.getByText("模型未配置")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "切换到深色主题" })).toBeInTheDocument();
  });
});
