import { describe, expect, it, vi } from "vitest";
import type { ChatMessage, SessionMessagesPage } from "@/api/types";
import {
  exportFileName,
  exportSessionJson,
  exportSessionMarkdown,
  loadFullSessionHistory,
} from "@/features/thread/sessionExport";
import {
  makeAssistantMessage,
  makePresentation,
  makeUserMessage,
  makeView,
} from "../support/factories";

function anchored(message: ChatMessage, anchor: number): ChatMessage {
  return { ...message, anchorSeq: anchor };
}

describe("session export helpers", () => {
  it("loads older pages without duplicating messages and merges presentations", async () => {
    const tail = [
      anchored(makeUserMessage("tail"), 3),
      anchored(makeAssistantMessage("tail answer"), 4),
    ];
    const view = makeView({
      messages: tail,
      hasEarlierMessages: true,
      nextBefore: 3,
      presentations: [makePresentation({ callId: "tail-call", status: "done" })],
    });
    const older: ChatMessage[] = [
      anchored(makeUserMessage("first"), 1),
      anchored(makeAssistantMessage("second"), 2),
    ];
    const fetchPage = vi.fn(async (): Promise<SessionMessagesPage> => ({
      sessionId: "session-1",
      messages: older,
      presentations: [makePresentation({ callId: "old-call", status: "done" })],
      messagesTotal: 4,
      hasEarlierMessages: false,
      nextBefore: null,
      messageWindow: 2,
      eventCount: 2,
      streamSeq: 2,
    }));
    const history = await loadFullSessionHistory("session-1", view, fetchPage);
    expect(fetchPage).toHaveBeenCalledWith("session-1", 3, undefined);
    expect(history.messages.map((message) => message.anchorSeq)).toEqual([1, 2, 3, 4]);
    expect(history.presentations.map((item) => item.callId).sort()).toEqual([
      "old-call",
      "tail-call",
    ]);
  });

  it("renders markdown with readable citations, tool summaries and interrupted draft", () => {
    const assistant: ChatMessage = {
      ...makeAssistantMessage(""),
      content: [
        {
          type: "text",
          text: "结论见[原文](cite:2:10-12)与[另一处](cite:2:20)。",
        },
        { type: "tool-call", id: "call-1", name: "read_chapter", arguments: '{"seq":1}' },
      ],
    };
    const view = makeView({
      title: "导出测试",
      messages: [anchored(makeUserMessage("问题"), 1), anchored(assistant, 2)],
      presentations: [
        makePresentation({
          callId: "call-1",
          status: "done",
          callView: { title: "读取章节" },
        }),
      ],
      interruptedDraft: { text: "半截 [原句](cite:1:1)", reason: "interrupted" },
    });
    const markdown = exportSessionMarkdown({
      sessionId: "session-1",
      view,
      history: { messages: view.messages, presentations: view.presentations },
      citationLabel: (reference) =>
        `第${reference.seq}章 行${reference.startLine}${
          reference.endLine > reference.startLine ? `–${reference.endLine}` : ""
        }`,
      exportedAt: new Date("2026-01-01T00:00:00Z"),
    });
    expect(markdown).toContain("# 导出测试");
    expect(markdown).toContain("## 用户");
    expect(markdown).toContain("## 助手");
    expect(markdown).toContain("原文（第2章 行10–12）");
    expect(markdown).toContain("另一处（第2章 行20）");
    expect(markdown).toContain("- 工具：读取章节（完成）");
    expect(markdown).toContain("## 已中断的回复（未完成）");
    expect(markdown).toContain("半截 原句（第1章 行1）");
    expect(markdown).not.toContain("cite:");

    const generic = exportSessionMarkdown({
      sessionId: "session-1",
      view,
      history: { messages: view.messages, presentations: view.presentations },
    });
    expect(generic).toContain("第 2 节 · 第 10–12 行");
  });

  it("excludes internal notices such as tool-jobs from markdown while keeping human turns", () => {
    const toolJobsNotice: ChatMessage = {
      id: "tool-jobs-notice",
      role: "user",
      content: [{ type: "text", text: "TOOL_JOBS_HIDDEN_FROM_EXPORT" }],
      source: { kind: "tool-jobs" },
    };
    const relayNotice: ChatMessage = {
      id: "agent-relay",
      role: "user",
      content: [{ type: "text", text: "AGENT_RELAY_HIDDEN_FROM_EXPORT" }],
      source: { kind: "agent-message" },
    };
    const view = makeView({
      title: "导出过滤",
      messages: [
        anchored(makeUserMessage("导出中的真实问题"), 1),
        anchored(toolJobsNotice, 2),
        anchored(relayNotice, 3),
        anchored(makeAssistantMessage("导出中的真实回答"), 4),
      ],
    });
    const markdown = exportSessionMarkdown({
      sessionId: "session-1",
      view,
      history: { messages: view.messages, presentations: [] },
      exportedAt: new Date("2026-01-01T00:00:00Z"),
    });
    expect(markdown).toContain("导出中的真实问题");
    expect(markdown).toContain("导出中的真实回答");
    expect(markdown).not.toContain("TOOL_JOBS_HIDDEN_FROM_EXPORT");
    expect(markdown).not.toContain("AGENT_RELAY_HIDDEN_FROM_EXPORT");
  });

  it("renders approval-rejected tools as 已拒绝 without technical error details", () => {
    // 契约：审批拒绝是用户的正常决定，导出里的工具状态也应为“已拒绝”，
    // 不得出现失败/APPROVAL_REJECTED/英文内部信息；普通错误仍为“失败”。
    const rejectedPresentation = makePresentation({
      callId: "call-rejected",
      name: "save_note",
      status: "error",
      isError: true,
      callView: { title: "保存笔记" },
      error: {
        name: "ApprovalError",
        code: "APPROVAL_REJECTED",
        message: 'tool "save_note" approval was rejected',
      },
      resultText: 'Error: tool "save_note" approval was rejected',
    });
    const orphanRejected = makePresentation({
      callId: "call-orphan-rejected",
      name: "save_note",
      status: "error",
      isError: true,
      callView: { title: "孤儿工具" },
      error: {
        name: "ApprovalError",
        code: "APPROVAL_REJECTED",
        message: 'tool "save_note" approval was rejected',
      },
    });
    const assistant: ChatMessage = {
      ...makeAssistantMessage(""),
      content: [
        { type: "text", text: "我先保存这条笔记。" },
        { type: "tool-call", id: "call-rejected", name: "save_note", arguments: '{"text":"E2E"}' },
      ],
    };
    const rejectedView = makeView({
      title: "审批导出",
      messages: [anchored(makeUserMessage("请保存"), 1), anchored(assistant, 2)],
      presentations: [rejectedPresentation, orphanRejected],
    });
    const rejectedMarkdown = exportSessionMarkdown({
      sessionId: "session-1",
      view: rejectedView,
      history: { messages: rejectedView.messages, presentations: rejectedView.presentations },
      exportedAt: new Date("2026-01-01T00:00:00Z"),
    });
    expect(rejectedMarkdown).toContain("- 工具：保存笔记（已拒绝）");
    expect(rejectedMarkdown).toContain("- 工具：孤儿工具（已拒绝）");
    expect(rejectedMarkdown).not.toContain("失败");
    expect(rejectedMarkdown).not.toContain("APPROVAL_REJECTED");
    expect(rejectedMarkdown).not.toMatch(/approval\s+(was\s+)?rejected/i);
    // 原始 JSON 导出是完整记录，仍保留后端错误码；安静化只作用于 Markdown 展示。
    const rejectedJson = JSON.parse(
      exportSessionJson(
        "session-1",
        rejectedView,
        { messages: rejectedView.messages, presentations: rejectedView.presentations },
        new Date("2026-01-01T00:00:00Z"),
      ),
    );
    expect(rejectedJson.presentations[0]?.error?.code).toBe("APPROVAL_REJECTED");

    const failedPresentation = makePresentation({
      callId: "call-failed",
      name: "save_note",
      status: "error",
      isError: true,
      callView: { title: "保存笔记" },
      error: { name: "ToolError", code: "TOOL_ERROR", message: "工具执行出错，请查看日志。" },
      resultText: "工具执行出错，请查看日志。",
    });
    const failedAssistant: ChatMessage = {
      ...makeAssistantMessage(""),
      content: [
        { type: "text", text: "保存没有成功。" },
        { type: "tool-call", id: "call-failed", name: "save_note", arguments: '{"text":"E2E"}' },
      ],
    };
    const failedView = makeView({
      title: "错误对照",
      messages: [anchored(makeUserMessage("请保存"), 1), anchored(failedAssistant, 2)],
      presentations: [failedPresentation],
    });
    const failedMarkdown = exportSessionMarkdown({
      sessionId: "session-1",
      view: failedView,
      history: { messages: failedView.messages, presentations: failedView.presentations },
      exportedAt: new Date("2026-01-01T00:00:00Z"),
    });
    expect(failedMarkdown).toContain("- 工具：保存笔记（失败）");
    expect(failedMarkdown).not.toContain("已拒绝");
  });

  it("exports raw JSON, sanitizes filenames, and does not fetch without earlier pages", async () => {
    const view = makeView({
      title: "会话: 标题/测试?",
      messages: [anchored(makeUserMessage("hi"), 1)],
      hasEarlierMessages: false,
      nextBefore: null,
    });
    const fetchPage = vi.fn();
    const history = await loadFullSessionHistory("session-1", view, fetchPage);
    expect(fetchPage).not.toHaveBeenCalled();
    const json = JSON.parse(
      exportSessionJson("session-1", view, history, new Date("2026-01-01T00:00:00Z")),
    );
    expect(json.schemaVersion).toBe(1);
    expect(json.sessionId).toBe("session-1");
    expect(json.messages).toHaveLength(1);
    expect(exportFileName("会话: 标题/测试?", "md")).toBe("会话- 标题-测试-.md");
  });
});
