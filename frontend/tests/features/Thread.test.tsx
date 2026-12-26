import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import { Thread } from "@/features/thread/Thread";
import {
  initialThreadState,
  threadReducer,
  type ThreadState,
} from "@/features/thread/threadReducer";
import type { ThreadController } from "@/features/thread/useThread";
import {
  makeApproval,
  makeAssistantMessage,
  makeHealth,
  makePresentation,
  makeUserMessage,
  makeView,
} from "../support/factories";
function controllerFor(state: Partial<ThreadState> = {}): ThreadController {
  return {
    state: {
      view: null,
      liveText: "",
      liveReasoning: "",
      liveTools: [],
      loading: false,
      loadError: null,
      streamSeq: -1,
      viewSeq: -1,
      loadingEarlier: false,
      earlierHasMore: false,
      earlierBefore: null,
      earlierVersion: 0,
      ...state,
    },
    connection: "live",
    retry: vi.fn(),
    cancel: vi.fn(async () => true),
    resume: vi.fn(async () => true),
    retryTurn: vi.fn(async () => true),
    compact: vi.fn(async () => true),
    killJob: vi.fn(async () => true),
    resolveApproval: vi.fn(async () => true),
    loadEarlier: vi.fn(async () => true),
    approvalBusyIds: new Set(),
    cancelBusy: false,
    resumeBusy: false,
    retryBusy: false,
    compactBusy: false,
    jobBusyIds: new Set(),
    loadingEarlier: false,
  };
}
function threadProps(
  options: {
    sessionId?: string | null;
    state?: Partial<ThreadState>;
    welcomeExtra?: ReactNode;
    toolLabels?: Record<string, string>;
  } = {},
) {
  return {
    sessionId: options.sessionId ?? null,
    controller: controllerFor(options.state),
    health: makeHealth(),
    healthLoading: false,
    healthError: null,
    onRetryHealth: vi.fn(),
    onSuggestion: vi.fn(),
    onStartNewChat: vi.fn(),
    scrollRequest: 0,
    ...(options.welcomeExtra !== undefined ? { welcomeExtra: options.welcomeExtra } : {}),
    ...(options.toolLabels !== undefined ? { toolLabels: options.toolLabels } : {}),
  };
}
describe("Thread", () => {
  it("shows welcome suggestions for drafts and handles load errors with retry/new-chat", async () => {
    const user = userEvent.setup();
    const welcomeProps = threadProps();
    const welcome = render(<Thread {...welcomeProps} />);
    expect(screen.getByRole("heading", { name: "开始对话" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /把这份长文档整理成要点和待办/ }));
    expect(welcomeProps.onSuggestion).toHaveBeenCalledWith("把这份长文档整理成要点和待办");
    welcome.unmount();
    const errorProps = threadProps({
      sessionId: "session-1",
      state: {
        loadError: new ApiError("会话不存在", {
          code: "SESSION_NOT_FOUND",
          status: 404,
          retryable: false,
        }),
      },
    });
    const error = render(<Thread {...errorProps} />);
    expect(error.getByRole("heading", { name: "会话加载失败" })).toBeInTheDocument();
    await user.click(error.getByRole("button", { name: "重试" }));
    await user.click(error.getByRole("button", { name: "开始新对话" }));
    expect(errorProps.controller.retry).toHaveBeenCalled();
    expect(errorProps.onStartNewChat).toHaveBeenCalled();
  });
  it("R2-A/B: committed refresh plus empty running placeholder renders the persisted heading once", () => {
    const userMessage = makeUserMessage("继续推进");
    const assistant = makeAssistantMessage("## 已收到\n\n完整回复");
    let state = threadReducer(initialThreadState, {
      type: "initial",
      view: makeView({
        status: "running",
        busy: true,
        streamSeq: 10,
        liveText: "## 已收到\n\n你",
        messages: [userMessage],
      }),
    });
    state = threadReducer(state, {
      type: "refresh",
      view: makeView({
        status: "running",
        busy: true,
        streamSeq: 20,
        liveText: "",
        messages: [userMessage, assistant],
      }),
    });
    state = threadReducer(state, {
      type: "live",
      seq: 11,
      delta: { kind: "text", delta: "## 已收到\n\n迟到" },
    });
    expect(state.liveText).toBe("");
    const rendered = render(<Thread {...threadProps({ sessionId: "session-1", state })} />);
    expect(rendered.getAllByRole("heading", { name: "已收到" })).toHaveLength(1);
    const streaming = rendered.getByTestId("streaming-message");
    expect(streaming.textContent?.trim() ?? "").not.toContain("已收到");
    rendered.rerender(
      <Thread
        {...threadProps({
          sessionId: "session-1",
          state: threadReducer(state, { type: "status", seq: 21, status: "idle" }),
        })}
      />,
    );
    expect(rendered.queryByTestId("streaming-message")).toBeNull();
    expect(rendered.getAllByRole("heading", { name: "已收到" })).toHaveLength(1);
  });
  it("streams text and interrupted drafts, hiding the placeholder for running tools and approvals", () => {
    const userMessage = makeUserMessage("开始");
    const run = (state: Partial<ThreadState>) => threadProps({ sessionId: "session-1", state });
    const rendered = render(
      <Thread
        {...run({
          view: makeView({
            status: "running",
            messages: [userMessage],
            interruptedDraft: { text: "半截内容" },
          }),
          liveText: "正在输出",
        })}
      />,
    );
    expect(rendered.getByTestId("streaming-message")).toBeInTheDocument();
    expect(rendered.getByText("正在输出")).toBeInTheDocument();
    expect(rendered.queryByText("半截内容")).toBeNull();
    const runningTool = makePresentation({ status: "running", callView: { title: "保存笔记" } });
    rendered.rerender(
      <Thread
        {...run({
          view: makeView({
            status: "running",
            messages: [userMessage],
            presentations: [runningTool],
            interruptedDraft: { text: "半截内容" },
          }),
        })}
      />,
    );
    expect(rendered.queryByTestId("streaming-message")).toBeNull();
    const runningCard = rendered.container.querySelector(".tool-card") as HTMLElement;
    expect(runningCard).toHaveAttribute("data-status", "running");
    expect(rendered.getByRole("button", { name: /保存笔记/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    fireEvent.click(rendered.getByRole("button", { name: /保存笔记/ }));
    expect(rendered.getByText("等待工具结果…")).toBeInTheDocument();
    rendered.rerender(
      <Thread
        {...run({
          view: makeView({
            status: "running",
            messages: [userMessage],
            presentations: [runningTool],
            pendingApprovals: [makeApproval()],
          }),
        })}
      />,
    );
    expect(rendered.getByRole("button", { name: /保存笔记/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(rendered.getByText("等待审批后执行。")).toBeInTheDocument();
  });
  it("renders the latest 200 of 205 messages and expands all after showing earlier", async () => {
    const user = userEvent.setup();
    const messages = Array.from({ length: 205 }, (_, index) =>
      index % 2 === 0
        ? makeUserMessage(`消息 ${index + 1}`)
        : makeAssistantMessage(`回复 ${index + 1}`),
    );
    const rendered = render(
      <Thread
        {...threadProps({ sessionId: "session-1", state: { view: makeView({ messages }) } })}
      />,
    );
    expect(rendered.container.querySelectorAll("article.message")).toHaveLength(200);
    expect(rendered.queryByText("消息 1")).toBeNull();
    expect(rendered.getByText("回复 6")).toBeInTheDocument();
    const earlier = rendered.getByRole("button", { name: /显示更早的 5 条消息/ });
    expect(earlier).toHaveTextContent("还有 5 条");
    await user.click(earlier);
    expect(rendered.container.querySelectorAll("article.message")).toHaveLength(205);
    expect(rendered.queryByRole("button", { name: /显示更早/ })).toBeNull();
    expect(rendered.getByText("消息 1")).toBeInTheDocument();
    expect(rendered.getByText("消息 205")).toBeInTheDocument();
  });
  it("expands live reasoning, keeps a manual collapse, and folds when live text starts", () => {
    const base = makeView({ status: "running" });
    const props = (state: Partial<ThreadState>) =>
      threadProps({ sessionId: "session-1", state: { view: base, ...state } });
    const rendered = render(<Thread {...props({ liveReasoning: "先思考" })} />);
    expect(rendered.getByTestId("streaming-message")).toBeInTheDocument();
    const toggle = () => rendered.getByRole("button", { name: /思考过程/ });
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    expect(rendered.getByText("先思考")).toBeVisible();
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(rendered.queryByText("先思考")).toBeNull();
    rendered.rerender(<Thread {...props({ liveReasoning: "先思考，继续" })} />);
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(rendered.queryByText("先思考，继续")).toBeNull();
    rendered.rerender(<Thread {...props({ liveReasoning: "先思考，继续", liveText: "回答" })} />);
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(rendered.getByText("回答")).toBeVisible();
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    expect(rendered.getByText("先思考，继续")).toBeVisible();
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(rendered.queryByText("先思考，继续")).toBeNull();
  });
  it("renders transient preparing tool rows without waiting for assistant/message", () => {
    const base = makeView({ status: "running" });
    const props = (state: Partial<ThreadState>, toolLabels?: Record<string, string>) =>
      threadProps({
        sessionId: "session-1",
        state: { view: base, ...state },
        ...(toolLabels ? { toolLabels } : {}),
      });
    const liveTools = [
      {
        index: 1,
        callId: "call-1",
        name: "subagent",
        detail: "查证早期培育线帮助",
        argsChars: 20,
        argsComplete: false,
        phase: "preparing" as const,
      },
      {
        index: 2,
        callId: "call-2",
        name: "search_text",
        detail: "郭靖 帮助",
        argsChars: 30,
        argsComplete: true,
        phase: "ready" as const,
      },
      {
        index: 3,
        callId: "call-3",
        name: "custom_tool",
        detail: "自定义",
        argsChars: 10,
        argsComplete: false,
        phase: "preparing" as const,
      },
    ];
    const toolLabels = {
      subagent: "正在准备委派子代理",
      search_text: "正在准备搜索原文",
    };
    const rendered = render(<Thread {...props({ liveTools }, toolLabels)} />);
    expect(rendered.getByTestId("streaming-message")).toHaveTextContent("正在准备调用");
    expect(rendered.getByTestId("preparing-tools")).toBeInTheDocument();
    expect(rendered.getAllByTestId("preparing-tool")).toHaveLength(3);
    expect(rendered.getByText(/正在准备委派子代理/)).toBeInTheDocument();
    expect(rendered.getByText(/正在准备搜索原文/)).toBeInTheDocument();
    const customRow = rendered.getByText(/自定义/).closest("li");
    expect(customRow).toHaveTextContent("正在准备调用");
    expect(customRow).not.toHaveTextContent("正在准备调用 custom_tool");
    expect(rendered.getByText(/查证早期培育线帮助/)).toBeInTheDocument();
    expect(rendered.getByText("参数已生成")).toBeInTheDocument();
    rendered.rerender(<Thread {...props({ liveTools: [] })} />);
    expect(rendered.queryByTestId("preparing-tools")).toBeNull();
  });
  it("renders the welcome extra slot supplied by the feature and omits it otherwise", () => {
    const rendered = render(
      <Thread
        {...threadProps({
          welcomeExtra: <div data-testid="welcome-extra">模式选项</div>,
        })}
      />,
    );
    expect(rendered.getByTestId("welcome")).toContainElement(rendered.getByTestId("welcome-extra"));
    expect(rendered.queryByTestId("mode-selector")).toBeNull();
    rendered.rerender(<Thread {...threadProps()} />);
    expect(rendered.queryByTestId("welcome-extra")).toBeNull();
  });
  it("shows retry progress while an automatic retry is running", () => {
    const props = threadProps({
      sessionId: "session-1",
      state: {
        view: makeView({
          status: "running",
          busy: true,
          messages: [makeUserMessage("请继续讨论")],
          retryState: {
            code: "CONTENT_REFUSED",
            attempt: 1,
            maxAttempts: 2,
            active: true,
            exhausted: false,
          },
        }),
      },
    });
    render(<Thread {...props} />);
    expect(screen.getByText("模型拒绝回答，正在进行第 1 次重试（共 2 次）…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  });

  it("shows the exhausted hint and manual retry action after automatic retries fail", async () => {
    const user = userEvent.setup();
    const props = threadProps({
      sessionId: "session-1",
      state: {
        view: makeView({
          messages: [makeUserMessage("请继续讨论")],
          lastTurnError: {
            kind: "error",
            code: "CONTENT_REFUSED",
            message: "Chat completions content was filtered",
            retryable: false,
          },
          retryState: {
            code: "CONTENT_REFUSED",
            attempt: 2,
            maxAttempts: 2,
            active: false,
            exhausted: true,
          },
        }),
      },
    });
    render(<Thread {...props} />);
    expect(screen.getByText("上一轮回复未完成")).toBeInTheDocument();
    expect(
      screen.getByText("当前模型连续重试 2 次仍未成功，建议切换模型后重试。"),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(props.controller.retryTurn).toHaveBeenCalled();
  });
});
