import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ChatMessage, SubagentSummary } from "@/api/types";
import { ResearchActivity } from "@/features/thread/ResearchActivity";
import { projectThreadMessages } from "@/lib/threadView";

function child(patch: Partial<SubagentSummary>): SubagentSummary {
  return {
    childId: "child-1",
    name: "agent-1",
    label: "调查黄蓉",
    status: "running",
    ...patch,
  };
}

describe("ResearchActivity", () => {
  it("expands running research by default, opens a record and collapses on toggle", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(
      <ResearchActivity
        subagents={[
          child({ childId: "c1", label: "调查黄蓉", status: "running" }),
          child({ childId: "c2", label: "调查洪七公", status: "completed" }),
        ]}
        onOpenSubagent={onOpen}
      />,
    );
    const section = screen.getByTestId("research-activity");
    expect(within(section).getByRole("status").textContent).toContain("研究进展");
    expect(within(section).getByRole("status").textContent).toContain("1 路查证中");
    const rows = within(section).getAllByRole("button", { name: /查看子代理记录/ });
    expect(rows).toHaveLength(2);
    await user.click(rows[0]!);
    expect(onOpen).toHaveBeenCalledWith("c1");

    const toggle = within(section).getByRole("button", { name: "收起研究进展" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.click(toggle);
    expect(within(section).queryByRole("button", { name: /查看子代理记录/ })).toBeNull();
  });

  it("collapses completed history to a quiet summary", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(
      <ResearchActivity
        subagents={[
          child({ childId: "c1", label: "调查黄蓉", status: "completed" }),
          child({ childId: "c2", label: "调查洪七公", status: "error" }),
        ]}
        onOpenSubagent={onOpen}
      />,
    );
    const section = screen.getByTestId("research-activity");
    const summary = within(section).getByRole("status").textContent ?? "";
    expect(summary).toContain("研究记录");
    expect(summary).toContain("1 路已完成");
    expect(summary).toContain("1 路未完成");
    expect(within(section).queryByRole("button", { name: /查看子代理记录/ })).toBeNull();
    await user.click(within(section).getByRole("button", { name: "展开研究进展" }));
    expect(within(section).getAllByRole("button", { name: /查看子代理记录/ })).toHaveLength(2);
  });

  it("renders nothing without subagents", () => {
    const { container } = render(<ResearchActivity subagents={[]} onOpenSubagent={vi.fn()} />);
    expect(container.firstChild).toBeNull();
  });
});

describe("thread projection hides internal agent notices", () => {
  it("drops subagent settlement and agent relay messages from the visible thread", () => {
    const messages: ChatMessage[] = [
      { role: "user", content: [{ type: "text", text: "问题" }] },
      {
        role: "user",
        content: [{ type: "text", text: "Background subagent finished" }],
        source: { kind: "subagent-settled" },
      },
      {
        role: "user",
        content: [{ type: "text", text: "Agent sent a message" }],
        source: { kind: "agent-message" },
      },
      { role: "assistant", content: [{ type: "text", text: "最终回答" }] },
    ];
    const projection = projectThreadMessages({ messages, presentations: [] });
    expect(projection.messages.map(({ message }) => message.role)).toEqual(["user", "assistant"]);
    expect(projection.messages.map(({ message }) => message.content[0])).not.toEqual(
      expect.arrayContaining([expect.objectContaining({ text: "Background subagent finished" })]),
    );
  });
});
