import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "@/api/client";
import type { SubagentDetail } from "@/api/types";
import { makeUsage } from "@/test/factories";

import { SubagentDialog } from "./SubagentDialog";

const DETAIL: SubagentDetail = {
  childId: "child-1",
  parentSessionId: "session-1",
  title: "子代理记录测试",
  run: {
    childId: "child-1",
    name: "researcher",
    label: "调研子任务",
    mode: "subagent",
    status: "completed",
    startedAt: 1_700_000_000_000,
    endedAt: 1_700_000_030_000,
    stopReason: "completed",
    interrupted: false,
  },
  messages: [
    { role: "user", content: [{ type: "text", text: "请调研这个主题" }] },
    { role: "assistant", content: [{ type: "text", text: "子代理结论：可以推进。" }] },
  ],
  presentations: [],
  usage: makeUsage({ calls: 2, totalTokens: 512 }),
  interruptedDraft: null,
};

function renderDialog(onClose = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <SubagentDialog parentSessionId="session-1" childId="child-1" onClose={onClose} />
    </QueryClientProvider>,
  );
  return onClose;
}

describe("SubagentDialog", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads and renders a read-only subagent snapshot", async () => {
    const getSubagent = vi.spyOn(api, "getSubagent").mockResolvedValue(DETAIL);
    const onClose = renderDialog();
    expect(await screen.findByText("子代理结论：可以推进。")).toBeInTheDocument();
    expect(getSubagent).toHaveBeenCalledWith("session-1", "child-1", expect.any(AbortSignal));
    expect(screen.getByText("子代理记录测试")).toBeInTheDocument();
    expect(screen.getByText("调研子任务")).toBeInTheDocument();
    expect(screen.getAllByText("只读快照").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/调用 \/ tokens/)).toBeInTheDocument();
    expect(screen.getByText(/2 次 · 512/)).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "刷新子代理记录" }));
    await waitFor(() => expect(getSubagent).toHaveBeenCalledTimes(2));
    await user.click(screen.getByRole("button", { name: "关闭" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("shows an error state with retry", async () => {
    vi.spyOn(api, "getSubagent").mockRejectedValue(new Error("子代理记录不存在"));
    renderDialog();
    expect(await screen.findByText("子代理记录不存在", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText("子代理记录加载失败")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });
});
