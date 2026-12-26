import { describe, expect, it } from "vitest";
import { eventEffects, parseStreamMessage, subagentSummaryChanged } from "@/features/thread/stream";
describe("stream protocol", () => {
  it("parses known frames and rejects malformed or unknown payloads", () => {
    expect(parseStreamMessage('{"type":"status","status":"running"}')).toEqual({
      type: "status",
      status: "running",
    });
    expect(parseStreamMessage('{"type":"snapshot","id":"s1","streamSeq":4}')).toMatchObject({
      type: "snapshot",
      id: "s1",
      streamSeq: 4,
    });
    expect(parseStreamMessage('{"type":"unknown"}')).toBeNull();
    expect(parseStreamMessage("not json")).toBeNull();
  });
  it("classifies durable refresh/clear effects and live-only stream events", () => {
    expect(eventEffects("assistant/message")).toEqual({ refresh: true, clearLive: true });
    expect(eventEffects("assistant/attempt")).toEqual({ refresh: true, clearLive: true });
    expect(eventEffects("turn/end")).toEqual({ refresh: true, clearLive: true });
    expect(eventEffects("user/message")).toEqual({ refresh: true, clearLive: false });
    expect(eventEffects("agent/inbox/spliced")).toEqual({ refresh: true, clearLive: false });
    expect(eventEffects("tool/result")).toEqual({ refresh: true, clearLive: false });
    expect(eventEffects("assistant/stream")).toEqual({ refresh: false, clearLive: false });
    expect(eventEffects("step/start")).toEqual({ refresh: false, clearLive: false });
  });
  it("only refreshes the parent snapshot for summary-affecting subagent events", () => {
    expect(subagentSummaryChanged(["session"])).toBe(true);
    expect(subagentSummaryChanged(["subagent/start"])).toBe(true);
    expect(subagentSummaryChanged(["assistant/message"])).toBe(true);
    expect(subagentSummaryChanged(["turn/end", "tool/result"])).toBe(true);
    expect(subagentSummaryChanged(["tool/call", "tool/result"])).toBe(false);
    expect(subagentSummaryChanged(["turn/start"])).toBe(false);
    expect(subagentSummaryChanged(undefined)).toBe(false);
  });
});
