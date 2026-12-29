import { MEMORY_ADMIN_WRITE_TOOL_TITLES } from "./memoryAdminConfig";

export interface MemoryApprovalPreviewRow {
  label: string;
  value: string;
  multiline?: boolean;
}

export interface MemoryApprovalPreview {
  toolName: string;
  title: string;
  rows: MemoryApprovalPreviewRow[];
  note?: string;
}

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseArguments(raw: unknown): UnknownRecord {
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return {};
    try {
      const parsed: unknown = JSON.parse(trimmed);
      return isRecord(parsed) ? parsed : {};
    } catch {
      return {};
    }
  }
  return isRecord(raw) ? raw : {};
}

function textValue(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

function row(label: string, value: unknown, multiline = false): MemoryApprovalPreviewRow | null {
  const text = textValue(value);
  if (!text) return null;
  return { label, value: text, multiline };
}

function pushRow(
  rows: MemoryApprovalPreviewRow[],
  label: string,
  value: unknown,
  multiline = false,
): void {
  const item = row(label, value, multiline);
  if (item) rows.push(item);
}

function formatScope(scope: unknown, bookId: unknown): string {
  const scopeText = textValue(scope);
  if (scopeText === "user") return "跨书通用";
  if (scopeText === "book") {
    const bookText = textValue(bookId);
    return bookText ? `当前书（${bookText}）` : "当前书";
  }
  return scopeText;
}

function formatMergeTargets(args: UnknownRecord): string {
  const rawPageIds = args.page_ids;
  const rawVersions = args.versions;
  const versionByPage = new Map<string, string>();
  if (Array.isArray(rawVersions)) {
    for (const item of rawVersions) {
      if (!isRecord(item)) continue;
      const pageId = textValue(item.pageId ?? item.page_id);
      const version = textValue(item.version);
      if (pageId && version) versionByPage.set(pageId, version);
    }
  }
  if (Array.isArray(rawPageIds)) {
    const labels = rawPageIds
      .map((item) => textValue(item))
      .filter(Boolean)
      .map((pageId) => {
        const version = versionByPage.get(pageId);
        return version ? `${pageId}（版本 ${version}）` : pageId;
      });
    if (labels.length > 0) return labels.join("、");
  }
  if (Array.isArray(rawVersions)) {
    const labels = rawVersions
      .map((item) => {
        if (!isRecord(item)) return "";
        const pageId = textValue(item.pageId ?? item.page_id);
        const version = textValue(item.version);
        if (!pageId) return "";
        return version ? `${pageId}（版本 ${version}）` : pageId;
      })
      .filter(Boolean);
    if (labels.length > 0) return labels.join("、");
  }
  return "";
}

export function memoryAdminWriteToolTitle(toolName: string): string | null {
  if (Object.prototype.hasOwnProperty.call(MEMORY_ADMIN_WRITE_TOOL_TITLES, toolName)) {
    return MEMORY_ADMIN_WRITE_TOOL_TITLES[toolName as keyof typeof MEMORY_ADMIN_WRITE_TOOL_TITLES];
  }
  return null;
}

export function buildMemoryApprovalPreview(
  toolName: string,
  rawArguments: unknown,
): MemoryApprovalPreview | null {
  const title = memoryAdminWriteToolTitle(toolName);
  if (!title) return null;
  const args = parseArguments(rawArguments);
  const rows: MemoryApprovalPreviewRow[] = [];
  let note: string | undefined;

  switch (toolName) {
    case "update_memory_page": {
      pushRow(rows, "记忆页 ID", args.page_id);
      pushRow(rows, "基础版本", args.base_version);
      pushRow(rows, "新标题", args.title);
      pushRow(rows, "新摘要", args.summary);
      pushRow(rows, "新正文", args.body_markdown, true);
      pushRow(rows, "重要度", args.importance);
      if (args.scope !== undefined && args.scope !== null) {
        pushRow(rows, "调整作用域", formatScope(args.scope, args.book_id));
      }
      pushRow(rows, "原因", args.reason);
      note = "确认后才会更新这页记忆；旧版本会保留在修订记录中。";
      break;
    }
    case "merge_memory_pages": {
      pushRow(rows, "目标记忆页", args.target_page_id);
      const targets = formatMergeTargets(args);
      if (targets) rows.push({ label: "参与合并的记忆页", value: targets });
      pushRow(rows, "新标题", args.title);
      pushRow(rows, "新摘要", args.summary);
      pushRow(rows, "新正文", args.body_markdown, true);
      pushRow(rows, "重要度", args.importance);
      pushRow(rows, "原因", args.reason);
      note = "合并后仅保留目标页为新内容；其余原页会进入可恢复的已遗忘状态，之后可再恢复。";
      break;
    }
    case "retire_memory_page": {
      pushRow(rows, "记忆页 ID", args.page_id);
      pushRow(rows, "基础版本", args.base_version);
      pushRow(rows, "原因", args.reason);
      note = "遗忘后书友不会再检索到这页记忆；数据、证据与修订记录都会保留，之后可随时恢复。";
      break;
    }
    case "restore_memory_page": {
      pushRow(rows, "记忆页 ID", args.page_id);
      pushRow(rows, "基础版本", args.base_version);
      pushRow(rows, "原因", args.reason);
      note = "恢复后这页记忆会重新参与书友的检索与推荐。";
      break;
    }
    case "revert_memory_page": {
      pushRow(rows, "记忆页 ID", args.page_id);
      pushRow(rows, "当前版本", args.base_version);
      pushRow(rows, "回退到版本", args.target_version);
      pushRow(rows, "原因", args.reason);
      note = "仅恢复标题、摘要、正文；作用域与重要度保持不变。";
      break;
    }
    case "update_memory_point": {
      pushRow(rows, "记忆点 ID", args.point_id);
      pushRow(rows, "基础版本", args.base_version);
      pushRow(rows, "新内容", args.content, true);
      pushRow(rows, "重要度", args.importance);
      pushRow(rows, "原因", args.reason);
      note = "确认后才会更新这条记忆点；旧版本会保留在修订记录中。";
      break;
    }
    case "retire_memory_point": {
      pushRow(rows, "记忆点 ID", args.point_id);
      pushRow(rows, "基础版本", args.base_version);
      pushRow(rows, "原因", args.reason);
      note = "遗忘后书友不会再读到这条记忆点；数据、证据与修订记录都会保留，之后可随时恢复。";
      break;
    }
    case "restore_memory_point": {
      pushRow(rows, "记忆点 ID", args.point_id);
      pushRow(rows, "基础版本", args.base_version);
      pushRow(rows, "原因", args.reason);
      note = "恢复后这条记忆点会重新参与书友的上下文与检索。";
      break;
    }
    case "revert_memory_point": {
      pushRow(rows, "记忆点 ID", args.point_id);
      pushRow(rows, "当前版本", args.base_version);
      pushRow(rows, "回退到版本", args.target_version);
      pushRow(rows, "原因", args.reason);
      note = "仅恢复该版本的内容与重要度，并生成新的修订记录。";
      break;
    }
    default:
      return null;
  }

  return { toolName, title, rows, note };
}
