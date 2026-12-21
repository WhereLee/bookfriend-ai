export const NOVEL_MAX_FILE_BYTES = 32 * 1024 * 1024;
export const NOVEL_BOOK_PARAM = "book";

export function validateTxtFile(file: Pick<File, "name" | "size">): string | null {
  if (!file.name.toLowerCase().endsWith(".txt")) return "请选择 .txt 文本文档。";
  if (file.size <= 0) return "文件为空，无法导入。";
  if (file.size > NOVEL_MAX_FILE_BYTES) return "文件超过 32 MB 的上传上限。";
  return null;
}

export function defaultNovelTitle(fileName: string): string {
  const base = fileName.split(/[\\/]/).pop() ?? "";
  const withoutExtension = base.replace(/\.[^./\\]+$/, "").trim();
  return withoutExtension || base.trim();
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ["KB", "MB", "GB"] as const;
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${parseFloat(value.toFixed(1))} ${units[unitIndex]}`;
}

const countFormatter = new Intl.NumberFormat("zh-CN");

export function formatCount(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0 字";
  return `${countFormatter.format(Math.round(value))} 字`;
}

function currentSearch(): string {
  return typeof window === "undefined" ? "" : window.location.search;
}

export function readNovelBookFromUrl(search: string = currentSearch()): string | null {
  try {
    const raw = search.trim();
    if (!raw) return null;
    const params = raw.includes("?")
      ? new URL(raw, "http://localhost").searchParams
      : new URLSearchParams(raw);
    const value = params.get(NOVEL_BOOK_PARAM);
    return value && value.trim() ? value.trim() : null;
  } catch {
    return null;
  }
}

export function writeNovelBookToUrl(bookId: string | null): void {
  if (typeof window === "undefined") return;
  try {
    const url = new URL(window.location.href);
    if (bookId) url.searchParams.set(NOVEL_BOOK_PARAM, bookId);
    else url.searchParams.delete(NOVEL_BOOK_PARAM);
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  } catch {
    // History can be unavailable in restricted browsing contexts.
  }
}
