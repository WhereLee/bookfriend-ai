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
