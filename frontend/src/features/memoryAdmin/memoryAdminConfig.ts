export const MEMORY_ADMIN_AGENT_KIND = "memory_admin";

export const MEMORY_ADMIN_DOCUMENT_TITLE = "记忆管理员 · 书友";

export const MEMORY_ADMIN_TOOL_LABELS: Readonly<Record<string, string>> = {
  list_memory_pages: "正在准备查看记忆列表",
  list_memory_points: "正在准备查看记忆点列表",
  read_memory_page: "正在准备读取记忆页",
  read_memory_point: "正在准备读取记忆点",
  update_memory_page: "正在准备修改记忆页",
  merge_memory_pages: "正在准备合并记忆页",
  retire_memory_page: "正在准备遗忘记忆页",
  restore_memory_page: "正在准备恢复记忆页",
  revert_memory_page: "正在准备回退记忆页",
  update_memory_point: "正在准备修改记忆点",
  retire_memory_point: "正在准备遗忘记忆点",
  restore_memory_point: "正在准备恢复记忆点",
  revert_memory_point: "正在准备回退记忆点",
  search_conversation: "正在准备检索历史对话",
  search_wiki: "正在准备检索长期记忆",
};

export const MEMORY_ADMIN_WRITE_TOOL_TITLES = {
  update_memory_page: "修改记忆页",
  merge_memory_pages: "合并记忆页",
  retire_memory_page: "遗忘记忆页",
  restore_memory_page: "恢复记忆页",
  revert_memory_page: "回退记忆页",
  update_memory_point: "修改记忆点",
  retire_memory_point: "遗忘记忆点",
  restore_memory_point: "恢复记忆点",
  revert_memory_point: "回退记忆点",
} as const;

export type MemoryAdminWriteToolName = keyof typeof MEMORY_ADMIN_WRITE_TOOL_TITLES;

export const MEMORY_ADMIN_LANDING_DESCRIPTION =
  "这里是独立于书友对话的记忆管理员：先查看长期记忆与对话依据，再给出改动预览，你确认之后才会写入；遗忘可以恢复，不提供物理删除。";

export const MEMORY_ADMIN_WELCOME_DESCRIPTION =
  "这是独立于书友对话的记忆管理员，只处理记忆与对话证据，不读原著正文。先看记忆与依据，再给出改动预览，你确认后才写入；遗忘可恢复。";

export const MEMORY_ADMIN_WELCOME_SUGGESTIONS = [
  "帮我看看你记得我哪些偏好",
  "为什么你会记下这一条",
  "有一条记忆我想忘掉",
] as const;

export const MEMORY_ADMIN_BACK_TO_SHELF_LABEL = "返回书架";

export const MEMORY_ADMIN_UNAVAILABLE_TITLE = "记忆系统未启用";
export const MEMORY_ADMIN_UNAVAILABLE_MESSAGE =
  "记忆管理员暂时不可用；书友对话仍可使用，但记忆页的查看与修改已关闭。";

export const MEMORY_ADMIN_STATUS_ERROR_TITLE = "记忆状态读取失败";

export const MEMORY_ADMIN_SCOPE_ARIA_LABEL = "管理范围";
export const MEMORY_ADMIN_SCOPE_USER_LABEL = "跨书通用";
export const MEMORY_ADMIN_SCOPE_USER_VALUE = "user";

export function memoryAdminBookScopeValue(bookId: string): string {
  return `book:${bookId}`;
}

export function memoryAdminBookIdFromScopeValue(value: string): string | null {
  if (!value.startsWith("book:")) return null;
  const bookId = value.slice("book:".length).trim();
  return bookId || null;
}

export function memoryAdminBookScopeLabel(bookTitle: string): string {
  return `《${bookTitle}》`;
}

export function memoryAdminScopeHintLabel(bookTitleOrId: string | null): string {
  return bookTitleOrId ? `当前管理范围：《${bookTitleOrId}》` : "当前管理范围：跨书通用";
}
