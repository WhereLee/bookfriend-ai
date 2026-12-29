export const NOVEL_WELCOME_SUGGESTIONS = [
  "这本书讲了什么？帮我理清主线",
  "主角的性格有哪些文本依据？",
  "结局为什么这样安排？",
] as const;

export const NOVEL_TOOL_LABELS: Readonly<Record<string, string>> = {
  search_text: "正在准备搜索原文",
  read_chapter: "正在准备读取章节",
  list_chapters: "正在准备查看目录",
  list_books: "正在准备查看书架",
  read_wiki_page: "正在准备读取长期记忆",
  save_memory: "正在准备保存长期记忆",
  search_conversation: "正在准备检索历史对话",
  search_wiki: "正在准备检索长期记忆",
  search_memory_points: "正在准备翻阅记忆点",
};

export function novelWelcomeDescription(bookTitle: string): string {
  return `围绕《${bookTitle}》提问，书友会边聊边翻原文，查到一处说一处。`;
}

export function novelDocumentTitle(bookTitle: string | null | undefined): string {
  return bookTitle ? `《${bookTitle}》 · 书友` : "书友";
}
