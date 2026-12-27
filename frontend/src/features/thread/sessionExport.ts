import { api } from "@/api/client";
import type {
  ChatMessage,
  InterruptedDraft,
  SessionMessagesPage,
  SessionView,
  ToolCallBlock,
  ToolPresentation,
} from "@/api/types";
import { fallbackCitationLabel, formatCitationLinks, type CitationRef } from "@/lib/citations";
import { contentBlocks, isContextSourceMessage, messageText, reasoningText } from "@/lib/messages";
import { projectThreadMessages } from "@/lib/threadView";
import { isApprovalRejected } from "@/lib/toolPresentation";

const MAX_EXPORT_HISTORY_PAGES = 10_000;

export interface FullSessionHistory {
  messages: ChatMessage[];
  presentations: ToolPresentation[];
}

type FetchMessagesPage = (
  sessionId: string,
  before: number,
  signal?: AbortSignal,
) => Promise<SessionMessagesPage>;

function mergeOlderMessages(existing: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  const existingAnchors = new Set(
    existing
      .map((message) => message.anchorSeq)
      .filter((anchor): anchor is number => typeof anchor === "number"),
  );
  const prepend = incoming.filter(
    (message) => typeof message.anchorSeq !== "number" || !existingAnchors.has(message.anchorSeq),
  );
  return [...prepend, ...existing];
}

export async function loadFullSessionHistory(
  sessionId: string,
  view: SessionView,
  fetchPage: FetchMessagesPage = api.getSessionMessages,
  signal?: AbortSignal,
): Promise<FullSessionHistory> {
  const collected = new Map<string, ToolPresentation>(
    (view.presentations ?? []).map((presentation) => [presentation.callId, presentation]),
  );
  let messages = [...(view.messages ?? [])];
  let cursor = view.hasEarlierMessages ? view.nextBefore : null;
  let guard = 0;
  while (cursor !== null && guard < MAX_EXPORT_HISTORY_PAGES) {
    guard += 1;
    const page = await fetchPage(sessionId, cursor, signal);
    messages = mergeOlderMessages(messages, page.messages ?? []);
    for (const presentation of page.presentations ?? []) {
      if (!collected.has(presentation.callId)) collected.set(presentation.callId, presentation);
    }
    cursor = page.hasEarlierMessages ? page.nextBefore : null;
  }
  return { messages, presentations: [...collected.values()] };
}

export interface ExportMarkdownOptions {
  sessionId: string;
  view: SessionView;
  history: FullSessionHistory;
  citationLabel?: (reference: CitationRef) => string | null | undefined;
  exportedAt?: Date;
}

function toolTitle(presentation: ToolPresentation | undefined, fallbackName: string): string {
  const callTitle = presentation?.callView?.title;
  const resultTitle = presentation?.resultView?.title;
  return callTitle || resultTitle || presentation?.name || fallbackName;
}

function toolStatus(presentation: ToolPresentation | undefined): string {
  if (!presentation) return "未执行";
  if (isApprovalRejected(presentation)) return "已拒绝";
  if (presentation.status === "running") return "进行中";
  if (presentation.status === "error" || presentation.isError) return "失败";
  if (presentation.status === "done") return "完成";
  return presentation.status || "未知";
}

export function exportSessionMarkdown({
  sessionId,
  view,
  history,
  citationLabel,
  exportedAt = new Date(),
}: ExportMarkdownOptions): string {
  const format = (text: string) =>
    formatCitationLinks(
      text,
      (reference) => citationLabel?.(reference) || fallbackCitationLabel(reference),
    );
  const projection = projectThreadMessages({
    messages: history.messages,
    presentations: history.presentations,
    approvals: [],
    interruptedDraft: view.interruptedDraft,
  });
  const lines: string[] = [
    `# ${view.title || "未命名会话"}`,
    "",
    `- 会话 ID：\`${sessionId}\``,
    `- 导出时间：${exportedAt.toISOString()}`,
    "",
  ];
  for (const { message } of projection.messages) {
    if (isContextSourceMessage(message)) continue;
    if (message.role === "user") {
      const text = messageText(message);
      if (!text) continue;
      lines.push("## 用户", "", text, "");
      continue;
    }
    if (message.role !== "assistant") continue;
    const text = messageText(message);
    const reasoning = reasoningText(message);
    const calls = contentBlocks(message).filter(
      (block): block is ToolCallBlock => block.type === "tool-call",
    );
    lines.push("## 助手", "");
    if (message.interrupted === true) {
      lines.push("> 已中断的回复（未完成）", "");
    }
    if (reasoning) {
      lines.push("<details>", "<summary>思考过程</summary>", "", reasoning, "", "</details>", "");
    }
    if (text) {
      lines.push(format(text), "");
    }
    for (const call of calls) {
      const presentation = projection.presentationByCall.get(call.id);
      lines.push(`- 工具：${toolTitle(presentation, call.name)}（${toolStatus(presentation)}）`);
    }
    if (calls.length > 0) lines.push("");
  }
  if (projection.unmatchedTools.length > 0) {
    lines.push("## 工具记录", "");
    for (const item of projection.unmatchedTools) {
      lines.push(
        `- 工具：${toolTitle(item.presentation, item.presentation.name ?? "工具")}（${toolStatus(item.presentation)}）`,
      );
    }
    lines.push("");
  }
  if (projection.draft) {
    lines.push("## 已中断的回复（未完成）", "", format(projection.draft.text), "");
  }
  return `${lines
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trimEnd()}\n`;
}

export function exportSessionJson(
  sessionId: string,
  view: SessionView,
  history: FullSessionHistory,
  exportedAt: Date = new Date(),
): string {
  return (
    JSON.stringify(
      {
        schemaVersion: 1,
        exportedAt: exportedAt.toISOString(),
        sessionId,
        title: view.title,
        createdAt: view.createdAt,
        updatedAt: view.updatedAt,
        messages: history.messages,
        presentations: history.presentations,
        interruptedDraft: view.interruptedDraft as InterruptedDraft | null,
        usage: view.usage,
      },
      null,
      2,
    ) + "\n"
  );
}

export function exportFileName(title: string, extension: "md" | "json"): string {
  const sanitized = Array.from(title || "session", (char) => {
    const code = char.charCodeAt(0);
    return code < 32 || '\\/:*?"<>|'.includes(char) ? "-" : char;
  }).join("");
  const base = sanitized.replace(/\s+/g, " ").trim().slice(0, 80);
  return `${base || "session"}.${extension}`;
}
