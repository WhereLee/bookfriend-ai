import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SideEffectBadges } from "@/components/tool/SideEffectBadges";
import { excerpt, formatNumber, formatPercent, groupSessionsByDay } from "@/lib/format";
import {
  approvalSummary,
  draftReasonLabel,
  jobStatusLabel,
  sideEffectBadges,
  subagentStatusLabel,
  toolStatusLabel,
} from "@/lib/labels";
import {
  blocksText,
  contentBlocks,
  isContextSourceMessage,
  messageText,
  reasoningText,
  toolCallBlocks,
  toolCallIdOf,
} from "@/lib/messages";
import { messageWindow, projectThreadMessages, visibleInterruptedDraft } from "@/lib/threadView";
import {
  makeApproval,
  makeMessage,
  makePresentation,
  makeSessionSummary,
} from "../support/factories";
import { F2_MESSAGES } from "../support/fixtures";
describe("shared helpers", () => {
  it("F2 projection filters system/developer, hides presented tools and keeps orphan tools", () => {
    const messages = F2_MESSAGES;
    const presentation = (callId: string) => makePresentation({ callId });
    const projection = projectThreadMessages({
      messages,
      presentations: [presentation("c1"), presentation("c2"), presentation("c3")],
      approvals: [makeApproval({ id: "apr-c3", callId: "c3" })],
    });
    expect(projection.messages.map((item) => item.key)).toEqual([
      "user:2",
      "message:a1",
      "message:m-orphan",
    ]);
    const visible = JSON.stringify(projection.messages);
    expect(visible).toContain("ORPHAN_VISIBLE");
    for (const hidden of ["SYSTEM_HIDDEN", "DEV_HIDDEN", "TOOL_HIDDEN_C1", "TOOL_HIDDEN_C2"]) {
      expect(visible).not.toContain(hidden);
    }
    expect(projection.unmatchedTools.map((item) => item.key)).toEqual(["c3"]);
    expect(projection.unmatchedTools[0]?.approvalPending).toBe(true);
  });
  it("extracts message blocks/tool calls and formats numbers, times and day groups", () => {
    const message = makeMessage({
      content: [
        { type: "reasoning", text: "先想一想" },
        { type: "text", text: "第一段" },
        { type: "text", text: "第二段" },
      ],
    });
    expect([messageText(message), reasoningText(message), contentBlocks(message).length]).toEqual([
      "第一段\n第二段",
      "先想一想",
      3,
    ]);
    const tool = makeMessage({
      content: [
        { type: "text", text: "我来保存" },
        { type: "tool-call", id: "call-1", name: "save_note", arguments: { text: "hello" } },
      ],
    });
    expect(toolCallBlocks(tool)).toEqual([
      { type: "tool-call", id: "call-1", name: "save_note", arguments: { text: "hello" } },
    ]);
    expect([
      toolCallIdOf(makeMessage({ role: "tool", toolCallId: "c2" })),
      toolCallIdOf(makeMessage({ role: "tool", source: { callId: "c4" } })),
    ]).toEqual(["c2", "c4"]);
    expect(
      blocksText(
        makeMessage({
          content: [
            null as never,
            { type: "text", text: 5 as never },
            { type: "text", text: "ok" },
          ],
        }).content,
      ),
    ).toBe("ok");
    for (const [value, total, expected] of [
      [402, 128_000, "<1%"],
      [512, 10_240, "5.0%"],
      [20_000, 10_000, "100%"],
      [10, 0, "—"],
    ] as Array<[number, number, string]>) {
      expect(formatPercent(value, total)).toBe(expected);
    }
    expect([
      formatNumber(128_000),
      formatNumber(undefined),
      excerpt("  第一行\n第二行  内容  ", 6),
    ]).toEqual(["128,000", "—", "第一行 第…"]);
    const now = new Date(2026, 11, 19, 12, 0, 0).getTime();
    const today = new Date(2026, 11, 19, 9, 30, 0).getTime();
    const yesterday = new Date(2026, 11, 18, 23, 0, 0).getTime();
    const groups = groupSessionsByDay(
      [
        makeSessionSummary({ id: "today", updatedAt: today }),
        makeSessionSummary({ id: "yesterday", updatedAt: yesterday }),
        makeSessionSummary({ id: "older", updatedAt: now - 7 * 24 * 3600 * 1000 }),
      ],
      now,
    );
    expect(groups.map((group) => group.label)).toEqual(["今天", "昨天", "更早"]);
  });
  it("maps used labels, approval summaries and side-effect badge order", () => {
    expect(
      ["running", "stopping", "completed", "killed", "failed", "custom", undefined].map((status) =>
        jobStatusLabel(status),
      ),
    ).toEqual(["运行中", "正在终止", "已完成", "已终止", "失败", "custom", "未知"]);
    expect(
      ["running", "completed", "max-tokens", "refusal", "missing", "error", "aborted"].map(
        subagentStatusLabel,
      ),
    ).toEqual(["运行中", "已完成", "触及输出上限", "模型拒绝", "记录缺失", "失败", "已中止"]);
    expect([
      toolStatusLabel("running"),
      toolStatusLabel("running", true),
      toolStatusLabel("error"),
      toolStatusLabel("done"),
    ]).toEqual(["运行中", "等待审批", "失败", "完成"]);
    expect(
      ["interrupted", "aborted", "error", "custom", null].map((reason) => draftReasonLabel(reason)),
    ).toEqual(["会话中断", "已中止", "生成出错", "custom", "未完成"]);
    for (const [args, expected] of [
      ["raw", "raw"],
      [{ path: " p ", text: "t" }, "p"],
      [{ text: " t ", query: "q" }, "t"],
      [{ other: "x" }, ""],
      [[], ""],
    ] as Array<[unknown, string]>) {
      expect(approvalSummary(makeApproval({ arguments: args }))).toBe(expected);
    }
    expect(sideEffectBadges({ readOnly: true, idempotent: true })).toEqual([
      { tone: "success", label: "只读" },
    ]);
    expect(sideEffectBadges({ readOnly: false, idempotent: true })).toEqual([
      { tone: "warning", label: "非只读" },
      { tone: "neutral", label: "幂等" },
    ]);
    expect(
      sideEffectBadges({
        readOnly: false,
        requiresApproval: true,
        destructive: true,
        openWorld: true,
        idempotent: false,
      }).map((badge) => `${badge.tone}:${badge.label}`),
    ).toEqual(["warning:非只读", "warning:需审批", "danger:破坏性", "warning:开放世界"]);
  });
  it("windows long histories and hides interrupted drafts while streaming", () => {
    const entries = Array.from({ length: 205 }, (_, index) => ({
      key: `k-${index}`,
      message: makeMessage({ id: `m-${index}` }),
    }));
    const windowed = messageWindow(entries, 200);
    expect([
      windowed.hiddenCount,
      windowed.visibleMessages[0]?.key,
      windowed.visibleMessages.at(-1)?.key,
    ]).toEqual([5, "k-5", "k-204"]);
    expect(messageWindow(entries.slice(0, 200), 200)).toEqual({
      hiddenCount: 0,
      visibleMessages: entries.slice(0, 200),
    });
    const draft = { text: "半截", turn: 2, reason: "interrupted" };
    expect(visibleInterruptedDraft({ draft, hasDraft: true })).toEqual(draft);
    expect(visibleInterruptedDraft({ draft, hasDraft: true }, true)).toBeNull();
    expect(visibleInterruptedDraft({ draft: null, hasDraft: false })).toBeNull();
  });
  it("SideEffectBadges renders plain-text side effects", () => {
    const plain = render(<SideEffectBadges sideEffects={{ readOnly: false, idempotent: true }} />);
    expect(plain.container.textContent).toBe("非只读·幂等");
    plain.unmount();
  });
  it("hides all internal user-message sources from the visible thread and keeps human messages", () => {
    // 契约：6 种 context 注入 + subagent-settled + agent-message + tool-jobs 都不是可见聊天内容。
    const internalKinds = [
      "runtime-context",
      "compact-checkpoint",
      "system-prompt",
      "agent-instructions",
      "time-context",
      "session-reference",
      "subagent-settled",
      "agent-message",
      "tool-jobs",
    ];
    const messages = [
      makeMessage({ id: "u", role: "user", content: [{ type: "text", text: "真实问题" }] }),
      ...internalKinds.map((kind) =>
        makeMessage({
          id: `internal-${kind}`,
          role: "user",
          content: [{ type: "text", text: `INTERNAL_${kind}` }],
          source: { kind },
        }),
      ),
      makeMessage({ id: "a", content: [{ type: "text", text: "最终回答" }] }),
    ];
    for (const kind of internalKinds) {
      expect(
        isContextSourceMessage(
          makeMessage({ role: "user", content: [{ type: "text", text: "x" }], source: { kind } }),
        ),
      ).toBe(true);
    }
    expect(
      isContextSourceMessage(makeMessage({ role: "user", content: [{ type: "text", text: "x" }] })),
    ).toBe(false);
    const projection = projectThreadMessages({ messages, presentations: [] });
    expect(projection.messages.map(({ message }) => message.role)).toEqual(["user", "assistant"]);
    expect(projection.messages.map(({ message }) => message.id)).toEqual(["u", "a"]);
    const visible = JSON.stringify(projection.messages);
    expect(visible).toContain("真实问题");
    expect(visible).toContain("最终回答");
    for (const kind of internalKinds) expect(visible).not.toContain(`INTERNAL_${kind}`);
  });
});
