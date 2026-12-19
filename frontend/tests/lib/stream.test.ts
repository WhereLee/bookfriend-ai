import { describe, expect, it } from "vitest";
import { eventEffects, parseStreamMessage } from "@/features/thread/stream";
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
    expect(eventEffects("tool/result")).toEqual({ refresh: true, clearLive: false });
    expect(eventEffects("assistant/stream")).toEqual({ refresh: false, clearLive: false });
    expect(eventEffects("step/start")).toEqual({ refresh: false, clearLive: false });
  });
});
