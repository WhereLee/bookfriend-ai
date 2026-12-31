import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, ArrowDown, ChevronUp, RefreshCw, WifiOff } from "lucide-react";

import type { ChatMessage, HealthPayload } from "@/api/types";
import { ToolCard } from "@/components/tool/ToolCard";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { MESSAGE_WINDOW } from "@/lib/constants";
import { cn } from "@/lib/cn";
import { CloudQuotaActions } from "@/features/cloud/CloudQuotaActions";
import { errorGuidance } from "@/lib/errorGuidance";
import { connectionInterruption, isThreadStreaming } from "@/lib/sessionState";
import {
  EMPTY_APPROVALS,
  EMPTY_MESSAGES,
  EMPTY_PRESENTATIONS,
  messageWindow,
  projectThreadMessages,
  visibleInterruptedDraft,
} from "@/lib/threadView";

import { InterruptedDraft } from "./InterruptedDraft";
import { MessageItem } from "./MessageItem";
import { StreamingMessage } from "./StreamingMessage";
import type { ThreadController } from "./useThread";
import { useStickToBottom } from "./useStickToBottom";
import { Welcome } from "./Welcome";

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
  optimisticMessages?: readonly ChatMessage[];
  welcomeHeading?: string;
  welcomeDescription?: string;
  welcomeSuggestions?: readonly string[];
  welcomeExtra?: ReactNode;
  toolLabels?: Readonly<Record<string, string>>;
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
        className="border-danger/30 bg-surface w-full max-w-md rounded-xl border p-5 shadow-[var(--shadow-float)]"
      >
        <AlertTriangle aria-hidden="true" className="text-danger size-5" />
        <h2 className="text-fg mt-3 text-[15px] font-semibold">会话加载失败</h2>
        <p className="text-fg-muted mt-1.5 text-sm leading-6 break-words">{message}</p>
        {detail ? <p className="text-fg-subtle mt-2 font-mono text-xs">{detail}</p> : null}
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
  const interruption = connectionInterruption(connection);
  if (interruption === "reconnecting") {
    return (
      <div
        role="status"
        className="text-warning mx-auto flex w-full max-w-[760px] items-center gap-2 px-4 pt-3 pb-1 text-xs sm:px-6"
      >
        <WifiOff aria-hidden="true" className="size-3.5 shrink-0" />
        <span>连接中断，正在重连…</span>
      </div>
    );
  }
  if (interruption === "closed") {
    return (
      <div
        role="status"
        className="text-danger mx-auto flex w-full max-w-[760px] items-center gap-2 px-4 pt-3 pb-1 text-xs sm:px-6"
      >
        <WifiOff aria-hidden="true" className="size-3.5 shrink-0" />
        <span>连接已关闭，当前显示最后一次快照。</span>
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
  optimisticMessages,
  welcomeHeading,
  welcomeDescription,
  welcomeSuggestions,
  welcomeExtra,
  toolLabels,
}: ThreadProps) {
  const { state, connection } = controller;
  const view = state.view;
  const [visibleCount, setVisibleCount] = useState(MESSAGE_WINDOW);
  const pendingAnchor = useRef<number | null>(null);

  const presentations = view?.presentations ?? EMPTY_PRESENTATIONS;
  const pendingApprovals = view?.pendingApprovals ?? EMPTY_APPROVALS;
  const messages = view?.messages ?? EMPTY_MESSAGES;
  const interruptedDraft = view?.interruptedDraft ?? null;
  const projection = useMemo(
    () =>
      projectThreadMessages({
        messages:
          optimisticMessages && optimisticMessages.length
            ? [...messages, ...optimisticMessages]
            : messages,
        presentations,
        approvals: pendingApprovals,
        interruptedDraft,
      }),
    [messages, optimisticMessages, presentations, pendingApprovals, interruptedDraft],
  );
  const { hiddenCount, visibleMessages } = messageWindow(projection.messages, visibleCount);
  const earlierHasMore = state.earlierHasMore;
  const loadingEarlier = controller.loadingEarlier;
  const remainingEarlier = Math.max(0, (view?.messagesTotal ?? messages.length) - messages.length);
  const serverPageSize = Math.min(
    view?.messageWindow ?? MESSAGE_WINDOW,
    Math.max(1, remainingEarlier || (view?.messageWindow ?? MESSAGE_WINDOW)),
  );
  const showEarlierButton = hiddenCount > 0 || earlierHasMore;
  const streaming = isThreadStreaming(state);
  const liveToolsVersion = state.liveTools
    .map((tool) => `${tool.index}:${tool.callId}:${tool.detail}:${tool.phase}:${tool.argsComplete}`)
    .join(",");
  const streamVersion = `${state.liveText}\u0000${state.liveReasoning ?? ""}\u0000${liveToolsVersion}`;
  const visibleDraft = visibleInterruptedDraft(projection, streaming);
  const showWelcome = !sessionId || Boolean(view && projection.isEmpty && !streaming);

  const anchorCount = projection.messages.length + (visibleDraft ? 1 : 0);
  const auxiliaryKey = `${pendingApprovals.length}:${view?.pendingInputs.length ?? 0}`;
  const { scrollRef, pinned, unseen, handleScroll, scrollToBottom } = useStickToBottom({
    anchorCount,
    streamVersion,
    auxiliaryKey,
    historyVersion: state.earlierVersion,
    resetKey: sessionId ?? "draft",
    scrollRequest,
  });

  useLayoutEffect(() => {
    if (pendingAnchor.current === null || !scrollRef.current) return;
    const element = scrollRef.current;
    element.scrollTop += element.scrollHeight - pendingAnchor.current;
    pendingAnchor.current = null;
  }, [visibleCount, scrollRef]);

  async function showEarlier() {
    if (hiddenCount > 0) {
      if (!scrollRef.current) {
        setVisibleCount((current) => current + MESSAGE_WINDOW);
        return;
      }
      pendingAnchor.current = scrollRef.current.scrollHeight;
      setVisibleCount((current) => current + MESSAGE_WINDOW);
      return;
    }
    if (!earlierHasMore || loadingEarlier) return;
    if (scrollRef.current) pendingAnchor.current = scrollRef.current.scrollHeight;
    const loaded = await controller.loadEarlier();
    if (loaded) {
      setVisibleCount((current) => current + MESSAGE_WINDOW);
    } else {
      pendingAnchor.current = null;
    }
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
          heading={welcomeHeading}
          description={welcomeDescription}
          suggestions={welcomeSuggestions}
          extra={welcomeExtra}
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
        <div className="mx-auto w-full max-w-[760px] px-4 pt-5 pb-8 sm:px-6 sm:pt-7">
          {showEarlierButton ? (
            <div className="mb-5 flex justify-center">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  void showEarlier();
                }}
                disabled={loadingEarlier}
              >
                <ChevronUp aria-hidden="true" className="size-3.5" />
                {loadingEarlier ? (
                  "正在加载更早的消息…"
                ) : hiddenCount > 0 ? (
                  <>
                    显示更早的 {Math.min(MESSAGE_WINDOW, hiddenCount)} 条消息
                    <span className="text-fg-subtle">（还有 {hiddenCount} 条）</span>
                  </>
                ) : (
                  <>
                    显示更早的 {serverPageSize} 条消息
                    {remainingEarlier > 0 ? (
                      <span className="text-fg-subtle">（还有 {remainingEarlier} 条）</span>
                    ) : null}
                  </>
                )}
              </Button>
            </div>
          ) : null}
          <div className="space-y-5 sm:space-y-6">
            {visibleMessages.map(({ key, message }) => (
              <MessageItem
                key={key}
                message={message}
                presentations={projection.presentationByCall}
                approvalsByCall={projection.approvalsByCall}
                variant="thread"
              />
            ))}
          </div>

          {projection.unmatchedTools.length ? (
            <section className="mt-7" aria-label="工具记录">
              <div className="mb-2 flex items-center gap-2">
                <h2 className="text-fg-subtle text-xs font-medium">工具记录</h2>
                <span className="text-fg-subtle text-xs">{projection.unmatchedTools.length}</span>
              </div>
              <div className="space-y-2">
                {projection.unmatchedTools.map(({ key, presentation, approvalPending }) => (
                  <ToolCard
                    key={key}
                    presentation={presentation}
                    approvalPending={approvalPending}
                  />
                ))}
              </div>
            </section>
          ) : null}

          {visibleDraft ? <InterruptedDraft draft={visibleDraft} /> : null}
          {view?.lastFallback ? (
            <div
              role="status"
              data-testid="fallback-notice"
              className="border-warning/30 bg-warning-soft mt-5 flex items-start gap-2 rounded-lg border px-3 py-2.5"
            >
              <AlertTriangle aria-hidden="true" className="text-warning mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <p className="text-fg text-xs font-medium">
                  {view.lastFallback.kind === "circuit-skip"
                    ? "模型线路熔断跳过"
                    : "本次回复已切换备用模型"}
                </p>
                <p className="text-fg-muted mt-0.5 text-xs leading-5">
                  {view.lastFallback.kind === "circuit-skip"
                    ? `${[view.lastFallback.fromProvider, view.lastFallback.fromModel].filter(Boolean).join("/") || view.lastFallback.fromModel} 熔断冷却中（${view.lastFallback.code}），已跳过该线路${
                        view.lastFallback.toModel
                          ? `，继续尝试 ${[view.lastFallback.toProvider, view.lastFallback.toModel].filter(Boolean).join("/")}`
                          : "，已无后续候选线路"
                      }。`
                    : `因 ${[view.lastFallback.fromProvider, view.lastFallback.fromModel].filter(Boolean).join("/") || view.lastFallback.fromModel} 不可用（${view.lastFallback.code}），已切换至 ${[view.lastFallback.toProvider, view.lastFallback.toModel].filter(Boolean).join("/")} 继续回复。`}
                </p>
              </div>
            </div>
          ) : null}
          {view?.retryState?.active ? (
            <div
              role="status"
              className="border-warning/30 bg-warning-soft mt-5 flex items-center gap-2 rounded-lg border px-3 py-2.5"
            >
              <Spinner className="size-3.5 shrink-0" />
              <span className="text-fg-muted text-xs leading-5">
                模型拒绝回答，正在进行第 {view.retryState.attempt} 次重试（共{" "}
                {view.retryState.maxAttempts} 次）…
              </span>
            </div>
          ) : null}
          {!streaming && view?.lastTurnError && !view?.retryState?.active ? (
            <div
              role="alert"
              className="border-danger/30 bg-danger-soft/50 mt-5 flex flex-wrap items-start gap-3 rounded-lg border px-3 py-2.5"
            >
              <AlertTriangle aria-hidden="true" className="text-danger mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <p className="text-fg text-xs font-medium">上一轮回复未完成</p>
                <p className="text-fg-muted mt-0.5 text-xs leading-5">
                  {view.retryState?.exhausted && view.lastTurnError.code === "CONTENT_REFUSED"
                    ? `当前模型连续重试 ${view.retryState.maxAttempts} 次仍未成功，建议切换模型后重试。`
                    : (errorGuidance(view.lastTurnError, {
                        cloudConnected: health?.cloud?.connected === true,
                      }) ?? view.lastTurnError.message)}
                </p>
                <p className="text-fg-subtle mt-0.5 font-mono text-[11px]">
                  {view.lastTurnError.code}
                </p>
                {health?.cloud?.connected && view.lastTurnError.code === "QUOTA" ? (
                  <CloudQuotaActions />
                ) : null}
              </div>
              <Button
                variant="outline"
                size="sm"
                disabled={
                  controller.retryBusy ||
                  view.status === "running" ||
                  Boolean(view.retryState?.active)
                }
                onClick={() => void controller.retryTurn()}
              >
                {controller.retryBusy ? (
                  <Spinner className="size-3" />
                ) : (
                  <RefreshCw aria-hidden="true" className="size-3.5" />
                )}
                重试
              </Button>
            </div>
          ) : null}
          {streaming ? (
            <StreamingMessage
              liveText={state.liveText}
              liveReasoning={state.liveReasoning ?? ""}
              liveTools={state.liveTools}
              toolLabels={toolLabels}
            />
          ) : null}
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
