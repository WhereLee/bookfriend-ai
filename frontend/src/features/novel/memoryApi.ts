import { ApiError, apiRequest } from "@/api/client";

export interface MemoryStatus {
  enabled: boolean;
  configured: boolean;
  ready: boolean;
  attached?: boolean;
  workerRunning?: boolean;
  error?: string | null;
  embeddingModel?: string;
  embeddingDim?: number;
  rerankModel?: string;
  autoRecall?: boolean;
  items?: number;
  byKind?: Record<string, number>;
  byStatus?: Record<string, number>;
  jobs?: Record<string, number>;
  schema?: { ok?: boolean; error?: string; meta?: Record<string, unknown> };
  vector?: { status?: string; available?: boolean | null; model?: string; error?: string };
  rerank?: { status?: string; available?: boolean | null; model?: string; error?: string };
  recentErrors?: Array<{
    jobId: string;
    jobType: string;
    lastError: string;
    updatedAt: number;
  }>;
}

export interface MemoryItemView {
  id: string;
  kind: string;
  factType?: string | null;
  scopeKind: string;
  bookId?: string | null;
  originSessionId?: string | null;
  subject: string;
  title: string;
  content: string;
  details: Record<string, unknown>;
  status: string;
  sourceType: string;
  epistemicType: string;
  importance: number;
  confidence: number;
  valence?: number | null;
  arousal?: number | null;
  supportScore: number;
  challengeScore: number;
  evidenceCount: number;
  eventTime?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
  lastAccessedAt?: string | null;
  accessCount: number;
  supersedesId?: string | null;
  supersededBy?: string | null;
  archivedAt?: string | null;
  purgedAt?: string | null;
}

export interface MemoryEvidenceView {
  id: string;
  stance: string;
  sourceType: string;
  sessionId?: string | null;
  eventSeq?: number | null;
  speakerRole?: string | null;
  excerpt?: string | null;
  weight: number;
  observedAt?: string | null;
  note?: string | null;
}

export interface MemoryLinkView {
  fromId: string;
  toId: string;
  relation: string;
  weight: number;
  createdAt?: string | null;
}

export interface MemoryRevisionView {
  id: string;
  revision: number;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  actor: string;
  reason?: string | null;
  createdAt?: string | null;
}

export interface MemoryDetail {
  item: MemoryItemView;
  evidence: MemoryEvidenceView[];
  revisions: MemoryRevisionView[];
  links: MemoryLinkView[];
}

export interface MemoryJobView {
  id: string;
  jobType: string;
  status: string;
  attempts: number;
  maxAttempts: number;
  lastError?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface MemoryListParams {
  scopeKind?: string;
  bookId?: string;
  kind?: string;
  status?: string;
  q?: string;
  before?: string;
  limit?: number;
}

export interface MemoryListResponse {
  items: MemoryItemView[];
  nextBefore?: string | null;
}

export interface CreateMemoryInput {
  kind: string;
  scopeKind?: string;
  content: string;
  bookId?: string | null;
  subject?: string | null;
  title?: string;
  details?: Record<string, unknown>;
  importance?: number;
  confidence?: number;
}

function queryString(params: object): string {
  const search = new URLSearchParams();
  for (const [key, raw] of Object.entries(params)) {
    if (raw === undefined || raw === null || raw === "") continue;
    search.set(key, String(raw));
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : "";
}

export function memoryErrorMessage(error: unknown, fallback = "操作失败，请重试。"): string {
  if (error instanceof ApiError) return error.message || fallback;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export function getMemoryStatus(signal?: AbortSignal): Promise<MemoryStatus> {
  return apiRequest<MemoryStatus>("/api/memory/status", { signal });
}

export function listMemoryItems(
  params: MemoryListParams = {},
  signal?: AbortSignal,
): Promise<MemoryListResponse> {
  return apiRequest<MemoryListResponse>(`/api/memory/items${queryString(params)}`, {
    signal,
  });
}

export function getMemoryItem(memoryId: string, signal?: AbortSignal): Promise<MemoryDetail> {
  return apiRequest<MemoryDetail>(`/api/memory/items/${encodeURIComponent(memoryId)}`, { signal });
}

export function feedbackMemoryItem(
  memoryId: string,
  decision: "confirm" | "dispute",
  note?: string,
): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>(
    `/api/memory/items/${encodeURIComponent(memoryId)}/feedback`,
    { method: "POST", body: { decision, note } },
  );
}

export function patchMemoryItem(
  memoryId: string,
  changes: Record<string, unknown>,
): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>(`/api/memory/items/${encodeURIComponent(memoryId)}`, {
    method: "PATCH",
    body: changes,
  });
}

export function archiveMemoryItem(memoryId: string): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>(
    `/api/memory/items/${encodeURIComponent(memoryId)}/archive`,
    { method: "POST" },
  );
}

export function restoreMemoryItem(memoryId: string): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>(
    `/api/memory/items/${encodeURIComponent(memoryId)}/restore`,
    { method: "POST" },
  );
}

export function pinMemoryItem(
  memoryId: string,
  pinned: boolean,
): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>(
    `/api/memory/items/${encodeURIComponent(memoryId)}/${pinned ? "pin" : "unpin"}`,
    { method: "POST" },
  );
}

export function purgeMemoryItem(memoryId: string): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>(
    `/api/memory/items/${encodeURIComponent(memoryId)}/purge`,
    { method: "POST" },
  );
}

export function listMemoryRevisions(
  memoryId: string,
  signal?: AbortSignal,
): Promise<{ revisions: MemoryRevisionView[] }> {
  return apiRequest<{ revisions: MemoryRevisionView[] }>(
    `/api/memory/items/${encodeURIComponent(memoryId)}/revisions`,
    { signal },
  );
}

export function createMemoryItem(input: CreateMemoryInput): Promise<{ item: MemoryItemView }> {
  return apiRequest<{ item: MemoryItemView }>("/api/memory/items", {
    method: "POST",
    body: input,
  });
}

export function listMemoryJobs(
  params: { status?: string; limit?: number } = {},
  signal?: AbortSignal,
): Promise<{ jobs: MemoryJobView[] }> {
  return apiRequest<{ jobs: MemoryJobView[] }>(`/api/memory/jobs${queryString(params)}`, {
    signal,
  });
}

export function retryMemoryJob(jobId: string): Promise<{ job: MemoryJobView }> {
  return apiRequest<{ job: MemoryJobView }>(`/api/memory/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
  });
}
