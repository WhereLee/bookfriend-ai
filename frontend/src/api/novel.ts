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

export interface NovelChapter {
  seq: number;
  title: string;
  kind: "chapter" | "extra";
  volume: string | null;
  lineCount: number;
  charCount: number;
  file: string;
}

export interface NovelChaptersPayload {
  book: NovelBook;
  chapters: NovelChapter[];
}

export interface NovelReadLine {
  line: number;
  text: string;
}

export interface NovelReadResult {
  bookId: string;
  chapter: number;
  title: string;
  kind: "chapter" | "extra";
  startLine: number;
  endLine: number;
  totalLines: number;
  lines: NovelReadLine[];
}

export type NovelReadPayload = NovelReadResult;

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

export interface NovelReadOptions {
  startLine?: number;
  endLine?: number;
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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

function errorFromEnvelope(status: number, body: unknown, fallbackText: string): NovelApiError {
  const root = isRecord(body) ? body : {};
  const nested = isRecord(root.error) ? root.error : {};
  const detail =
    typeof root.detail === "string" && root.detail.trim() ? root.detail.trim() : undefined;
  const code = typeof nested.code === "string" && nested.code ? nested.code : `HTTP_${status}`;
  const rawMessage =
    typeof nested.message === "string" && nested.message.trim()
      ? nested.message.trim()
      : (detail ?? (fallbackText || `请求失败（HTTP ${status}）`));
  const message =
    code === "REQUEST_TOO_LARGE" || status === 413
      ? "文件超过本地上传大小上限（32 MB）。"
      : rawMessage;
  return new NovelApiError(message, {
    code,
    status,
    prompt: typeof nested.prompt === "string" ? nested.prompt : undefined,
    retryable: nested.retryable === true,
  });
}

async function readResponse<T>(response: Response, fallbackText: string): Promise<T> {
  if (response.status === 204) return undefined as T;
  let text = "";
  try {
    text = await response.text();
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new NovelApiError("读取本地服务响应失败，请重试。", {
      code: "RESPONSE_READ_ERROR",
      status: response.status,
      retryable: true,
      cause: error,
    });
  }
  let parsed: unknown;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch (error) {
      if (!response.ok) {
        throw errorFromEnvelope(response.status, undefined, text.slice(0, 300) || fallbackText);
      }
      throw new NovelApiError("本地服务返回了无法解析的响应。", {
        code: "INVALID_RESPONSE",
        status: response.status,
        cause: error,
      });
    }
  }
  if (!response.ok) throw errorFromEnvelope(response.status, parsed, text.slice(0, 300));
  return parsed as T;
}

async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers,
      credentials: "same-origin",
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new NovelApiError("无法连接本地服务，请确认服务仍在运行。", {
      code: "NETWORK_ERROR",
      status: 0,
      retryable: true,
      cause: error,
    });
  }
  return readResponse<T>(response, response.statusText ?? "");
}

export function novelErrorMessage(error: unknown, fallback = "操作失败，请重试。"): string {
  if (error instanceof NovelApiError) return error.message || fallback;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export function toNovelApiError(error: unknown): NovelApiError {
  if (error instanceof NovelApiError) return error;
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

export async function listNovelBooks(signal?: AbortSignal): Promise<NovelBook[]> {
  const payload = await requestJson<{ books: NovelBook[] }>("/api/novel/books", { signal });
  return payload.books ?? [];
}

export async function listNovelChapters(
  bookId: string,
  signal?: AbortSignal,
): Promise<NovelChaptersPayload> {
  return requestJson<NovelChaptersPayload>(
    `/api/novel/books/${encodeURIComponent(bookId)}/chapters`,
    { signal },
  );
}

export async function readNovelChapter(
  bookId: string,
  seq: number,
  options: NovelReadOptions = {},
  signal?: AbortSignal,
): Promise<NovelReadResult> {
  const params = new URLSearchParams();
  if (options.startLine !== undefined) params.set("startLine", String(options.startLine));
  if (options.endLine !== undefined) params.set("endLine", String(options.endLine));
  const query = params.toString();
  return requestJson<NovelReadResult>(
    `/api/novel/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(String(seq))}${query ? `?${query}` : ""}`,
    { signal },
  );
}

export async function listNovelRules(signal?: AbortSignal): Promise<NovelRule[]> {
  const payload = await requestJson<{ rules: NovelRule[] }>("/api/novel/rules", { signal });
  return payload.rules ?? [];
}

export async function removeNovelRule(
  ruleId: string,
  signal?: AbortSignal,
): Promise<{ removed: NovelRule }> {
  return requestJson<{ removed: NovelRule }>(`/api/novel/rules/${encodeURIComponent(ruleId)}`, {
    method: "DELETE",
    signal,
  });
}

export async function removeNovelBook(
  bookId: string,
  signal?: AbortSignal,
): Promise<{ removed: { id: string; title: string } }> {
  return requestJson<{ removed: { id: string; title: string } }>(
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
  let response: Response;
  try {
    response = await fetch(`/api/novel/import?${params.toString()}`, {
      method: "POST",
      body: file,
      headers: {
        Accept: "application/json",
        "Content-Type": "application/octet-stream",
      },
      credentials: "same-origin",
      signal,
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new NovelApiError("无法连接本地服务，请确认服务仍在运行。", {
      code: "NETWORK_ERROR",
      status: 0,
      retryable: true,
      cause: error,
    });
  }
  return readResponse<NovelImportResult>(response, response.statusText ?? "");
}
