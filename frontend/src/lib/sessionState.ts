import type {
  HealthPayload,
  PendingInput,
  SessionMode,
  SessionSummary,
  SessionView,
} from "@/api/types";
import type { ConnectionState } from "@/features/thread/useThread";

const EMPTY_PENDING_INPUTS: PendingInput[] = [];

export const SESSION_MODE_LABEL: Record<SessionMode, string> = {
  regular: "常规",
  research: "调研",
};

export const SESSION_MODE_OPTIONS: ReadonlyArray<{
  value: SessionMode;
  label: string;
  summary: string;
}> = [
  { value: "regular", label: "常规", summary: "边说边查" },
  { value: "research", label: "调研", summary: "多路查证" },
];

export function sessionModeOf(value: { mode?: string | null } | null | undefined): SessionMode {
  return value?.mode === "regular" ? "regular" : "research";
}

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

export const TONE_TEXT_CLASS: Record<Tone, string> = {
  neutral: "text-fg-muted",
  accent: "text-fg-muted",
  success: "text-success",
  warning: "text-warning",
  danger: "text-danger",
  info: "text-info",
};

export const SIDE_EFFECT_TONE_TEXT_CLASS: Record<Tone, string> = {
  ...TONE_TEXT_CLASS,
  neutral: "text-fg-subtle",
};

export const TONE_BADGE_CLASS: Record<Tone, string> = {
  neutral: "bg-surface-strong text-fg-muted",
  accent: "bg-accent-soft text-accent-strong",
  success: "bg-success-soft text-success",
  warning: "bg-warning-soft text-warning",
  danger: "bg-danger-soft text-danger",
  info: "bg-info-soft text-info",
};

export type SessionPhase =
  "needs-resume" | "awaiting-approval" | "compacting" | "running" | "researching" | "idle";
export type ThreadStateName = "draft" | "loading" | SessionPhase;

export const SESSION_PHASE_LABEL: Record<SessionPhase, string> = {
  "needs-resume": "待恢复",
  "awaiting-approval": "等待审批",
  compacting: "压缩中",
  running: "生成中",
  researching: "查证中",
  idle: "空闲",
};

export const CONNECTION_LABEL: Record<ConnectionState, string> = {
  idle: "未连接",
  connecting: "连接中",
  live: "实时连接正常",
  reconnecting: "重连中",
  closed: "连接已关闭",
  error: "连接失败",
};

export const CONNECTION_TONE: Record<ConnectionState, Tone> = {
  idle: "neutral",
  connecting: "warning",
  live: "success",
  reconnecting: "warning",
  closed: "danger",
  error: "danger",
};

export function connectionInterruption(
  connection: ConnectionState,
): "reconnecting" | "closed" | null {
  if (connection === "reconnecting") return "reconnecting";
  if (connection === "closed" || connection === "error") return "closed";
  return null;
}

export function connectionNotice(connection: ConnectionState): string | null {
  const interruption = connectionInterruption(connection);
  if (interruption === "reconnecting") return "连接中断";
  if (interruption === "closed") return "连接已关闭";
  return null;
}

export interface HealthStatusPresentation {
  label: string;
  textClass: string;
  showDot: boolean;
}

export function sidebarHealthStatus({
  health,
  healthLoading,
  healthError,
}: {
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
}): HealthStatusPresentation {
  if (healthError) return { label: "服务未连接", textClass: "text-danger", showDot: true };
  if (!healthLoading && health) {
    if (health.modelConfigured) {
      return { label: health.model, textClass: "text-fg-muted", showDot: false };
    }
    return { label: "模型未配置", textClass: "text-warning", showDot: true };
  }
  return { label: "正在读取服务状态", textClass: "text-fg-subtle", showDot: false };
}

function pendingApprovalCount(view: SessionView | null): number {
  return view?.pendingApprovals?.length ?? 0;
}

export function isAwaitingApproval(view: SessionView | null): boolean {
  return pendingApprovalCount(view) > 0;
}

export function isThreadStreaming(state: {
  view: SessionView | null;
  liveText: string;
  liveReasoning?: string;
  liveTools?: readonly unknown[];
}): boolean {
  const view = state.view;
  const toolRunning = (view?.presentations ?? []).some((item) => item.status === "running");
  return (
    Boolean(state.liveText) ||
    Boolean(state.liveReasoning) ||
    Boolean(state.liveTools?.length) ||
    (view?.status === "running" && !isAwaitingApproval(view) && !toolRunning)
  );
}

function hasRunningSubagent(view: SessionView | null): boolean {
  if (!view || sessionModeOf(view) === "regular") return false;
  return (view.subagents?.subagents ?? []).some((child) => child.status === "running");
}

// Topbar / data-thread-state priority: 待恢复 → 等待审批 → 生成中 → 查证中 → 压缩中 → 空闲.
// A normal turn reports running+busy (agent busy during RunningPhase), so running
// must win; when the root is idle waiting for subagents, the surface shows 查证中.
function threadPhase(view: SessionView | null): SessionPhase {
  if (view?.needsResume) return "needs-resume";
  if (isAwaitingApproval(view)) return "awaiting-approval";
  if (view?.status === "running") return "running";
  if (hasRunningSubagent(view)) return "researching";
  if (view?.busy) return "compacting";
  return "idle";
}

export function threadState(view: SessionView | null, sessionId: string | null): ThreadStateName {
  if (!sessionId) return "draft";
  if (!view) return "loading";
  return threadPhase(view);
}

export interface TopbarStatus {
  label: string;
  tone: Tone;
  pulse: boolean;
}

export function topbarStatus(
  view: SessionView | null,
  modelConfigured: boolean | null,
): TopbarStatus | null {
  const phase = threadPhase(view);
  if (phase === "needs-resume" || phase === "awaiting-approval") {
    return { label: SESSION_PHASE_LABEL[phase], tone: "warning", pulse: false };
  }
  if (phase === "compacting" || phase === "running" || phase === "researching") {
    return { label: SESSION_PHASE_LABEL[phase], tone: "info", pulse: true };
  }
  if (modelConfigured === false) {
    return { label: "模型未配置", tone: "warning", pulse: false };
  }
  return null;
}

// Inspector's 状态 row: 待恢复 → 生成中 → 压缩中 → 空闲 (same running-before-busy order
// as Topbar; Topbar additionally prioritizes 等待审批 and surfaces 模型未配置 when idle).
export function inspectorSessionStatus(view: SessionView | null): string {
  if (!view) return SESSION_PHASE_LABEL.idle;
  if (view.needsResume) return SESSION_PHASE_LABEL["needs-resume"];
  if (view.status === "running") return SESSION_PHASE_LABEL.running;
  if (hasRunningSubagent(view)) return SESSION_PHASE_LABEL.researching;
  if (view.busy) return SESSION_PHASE_LABEL.compacting;
  return SESSION_PHASE_LABEL.idle;
}

export function hasSessionActivity(view: SessionView | null): boolean {
  return Boolean(
    view &&
    (view.status === "running" ||
      view.busy ||
      pendingApprovalCount(view) > 0 ||
      hasRunningSubagent(view)),
  );
}

export interface SessionSummaryStatus {
  running: boolean;
  needsResume: boolean;
}

export function sessionSummaryStatus(session: SessionSummary): SessionSummaryStatus {
  return { running: session.status === "running", needsResume: session.needsResume === true };
}

export interface SessionFlags {
  running: boolean;
  busy: boolean;
  researching: boolean;
  needsResume: boolean;
  approvalCount: number;
  pendingInputs: PendingInput[];
  queuedInputCount: number;
  backgroundActivity: boolean;
  activity: boolean;
  canStop: boolean;
  canDelete: boolean;
}

export function sessionFlags(view: SessionView | null, sessionId: string | null): SessionFlags {
  const running = view?.status === "running";
  const busy = Boolean(view?.busy);
  const researching = hasRunningSubagent(view);
  const needsResume = view?.needsResume === true;
  const pendingInputs = view?.pendingInputs ?? EMPTY_PENDING_INPUTS;
  const queuedInputCount = pendingInputs.length > 0 && !needsResume ? pendingInputs.length : 0;
  const backgroundActivity =
    (view?.jobs.jobs ?? []).some((job) => job.status === "running") || researching;
  return {
    running,
    busy,
    researching,
    needsResume,
    approvalCount: pendingApprovalCount(view),
    pendingInputs,
    queuedInputCount,
    backgroundActivity,
    activity: hasSessionActivity(view),
    canStop: Boolean(sessionId) && (running || busy || researching),
    canDelete: Boolean(sessionId),
  };
}

export interface ComposerDisabledInput {
  modelConfigured: boolean;
  healthError: string | null;
  sending: boolean;
  pendingSend: boolean;
  sessionId: string | null;
  loading: boolean;
  loadError: boolean;
  connection: ConnectionState;
}

export interface ComposerDisabledState {
  inputDisabled: boolean;
  disabledReason: string | null;
}

export function composerDisabledState(input: ComposerDisabledInput): ComposerDisabledState {
  // Preserve the original split: disabled uses sessionId !== null, reasons use truthiness.
  const sessionPresent = input.sessionId !== null;
  const hasSession = Boolean(input.sessionId);
  const inputDisabled =
    !input.modelConfigured ||
    input.sending ||
    (sessionPresent && (input.loading || input.loadError || input.connection !== "live"));
  let disabledReason: string | null = null;
  if (input.healthError) disabledReason = "无法读取本地服务状态，请重试";
  else if (!input.modelConfigured) disabledReason = "模型未配置：请在 .env 中配置后重启本地服务";
  else if (input.sending) {
    disabledReason = input.pendingSend ? "正在建立会话并发送…" : "正在发送…";
  } else if (hasSession && input.loading) disabledReason = "正在加载会话…";
  else if (hasSession && input.loadError) disabledReason = "会话加载失败，请先重试";
  else if (hasSession && input.connection === "reconnecting") {
    disabledReason = "实时连接中断，重连后可继续发送";
  } else if (hasSession && (input.connection === "closed" || input.connection === "error")) {
    disabledReason = "实时连接已关闭，请先重新连接";
  } else if (hasSession && input.connection !== "live") {
    disabledReason = "正在建立实时连接…";
  }
  return { inputDisabled, disabledReason };
}

export interface ManualCompactInput {
  sessionId: string | null;
  modelConfigured: boolean;
  view: SessionView | null;
  loading: boolean;
  sending: boolean;
  compactBusy: boolean;
  cancelBusy: boolean;
}

export function manualCompactDisabledReason(input: ManualCompactInput): string | null {
  if (!input.sessionId) return "当前没有会话";
  if (!input.modelConfigured) return "模型未配置";
  if (!input.view || input.loading) return "会话尚未加载";
  if (input.sending || input.compactBusy) return "正在处理中";
  if (input.view.status === "running" || input.view.busy || input.cancelBusy) {
    return "运行或压缩中不可手动压缩";
  }
  if (!input.view.compactEnabled) return "自动压缩未启用";
  return null;
}

export interface ComposerViewInput {
  value: string;
  sending: boolean;
  running: boolean;
  researching?: boolean;
  needsResume: boolean;
  approvalCount: number;
  modelConfigured: boolean;
  inputDisabled: boolean;
  disabledReason?: string | null;
  coarsePointer: boolean;
}

export interface ComposerViewState {
  trimmed: string;
  canSend: boolean;
  placeholder: string;
  hint: string;
  sendLabel: string;
  sendText: string;
}

export function composerViewState(input: ComposerViewInput): ComposerViewState {
  const trimmed = input.value.trim();
  const canSend =
    Boolean(trimmed) &&
    !input.sending &&
    !input.needsResume &&
    !input.inputDisabled &&
    input.modelConfigured;
  const placeholder = input.inputDisabled
    ? input.disabledReason || "当前暂时无法发送消息"
    : input.needsResume
      ? "恢复执行后继续输入…"
      : "输入消息…";
  const hint = input.inputDisabled
    ? input.disabledReason || "当前不可发送"
    : input.needsResume
      ? "需先恢复执行"
      : input.approvalCount > 0
        ? "等待审批；新消息会排队"
        : input.running
          ? "当前回合进行中，新消息会排队"
          : input.researching
            ? "书友正在查证原文，可继续补充要求"
            : input.coarsePointer
              ? "点击发送"
              : "Enter 发送 · Shift+Enter 换行";
  const sendLabel = input.sending ? "正在发送" : input.running ? "排队发送消息" : "发送消息";
  const sendText = input.sending ? "发送中" : input.running ? "排队发送" : "发送";
  return { trimmed, canSend, placeholder, hint, sendLabel, sendText };
}
