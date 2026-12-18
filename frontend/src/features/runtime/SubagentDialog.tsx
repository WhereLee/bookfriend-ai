import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw, Users } from "lucide-react";

import { api, toApiError } from "@/api/client";
import type { ChatMessage, ToolPresentation } from "@/api/types";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { ToolCard } from "@/components/tool/ToolCard";
import { formatDateTime, formatNumber } from "@/lib/format";
import { subagentStatusLabel, subagentStatusTone } from "@/lib/labels";
import { toolCallBlocks } from "@/lib/messages";
import { InterruptedDraft } from "@/features/thread/InterruptedDraft";
import { MessageItem } from "@/features/thread/MessageItem";

const EMPTY_PRESENTATIONS: ToolPresentation[] = [];
const EMPTY_APPROVALS = new Map<string, never>();
const EMPTY_MESSAGES: ChatMessage[] = [];

export interface SubagentDialogProps {
  parentSessionId: string | null;
  childId: string | null;
  onClose: () => void;
}

export function SubagentDialog({ parentSessionId, childId, onClose }: SubagentDialogProps) {
  const open = Boolean(parentSessionId && childId);
  const query = useQuery({
    queryKey: ["subagent", parentSessionId, childId],
    queryFn: ({ signal }) => api.getSubagent(parentSessionId ?? "", childId ?? "", signal),
    enabled: open,
    staleTime: 0,
    gcTime: 30_000,
    retry: 1,
  });
  const detail = query.data;
  const presentations = detail?.presentations ?? EMPTY_PRESENTATIONS;
  const messages = detail?.messages ?? EMPTY_MESSAGES;
  const presentationByCall = useMemo(
    () => new Map(presentations.map((item) => [item.callId, item])),
    [presentations],
  );
  const inlineCallIds = useMemo(() => {
    const ids = new Set<string>();
    for (const message of messages) {
      for (const block of toolCallBlocks(message)) ids.add(block.id);
    }
    return ids;
  }, [messages]);
  const unmatched = useMemo(
    () => presentations.filter((item) => !inlineCallIds.has(item.callId)),
    [presentations, inlineCallIds],
  );
  const visibleMessages = useMemo(
    () =>
      messages.filter(
        (message) =>
          message.role !== "system" &&
          message.role !== "developer" &&
          !(
            message.role === "tool" &&
            (() => {
              const callId =
                typeof message.toolCallId === "string"
                  ? message.toolCallId
                  : typeof message.tool_call_id === "string"
                    ? message.tool_call_id
                    : undefined;
              return Boolean(callId && presentationByCall.has(callId));
            })()
          ),
      ),
    [messages, presentationByCall],
  );
  const run = detail?.run;
  const title = detail?.title || "子代理记录";
  const error = query.isError ? toApiError(query.error) : null;

  if (!open) return null;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      side="center"
      size="xl"
      title={title}
      description="只读快照 · 不提供子会话直接输入或继续"
      headerActions={
        <IconButton
          label="刷新子代理记录"
          tooltip="刷新记录"
          size="icon-sm"
          variant="ghost"
          showTooltip={false}
          onClick={() => void query.refetch()}
          disabled={query.isFetching}
        >
          {query.isFetching ? <Spinner /> : <RefreshCw aria-hidden="true" className="size-4" />}
        </IconButton>
      }
      bodyClassName="px-4 py-4 sm:px-5"
    >
      {query.isPending ? (
        <div
          className="text-fg-muted flex min-h-[240px] flex-col items-center justify-center gap-3"
          role="status"
        >
          <Spinner className="size-5" />
          <span className="text-xs">正在读取子代理只读记录…</span>
        </div>
      ) : error && !detail ? (
        <div role="alert" className="border-danger/30 bg-danger-soft rounded-xl border p-4">
          <div className="text-fg flex items-center gap-2 text-sm font-medium">
            <Users aria-hidden="true" className="text-danger size-4" />
            子代理记录加载失败
          </div>
          <p className="text-fg-muted mt-1.5 text-xs leading-5 break-words">{error.message}</p>
          <p className="text-fg-subtle mt-1 font-mono text-[10.5px]">
            {error.code}
            {error.status ? ` · HTTP ${error.status}` : ""}
          </p>
          <Button
            variant="secondary"
            size="sm"
            className="mt-3"
            onClick={() => void query.refetch()}
          >
            <RefreshCw aria-hidden="true" className="size-3.5" />
            重试
          </Button>
        </div>
      ) : detail && run ? (
        <div className="space-y-4">
          <section className="border-line bg-surface/70 rounded-xl border p-3.5">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={subagentStatusTone(run.status)}>{subagentStatusLabel(run.status)}</Badge>
              <Badge tone="neutral">只读快照</Badge>
              {run.label ? (
                <span className="text-fg min-w-0 truncate text-[12px] font-medium">
                  {run.label}
                </span>
              ) : null}
              <span className="text-fg-subtle ml-auto font-mono text-[10.5px]">
                {detail.childId}
              </span>
            </div>
            <dl className="mt-3 grid grid-cols-1 gap-x-5 gap-y-1.5 text-[11.5px] sm:grid-cols-2">
              {run.mode ? (
                <div className="flex justify-between gap-3">
                  <dt className="text-fg-subtle">模式</dt>
                  <dd className="text-fg">{run.mode}</dd>
                </div>
              ) : null}
              {run.stopReason ? (
                <div className="flex justify-between gap-3">
                  <dt className="text-fg-subtle">停止原因</dt>
                  <dd className="text-fg font-mono text-[10.5px]">{run.stopReason}</dd>
                </div>
              ) : null}
              {run.startedAt ? (
                <div className="flex justify-between gap-3">
                  <dt className="text-fg-subtle">开始</dt>
                  <dd className="text-fg">{formatDateTime(run.startedAt)}</dd>
                </div>
              ) : null}
              {run.endedAt ? (
                <div className="flex justify-between gap-3">
                  <dt className="text-fg-subtle">结束</dt>
                  <dd className="text-fg">{formatDateTime(run.endedAt)}</dd>
                </div>
              ) : null}
              <div className="flex justify-between gap-3">
                <dt className="text-fg-subtle">调用 / tokens</dt>
                <dd className="text-fg font-mono text-[10.5px] tabular-nums">
                  {formatNumber(detail.usage.calls)} 次 · {formatNumber(detail.usage.totalTokens)}
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-fg-subtle">父会话</dt>
                <dd className="text-fg max-w-[60%] truncate font-mono text-[10.5px]">
                  {detail.parentSessionId}
                </dd>
              </div>
            </dl>
            {run.diagnostic ? (
              <pre className="tool-pre mt-3 max-h-32 overflow-y-auto">{run.diagnostic}</pre>
            ) : null}
            {run.interrupted ? (
              <div className="border-warning/25 bg-warning-soft text-warning mt-3 rounded-lg border px-3 py-2 text-xs leading-5">
                子代理曾中断；以下为已保存的只读记录，可在主会话中重新委派或继续处理。
              </div>
            ) : null}
          </section>

          {visibleMessages.length === 0 && !detail.interruptedDraft && unmatched.length === 0 ? (
            <div className="border-line text-fg-muted rounded-xl border border-dashed px-4 py-8 text-center text-xs leading-6">
              这个子代理还没有可显示的对话记录。
            </div>
          ) : null}

          <div className="border-line bg-canvas/35 space-y-5 rounded-xl border p-4">
            {visibleMessages.map((message, index) => (
              <MessageItem
                key={
                  message.id ||
                  (typeof message.toolCallId === "string"
                    ? message.toolCallId
                    : `${message.role}:${index}`)
                }
                message={message}
                presentations={presentationByCall}
                approvalsByCall={EMPTY_APPROVALS}
                variant="dialog"
              />
            ))}
            {unmatched.length ? (
              <section aria-label="子代理工具记录" className="space-y-2">
                <h3 className="text-fg-subtle text-[11px] font-semibold tracking-[0.1em] uppercase">
                  工具记录
                </h3>
                {unmatched.map((presentation) => (
                  <ToolCard key={presentation.callId} presentation={presentation} />
                ))}
              </section>
            ) : null}
            {detail.interruptedDraft?.text ? (
              <InterruptedDraft draft={detail.interruptedDraft} />
            ) : null}
          </div>
          <p className="text-fg-subtle text-[10.5px] leading-4">
            这是打开时拉取的只读快照；子代理不会接收来自此对话框的输入。刷新按钮可重新读取最新记录。
          </p>
        </div>
      ) : (
        <div className="text-fg-muted py-10 text-center text-xs">没有可显示的记录。</div>
      )}
    </Dialog>
  );
}
