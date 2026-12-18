import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, ChevronUp, RefreshCw, WifiOff } from "lucide-react";

import type { ChatMessage, HealthPayload, PendingApproval, ToolPresentation } from "@/api/types";
import { ToolCard } from "@/components/tool/ToolCard";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { MESSAGE_WINDOW } from "@/lib/constants";
import { messageKey, toolCallBlocks, toolCallIdOf } from "@/lib/messages";
import { cn } from "@/lib/cn";

import { InterruptedDraft } from "./InterruptedDraft";
import { MessageItem } from "./MessageItem";
import { StreamingMessage } from "./StreamingMessage";
import type { ThreadController } from "./useThread";
import { useStickToBottom } from "./useStickToBottom";
import { Welcome } from "./Welcome";

const EMPTY_PRESENTATION_LIST: ToolPresentation[] = [];
const EMPTY_APPROVAL_LIST: PendingApproval[] = [];
const EMPTY_MESSAGES: ChatMessage[] = [];

export interface ThreadProps {
  sessionId: string | null;
  controller: ThreadController;
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  onRetryHealth: () => void;
  onSuggestion: (prompt: string) => void;
  onStartNewChat: () => void;
  scrollRequest: number;
}

function ThreadSkeleton() {
  return (
    <div
      className="text-fg-muted flex min-h-0 flex-1 flex-col items-center justify-center gap-3 px-6"
      role="status"
      aria-live="polite"
    >
      <Spinner className="size-5" />
      <span className="text-xs">正在加载会话…</span>
    </div>
  );
}

function ThreadError({
  message,
  detail,
  onRetry,
  onStartNewChat,
}: {
  message: string;
  detail?: string;
  onRetry: () => void;
  onStartNewChat: () => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 items-center justify-center px-4 py-10">
      <div
        role="alert"
        className="border-danger/30 bg-surface w-full max-w-md rounded-2xl border p-5 shadow-[var(--shadow-float)]"
      >
        <AlertTriangle aria-hidden="true" className="text-danger size-5" />
        <h2 className="text-fg mt-3 text-[15px] font-semibold">会话加载失败</h2>
        <p className="text-fg-muted mt-1.5 text-sm leading-6 break-words">{message}</p>
        {detail ? <p className="text-fg-subtle mt-2 font-mono text-[11px]">{detail}</p> : null}
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" size="sm" onClick={onRetry}>
            <RefreshCw aria-hidden="true" className="size-3.5" />
            重试
          </Button>
          <Button variant="ghost" size="sm" onClick={onStartNewChat}>
            开始新对话
          </Button>
        </div>
      </div>
    </div>
  );
}

function ConnectionBanner({
  connection,
  onRetry,
}: {
  connection: ThreadController["connection"];
  onRetry: () => void;
}) {
  if (connection === "reconnecting") {
    return (
      <div
        role="status"
        className="text-warning mx-auto flex w-full max-w-[820px] items-center gap-2 px-4 pt-3 pb-1 text-[11.5px] sm:px-6"
      >
        <WifiOff aria-hidden="true" className="size-3.5 shrink-0" />
        <span>实时连接中断，正在重连并获取最新快照…</span>
      </div>
    );
  }
  if (connection === "closed" || connection === "error") {
    return (
      <div
        role="status"
        className="text-danger mx-auto flex w-full max-w-[820px] items-center gap-2 px-4 pt-3 pb-1 text-[11.5px] sm:px-6"
      >
        <WifiOff aria-hidden="true" className="size-3.5 shrink-0" />
        <span>实时连接已关闭，当前显示的是最后一次快照。</span>
        <button
          type="button"
          onClick={onRetry}
          className="text-fg hover:bg-surface-hover ml-auto inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium underline underline-offset-2"
        >
          <RefreshCw aria-hidden="true" className="size-3" />
          重新连接
        </button>
      </div>
    );
  }
  return null;
}

export function Thread({
  sessionId,
  controller,
  health,
  healthLoading,
  healthError,
  onRetryHealth,
  onSuggestion,
  onStartNewChat,
  scrollRequest,
}: ThreadProps) {
  const { state, connection } = controller;
  const view = state.view;
  const [visibleCount, setVisibleCount] = useState(MESSAGE_WINDOW);
  const pendingAnchor = useRef<number | null>(null);

  const presentations = view?.presentations ?? EMPTY_PRESENTATION_LIST;
  const pendingApprovals = view?.pendingApprovals ?? EMPTY_APPROVAL_LIST;
  const messages = view?.messages ?? EMPTY_MESSAGES;
  const presentationByCall = useMemo(
    () => new Map(presentations.map((item) => [item.callId, item])),
    [presentations],
  );
  const approvalsByCall = useMemo(
    () => new Map(pendingApprovals.map((item) => [item.callId, item])),
    [pendingApprovals],
  );

  const allInlineCallIds = useMemo(() => {
    const ids = new Set<string>();
    for (const message of messages) {
      for (const block of toolCallBlocks(message)) ids.add(block.id);
    }
    return ids;
  }, [messages]);

  const unmatchedPresentations = useMemo(
    () => presentations.filter((item) => !allInlineCallIds.has(item.callId)),
    [presentations, allInlineCallIds],
  );

  const allMessages = useMemo(() => {
    const prepared: Array<{ key: string; message: ChatMessage }> = [];
    for (const [index, message] of messages.entries()) {
      if (message.role === "system" || message.role === "developer") continue;
      if (message.role === "tool") {
        const callId = toolCallIdOf(message);
        if (callId && presentationByCall.has(callId)) continue;
      }
      prepared.push({ key: messageKey(message, index), message });
    }
    return prepared;
  }, [messages, presentationByCall]);

  const hiddenCount = Math.max(0, allMessages.length - visibleCount);
  const visibleMessages = hiddenCount > 0 ? allMessages.slice(-visibleCount) : allMessages;
  const draft = view?.interruptedDraft ?? null;
  const hasDraft = Boolean(draft?.text);
  const awaitingApproval = pendingApprovals.length > 0;
  const toolRunning = presentations.some((item) => item.status === "running");
  const streaming =
    Boolean(state.liveText) ||
    (state.view?.status === "running" && !awaitingApproval && !toolRunning);
  const showWelcome =
    !sessionId ||
    Boolean(
      view &&
      allMessages.length === 0 &&
      unmatchedPresentations.length === 0 &&
      !hasDraft &&
      !streaming,
    );

  const anchorCount = allMessages.length + (hasDraft && !streaming ? 1 : 0);
  const auxiliaryKey = `${pendingApprovals.length}:${view?.pendingInputs.length ?? 0}`;
  const { scrollRef, pinned, unseen, handleScroll, scrollToBottom } = useStickToBottom({
    anchorCount,
    streamVersion: state.liveText,
    auxiliaryKey,
    resetKey: sessionId ?? "draft",
    scrollRequest,
  });

  useLayoutEffect(() => {
    if (pendingAnchor.current === null || !scrollRef.current) return;
    const element = scrollRef.current;
    element.scrollTop += element.scrollHeight - pendingAnchor.current;
    pendingAnchor.current = null;
  }, [visibleCount, scrollRef]);

  function showEarlier() {
    if (!scrollRef.current) {
      setVisibleCount((current) => current + MESSAGE_WINDOW);
      return;
    }
    pendingAnchor.current = scrollRef.current.scrollHeight;
    setVisibleCount((current) => current + MESSAGE_WINDOW);
  }

  if (sessionId && state.loading) {
    return <ThreadSkeleton />;
  }
  if (sessionId && state.loadError) {
    const error = state.loadError;
    const detail = [error.code, error.status ? `HTTP ${error.status}` : ""]
      .filter(Boolean)
      .join(" · ");
    return (
      <ThreadError
        message={error.message}
        detail={detail || undefined}
        onRetry={controller.retry}
        onStartNewChat={onStartNewChat}
      />
    );
  }
  if (!sessionId || (!view && !state.loading && !state.loadError)) {
    if (sessionId) return <ThreadSkeleton />;
  }
  if (showWelcome) {
    return (
      <div className="min-h-0 flex-1 overflow-y-auto">
        <Welcome
          health={health}
          healthLoading={healthLoading}
          healthError={healthError}
          onRetryHealth={onRetryHealth}
          onSuggestion={onSuggestion}
        />
      </div>
    );
  }

  const showScrollButton = !pinned || unseen > 0;

  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <ConnectionBanner connection={connection} onRetry={controller.retry} />
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        role="log"
        aria-label="对话记录"
        aria-live="off"
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <div className="mx-auto w-full max-w-[820px] px-4 pt-5 pb-8 sm:px-6 sm:pt-7">
          {hiddenCount > 0 ? (
            <div className="mb-5 flex justify-center">
              <Button variant="ghost" size="sm" onClick={showEarlier}>
                <ChevronUp aria-hidden="true" className="size-3.5" />
                显示更早的 {Math.min(MESSAGE_WINDOW, hiddenCount)} 条消息
                <span className="text-fg-subtle">（还有 {hiddenCount} 条）</span>
              </Button>
            </div>
          ) : null}
          <div className="space-y-5 sm:space-y-6">
            {visibleMessages.map(({ key, message }) => (
              <MessageItem
                key={key}
                message={message}
                presentations={presentationByCall}
                approvalsByCall={approvalsByCall}
                variant="thread"
              />
            ))}
          </div>

          {unmatchedPresentations.length ? (
            <section className="mt-7" aria-label="工具记录">
              <div className="mb-2 flex items-center gap-2">
                <h2 className="text-fg-subtle text-[11px] font-semibold tracking-[0.1em] uppercase">
                  工具记录
                </h2>
                <span className="text-fg-subtle text-[11px]">{unmatchedPresentations.length}</span>
              </div>
              <div className="space-y-2">
                {unmatchedPresentations.map((presentation) => (
                  <ToolCard
                    key={presentation.callId}
                    presentation={presentation}
                    approvalPending={approvalsByCall.has(presentation.callId)}
                  />
                ))}
              </div>
            </section>
          ) : null}

          {hasDraft && draft && !streaming ? <InterruptedDraft draft={draft} /> : null}
          {streaming ? <StreamingMessage liveText={state.liveText} /> : null}
        </div>
      </div>

      {showScrollButton ? (
        <div className="pointer-events-none absolute inset-x-0 bottom-3 z-10 flex justify-center">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => scrollToBottom("smooth")}
            className={cn(
              "border-line-strong bg-surface-strong/95 pointer-events-auto rounded-full px-3.5 shadow-[var(--shadow-float)] backdrop-blur",
            )}
            aria-label={unseen > 0 ? `有新消息，回到底部（${unseen} 条）` : "回到底部"}
          >
            <ArrowDown aria-hidden="true" className="size-3.5" />
            {unseen > 0 ? `有新消息 · ${unseen}` : "回到底部"}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
