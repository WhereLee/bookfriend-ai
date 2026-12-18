import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { ChatMessage, HealthPayload } from "@/api/types";
import {
  makeApproval,
  makeHealth,
  makeMessage,
  makePresentation,
  makeView,
} from "@/test/factories";

import { Thread } from "./Thread";
import type { ThreadController } from "./useThread";
import type { ThreadState } from "./threadReducer";

function makeController(
  state: Partial<ThreadState> = {},
  overrides: Partial<ThreadController> = {},
): ThreadController {
  return {
    state: {
      view: null,
      liveText: "",
      loading: false,
      loadError: null,
      ...state,
    },
    connection: "live",
    retry: vi.fn(),
    cancel: vi.fn(async () => true),
    resume: vi.fn(async () => true),
    compact: vi.fn(async () => true),
    killJob: vi.fn(async () => true),
    resolveApproval: vi.fn(async () => true),
    approvalBusyIds: new Set(),
    cancelBusy: false,
    resumeBusy: false,
    compactBusy: false,
    jobBusyIds: new Set(),
    ...overrides,
  };
}

function renderThread(
  options: {
    sessionId?: string | null;
    state?: Partial<ThreadState>;
    health?: HealthPayload | null;
    controller?: Partial<ThreadController>;
  } = {},
) {
  const controller = makeController(options.state, options.controller);
  const onSuggestion = vi.fn();
  const onStartNewChat = vi.fn();
  const onRetryHealth = vi.fn();
  render(
    <Thread
      sessionId={options.sessionId === undefined ? null : options.sessionId}
      controller={controller}
      health={options.health === undefined ? makeHealth() : options.health}
      healthLoading={false}
      healthError={null}
      onRetryHealth={onRetryHealth}
      onSuggestion={onSuggestion}
      onStartNewChat={onStartNewChat}
      scrollRequest={0}
    />,
  );
  return { controller, onSuggestion, onStartNewChat, onRetryHealth };
}

describe("Thread", () => {
  it("shows the welcome landing for drafts and fills suggestions", async () => {
    const user = userEvent.setup();
    const { onSuggestion } = renderThread();
    expect(screen.getByRole("heading", { name: /把复杂任务/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /拆解复杂任务/ }));
    expect(onSuggestion).toHaveBeenCalledWith(
      "帮我把一个复杂任务拆解成清晰的步骤、风险点和下一步行动。",
    );
  });

  it("renders load errors with retry and new-chat actions", async () => {
    const user = userEvent.setup();
    const { controller, onStartNewChat } = renderThread({
      sessionId: "session-1",
      state: {
        loadError: new ApiError("会话不存在", {
          code: "SESSION_NOT_FOUND",
          status: 404,
          retryable: false,
        }),
      },
    });
    expect(screen.getByRole("heading", { name: "会话加载失败" })).toBeInTheDocument();
    expect(screen.getByText("会话不存在")).toBeInTheDocument();
    expect(screen.getByText("SESSION_NOT_FOUND · HTTP 404")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(controller.retry).toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "开始新对话" }));
    expect(onStartNewChat).toHaveBeenCalled();
  });

  it("hides the thinking indicator while a tool is running or awaiting approval", () => {
    const userMessage = makeMessage({
      role: "user",
      content: [{ type: "text", text: "请保存一条笔记" }],
    });
    const runningTool = makePresentation({
      status: "running",
      callView: { title: "保存笔记" },
      sideEffects: { readOnly: false, idempotent: true },
    });
    const { rerender } = render(
      <Thread
        sessionId="session-1"
        controller={makeController({
          view: makeView({
            status: "running",
            messages: [userMessage],
            presentations: [runningTool],
          }),
        })}
        health={makeHealth()}
        healthLoading={false}
        healthError={null}
        onRetryHealth={vi.fn()}
        onSuggestion={vi.fn()}
        onStartNewChat={vi.fn()}
        scrollRequest={0}
      />,
    );
    expect(screen.queryByTestId("streaming-message")).toBeNull();
    expect(screen.getByText("等待工具结果…")).toBeInTheDocument();

    rerender(
      <Thread
        sessionId="session-1"
        controller={makeController({
          view: makeView({
            status: "running",
            messages: [userMessage],
            presentations: [runningTool],
            pendingApprovals: [makeApproval()],
          }),
        })}
        health={makeHealth()}
        healthLoading={false}
        healthError={null}
        onRetryHealth={vi.fn()}
        onSuggestion={vi.fn()}
        onStartNewChat={vi.fn()}
        scrollRequest={0}
      />,
    );
    expect(screen.queryByTestId("streaming-message")).toBeNull();
    expect(screen.getByText(/该调用正在等待你的审批/)).toBeInTheDocument();
  });

  it("shows streaming output and interrupted drafts when appropriate", () => {
    const userMessage = makeMessage({
      role: "user",
      content: [{ type: "text", text: "开始" }],
    });
    const { container } = render(
      <Thread
        sessionId="session-1"
        controller={makeController({
          view: makeView({
            status: "running",
            messages: [userMessage],
            interruptedDraft: { text: "半截内容" },
          }),
          liveText: "正在输出",
        })}
        health={makeHealth()}
        healthLoading={false}
        healthError={null}
        onRetryHealth={vi.fn()}
        onSuggestion={vi.fn()}
        onStartNewChat={vi.fn()}
        scrollRequest={0}
      />,
    );
    expect(screen.getByTestId("streaming-message")).toBeInTheDocument();
    expect(screen.getByText("正在输出")).toBeInTheDocument();
    expect(container.querySelector(".cursor")).not.toBeNull();
    expect(screen.queryByText("半截内容")).toBeNull();
  });

  it("windows long histories and reveals earlier messages on demand", async () => {
    const user = userEvent.setup();
    const messages: ChatMessage[] = Array.from({ length: 205 }, (_, index) => ({
      role: "user",
      content: [{ type: "text", text: `消息 ${index}` }],
    }));
    render(
      <Thread
        sessionId="session-1"
        controller={makeController({
          view: makeView({ status: "idle", messages }),
        })}
        health={makeHealth()}
        healthLoading={false}
        healthError={null}
        onRetryHealth={vi.fn()}
        onSuggestion={vi.fn()}
        onStartNewChat={vi.fn()}
        scrollRequest={0}
      />,
    );
    expect(screen.queryByText("消息 0")).toBeNull();
    expect(screen.getByText("消息 204")).toBeInTheDocument();
    const earlier = screen.getByRole("button", { name: /显示更早的 5 条消息/ });
    expect(earlier).toHaveTextContent("还有 5 条");
    await user.click(earlier);
    await waitFor(() => expect(screen.getByText("消息 0")).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /显示更早的/ })).toBeNull();
  });
});
