import { describe, expect, it } from "vitest";
import type { ChatMessage, SessionView } from "@/api/types";
import { threadReducer, type ThreadState } from "@/features/thread/threadReducer";
import { isThreadStreaming } from "@/lib/sessionState";
import {
  makeApproval,
  makeAssistantMessage,
  makePresentation,
  makeUserMessage,
  makeView,
} from "../support/factories";
const view = (overrides: Partial<SessionView> = {}) =>
  makeView({ id: "A", streamSeq: 10, ...overrides });
const stateOf = (target: SessionView, overrides: Partial<ThreadState> = {}): ThreadState => ({
  view: target,
  liveText: target.liveText ?? "",
  liveReasoning: "",
  liveTools: [],
  loading: false,
  loadError: null,
  streamSeq: target.streamSeq,
  viewSeq: target.streamSeq,
  loadingEarlier: false,
  earlierHasMore: target.hasEarlierMessages ?? false,
  earlierBefore: target.nextBefore ?? null,
  earlierVersion: 0,
  ...overrides,
});
const user = (text = "继续推进"): ChatMessage => makeUserMessage(text);
const assistant = (text: string): ChatMessage => makeAssistantMessage(text);
describe("R2 threadReducer watermarks and refresh reconciliation", () => {
  it("handles every refresh state: old ignored, leading adopted, local-lead fields preserved", () => {
    const base = stateOf(view({ status: "running", busy: true, streamSeq: 20, liveText: "local" }));
    expect(threadReducer(base, { type: "refresh", view: view({ streamSeq: 15 }) })).toBe(base);
    const ahead = threadReducer(
      stateOf(view({ status: "running", busy: true, streamSeq: 10, liveText: "part" })),
      {
        type: "refresh",
        view: view({ status: "running", busy: true, streamSeq: 14, liveText: "server" }),
      },
    );
    expect(ahead).toMatchObject({ streamSeq: 14, viewSeq: 14, liveText: "server" });
    expect(
      threadReducer(ahead, { type: "live", seq: 11, delta: { kind: "text", delta: "DUP" } }),
    ).toBe(ahead);
    expect(
      threadReducer(ahead, { type: "live", seq: 15, delta: { kind: "text", delta: "!" } }).liveText,
    ).toBe("server!");
    const equalRunning = threadReducer(
      stateOf(view({ status: "running", busy: true, liveText: "localLive" })),
      {
        type: "refresh",
        view: view({ status: "running", busy: true, streamSeq: 10, liveText: "serverLive" }),
      },
    );
    const equalIdle = threadReducer(
      stateOf(view({ status: "running", busy: true, liveText: "localLive" })),
      { type: "refresh", view: view({ status: "idle", streamSeq: 10, liveText: "serverLive" }) },
    );
    expect([
      equalRunning.liveText,
      equalRunning.view?.liveText,
      equalIdle.liveText,
      equalIdle.view?.status,
    ]).toEqual(["localLive", "serverLive", "", "idle"]);
    const localLead = stateOf(
      view({
        status: "idle",
        streamSeq: 20,
        liveText: "local",
        messages: [user()],
        pendingApprovals: [],
      }),
      { viewSeq: 10 },
    );
    const behind = threadReducer(localLead, {
      type: "refresh",
      view: view({
        status: "running",
        busy: true,
        streamSeq: 15,
        liveText: "server",
        messages: [user(), assistant("from view")],
        pendingApprovals: [makeApproval({ id: "apr-keep" })],
        needsResume: true,
        pendingInputs: [{ id: "p1", text: "pending" }],
      }),
    });
    expect(behind).toMatchObject({ streamSeq: 20, viewSeq: 15, liveText: "" });
    expect(behind.view).toMatchObject({
      status: "idle",
      busy: false,
      pendingApprovals: [],
      needsResume: true,
    });
  });
  it("guards frames by top-level seq, advances the floor and always applies local approval_resolved", () => {
    const live = (s: ThreadState, seq: number, kind: string, delta: string) =>
      threadReducer(s, { type: "live", seq, delta: { kind, delta } });
    let state = stateOf(view({ status: "running", busy: true, streamSeq: 10, liveText: "AB" }));
    expect(
      threadReducer(state, { type: "live", seq: 10, delta: { kind: "text", delta: "X" } }),
    ).toBe(state);
    state = live(state, 11, "reasoning", "R");
    expect(state).toMatchObject({ liveText: "AB", liveReasoning: "R", streamSeq: 11 });
    state = live(state, 12, "reasoning", "S");
    expect(state).toMatchObject({ liveText: "AB", liveReasoning: "RS", streamSeq: 12 });
    state = live(state, 13, "text", "C");
    expect(threadReducer(state, { type: "event", seq: 13, clearLive: true })).toBe(state);
    state = threadReducer(state, { type: "event", seq: 14, clearLive: true });
    expect(state).toMatchObject({ liveText: "", liveReasoning: "", streamSeq: 14 });
    state = threadReducer(state, { type: "frame", seq: 15 });
    expect(live(state, 15, "text", "no")).toBe(state);
    const first = makeApproval({ id: "first", createdAt: 1 });
    const second = makeApproval({ id: "second", createdAt: 2 });
    let approvals = stateOf(
      view({ streamSeq: 20, status: "running", busy: true, pendingApprovals: [first, second] }),
    );
    approvals = threadReducer(approvals, {
      type: "approval_resolved",
      seq: 20,
      approvalId: "first",
    });
    expect(approvals.view?.pendingApprovals.map((item) => item.id)).toEqual(["first", "second"]);
    approvals = threadReducer(approvals, { type: "approval_resolved", approvalId: "second" });
    expect(approvals.view?.pendingApprovals.map((item) => item.id)).toEqual(["first"]);
    approvals = threadReducer(approvals, { type: "approval", seq: 21, approval: second });
    expect(
      threadReducer(approvals, { type: "approval", seq: 21, approval: second }).view
        ?.pendingApprovals,
    ).toHaveLength(2);
  });
  it("R2-A/B/D: committed refresh clears live, late frames cannot duplicate, server buffer adopts once", () => {
    const committed = threadReducer(
      stateOf(
        view({
          status: "running",
          busy: true,
          streamSeq: 10,
          liveText: "## 已收到\n\n你",
          messages: [user()],
        }),
      ),
      {
        type: "refresh",
        view: view({
          status: "running",
          busy: true,
          streamSeq: 20,
          liveText: "",
          messages: [user(), assistant("## 已收到\n\n完整回复")],
        }),
      },
    );
    expect(committed).toMatchObject({ liveText: "", streamSeq: 20, viewSeq: 20 });
    expect(isThreadStreaming(committed)).toBe(true);
    for (const frame of [
      { type: "live" as const, seq: 11, delta: { kind: "text", delta: "## 已收到" } },
      { type: "live" as const, seq: 20, delta: { kind: "text", delta: "## 已收到" } },
      { type: "event" as const, seq: 20, clearLive: true },
    ]) {
      expect(threadReducer(committed, frame)).toBe(committed);
    }
    expect(
      isThreadStreaming(threadReducer(committed, { type: "status", seq: 21, status: "idle" })),
    ).toBe(false);
    const leading = threadReducer(
      stateOf(view({ status: "running", busy: true, streamSeq: 10, liveText: "A" })),
      {
        type: "refresh",
        view: view({
          status: "running",
          busy: true,
          streamSeq: 14,
          liveText: "ABC",
          messages: [user()],
        }),
      },
    );
    expect(leading).toMatchObject({ liveText: "ABC", streamSeq: 14 });
    expect(
      threadReducer(leading, { type: "live", seq: 11, delta: { kind: "text", delta: "B" } }),
    ).toBe(leading);
    expect(
      threadReducer(leading, { type: "live", seq: 15, delta: { kind: "text", delta: "D" } })
        .liveText,
    ).toBe("ABCD");
    const reconnect = threadReducer(
      stateOf(view({ status: "running", busy: true, streamSeq: 10, liveText: "old" })),
      {
        type: "snapshot",
        view: view({ status: "running", busy: true, streamSeq: 30, liveText: "X" }),
      },
    );
    expect(threadReducer(reconnect, { type: "refresh", view: view({ streamSeq: 22 }) })).toBe(
      reconnect,
    );
    expect(
      threadReducer(reconnect, { type: "live", seq: 25, delta: { kind: "text", delta: "no" } }),
    ).toBe(reconnect);
    expect(
      threadReducer(reconnect, { type: "live", seq: 31, delta: { kind: "text", delta: "Y" } })
        .liveText,
    ).toBe("XY");
  });
  it("tracks transient tool preparation rows, prunes settled calls, and clears on idle", () => {
    let state = stateOf(view({ status: "running", busy: true, streamSeq: 10 }));
    state = threadReducer(state, {
      type: "live",
      seq: 11,
      delta: {
        kind: "tool",
        phase: "preparing",
        index: 1,
        callId: "c1",
        name: "subagent",
        detail: "查证早期",
        argsChars: 20,
        argsComplete: false,
      },
    });
    state = threadReducer(state, {
      type: "live",
      seq: 12,
      delta: {
        kind: "tool",
        phase: "preparing",
        index: 2,
        callId: "c2",
        name: "search_text",
        detail: "郭靖",
        argsChars: 10,
        argsComplete: false,
      },
    });
    expect(state.liveTools.map((tool) => tool.index)).toEqual([1, 2]);
    expect(state.liveText).toBe("");
    expect(isThreadStreaming({ view: state.view, liveText: "", liveTools: state.liveTools })).toBe(
      true,
    );
    state = threadReducer(state, {
      type: "live",
      seq: 13,
      delta: {
        kind: "tool",
        phase: "ready",
        index: 1,
        callId: "c1",
        name: "subagent",
        detail: "查证早期培育线",
        argsChars: 40,
        argsComplete: true,
      },
    });
    expect(state.liveTools.find((tool) => tool.index === 1)).toMatchObject({
      phase: "ready",
      argsComplete: true,
      detail: "查证早期培育线",
    });
    state = threadReducer(state, {
      type: "refresh",
      view: view({
        status: "running",
        busy: true,
        streamSeq: 14,
        presentations: [makePresentation({ callId: "c1" })],
      }),
    });
    expect(state.liveTools.map((tool) => tool.index)).toEqual([2]);
    state = threadReducer(state, {
      type: "live",
      seq: 15,
      delta: { kind: "tool", phase: "clear" },
    });
    expect(state.liveTools).toEqual([]);
    let active = threadReducer(state, {
      type: "live",
      seq: 16,
      delta: {
        kind: "tool",
        phase: "preparing",
        index: 3,
        callId: "c3",
        name: "read_chapter",
        detail: "第 1 章",
        argsChars: 5,
        argsComplete: false,
      },
    });
    active = threadReducer(active, { type: "status", seq: 17, status: "idle" });
    expect(active.liveTools).toEqual([]);
    active = threadReducer(active, {
      type: "live",
      seq: 18,
      delta: { kind: "tool", phase: "preparing", index: 4, callId: "c4", name: "echo" },
    });
    active = threadReducer(active, { type: "event", seq: 19, clearLive: true });
    expect(active.liveTools).toEqual([]);
  });
});
