import { describe, expect, it } from "vitest";
import type { ChatMessage, SessionMessagesPage } from "@/api/types";
import { initialThreadState, threadReducer } from "@/features/thread/threadReducer";
import { makeAssistantMessage, makeUserMessage, makeView } from "../support/factories";

function anchored(message: ChatMessage, anchor: number): ChatMessage {
  return { ...message, anchorSeq: anchor };
}
function anchors(messages: ChatMessage[]): Array<number | undefined> {
  return messages.map((message) => message.anchorSeq);
}

describe("threadReducer history paging", () => {
  it("merges refresh tails with loaded older pages and fills the gap", () => {
    const first = makeUserMessage("一");
    const second = makeAssistantMessage("二");
    const third = makeUserMessage("三");
    let state = threadReducer(initialThreadState, {
      type: "initial",
      view: makeView({
        streamSeq: 10,
        messages: [anchored(first, 4), anchored(second, 5), anchored(third, 6)],
        messagesTotal: 6,
        hasEarlierMessages: true,
        nextBefore: 4,
        messageWindow: 3,
      }),
    });
    expect(state).toMatchObject({ earlierHasMore: true, earlierBefore: 4 });
    const fourth = makeAssistantMessage("四");
    state = threadReducer(state, {
      type: "refresh",
      view: makeView({
        streamSeq: 12,
        messages: [anchored(third, 6), anchored(fourth, 7)],
        messagesTotal: 7,
        hasEarlierMessages: true,
        nextBefore: 6,
        messageWindow: 3,
      }),
    });
    expect(anchors(state.view?.messages ?? [])).toEqual([4, 5, 6, 7]);
    expect(state).toMatchObject({ earlierHasMore: true, earlierBefore: 4, viewSeq: 12 });
    const page: SessionMessagesPage = {
      sessionId: "session-1",
      messages: [
        anchored(makeUserMessage("a"), 1),
        anchored(makeAssistantMessage("b"), 2),
        anchored(makeUserMessage("c"), 3),
      ],
      presentations: [],
      messagesTotal: 7,
      hasEarlierMessages: false,
      nextBefore: null,
      messageWindow: 3,
      eventCount: 5,
      streamSeq: 9,
    };
    state = threadReducer(state, { type: "earlier_start" });
    expect(state.loadingEarlier).toBe(true);
    state = threadReducer(state, { type: "earlier", page });
    expect(anchors(state.view?.messages ?? [])).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(state.view?.hasEarlierMessages).toBe(false);
    expect(state.view?.nextBefore).toBeNull();
    expect(state).toMatchObject({
      loadingEarlier: false,
      earlierHasMore: false,
      earlierBefore: null,
      earlierVersion: 1,
    });
  });

  it("drops loaded older pages when compaction invalidates the prefix", () => {
    const state = threadReducer(initialThreadState, {
      type: "initial",
      view: makeView({
        streamSeq: 10,
        messages: [
          anchored(makeUserMessage("old"), 1),
          anchored(makeAssistantMessage("old answer"), 2),
          anchored(makeUserMessage("tail"), 8),
        ],
        messagesTotal: 3,
        hasEarlierMessages: true,
        nextBefore: 1,
        messageWindow: 3,
      }),
    });
    const compacted = threadReducer(state, {
      type: "refresh",
      view: makeView({
        streamSeq: 20,
        messages: [
          anchored(makeUserMessage("summary"), 9),
          anchored(makeAssistantMessage("tail"), 10),
        ],
        messagesTotal: 2,
        hasEarlierMessages: false,
        nextBefore: null,
        messageWindow: 3,
      }),
    });
    expect(anchors(compacted.view?.messages ?? [])).toEqual([9, 10]);
    expect(compacted).toMatchObject({ earlierHasMore: false, earlierBefore: null });
  });

  it("deduplicates earlier pages by anchor and keeps existing presentations", () => {
    const state = threadReducer(initialThreadState, {
      type: "initial",
      view: makeView({
        streamSeq: 10,
        messages: [anchored(makeAssistantMessage("tail"), 5)],
        messagesTotal: 3,
        hasEarlierMessages: true,
        nextBefore: 3,
        messageWindow: 1,
        presentations: [{ callId: "keep", status: "done" }],
      }),
    });
    const next = threadReducer(state, {
      type: "earlier",
      page: {
        sessionId: "session-1",
        messages: [
          anchored(makeUserMessage("three"), 3),
          anchored(makeAssistantMessage("tail"), 5),
        ],
        presentations: [{ callId: "new", status: "done" }],
        messagesTotal: 3,
        hasEarlierMessages: false,
        nextBefore: null,
        messageWindow: 1,
        eventCount: 2,
        streamSeq: 8,
      },
    });
    expect(anchors(next.view?.messages ?? [])).toEqual([3, 5]);
    expect(next.view?.presentations.map((item) => item.callId)).toEqual(["keep", "new"]);
  });
});
