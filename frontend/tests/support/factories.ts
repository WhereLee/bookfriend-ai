import type {
  ChatMessage,
  HealthPayload,
  PendingApproval,
  SessionView,
  ToolPresentation,
  UsageInfo,
} from "@/api/types";
import type { NovelBook, NovelSessionSummary, NovelSessionView } from "@/api/novel";
export function makeUsage(overrides: Partial<UsageInfo> = {}): UsageInfo {
  return {
    inputTokens: 120,
    outputTokens: 40,
    totalTokens: 160,
    cacheReadTokens: 0,
    cacheWriteTokens: 0,
    reasoningTokens: 0,
    calls: 1,
    estimatedCalls: 0,
    ...overrides,
  };
}
const emptyCircuit = {
  providers: {},
  counters: {},
  config: { enabled: true, failureThreshold: 3, cooldownS: 30 },
};
export function makeHealth(overrides: Partial<HealthPayload> = {}): HealthPayload {
  return {
    ok: true,
    mode: "local-single-user",
    modelConfigured: true,
    provider: "fixture",
    model: "fixture-markdown",
    protocol: "chat_completions",
    contextWindow: 128_000,
    maxOutputTokens: 4096,
    routes: [
      {
        provider: "fixture",
        model: "fixture-markdown",
        protocol: "chat_completions",
        contextWindow: 128_000,
        maxOutputTokens: 4096,
      },
    ],
    compactEnabled: true,
    compactThresholdTokens: 102_400,
    compactRetainTokens: 19_824,
    compactSummaryMaxTokens: 4096,
    headroomTokens: 0,
    maxParallelTools: 10,
    maxBodyBytes: 8_388_608,
    instructions: { files: ["AGENTS.md"], chars: 1200, maxBytes: 65_536 },
    circuit: {
      providers: {},
      counters: {
        circuit_open: 0,
        circuit_failures: 0,
        circuit_skips: 0,
        circuit_probes: 0,
        circuit_recoveries: 0,
      },
      config: { enabled: true, failureThreshold: 3, cooldownS: 30 },
    },
    approval: { enabled: true, mode: "web" },
    orchestration: {
      jobs: { enabled: true, maxConcurrentTotal: 64, maxConcurrentPerOwner: 10 },
      subagents: { enabled: true, maxActive: 8, maxDepth: 1, maxActiveTotal: 64, active: 0 },
    },
    ...overrides,
  };
}
export function makeNovelBook(overrides: Partial<NovelBook> = {}): NovelBook {
  return {
    id: "book-1",
    title: "测试小说",
    author: "测试作者",
    chapterCount: 2,
    charCount: 1_200,
    createdAt: "2026-12-20T00:00:00Z",
    ...overrides,
  };
}
export function makeView(overrides: Partial<NovelSessionView> = {}): NovelSessionView {
  const messages = overrides.messages ?? [];
  return {
    id: "session-1",
    title: "测试会话",
    createdAt: 1_700_000_000_000,
    updatedAt: 1_700_000_060_000,
    status: "idle",
    busy: false,
    messages,
    messagesTotal: overrides.messagesTotal ?? messages.length,
    hasEarlierMessages: overrides.hasEarlierMessages ?? false,
    nextBefore: overrides.nextBefore ?? null,
    messageWindow: overrides.messageWindow ?? 200,
    eventCount: 0,
    streamSeq: 3,
    liveText: "",
    interruptedDraft: null,
    lastTurnError: null,
    retryState: null,
    presentations: [],
    usage: makeUsage({ calls: 0, inputTokens: 0, outputTokens: 0, totalTokens: 0 }),
    pendingApprovals: [],
    circuit: emptyCircuit,
    instructions: { files: [], chars: 0, maxBytes: 65_536 },
    jobs: { enabled: true, jobs: [] },
    subagents: { enabled: true, capacity: null, subagents: [] },
    pendingInputs: [],
    needsResume: false,
    contextTokens: 400,
    contextWindow: 128_000,
    compactEnabled: true,
    compactThresholdTokens: 102_400,
    compactRetainTokens: 19_824,
    compactSummaryMaxTokens: 4096,
    headroomTokens: 0,
    modelConfigured: true,
    ...overrides,
  };
}
export function makeSessionSummary(
  overrides: Partial<NovelSessionSummary> = {},
): NovelSessionSummary {
  return {
    id: "session-1",
    title: "测试会话",
    createdAt: 1_700_000_000_000,
    updatedAt: 1_700_000_060_000,
    eventCount: 12,
    status: "idle",
    needsResume: false,
    ...overrides,
  };
}
export function makeMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return { role: "assistant", content: [{ type: "text", text: "你好" }], ...overrides };
}
export function makeUserMessage(text: string): ChatMessage {
  return { id: `u-${text}`, role: "user", content: [{ type: "text", text }] };
}
export function makeAssistantMessage(text: string): ChatMessage {
  return { id: `a-${text}`, role: "assistant", content: [{ type: "text", text }] };
}
export function makePresentation(overrides: Partial<ToolPresentation> = {}): ToolPresentation {
  return {
    callId: "call-1",
    name: "save_note",
    arguments: { text: "hello" },
    sideEffects: { readOnly: false, idempotent: true },
    status: "done",
    ...overrides,
  };
}
export function makeApproval(overrides: Partial<PendingApproval> = {}): PendingApproval {
  return {
    id: "apr_1",
    sessionId: "session-1",
    callId: "call-1",
    toolName: "save_note",
    arguments: { text: "hello" },
    reason: null,
    sideEffects: { readOnly: false, idempotent: true },
    createdAt: 1_700_000_000_000,
    ...overrides,
  };
}
export function makeDiagnosticsView(): SessionView {
  return makeView({
    id: "session-1",
    title: "诊断会话",
    eventCount: 42,
    contextTokens: 110_000,
    usage: makeUsage({
      inputTokens: 900,
      outputTokens: 300,
      totalTokens: 1200,
      cacheReadTokens: 200,
      cacheWriteTokens: 50,
      reasoningTokens: 10,
      calls: 3,
      estimatedCalls: 1,
    }),
    circuit: {
      providers: {
        fixture: { state: "open", consecutiveFailures: 3, opens: 2, cooldownRemainingS: 12 },
      },
      counters: {
        circuit_open: 2,
        circuit_failures: 5,
        circuit_skips: 1,
        circuit_probes: 1,
        circuit_recoveries: 0,
      },
      config: { enabled: true, failureThreshold: 3, cooldownS: 30 },
    },
    instructions: { files: ["AGENTS.md", "docs/rules.md"], chars: 2048, maxBytes: 65_536 },
    jobs: {
      enabled: true,
      jobs: [
        {
          id: "job-1",
          kind: "analysis",
          label: "后台分析",
          status: "running",
          startedAt: 1_700_000_000_000,
        },
      ],
    },
    subagents: {
      enabled: true,
      capacity: { limit: 8, active: 2, forSession: 1 },
      subagents: [
        {
          childId: "child-1",
          name: "researcher",
          label: "调研子任务",
          mode: "subagent",
          status: "completed",
          resultText: "子任务结论",
          interrupted: false,
        },
      ],
    },
  });
}
