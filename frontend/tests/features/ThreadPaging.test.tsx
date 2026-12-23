import { act, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/api/client";
import type { ChatMessage, SessionMessagesPage } from "@/api/types";
import {
  MockEventSource,
  awaitThreadLive,
  renderThreadHook,
  setupAppTestEnv,
  teardownAppTestEnv,
} from "../support/app";
import { makeAssistantMessage, makeUserMessage, makeView } from "../support/factories";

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
