import type {
  ApiErrorEnvelope,
  ApprovalDecision,
  CancelResult,
  CompactResult,
  HealthPayload,
  KillJobResult,
  MemoryStatusPayload,
  ModelRouteInfo,
  ResolveApprovalResult,
  ResumeResult,
  SendMessageResult,
  SessionListIssue,
  SessionMessagesPage,
  SessionSummary,
  SessionView,
  SessionsPayload,
  SubagentDetail,
} from "./types";

export interface ApiErrorOptions {
  code: string;
  status: number;
  retryable: boolean;
  prompt?: string;
  cause?: unknown;
}

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly retryable: boolean;
  readonly prompt?: string;

  constructor(message: string, options: ApiErrorOptions) {
    super(message, { cause: options.cause });
    this.name = "ApiError";
    this.code = options.code;
    this.status = options.status;
    this.retryable = options.retryable;
    this.prompt = options.prompt;
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  if (error instanceof Error) {
    return new ApiError(error.message || "请求失败", {
      code: "UNKNOWN_ERROR",
      status: 0,
      retryable: false,
      cause: error,
    });
  }
  return new ApiError("请求失败", {
    code: "UNKNOWN_ERROR",
    status: 0,
    retryable: false,
    cause: error,
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function errorFromEnvelope(status: number, body: unknown, fallbackText: string): ApiError {
  const envelope: ApiErrorEnvelope = isRecord(body) ? body : {};
  const detail =
    typeof envelope.detail === "string" && envelope.detail.trim()
      ? envelope.detail.trim()
      : undefined;
  const nested = isRecord(envelope.error) ? envelope.error : undefined;
  const message =
    detail ??
    (typeof nested?.message === "string" && nested.message.trim()
      ? nested.message.trim()
      : undefined) ??
    fallbackText ??
    `请求失败（HTTP ${status}）`;
  return new ApiError(message, {
    code: typeof nested?.code === "string" && nested.code ? nested.code : `HTTP_${status}`,
    status,
    retryable: nested?.retryable === true,
    prompt: typeof nested?.prompt === "string" ? nested.prompt : undefined,
  });
}

export interface ApiRequestOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  rawBody?: BodyInit;
  signal?: AbortSignal;
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { body, rawBody, headers, signal, ...rest } = options;
  const requestHeaders = new Headers(headers);
  if (!requestHeaders.has("Accept")) requestHeaders.set("Accept", "application/json");
  let requestBody: BodyInit | undefined;
  if (rawBody !== undefined) {
    requestBody = rawBody;
  } else if (body !== undefined) {
    requestHeaders.set("Content-Type", "application/json");
    requestBody = JSON.stringify(body);
  }

  let response: Response;
  try {
    response = await fetch(path, {
      ...rest,
      body: requestBody,
      headers: requestHeaders,
      signal,
      credentials: "same-origin",
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError("无法连接本地服务，请确认服务仍在运行。", {
      code: "NETWORK_ERROR",
      status: 0,
      retryable: true,
      cause: error,
    });
  }

  if (response.status === 204) return undefined as T;

  let text = "";
  try {
    text = await response.text();
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError("读取本地服务响应失败。", {
      code: "RESPONSE_READ_ERROR",
      status: response.status,
      retryable: true,
      cause: error,
    });
  }

  let parsed: unknown = undefined;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch (error) {
      if (!response.ok) {
        throw errorFromEnvelope(response.status, undefined, text.slice(0, 300));
      }
      throw new ApiError("本地服务返回了无法解析的响应。", {
        code: "INVALID_RESPONSE",
        status: response.status,
        retryable: false,
        cause: error,
      });
    }
  }

  if (!response.ok) {
    throw errorFromEnvelope(response.status, parsed, text.slice(0, 300));
  }
  return parsed as T;
}

function sessionPath(sessionId: string, suffix = ""): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}${suffix}`;
}

function normalizeSessionIssue(value: unknown): SessionListIssue | null {
  if (!isRecord(value)) return null;
  if (typeof value.message !== "string" || !value.message.trim()) return null;
  return {
    id: typeof value.id === "string" ? value.id : "",
    code: typeof value.code === "string" ? value.code : "",
    message: value.message,
  };
}

function normalizeSessionsPayload(value: unknown): SessionsPayload {
  const record = isRecord(value) ? value : {};
  const sessions = Array.isArray(record.sessions)
    ? record.sessions.filter(
        (item): item is SessionSummary => isRecord(item) && typeof item.id === "string",
      )
    : [];
  const errors = Array.isArray(record.errors)
    ? record.errors
        .map(normalizeSessionIssue)
        .filter((issue): issue is SessionListIssue => issue !== null)
    : [];
  return { sessions, errors };
}

export const api = {
  health: (signal?: AbortSignal) => apiRequest<HealthPayload>("/api/health", { signal }),

  memoryStatus: (signal?: AbortSignal) =>
    apiRequest<MemoryStatusPayload>("/api/memory/status", { signal }),

  selectModel: (route: Pick<ModelRouteInfo, "provider" | "model" | "protocol">) =>
    apiRequest<HealthPayload>("/api/model", {
      method: "PUT",
      body: route,
    }),

  listSessions: (signal?: AbortSignal) =>
    apiRequest<unknown>("/api/sessions", { signal }).then(normalizeSessionsPayload),

  createSession: (
    title = "",
    options?: { metadata?: Record<string, unknown>; signal?: AbortSignal },
  ) =>
    apiRequest<SessionView>("/api/sessions", {
      method: "POST",
      body: {
        title,
        ...(options?.metadata ? { metadata: options.metadata } : {}),
      },
      signal: options?.signal,
    }),

  getSession: (sessionId: string, signal?: AbortSignal) =>
    apiRequest<SessionView>(sessionPath(sessionId), { signal }),

  getSessionMessages: (sessionId: string, before: number, signal?: AbortSignal) =>
    apiRequest<SessionMessagesPage>(
      sessionPath(sessionId, `/messages?before=${encodeURIComponent(String(before))}`),
      { signal },
    ),

  deleteSession: (sessionId: string) =>
    apiRequest<void>(sessionPath(sessionId), { method: "DELETE" }),

  renameSession: (sessionId: string, title: string) =>
    apiRequest<SessionView>(sessionPath(sessionId), {
      method: "PATCH",
      body: { title },
    }),

  sendMessage: (
    sessionId: string,
    text: string,
    options?: { signal?: AbortSignal; messageId?: string },
  ) =>
    apiRequest<SendMessageResult>(sessionPath(sessionId, "/messages"), {
      method: "POST",
      body: { text, ...(options?.messageId ? { messageId: options.messageId } : {}) },
      signal: options?.signal,
    }),

  cancel: (sessionId: string) =>
    apiRequest<CancelResult>(sessionPath(sessionId, "/cancel"), { method: "POST" }),

  resume: (sessionId: string) =>
    apiRequest<ResumeResult>(sessionPath(sessionId, "/resume"), { method: "POST" }),

  retryLastTurn: (sessionId: string) =>
    apiRequest<{ accepted: boolean; sessionId: string; retry?: boolean }>(
      sessionPath(sessionId, "/retry"),
      { method: "POST" },
    ),

  compact: (sessionId: string) =>
    apiRequest<CompactResult>(sessionPath(sessionId, "/compact"), {
      method: "POST",
    }),

  resolveApproval: (sessionId: string, approvalId: string, decision: ApprovalDecision) =>
    apiRequest<ResolveApprovalResult>(
      sessionPath(sessionId, `/approvals/${encodeURIComponent(approvalId)}`),
      { method: "POST", body: { decision } },
    ),

  getSubagent: (sessionId: string, childId: string, signal?: AbortSignal) =>
    apiRequest<SubagentDetail>(
      sessionPath(sessionId, `/subagents/${encodeURIComponent(childId)}`),
      { signal },
    ),

  killJob: (sessionId: string, jobId: string, reason = "user") =>
    apiRequest<KillJobResult>(sessionPath(sessionId, `/jobs/${encodeURIComponent(jobId)}/kill`), {
      method: "POST",
      body: { reason },
    }),
};

export type SessionList = SessionSummary[];
