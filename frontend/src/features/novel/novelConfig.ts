import type { NovelSessionMode, NovelSessionSummary } from "@/api/novel";

export const NOVEL_MODE_LABEL: Record<NovelSessionMode, string> = {
  regular: "常规",
  research: "调研",
};

export interface NovelModeOption {
  value: NovelSessionMode;
  label: string;
  summary: string;
  hint: string;
}

export const NOVEL_MODE_OPTIONS: readonly NovelModeOption[] = [
  {
    value: "regular",
    label: "常规",
    summary: "边说边查",
    hint: "边说边查：像书友陪你一起翻原文，查到一处说一处。",
  },
  {
    value: "research",
    label: "调研",
    summary: "多路查证",
    hint: "多路查证：把跨章节、多线索的问题交给子代理并行调查后再梳理。",
  },
];

export function sessionModeOf(
  value: { mode?: string | null } | null | undefined,
): NovelSessionMode {
  return value?.mode === "regular" ? "regular" : "research";
}

export function novelSessionModeLabel(session: NovelSessionSummary): string {
  return NOVEL_MODE_LABEL[sessionModeOf(session)];
}

export const NOVEL_WELCOME_SUGGESTIONS = [
  "这本书讲了什么？帮我理清主线",
  "主角的性格有哪些文本依据？",
  "结局为什么这样安排？",
] as const;

export const NOVEL_TOOL_LABELS: Readonly<Record<string, string>> = {
  subagent: "正在准备委派子代理",
  search_text: "正在准备搜索原文",
  read_chapter: "正在准备读取章节",
  list_chapters: "正在准备查看目录",
  list_books: "正在准备查看书架",
  send_message: "正在准备发送消息",
  wait_agent: "正在准备等待子代理",
  interrupt_agent: "正在准备停止子代理",
};

export function novelWelcomeDescription(bookTitle: string, mode: NovelSessionMode): string {
  return mode === "regular"
    ? `围绕《${bookTitle}》提问，书友会边聊边翻原文，查到一处说一处。`
    : `把《${bookTitle}》里需要跨章节对照的问题交给调研模式：多路查证后再梳理回答。`;
}

export function novelDocumentTitle(bookTitle: string | null | undefined): string {
  return bookTitle ? `《${bookTitle}》 · 书友` : "书友";
}
