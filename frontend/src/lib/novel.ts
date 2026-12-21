export const NOVEL_SELECTION_STORAGE_KEY = "local-harness:novel:selection";
export const NOVEL_MAX_FILE_BYTES = 32 * 1024 * 1024;
export const NOVEL_VIEW_PARAM = "view";
export const NOVEL_VIEW_VALUE = "novel";
export const NOVEL_BOOK_PARAM = "book";

export interface NovelSelection {
  bookId: string;
  seq: number;
}

export interface VolumeChapterLike {
  seq: number;
  title: string;
  volume?: string | null;
}

export interface NovelChapterGroup<T extends VolumeChapterLike = VolumeChapterLike> {
  volume: string | null;
  chapters: T[];
}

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

function normalizedVolume(volume: string | null | undefined): string | null {
  if (typeof volume !== "string") return null;
  const trimmed = volume.trim();
  return trimmed || null;
}

export function groupChaptersByVolume<T extends VolumeChapterLike>(
  chapters: readonly T[],
): NovelChapterGroup<T>[] {
  const groups: NovelChapterGroup<T>[] = [];
  for (const chapter of chapters) {
    const volume = normalizedVolume(chapter.volume);
    const previous = groups[groups.length - 1];
    if (previous && previous.volume === volume) {
      previous.chapters.push(chapter);
    } else {
      groups.push({ volume, chapters: [chapter] });
    }
  }
  return groups;
}

function resolveStorage(storage?: Storage | null): Storage | null {
  if (storage !== undefined) return storage;
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function readNovelSelection(storage?: Storage | null): NovelSelection | null {
  const target = resolveStorage(storage);
  if (!target) return null;
  try {
    const raw = target.getItem(NOVEL_SELECTION_STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed)) return null;
    const bookId = parsed.bookId;
    const seq = parsed.seq;
    if (typeof bookId !== "string" || !bookId.trim()) return null;
    if (typeof seq !== "number" || !Number.isInteger(seq) || seq <= 0) return null;
    return { bookId, seq };
  } catch {
    return null;
  }
}

export function writeNovelSelection(
  selection: NovelSelection | null,
  storage?: Storage | null,
): void {
  const target = resolveStorage(storage);
  if (!target) return;
  try {
    if (selection === null) {
      target.removeItem(NOVEL_SELECTION_STORAGE_KEY);
      return;
    }
    target.setItem(
      NOVEL_SELECTION_STORAGE_KEY,
      JSON.stringify({ bookId: selection.bookId, seq: selection.seq }),
    );
  } catch {
    // localStorage can be unavailable or full; selection memory simply does not persist.
  }
}

function currentSearch(): string {
  return typeof window === "undefined" ? "" : window.location.search;
}

export function readNovelViewFromUrl(search: string = currentSearch()): boolean {
  try {
    const raw = search.trim();
    if (!raw) return false;
    const params = raw.includes("?")
      ? new URL(raw, "http://localhost").searchParams
      : new URLSearchParams(raw);
    return params.get(NOVEL_VIEW_PARAM) === NOVEL_VIEW_VALUE;
  } catch {
    return false;
  }
}

export function writeNovelViewToUrl(open: boolean): void {
  if (typeof window === "undefined") return;
  try {
    const url = new URL(window.location.href);
    if (open) url.searchParams.set(NOVEL_VIEW_PARAM, NOVEL_VIEW_VALUE);
    else url.searchParams.delete(NOVEL_VIEW_PARAM);
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  } catch {
    // History can be unavailable in restricted browsing contexts.
  }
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
    url.searchParams.delete(NOVEL_VIEW_PARAM);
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
