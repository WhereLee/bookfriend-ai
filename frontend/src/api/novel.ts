import { ApiError, apiRequest, isAbortError, type ApiRequestOptions } from "./client";
import type { SessionSummary, SessionView } from "./types";

export interface NovelSessionSummary extends SessionSummary {
  bookId?: string | null;
}

export interface NovelSessionView extends SessionView {
  bookId?: string | null;
}

export interface NovelBook {
  schemaVersion?: number;
  id: string;
  title: string;
  author: string;
  sourceName?: string;
  sourceSha256?: string;
  encoding?: string;
  chapterCount: number;
  charCount: number;
  createdAt: string;
  rulesUsed?: string[];
}

export type NovelBookSummary = NovelBook;

export interface NovelBookIssue {
  id: string;
  code: string;
  message: string;
}

export interface NovelBooksPayload {
  books: NovelBook[];
  errors: NovelBookIssue[];
}

export interface NovelChapter {
  seq: number;
  title: string;
  kind: string;
  volume?: string | null;
  lineCount: number;
  charCount: number;
}

export interface NovelChaptersPayload {
  book: NovelBook;
  chapters: NovelChapter[];
}

export interface NovelChapterLine {
  line: number;
  text: string;
}

export interface NovelChapterContent {
  bookId: string;
  chapter: number;
  title: string;
  kind: string;
  startLine: number;
  endLine: number;
  totalLines: number;
  lines: NovelChapterLine[];
}

export interface NovelBookRemoved {
  id: string;
  title: string;
}

export interface NovelRule {
  id: string;
  name: string;
  kind: string;
  pattern: string;
  flags: string;
  source: "builtin" | "user";
  sample?: string | null;
  createdAt?: string | null;
}

export interface NovelLearnedRule {
  id: string;
  pattern: string;
  source: "user";
  sample: string;
}

export interface NovelImportResult {
  book: NovelBook;
  learnedRule: NovelLearnedRule | null;
}

export interface NovelImportOptions {
  filename?: string;
  title?: string;
  author?: string;
  encoding?: string;
  sample?: string;
  samples?: string[];
}

export interface NovelApiErrorOptions {
  code: string;
  status: number;
  prompt?: string;
  retryable?: boolean;
  cause?: unknown;
}

export class NovelApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly prompt?: string;
  readonly retryable: boolean;

  constructor(message: string, options: NovelApiErrorOptions) {
    super(message, { cause: options.cause });
    this.name = "NovelApiError";
    this.code = options.code;
    this.status = options.status;
    this.prompt = options.prompt;
    this.retryable = options.retryable ?? false;
  }
}

const UPLOAD_TOO_LARGE_MESSAGE = "文件超过本地上传大小上限（32 MB）。";

function fromApiError(error: ApiError): NovelApiError {
  const tooLarge = error.code === "REQUEST_TOO_LARGE" || error.status === 413;
  return new NovelApiError(tooLarge ? UPLOAD_TOO_LARGE_MESSAGE : error.message, {
    code: error.code,
    status: error.status,
    prompt: error.prompt,
    retryable: error.retryable,
    cause: error,
  });
}

export function novelErrorMessage(error: unknown, fallback = "操作失败，请重试。"): string {
  if (error instanceof NovelApiError || error instanceof ApiError) {
    return error.message || fallback;
  }
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export function toNovelApiError(error: unknown): NovelApiError {
  if (error instanceof NovelApiError) return error;
  if (error instanceof ApiError) return fromApiError(error);
  if (error instanceof Error) {
    return new NovelApiError(error.message || "操作失败，请重试。", {
      code: "UNKNOWN_ERROR",
      status: 0,
      cause: error,
    });
  }
  return new NovelApiError("操作失败，请重试。", {
    code: "UNKNOWN_ERROR",
    status: 0,
    cause: error,
  });
}

async function novelRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  try {
    return await apiRequest<T>(path, options);
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw toNovelApiError(error);
  }
}

function stringField(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function normalizeBook(value: unknown): NovelBook | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (typeof record.id !== "string" || !record.id.trim()) return null;
  if (typeof record.title !== "string") return null;
  return record as unknown as NovelBook;
}

function normalizeBookIssue(value: unknown): NovelBookIssue | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  const message = stringField(record.message);
  if (!message.trim()) return null;
  return { id: stringField(record.id), code: stringField(record.code), message };
}

function normalizeBooksPayload(value: unknown): NovelBooksPayload {
  const record =
    typeof value === "object" && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  const books = Array.isArray(record.books)
    ? record.books.map(normalizeBook).filter((book): book is NovelBook => book !== null)
    : [];
  const errors = Array.isArray(record.errors)
    ? record.errors
        .map(normalizeBookIssue)
        .filter((issue): issue is NovelBookIssue => issue !== null)
    : [];
  return { books, errors };
}

export async function listNovelBooks(signal?: AbortSignal): Promise<NovelBooksPayload> {
  const payload = await novelRequest<unknown>("/api/novel/books", { signal });
  return normalizeBooksPayload(payload);
}

export async function listNovelChapters(
  bookId: string,
  signal?: AbortSignal,
): Promise<NovelChaptersPayload> {
  return novelRequest<NovelChaptersPayload>(
    `/api/novel/books/${encodeURIComponent(bookId)}/chapters`,
    { signal },
  );
}

export async function readNovelChapter(
  bookId: string,
  seq: number,
  range: { startLine?: number; endLine?: number } = {},
  signal?: AbortSignal,
): Promise<NovelChapterContent> {
  const params = new URLSearchParams();
  if (range.startLine !== undefined) params.set("startLine", String(range.startLine));
  if (range.endLine !== undefined) params.set("endLine", String(range.endLine));
  const query = params.toString();
  return novelRequest<NovelChapterContent>(
    `/api/novel/books/${encodeURIComponent(bookId)}/chapters/${seq}${query ? `?${query}` : ""}`,
    { signal },
  );
}

export async function listNovelRules(signal?: AbortSignal): Promise<NovelRule[]> {
  const payload = await novelRequest<{ rules: NovelRule[] }>("/api/novel/rules", { signal });
  return payload.rules ?? [];
}

export async function removeNovelRule(
  ruleId: string,
  signal?: AbortSignal,
): Promise<{ removed: NovelRule }> {
  return novelRequest<{ removed: NovelRule }>(`/api/novel/rules/${encodeURIComponent(ruleId)}`, {
    method: "DELETE",
    signal,
  });
}

export async function updateNovelBook(
  bookId: string,
  payload: { title?: string; author?: string },
  signal?: AbortSignal,
): Promise<{ book: NovelBook }> {
  return novelRequest<{ book: NovelBook }>(`/api/novel/books/${encodeURIComponent(bookId)}`, {
    method: "PATCH",
    body: payload,
    signal,
  });
}

export async function deleteNovelBook(
  bookId: string,
  signal?: AbortSignal,
): Promise<{ removed: NovelBookRemoved }> {
  return novelRequest<{ removed: NovelBookRemoved }>(
    `/api/novel/books/${encodeURIComponent(bookId)}`,
    { method: "DELETE", signal },
  );
}

export async function importNovel(
  file: Blob & { name?: string },
  options: NovelImportOptions = {},
  signal?: AbortSignal,
): Promise<NovelImportResult> {
  const filename = (options.filename ?? file.name ?? "upload.txt").trim() || "upload.txt";
  const params = new URLSearchParams();
  params.set("filename", filename);
  if (options.title?.trim()) params.set("title", options.title.trim());
  if (options.author?.trim()) params.set("author", options.author.trim());
  if (options.encoding?.trim()) params.set("encoding", options.encoding.trim());
  const samples = options.samples ?? (options.sample ? [options.sample] : []);
  for (const sample of samples) {
    if (sample.trim()) params.append("sample", sample.trim());
  }
  return novelRequest<NovelImportResult>(`/api/novel/import?${params.toString()}`, {
    method: "POST",
    rawBody: file,
    headers: {
      Accept: "application/json",
      "Content-Type": "application/octet-stream",
    },
    signal,
  });
}
