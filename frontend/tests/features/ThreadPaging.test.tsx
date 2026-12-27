import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/api/client";
import type { ChatMessage, SessionMessagesPage } from "@/api/types";
import {
  MockEventSource,
  TEST_BOOK_ID,
  awaitThreadLive,
  mockAppApi,
  renderApp,
  renderThreadHook,
  setupAppTestEnv,
  teardownAppTestEnv,
  waitForComposerEnabled,
} from "../support/app";
import {
  makeAssistantMessage,
  makeSessionSummary,
  makeUserMessage,
  makeView,
} from "../support/factories";

beforeEach(setupAppTestEnv);
afterEach(teardownAppTestEnv);

function anchored(message: ChatMessage, anchor: number): ChatMessage {
  return { ...message, anchorSeq: anchor };
}

describe("useThread paging", () => {
  it("loads one older page and keeps merged history on refresh", async () => {
    const initial = makeView({
      id: "A",
      streamSeq: 10,
      messages: [
        anchored(makeUserMessage("tail user"), 4),
        anchored(makeAssistantMessage("tail answer"), 5),
      ],
      messagesTotal: 5,
      hasEarlierMessages: true,
      nextBefore: 4,
      messageWindow: 2,
    });
    const getSession = vi.spyOn(api, "getSession").mockResolvedValue(initial);
    const page: SessionMessagesPage = {
      sessionId: "A",
      messages: [
        anchored(makeUserMessage("first"), 1),
        anchored(makeAssistantMessage("second"), 2),
        anchored(makeUserMessage("third"), 3),
      ],
      presentations: [],
      messagesTotal: 5,
      hasEarlierMessages: false,
      nextBefore: null,
      messageWindow: 2,
      eventCount: 8,
      streamSeq: 9,
    };
    const getMessages = vi.spyOn(api, "getSessionMessages").mockResolvedValue(page);
    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");
    expect(hook.result.current.loadingEarlier).toBe(false);
    await act(async () => {
      const loaded = await hook.result.current.loadEarlier();
      expect(loaded).toBe(true);
    });
    expect(getMessages).toHaveBeenCalledWith("A", 4);
    expect(hook.result.current.state.view?.messages.map((m) => m.anchorSeq)).toEqual([
      1, 2, 3, 4, 5,
    ]);
    expect(hook.result.current.state.view?.hasEarlierMessages).toBe(false);
    expect(hook.result.current.state.earlierHasMore).toBe(false);
    await act(async () => {
      const loaded = await hook.result.current.loadEarlier();
      expect(loaded).toBe(false);
    });
    getSession.mockResolvedValue(
      makeView({
        id: "A",
        streamSeq: 12,
        messages: [
          anchored(makeAssistantMessage("tail answer"), 5),
          anchored(makeUserMessage("new"), 6),
        ],
        messagesTotal: 6,
        hasEarlierMessages: true,
        nextBefore: 5,
        messageWindow: 2,
      }),
    );
    act(() => {
      MockEventSource.lastFor("A").emit({
        type: "event",
        seq: 11,
        sessionId: "A",
        event: { type: "user/message" },
      });
    });
    await waitFor(() => expect(getSession).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(hook.result.current.state.view?.messages.map((m) => m.anchorSeq)).toEqual([
        1, 2, 3, 4, 5, 6,
      ]),
    );
    hook.unmount();
  });
});

describe("loadEarlier failure recovery", () => {
  function pagedInitialView() {
    return makeView({
      id: "A",
      title: "会话 A",
      streamSeq: 10,
      messages: [
        anchored(makeUserMessage("靠后的提问"), 4),
        anchored(makeAssistantMessage("靠后的回答"), 5),
      ],
      messagesTotal: 5,
      hasEarlierMessages: true,
      nextBefore: 4,
      messageWindow: 2,
    });
  }

  const olderPage: SessionMessagesPage = {
    sessionId: "A",
    messages: [
      anchored(makeUserMessage("更早的历史提问"), 1),
      anchored(makeAssistantMessage("更早的历史回答"), 2),
      anchored(makeUserMessage("中间的消息"), 3),
    ],
    presentations: [],
    messagesTotal: 5,
    hasEarlierMessages: false,
    nextBefore: null,
    messageWindow: 2,
    eventCount: 8,
    streamSeq: 9,
  };

  it("returns false, resets loadingEarlier and keeps visible messages and cursor when a page fails", async () => {
    vi.spyOn(api, "getSession").mockResolvedValue(pagedInitialView());
    const getMessages = vi
      .spyOn(api, "getSessionMessages")
      .mockRejectedValue(
        new ApiError("服务暂时不可用", { code: "INTERNAL_ERROR", status: 500, retryable: true }),
      );
    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");
    expect(hook.result.current.state.earlierBefore).toBe(4);
    expect(hook.result.current.state.earlierHasMore).toBe(true);
    let loaded: boolean | undefined;
    await act(async () => {
      loaded = await hook.result.current.loadEarlier();
    });
    expect(loaded).toBe(false);
    expect(hook.result.current.loadingEarlier).toBe(false);
    expect(hook.result.current.state.earlierBefore).toBe(4);
    expect(hook.result.current.state.earlierHasMore).toBe(true);
    expect(hook.result.current.state.view?.messages.map((m) => m.anchorSeq)).toEqual([4, 5]);
    expect(await screen.findByText("加载更早消息失败")).toBeInTheDocument();
    expect(screen.getByText("服务暂时不可用")).toBeInTheDocument();
    expect(screen.getByText(/INTERNAL_ERROR/)).toBeInTheDocument();
    expect(getMessages).toHaveBeenCalledWith("A", 4);
    hook.unmount();
  });

  it("keeps the page and cursor when the 显示更早 button load fails, then retries successfully", async () => {
    const user = userEvent.setup();
    mockAppApi({ A: pagedInitialView() }, [
      makeSessionSummary({ id: "A", title: "会话 A", bookId: TEST_BOOK_ID }),
    ]);
    MockEventSource.autoOpen = true;
    const getMessages = vi
      .spyOn(api, "getSessionMessages")
      .mockRejectedValueOnce(
        new ApiError("网络连接失败", { code: "NETWORK_ERROR", status: 0, retryable: true }),
      );
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    expect(await screen.findByText("靠后的提问")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: /显示更早的 2 条消息/ });
    expect(button).toHaveTextContent("还有 3 条");

    await user.click(button);
    const toast = (await screen.findByText("加载更早消息失败")).closest(
      '[role="alert"]',
    ) as HTMLElement;
    expect(toast).not.toBeNull();
    expect(toast).toHaveTextContent("网络连接失败");
    expect(toast).toHaveTextContent("NETWORK_ERROR");
    expect(toast).toHaveTextContent("可重试");
    expect(toast).toHaveTextContent("请确认本地服务仍在运行");
    // 失败后：已展示消息与游标不变，按钮复位可重试。
    expect(screen.getByText("靠后的提问")).toBeInTheDocument();
    expect(screen.getByText("靠后的回答")).toBeInTheDocument();
    expect(screen.queryByText("更早的历史提问")).not.toBeInTheDocument();
    const retryButton = screen.getByRole("button", { name: /显示更早的 2 条消息/ });
    expect(retryButton).toBeEnabled();
    expect(retryButton).toHaveTextContent("还有 3 条");

    getMessages.mockResolvedValueOnce(olderPage);
    await user.click(retryButton);
    expect(await screen.findByText("更早的历史提问")).toBeInTheDocument();
    expect(screen.getByText("更早的历史回答")).toBeInTheDocument();
    expect(screen.getByText("靠后的提问")).toBeInTheDocument();
    expect(screen.getByText("靠后的回答")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /显示更早/ })).not.toBeInTheDocument();
    expect(getMessages).toHaveBeenCalledTimes(2);
    expect(getMessages).toHaveBeenNthCalledWith(1, "A", 4);
    expect(getMessages).toHaveBeenNthCalledWith(2, "A", 4);
  });
});
