import type { ServerStreamMessage } from "@/api/types";

const STREAM_TYPES = new Set([
  "snapshot",
  "live",
  "event",
  "status",
  "approval",
  "approval_resolved",
  "job_event",
  "subagent_event",
  "error",
  "warning",
  "closed",
]);

const REFRESH_EVENT_TYPES = new Set([
  "user/message",
  "agent/inbox/spliced",
  "assistant/message",
  "assistant/attempt",
  "tool/call",
  "tool/result",
  "turn/start",
  "turn/end",
  "compaction/start",
  "compaction/summary",
  "compaction/end",
  "session/end-seed",
  "llm/fallback",
]);

const CLEAR_LIVE_EVENT_TYPES = new Set([
  "assistant/message",
  "assistant/attempt",
  "turn/start",
  "turn/end",
]);

const SUBAGENT_SUMMARY_EVENT_TYPES = new Set([
  "session",
  "subagent/start",
  "subagent/end",
  "assistant/message",
  "turn/end",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function parseStreamMessage(raw: string): ServerStreamMessage | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isRecord(parsed) || typeof parsed.type !== "string") return null;
  if (!STREAM_TYPES.has(parsed.type)) return null;
  return parsed as unknown as ServerStreamMessage;
}

export function eventEffects(eventType: string): {
  refresh: boolean;
  clearLive: boolean;
} {
  return {
    refresh: REFRESH_EVENT_TYPES.has(eventType),
    clearLive: CLEAR_LIVE_EVENT_TYPES.has(eventType),
  };
}

export function subagentSummaryChanged(eventTypes: readonly string[] | undefined): boolean {
  return (eventTypes ?? []).some((eventType) => SUBAGENT_SUMMARY_EVENT_TYPES.has(eventType));
}
