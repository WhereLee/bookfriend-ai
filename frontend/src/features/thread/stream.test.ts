import { describe, expect, it } from "vitest";

import { eventEffects, isTextDeltaKind, parseStreamMessage } from "./stream";

describe("stream protocol", () => {
  it("parses known server frames and rejects malformed data", () => {
    expect(parseStreamMessage('{"type":"status","status":"running"}')).toEqual({
      type: "status",
      status: "running",
    });
    expect(parseStreamMessage('{"type":"unknown"}')).toBeNull();
    expect(parseStreamMessage("not json")).toBeNull();
    expect(parseStreamMessage("[]")).toBeNull();
    expect(parseStreamMessage('{"type":3}')).toBeNull();
  });

  it("classifies durable events vs ephemeral live stream events", () => {
    expect(eventEffects("assistant/message")).toEqual({
      refresh: true,
      clearLive: true,
    });
    expect(eventEffects("turn/end")).toEqual({ refresh: true, clearLive: true });
    expect(eventEffects("user/message")).toEqual({
      refresh: true,
      clearLive: false,
    });
    expect(eventEffects("tool/result")).toEqual({
      refresh: true,
      clearLive: false,
    });
    expect(eventEffects("assistant/stream")).toEqual({
      refresh: false,
      clearLive: false,
    });
    expect(eventEffects("step/start")).toEqual({
      refresh: false,
      clearLive: false,
    });
  });

  it("only treats text/untyped deltas as visible live text", () => {
    expect(isTextDeltaKind("text")).toBe(true);
    expect(isTextDeltaKind(undefined)).toBe(true);
    expect(isTextDeltaKind("reasoning")).toBe(false);
  });
});
