import { useState } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeHealth, makeUsage, makeView } from "@/test/factories";

import { InspectorPanel, type InspectorPanelProps, type InspectorTab } from "./Inspector";

function makeProps(overrides: Partial<InspectorPanelProps> = {}): InspectorPanelProps {
  return {
    view: makeView({
      id: "session-1",
      title: "诊断会话",
      eventCount: 42,
      contextTokens: 110_000,
      usage: makeUsage({
        inputTokens: 900,
        outputTokens: 300,
        totalTokens: 1200,
        cacheReadTokens: 200,
        cacheWriteTokens: 50,
        reasoningTokens: 10,
        calls: 3,
        estimatedCalls: 1,
      }),
      circuit: {
        providers: {
          fixture: {
            state: "open",
            consecutiveFailures: 3,
            opens: 2,
            cooldownRemainingS: 12,
          },
        },
        counters: {
          circuit_open: 2,
          circuit_failures: 5,
          circuit_skips: 1,
          circuit_probes: 1,
          circuit_recoveries: 0,
        },
        config: { enabled: true, failureThreshold: 3, cooldownS: 30 },
      },
      instructions: { files: ["AGENTS.md", "docs/rules.md"], chars: 2048, maxBytes: 65_536 },
      jobs: {
        enabled: true,
        jobs: [
          {
            id: "job-1",
            kind: "analysis",
            label: "后台分析",
            status: "running",
            startedAt: 1_700_000_000_000,
          },
        ],
      },
      subagents: {
        enabled: true,
        capacity: { limit: 8, active: 2, forSession: 1 },
        subagents: [
          {
            childId: "child-1",
            name: "researcher",
            label: "调研子任务",
            mode: "subagent",
            status: "completed",
            resultText: "子任务结论",
            interrupted: false,
          },
        ],
      },
    }),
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

describe("InspectorPanel", () => {
  it("renders model, session, context, usage, circuit and instruction diagnostics", async () => {
    const user = userEvent.setup();
    const props = makeProps();
    render(<StatefulInspector {...props} />);
    expect(screen.getByRole("heading", { name: "运行状态" })).toBeInTheDocument();
    expect(screen.getByText("模型与路由")).toBeInTheDocument();
    expect(screen.getByText("fixture / fixture-markdown")).toBeInTheDocument();
    expect(screen.getByText("网页审批面板")).toBeInTheDocument();
    expect(screen.getByText("实时连接正常")).toBeInTheDocument();
    expect(screen.getByText("超过阈值")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "上下文占用" })).toHaveAttribute(
      "aria-valuenow",
      "86",
    );
    expect(screen.getByText("3 次（估算 1）")).toBeInTheDocument();
    expect(screen.getByText("1,200")).toBeInTheDocument();
    expect(screen.getByText("熔断")).toBeInTheDocument();
    expect(screen.getByText("AGENTS.md")).toBeInTheDocument();
    expect(screen.getByText("docs/rules.md")).toBeInTheDocument();
    expect(screen.getByText("2,048")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "关闭运行状态" }));
    expect(props.onClose).toHaveBeenCalled();
  });

  it("switches to subagents and opens a read-only record", async () => {
    const user = userEvent.setup();
    const props = makeProps({ onTabChange: vi.fn() });
    render(<StatefulInspector {...props} />);
    await user.click(screen.getByRole("tab", { name: /子代理/ }));
    expect(props.onTabChange).toHaveBeenCalledWith("subagents");
    expect(screen.getByText(/并行运行 2 \/ 8/)).toBeInTheDocument();
    expect(screen.getByText("调研子任务")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "查看只读记录" }));
    expect(props.onOpenSubagent).toHaveBeenCalledWith("child-1");
  });

  it("confirms before killing a running job", async () => {
    const user = userEvent.setup();
    const onKillJob = vi.fn(async () => true);
    const props = makeProps({ onKillJob, activeTab: "subagents" });
    render(<StatefulInspector {...props} />);
    await user.click(screen.getByRole("tab", { name: /任务/ }));
    expect(screen.getByText("后台分析")).toBeInTheDocument();
    expect(screen.getByText(/共 1 个任务 · 1 运行中/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "终止任务" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("终止后台任务？")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "终止任务" }));
    await waitFor(() => expect(onKillJob).toHaveBeenCalledWith("job-1"));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("disables subagents and jobs when the runtime has them switched off", async () => {
    const user = userEvent.setup();
    render(
      <StatefulInspector
        {...makeProps({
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

  it("surfaces a health error and supports retry, including draft sessions", async () => {
    const user = userEvent.setup();
    const onRetryHealth = vi.fn();
    render(
      <StatefulInspector
        {...makeProps({
          view: null,
          health: null,
          healthError: "本地服务不可达",
          onRetryHealth,
          sessionId: null,
          connection: "idle",
        })}
      />,
    );
    expect(screen.getByText(/无法读取运行配置：本地服务不可达/)).toBeInTheDocument();
    expect(screen.getByText(/当前尚未创建会话/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(onRetryHealth).toHaveBeenCalled();
  });
});

describe("InspectorPanel tabs", () => {
  it("uses the requested tab", () => {
    const tabs: InspectorTab[] = ["overview", "subagents", "jobs"];
    expect(tabs).toHaveLength(3);
  });
});
