import type { ChatMessage, InterruptedDraft, PendingApproval, ToolPresentation } from "@/api/types";
import { isContextSourceMessage, messageKey, toolCallBlocks, toolCallIdOf } from "@/lib/messages";

export const EMPTY_MESSAGES: ChatMessage[] = [];
export const EMPTY_PRESENTATIONS: ToolPresentation[] = [];
export const EMPTY_APPROVALS: PendingApproval[] = [];

export interface KeyedMessage {
  key: string;
  message: ChatMessage;
}

export interface UnmatchedToolRecord {
  key: string;
  presentation: ToolPresentation;
  approvalPending: boolean;
}

export interface ThreadProjectionInput {
  messages: ChatMessage[];
  presentations: ToolPresentation[];
  approvals?: PendingApproval[];
  interruptedDraft?: InterruptedDraft | null;
}

export interface ThreadMessageProjection {
  messages: KeyedMessage[];
  presentationByCall: Map<string, ToolPresentation>;
  approvalsByCall: Map<string, PendingApproval>;
  unmatchedTools: UnmatchedToolRecord[];
  draft: InterruptedDraft | null;
  hasDraft: boolean;
  isEmpty: boolean;
}

export function projectThreadMessages({
  messages,
  presentations,
  approvals = EMPTY_APPROVALS,
  interruptedDraft = null,
}: ThreadProjectionInput): ThreadMessageProjection {
  const presentationByCall = new Map(presentations.map((item) => [item.callId, item]));
  const approvalsByCall = new Map(approvals.map((item) => [item.callId, item]));
  const inlineCallIds = new Set<string>();
  for (const message of messages) {
    for (const block of toolCallBlocks(message)) inlineCallIds.add(block.id);
  }
  const unmatchedTools = presentations
    .filter((item) => !inlineCallIds.has(item.callId))
    .map((presentation) => ({
      key: presentation.callId,
      presentation,
      approvalPending: approvalsByCall.has(presentation.callId),
    }));
  const visibleMessages: KeyedMessage[] = [];
  for (const [index, message] of messages.entries()) {
    if (message.role === "system" || message.role === "developer") continue;
    if (isContextSourceMessage(message)) continue;
    if (message.role === "tool") {
      const callId = toolCallIdOf(message);
      if (callId && presentationByCall.has(callId)) continue;
    }
    visibleMessages.push({ key: messageKey(message, index), message });
  }
  const draft = interruptedDraft?.text ? interruptedDraft : null;
  const hasDraft = draft !== null;
  return {
    messages: visibleMessages,
    presentationByCall,
    approvalsByCall,
    unmatchedTools,
    draft,
    hasDraft,
    isEmpty: visibleMessages.length === 0 && unmatchedTools.length === 0 && !hasDraft,
  };
}

export interface WindowedMessages {
  hiddenCount: number;
  visibleMessages: KeyedMessage[];
}

export function messageWindow(messages: KeyedMessage[], visibleCount: number): WindowedMessages {
  const hiddenCount = Math.max(0, messages.length - visibleCount);
  return {
    hiddenCount,
    visibleMessages: hiddenCount > 0 ? messages.slice(-visibleCount) : messages,
  };
}

export function visibleInterruptedDraft(
  projection: Pick<ThreadMessageProjection, "draft" | "hasDraft">,
  streaming = false,
): InterruptedDraft | null {
  return projection.hasDraft && !streaming ? projection.draft : null;
}
