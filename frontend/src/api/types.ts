export type SessionStatus = "idle" | "running";

export type MessageRole = "user" | "assistant" | "tool" | "system" | "developer" | string;

export interface TextBlock {
  type: "text";
  text: string;
}

export interface ReasoningBlock {
  type: "reasoning";
  text: string;
}

export interface ToolCallBlock {
  type: "tool-call";
  id: string;
  name: string;
  arguments?: unknown;
}

export type ContentBlock = TextBlock | ReasoningBlock | ToolCallBlock;

export interface MessageSource {
  kind?: string;
  provider?: string;
  model?: string;
  messageId?: string;
  [key: string]: unknown;
}

export interface ChatMessage {
  id?: string;
  role: MessageRole;
  content: ContentBlock[];
  source?: MessageSource;
  toolCallId?: string;
  tool_call_id?: string;
  isError?: boolean;
  interrupted?: boolean;
  anchorSeq?: number;
  /** Gateway-side request id for this reply (cloud supply), for usage / dispute lookup. */
  providerRequestId?: string;
}

export type ToolCardKind = "diff" | "terminal" | "read" | "search" | "web" | "generic";

export interface ToolLocation {
  path?: string;
  line?: number | null;
}

export interface FileDiff {
  path?: string;
  old_text?: string;
  new_text?: string;
}

export interface SearchMatch {
  line_number?: number | null;
  line?: string;
}

export interface SearchMatchGroup {
  path?: string;
  matches?: SearchMatch[];
}

export interface ToolCallView {
  title?: string;
  kind?: string;
  card?: ToolCardKind;
  raw_input?: unknown;
  content?: ContentBlock[];
  locations?: ToolLocation[];
  diffs?: FileDiff[];
  description?: string;
  cwd?: string;
}

export interface ToolResultView {
  title?: string;
  card?: ToolCardKind;
  content?: ContentBlock[];
  diffs?: FileDiff[];
  output?: string;
  exit_code?: number | null;
  signal?: string | null;
  shape?: string;
  matches?: SearchMatchGroup[];
  paths?: string[];
  path?: string;
  lines?: Array<{ number?: number | null; text?: string }>;
  url?: string;
  locations?: ToolLocation[];
}

export interface ToolPresentationError {
  name?: string;
  code?: string;
  message?: string;
}

export interface SideEffects {
  readOnly?: boolean;
  idempotent?: boolean;
  destructive?: boolean;
  openWorld?: boolean;
  requiresApproval?: boolean;
}

export interface ToolPresentation {
  callId: string;
  name?: string | null;
  arguments?: unknown;
  sideEffects?: SideEffects;
  status?: "running" | "done" | "error" | string;
  startedSeq?: number;
  finishedSeq?: number;
  isError?: boolean;
  resultText?: string;
  callView?: ToolCallView | null;
  resultView?: ToolResultView | null;
  meta?: Record<string, unknown>;
  error?: ToolPresentationError | string | null;
  truncated?: boolean;
  originalTokens?: number;
  omittedChars?: number;
  spillPath?: string;
}

export interface PendingApproval {
  id: string;
  sessionId: string;
  callId: string;
  toolName: string;
  arguments: unknown;
  reason?: string | null;
  sideEffects?: SideEffects;
  createdAt: number;
}

export interface PendingInput {
  id?: string | null;
  role?: string;
  text: string;
}

export interface InterruptedDraft {
  text: string;
  turn?: number | null;
  reason?: string | null;
}

export interface UsageInfo {
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  reasoningTokens: number;
  calls: number;
  estimatedCalls: number;
}

export interface ProviderCircuitInfo {
  state?: string;
  consecutiveFailures?: number;
  opens?: number;
  failures?: number;
  recoveries?: number;
  cooldownRemainingS?: number;
}

export interface CircuitInfo {
  providers: Record<string, ProviderCircuitInfo>;
  counters: Record<string, number>;
  config: {
    enabled?: boolean;
    failureThreshold?: number;
    cooldownS?: number;
  };
}

export interface InstructionsInfo {
  files: string[];
  chars: number;
  maxBytes: number;
}

export interface JobSummary {
  id: string;
  kind?: string;
  label?: string;
  status?: string;
  startedAt?: number;
  finishedAt?: number;
  detail?: unknown;
}

export interface JobsInfo {
  enabled: boolean;
  jobs: JobSummary[];
}

export interface SubagentSummary {
  childId: string;
  name?: string;
  label?: string;
  mode?: string;
  createdAt?: number;
  parentSessionId?: string;
  status?: string;
  startedAt?: number | null;
  endedAt?: number | null;
  stopReason?: string | null;
  diagnostic?: string | null;
  interrupted?: boolean;
  resultText?: string;
}

export interface SubagentCapacity {
  limit?: number;
  active?: number;
  maxActive?: number;
  forSession?: number;
  activeTotal?: number;
  [key: string]: unknown;
}

export interface SubagentsInfo {
  enabled: boolean;
  capacity: SubagentCapacity | null;
  subagents: SubagentSummary[];
}

export interface SessionSummary {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  eventCount: number;
  status: SessionStatus;
  needsResume: boolean;
  agentKind?: string | null;
  memoryScope?: "user" | "book" | null;
}

export interface TurnErrorInfo {
  kind?: string;
  code: string;
  message: string;
  retryable?: boolean;
}

export interface RetryStateInfo {
  code?: string;
  attempt: number;
  maxAttempts: number;
  active: boolean;
  exhausted: boolean;
}

export interface FallbackInfo {
  kind: string;
  fromProvider: string;
  fromModel: string;
  toProvider?: string | null;
  toModel?: string | null;
  code: string;
  turn: number;
  step: number;
}

export interface SessionView {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  status: SessionStatus;
  busy: boolean;
  agentKind?: string | null;
  memoryScope?: "user" | "book" | null;
  messages: ChatMessage[];
  messagesTotal: number;
  hasEarlierMessages: boolean;
  nextBefore: number | null;
  messageWindow: number;
  eventCount: number;
  streamSeq: number;
  liveText: string;
  interruptedDraft: InterruptedDraft | null;
  lastTurnError?: TurnErrorInfo | null;
  retryState?: RetryStateInfo | null;
  lastFallback?: FallbackInfo | null;
  presentations: ToolPresentation[];
  usage: UsageInfo;
  pendingApprovals: PendingApproval[];
  circuit: CircuitInfo;
  instructions: InstructionsInfo;
  jobs: JobsInfo;
  subagents: SubagentsInfo;
  pendingInputs: PendingInput[];
  needsResume: boolean;
  contextTokens: number | null;
  contextWindow: number | null;
  compactEnabled: boolean;
  compactThresholdTokens: number | null;
  compactRetainTokens: number | null;
  compactSummaryMaxTokens: number | null;
  headroomTokens: number;
  modelConfigured: boolean;
}

export interface ModelRouteInfo {
  provider: string;
  model: string;
  protocol: string;
  contextWindow: number | null;
  maxOutputTokens: number | null;
  cloud?: boolean;
}

export interface OrchestrationInfo {
  jobs: {
    enabled: boolean;
    maxConcurrentTotal: number;
    maxConcurrentPerOwner: number;
  };
  subagents: {
    enabled: boolean;
    maxActive: number;
    maxDepth: number;
    maxActiveTotal: number;
    active: number;
  };
}

export interface HealthPayload {
  ok: boolean;
  mode: string;
  modelConfigured: boolean;
  modelSelectionWarning?: { code: string; message: string } | null;
  provider: string;
  model: string;
  protocol: string;
  contextWindow: number | null;
  maxOutputTokens: number | null;
  routes: ModelRouteInfo[];
  compactEnabled: boolean;
  compactThresholdTokens: number | null;
  compactRetainTokens: number | null;
  compactSummaryMaxTokens: number | null;
  headroomTokens: number;
  maxParallelTools: number;
  maxBodyBytes: number;
  instructions: InstructionsInfo;
  circuit: CircuitInfo;
  approval: { enabled: boolean; mode: string };
  orchestration: OrchestrationInfo;
  cloud?: CloudHealthInfo;
}

export interface CloudHealthInfo {
  configured: boolean;
  connected: boolean;
  modelCount: number;
}

export interface CloudAccountInfo {
  id?: number | null;
  email?: string | null;
  role?: string | null;
}

export interface CloudModelInfo {
  id: string;
  displayName: string;
  contextWindow: number;
  maxOutputTokens: number;
  allowed: boolean;
  multiplier: number | null;
}

export interface CloudLoginInfo {
  pending: boolean;
  userCode: string | null;
  verificationUri: string | null;
  expiresInS: number;
  intervalS: number | null;
  error: string | null;
}

export interface CloudWallet {
  subBalanceMicros: number;
  subHeldMicros?: number;
  subAvailableMicros: number;
  packBalanceMicros: number;
  packHeldMicros?: number;
  packAvailableMicros: number;
  totalAvailableMicros: number;
  [key: string]: unknown;
}

export interface CloudPendingPlanChange {
  planCode: string;
  planName?: string | null;
  priceCents?: number | null;
  includedMicros?: number | null;
  periodDays?: number | null;
  requestedAt?: string | null;
}

export interface CloudSubscription {
  active?: boolean;
  status?: string;
  planCode?: string | null;
  planName?: string | null;
  autoRenew?: boolean;
  agreementSigned?: boolean;
  agreementReleasePending?: boolean;
  pendingChange?: CloudPendingPlanChange | null;
  periodEnd?: string | null;
  includedMicros?: number | null;
  periodUsedMicros?: number | null;
  periodRemainingMicros?: number | null;
  [key: string]: unknown;
}

export interface CloudTicketMessage {
  id: number;
  authorRole: "READER" | "OPS" | string;
  body: string;
  createdAt: string | null;
}

export interface CloudTicketSummary {
  ticketNo: string;
  category: string;
  subject: string;
  status: string;
  requestId: string | null;
  orderNo: string | null;
  resolution?: string | null;
  resolutionNote?: string | null;
  assignedOpsId?: number | null;
  staffName?: string | null;
  priority?: string | null;
  tags?: string[];
  createdAt: string | null;
  updatedAt: string | null;
  resolvedAt?: string | null;
}

export interface CloudTicketAttachment {
  id: number;
  fileName: string;
  contentType: string;
  sizeBytes: number;
  uploaderRole: "READER" | "OPS" | string;
  createdAt: string | null;
}

export interface CloudTicketDetail extends CloudTicketSummary {
  closedAt?: string | null;
  satisfaction?: number | null;
  satisfactionNote?: string | null;
  ratedAt?: string | null;
  attachments?: CloudTicketAttachment[];
  messages: CloudTicketMessage[];
}

export interface CloudKbHit {
  id: number;
  slug: string;
  title: string;
  bodyMd: string;
  tags: string[];
  score: number;
}

export interface CloudTicketPage {
  items: CloudTicketSummary[];
  nextBeforeId: number | null;
}

export interface CloudUsageItem {
  requestId: string | null;
  model: string | null;
  promptTokens: number | null;
  completionTokens: number | null;
  costMicros: number | null;
  usageSource: string | null;
  status: string | null;
  errorCode?: string | null;
  ttftMs?: number | null;
  totalMs?: number | null;
  createdAt: string | null;
}

export interface CloudNoticeItem {
  id: number;
  kind: string | null;
  title: string;
  body: string;
  read: boolean;
  createdAt: string | null;
}

export interface CloudNotices {
  unreadCount: number;
  items: CloudNoticeItem[];
}

export interface CloudProduct {
  code: string;
  name: string;
  productType: "PLAN" | "PACK";
  priceCents: number | null;
  includedMicros: number | null;
}

export interface CloudOrder {
  orderNo: string;
  status: string;
  productCode: string | null;
  productType: string | null;
  amountFen: number | null;
  payUrl: string | null;
  createdAt: string | null;
  paidAt: string | null;
}

export interface CloudUsageDetail extends CloudUsageItem {
  priceRuleId?: number | null;
  inputUnitPriceMicrosPerMillion?: number | null;
  outputUnitPriceMicrosPerMillion?: number | null;
  holdMicros?: number | null;
  estimated?: boolean | null;
}

export interface CloudSessionItem {
  familyId: string;
  clientName: string | null;
  userAgent: string | null;
  createdAt: string | null;
  lastSeenAt: string | null;
}

export interface CloudStatusPayload {
  configured: boolean;
  connected: boolean;
  mode: "device" | "service-token" | null;
  baseUrl: string | null;
  account: CloudAccountInfo | null;
  models: CloudModelInfo[];
  ignoredModels: number;
  wallet: CloudWallet | null;
  subscription: CloudSubscription | null;
  recentUsage: CloudUsageItem[] | null;
  notices?: CloudNotices | null;
  noticesError?: string | null;
  products?: CloudProduct[] | null;
  capabilities: {
    wallet: boolean;
    usage: boolean;
    notices?: boolean;
    orders?: boolean;
    account?: boolean;
    tickets?: boolean;
  };
  login: CloudLoginInfo | null;
  lastError: string | null;
}

export interface SessionListIssue {
  id: string;
  code: string;
  message: string;
}

export interface SessionsPayload {
  sessions: SessionSummary[];
  errors: SessionListIssue[];
}

export interface MemoryStatusPayload {
  enabled: boolean;
  [key: string]: unknown;
}

export interface SessionMessagesPage {
  sessionId: string;
  messages: ChatMessage[];
  presentations: ToolPresentation[];
  messagesTotal: number;
  hasEarlierMessages: boolean;
  nextBefore: number | null;
  cursorStale?: boolean;
  messageWindow: number;
  eventCount: number;
  streamSeq: number;
}

export interface SubagentDetail {
  childId: string;
  parentSessionId: string;
  title: string;
  run: SubagentSummary;
  messages: ChatMessage[];
  presentations: ToolPresentation[];
  usage: UsageInfo;
  interruptedDraft: InterruptedDraft | null;
}

export interface SendMessageResult {
  accepted: boolean;
  sessionId: string;
  messageId?: string;
}

export interface CancelResult {
  cancelled?: boolean;
  sessionId?: string;
  [key: string]: unknown;
}

export interface ResumeResult {
  resumed: boolean;
  sessionId: string;
}

export interface CompactResult {
  compacted?: boolean;
  sessionId?: string;
  [key: string]: unknown;
}

export interface ResolveApprovalResult {
  resolved: boolean;
  sessionId: string;
  approvalId: string;
  outcome: string;
}

export interface KillJobResult {
  sessionId: string;
  outcome?: string;
  job?: JobSummary;
  [key: string]: unknown;
}

export type ApprovalDecision = "allow" | "reject";

export interface ServerEventRecord {
  type: string;
  seq?: number;
  data?: unknown;
  time?: number;
  [key: string]: unknown;
}

interface StreamMeta {
  seq?: number;
}

export interface SnapshotMessage extends SessionView, StreamMeta {
  type: "snapshot";
}

export type LiveToolPhase = "preparing" | "ready" | "clear";

export interface LiveDelta {
  kind?: string;
  delta?: string;
  phase?: LiveToolPhase;
  turn?: number;
  step?: number;
  index?: number;
  callId?: string;
  name?: string;
  detail?: string;
  argsChars?: number;
  argsComplete?: boolean;
}

export interface LiveMessage extends StreamMeta {
  type: "live";
  sessionId: string;
  delta: LiveDelta;
}

export interface EventMessage extends StreamMeta {
  type: "event";
  sessionId: string;
  event: ServerEventRecord;
}

export interface StatusMessage extends StreamMeta {
  type: "status";
  sessionId: string;
  status: SessionStatus;
}

export interface ApprovalMessage extends StreamMeta {
  type: "approval";
  sessionId: string;
  approval: PendingApproval;
}

export interface ApprovalResolvedMessage extends StreamMeta {
  type: "approval_resolved";
  sessionId: string;
  approvalId: string;
  callId?: string;
  toolName?: string;
  outcome?: string;
}

export interface JobEventMessage extends StreamMeta {
  type: "job_event";
  sessionId: string;
  eventType?: string;
  job?: unknown;
}

export interface SubagentEventMessage extends StreamMeta {
  type: "subagent_event";
  sessionId: string;
  childId?: string;
  eventTypes?: string[];
}

export interface ErrorMessage extends StreamMeta {
  type: "error" | "warning";
  sessionId?: string;
  code?: string;
  message?: string;
  retryable?: boolean;
  severity?: string;
}

export interface ClosedMessage extends StreamMeta {
  type: "closed";
}

export type ServerStreamMessage =
  | SnapshotMessage
  | LiveMessage
  | EventMessage
  | StatusMessage
  | ApprovalMessage
  | ApprovalResolvedMessage
  | JobEventMessage
  | SubagentEventMessage
  | ErrorMessage
  | ClosedMessage;

export interface ApiErrorEnvelope {
  detail?: string;
  error?: {
    code?: string;
    message?: string;
    retryable?: boolean;
    prompt?: string;
  };
}
