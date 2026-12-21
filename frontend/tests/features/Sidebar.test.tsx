import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SidebarContent, type SidebarProps } from "@/features/sessions/Sidebar";
import { makeHealth, makeSessionSummary } from "../support/factories";
function baseProps(overrides: Partial<SidebarProps> = {}): SidebarProps {
  return {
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
    sessionModeLabel: () => "调研",
    ...overrides,
  };
}
function renderSidebar(overrides: Partial<SidebarProps> = {}) {
  const props = baseProps(overrides);
  return { props, ...render(<SidebarContent {...props} />) };
}
describe("Sidebar", () => {
  it("groups sessions, marks the active one, omits event counts and selects/new-chats", async () => {
    const user = userEvent.setup();
    const { props } = renderSidebar();
    const todayButton = screen.getByRole("button", { name: /^今天的会话/ });
    expect(todayButton).toHaveAttribute("aria-current", "page");
    expect(within(todayButton).getByText("调研")).toBeInTheDocument();
    expect(within(todayButton).queryByText(/事件/)).toBeNull();
    await user.click(screen.getByRole("button", { name: /^昨天的会话/ }));
    expect(props.onSelectSession).toHaveBeenCalledWith("s-yesterday");
    await user.click(screen.getByRole("button", { name: /新对话/ }));
    expect(props.onNewChat).toHaveBeenCalled();
  });
  it("filters sessions by title and ID, shows empty results and clears search", async () => {
    const user = userEvent.setup();
    renderSidebar();
    const search = screen.getByPlaceholderText("搜索会话标题或 ID…");
    await user.type(search, "昨天");
    expect(screen.getByText("昨天的会话")).toBeInTheDocument();
    expect(screen.queryByText("今天的会话")).toBeNull();
    await user.clear(search);
    await user.type(search, "s-today");
    expect(screen.getByText("今天的会话")).toBeInTheDocument();
    await user.clear(search);
    await user.type(search, "不存在的会话");
    expect(screen.getByText("没有匹配的会话")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "清除搜索" })[0]!);
    expect(screen.getByText("今天的会话")).toBeInTheDocument();
  });
  it("wires row actions, health/theme/refresh/inspector and loading/error/empty states", async () => {
    const user = userEvent.setup();
    const { props, rerender } = renderSidebar();
    await user.click(screen.getByRole("button", { name: "会话操作：今天的会话" }));
    await user.click(await screen.findByRole("menuitem", { name: /复制会话 ID/ }));
    expect(props.onCopySessionId).toHaveBeenCalledWith(expect.objectContaining({ id: "s-today" }));
    await user.click(screen.getByRole("button", { name: "会话操作：今天的会话" }));
    await user.click(await screen.findByRole("menuitem", { name: /删除会话/ }));
    expect(props.onDeleteSession).toHaveBeenCalledWith(expect.objectContaining({ id: "s-today" }));
    await user.click(screen.getByRole("button", { name: "运行状态：fixture-markdown" }));
    expect(props.onOpenInspector).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "切换到浅色主题" }));
    expect(props.onToggleTheme).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "刷新会话列表" }));
    expect(props.onRefreshSessions).toHaveBeenCalled();
    rerender(
      <SidebarContent
        {...baseProps({
          sessions: [],
          sessionsLoading: true,
          activeSessionId: null,
          health: null,
          healthLoading: true,
        })}
      />,
    );
    expect(screen.getByRole("status", { name: "正在加载会话" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /正在读取服务状态/ })).toBeInTheDocument();
    rerender(
      <SidebarContent
        {...baseProps({
          sessions: [],
          sessionsError: "服务不可用",
          activeSessionId: null,
          health: null,
          healthError: "连接失败",
        })}
      />,
    );
    expect(screen.getByText("会话列表加载失败")).toBeInTheDocument();
    expect(screen.getByText("服务不可用")).toBeInTheDocument();
    rerender(
      <SidebarContent
        {...baseProps({
          sessions: [],
          activeSessionId: null,
          health: makeHealth({ modelConfigured: false }),
          theme: "light",
        })}
      />,
    );
    expect(screen.getByText("模型未配置")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "切换到深色主题" })).toBeInTheDocument();
  });
});
