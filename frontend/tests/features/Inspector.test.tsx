import { useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/api/client";
import {
  InspectorPanel,
  type InspectorPanelProps,
  type InspectorTab,
} from "@/features/runtime/Inspector";
import { SubagentDialog } from "@/features/runtime/SubagentDialog";
import { makeDiagnosticsView, makeHealth, makeView } from "../support/factories";
import { SUBAGENT_DETAIL } from "../support/fixtures";
function inspectorProps(overrides: Partial<InspectorPanelProps> = {}): InspectorPanelProps {
  return {
    view: makeDiagnosticsView(),
    health: makeHealth(),
    healthLoading: false,
    healthError: null,
    onRetryHealth: vi.fn(),
    connection: "live",
    sessionId: "session-1",
    activeTab: "overview",
    onTabChange: vi.fn(),
    onClose: vi.fn(),
    onOpenSubagent: vi.fn(),
    onKillJob: vi.fn(async () => true),
    jobBusyIds: new Set(),
    ...overrides,
  };
}
function StatefulInspector(props: InspectorPanelProps) {
  const [tab, setTab] = useState<InspectorTab>(props.activeTab);
  return (
    <InspectorPanel
      {...props}
      activeTab={tab}
      onTabChange={(next) => {
        props.onTabChange(next);
        setTab(next);
      }}
    />
  );
}
describe("Inspector and SubagentDialog", () => {
  it("renders overview diagnostics, layout testid and threshold/overflow tones", async () => {
    const user = userEvent.setup();
    const props = inspectorProps();
    const { rerender } = render(<StatefulInspector {...props} />);
    expect(screen.getByRole("heading", { name: "运行状态" })).toBeInTheDocument();
    expect(screen.getByText("超过阈值").className).toContain("text-warning");
    expect(screen.getByRole("progressbar", { name: "上下文占用" })).toHaveAttribute(
      "aria-valuenow",
      "86",
    );
    expect(document.querySelector('[data-testid="inspector-panel"]')).not.toBeNull();
    await user.click(screen.getByRole("button", { name: "关闭运行状态" }));
    expect(props.onClose).toHaveBeenCalled();
    rerender(
      <StatefulInspector
        {...inspectorProps({ view: makeView({ contextTokens: 140_000, contextWindow: 128_000 }) })}
      />,
    );
    expect(screen.getByText("超过窗口").className).toContain("text-danger");
  });
  it("switches subagent/job tabs, opens read-only records, confirms kill and disables when off", async () => {
    const user = userEvent.setup();
    const onOpenSubagent = vi.fn();
    const onKillJob = vi.fn(async () => true);
    const { rerender } = render(
      <StatefulInspector {...inspectorProps({ onOpenSubagent, onKillJob })} />,
    );
    await user.click(screen.getByRole("tab", { name: /子代理/ }));
    expect(screen.getByText(/并行运行 2 \/ 8/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "查看只读记录" }));
    expect(onOpenSubagent).toHaveBeenCalledWith("child-1");
    await user.click(screen.getByRole("tab", { name: /任务/ }));
    expect(screen.getByText("后台分析")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "终止任务" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("终止后台任务？")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "终止任务" }));
    await waitFor(() => expect(onKillJob).toHaveBeenCalledWith("job-1"));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    rerender(
      <StatefulInspector
        {...inspectorProps({
          view: makeView({
            jobs: { enabled: false, jobs: [] },
            subagents: { enabled: false, capacity: null, subagents: [] },
          }),
        })}
      />,
    );
    await user.click(screen.getByRole("tab", { name: /子代理/ }));
    expect(screen.getByText(/子代理未启用/)).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /任务/ }));
    expect(screen.getByText(/后台任务未启用/)).toBeInTheDocument();
  });
  it("hides the subagent tab for regular-mode sessions", () => {
    const rendered = render(
      <StatefulInspector
        {...inspectorProps({
          view: makeView(),
          showSubagents: false,
          subagentsEnabled: false,
        })}
      />,
    );
    expect(rendered.queryByRole("tab", { name: /子代理/ })).toBeNull();
    expect(rendered.getByRole("tab", { name: /任务/ })).toBeInTheDocument();
    rendered.rerender(
      <StatefulInspector
        {...inspectorProps({
          view: makeView(),
          subagentsEnabled: false,
        })}
      />,
    );
    expect(rendered.queryByRole("tab", { name: /子代理/ })).toBeNull();
  });
  it("shows health errors with retry; SubagentDialog loads/refreshes/closes and retries errors", async () => {
    const user = userEvent.setup();
    const onRetryHealth = vi.fn();
    const health = render(
      <StatefulInspector
        {...inspectorProps({
          view: null,
          health: null,
          healthError: "本地服务不可达",
          onRetryHealth,
          sessionId: null,
          connection: "idle",
        })}
      />,
    );
    expect(health.getByText(/无法读取运行配置：本地服务不可达/)).toBeInTheDocument();
    expect(health.getByText(/当前尚未创建会话/)).toBeInTheDocument();
    await user.click(health.getByRole("button", { name: "重试" }));
    expect(onRetryHealth).toHaveBeenCalled();
    health.unmount();
    const getSubagent = vi.spyOn(api, "getSubagent").mockResolvedValue(SUBAGENT_DETAIL);
    const onClose = vi.fn();
    const wrap = (children: ReactNode) => (
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        {children}
      </QueryClientProvider>
    );
    const first = render(
      wrap(<SubagentDialog parentSessionId="session-1" childId="child-1" onClose={onClose} />),
    );
    expect(await first.findByText("子代理结论：可以推进。")).toBeInTheDocument();
    expect(first.getAllByText("只读快照").length).toBeGreaterThanOrEqual(1);
    await user.click(first.getByRole("button", { name: "刷新子代理记录" }));
    await waitFor(() => expect(getSubagent).toHaveBeenCalledTimes(2));
    await user.click(first.getByRole("button", { name: "关闭" }));
    expect(onClose).toHaveBeenCalled();
    first.unmount();
    getSubagent.mockRejectedValue(new Error("子代理记录不存在"));
    render(
      wrap(<SubagentDialog parentSessionId="session-1" childId="child-1" onClose={vi.fn()} />),
    );
    expect(await screen.findByText("子代理记录不存在", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText("子代理记录加载失败")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });
});
afterEach(() => {
  vi.restoreAllMocks();
});
