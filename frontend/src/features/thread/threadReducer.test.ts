import { describe, expect, it } from "vitest";

import { ApiError } from "@/api/client";
import type { SessionView } from "@/api/types";
import { makeApproval, makeMessage, makeView } from "@/test/factories";

import {
  initialThreadState,
  isAwaitingApproval,
  isThreadStreaming,
  threadReducer,
  type ThreadState,
} from "./threadReducer";

function ready(overrides: Partial<SessionView> = {}): ThreadState {
  return {
    view: makeView(overrides),
    liveText: "",
    loading: false,
    loadError: null,
  };
}

describe("threadReducer", () => {
  it("resets, loads and surfaces load errors", () => {
    const loading = threadReducer(initialThreadState, { type: "loading" });
    expect(loading.loading).toBe(true);
    expect(loading.view).toBeNull();
    const error = new ApiError("not found", {
      code: "SESSION_NOT_FOUND",
      status: 404,
      retryable: false,
    });
    const failed = threadReducer(loading, { type: "load_error", error });
    expect(failed.loadError).toBe(error);
    expect(failed.loading).toBe(false);
    const initial = threadReducer(failed, {
      type: "initial",
      view: makeView({ liveText: "旧片段" }),
    });
    expect(initial.loadError).toBeNull();
    expect(initial.liveText).toBe("旧片段");
    expect(threadReducer(initial, { type: "reset" })).toEqual(initialThreadState);
  });

  it("replaces state from snapshots and resets live text", () => {
    const state = ready({ liveText: "old", status: "running" });
    const next = threadReducer(
      { ...state, liveText: "stale" },
      { type: "snapshot", view: makeView({ liveText: "fresh", streamSeq: 9 }) },
    );
    expect(next.liveText).toBe("fresh");
    expect(next.view?.streamSeq).toBe(9);
  });

  it("appends text deltas but ignores reasoning and empty chunks", () => {
    const state = ready({ status: "running" });
    let next = threadReducer(state, {
      type: "live",
      delta: { kind: "reasoning", delta: "想一想" },
    });
    expect(next.liveText).toBe("");
    next = threadReducer(next, { type: "live", delta: { kind: "text", delta: "你" } });
    next = threadReducer(next, { type: "live", delta: { delta: "好" } });
    next = threadReducer(next, { type: "live", delta: { delta: "" } });
    expect(next.liveText).toBe("你好");
    expect(threadReducer(initialThreadState, { type: "live", delta: { delta: "x" } })).toBe(
      initialThreadState,
    );
  });

  it("preserves live text during running refreshes and clears it when idle", () => {
    const running = ready({ status: "running" });
    const streamed = { ...running, liveText: "已经输出" };
    const refreshed = threadReducer(streamed, {
      type: "refresh",
      view: makeView({ status: "running", liveText: "服务端旧快照" }),
    });
    expect(refreshed.liveText).toBe("已经输出");
    const finished = threadReducer(refreshed, {
      type: "refresh",
      view: makeView({ status: "idle", eventCount: 5 }),
    });
    expect(finished.liveText).toBe("");
    expect(finished.view?.eventCount).toBe(5);
  });

  it("updates status and clears live text when the turn stops", () => {
    const streaming = { ...ready(), liveText: "半截", view: makeView({ status: "running" }) };
    const stopped = threadReducer(streaming, { type: "status", status: "idle" });
    expect(stopped.liveText).toBe("");
    expect(stopped.view?.status).toBe("idle");
    expect(stopped.view?.busy).toBe(false);
    const started = threadReducer(stopped, { type: "status", status: "running" });
    expect(started.view?.status).toBe("running");
  });

  it("upserts and resolves approvals while preserving order", () => {
    const state = ready();
    const first = makeApproval({ id: "apr_1", createdAt: 20 });
    const second = makeApproval({ id: "apr_2", createdAt: 10 });
    let next = threadReducer(state, { type: "approval", approval: first });
    next = threadReducer(next, { type: "approval", approval: second });
    expect(next.view?.pendingApprovals.map((item) => item.id)).toEqual(["apr_2", "apr_1"]);
    next = threadReducer(next, { type: "approval_resolved", approvalId: "apr_1" });
    expect(next.view?.pendingApprovals.map((item) => item.id)).toEqual(["apr_2"]);
    expect(isAwaitingApproval(next.view)).toBe(true);
    expect(threadReducer(next, { type: "approval_resolved", approvalId: "missing" })).toBe(next);
  });

  it("derives streaming and awaiting flags", () => {
    expect(isThreadStreaming(ready({ status: "running" }))).toBe(true);
    expect(isThreadStreaming({ ...ready(), liveText: "x" })).toBe(true);
    expect(isThreadStreaming(ready({ status: "idle" }))).toBe(false);
    expect(
      isAwaitingApproval(
        makeView({ pendingApprovals: [makeApproval()], messages: [makeMessage()] }),
      ),
    ).toBe(true);
  });
});
