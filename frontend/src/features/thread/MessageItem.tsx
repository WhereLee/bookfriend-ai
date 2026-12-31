import { memo, type ReactNode } from "react";
import { CircleSlash2, Wrench } from "lucide-react";

import type { ChatMessage, PendingApproval, ToolPresentation } from "@/api/types";
import { Markdown } from "@/components/markdown/Markdown";
import { ReasoningBlock } from "@/components/markdown/ReasoningBlock";
import { ToolCard, ToolChip } from "@/components/tool/ToolCard";
import { CopyButton } from "@/components/ui/CopyButton";
import { MessageCost } from "@/features/cloud/MessageCost";
import { stripCitationLinks } from "@/lib/citations";
import { cn } from "@/lib/cn";
import {
  contentBlocks,
  messageText,
  reasoningText,
  toolCallBlocks,
  toolCallIdOf,
} from "@/lib/messages";

export interface MessageItemProps {
  message: ChatMessage;
  presentations?: ReadonlyMap<string, ToolPresentation>;
  approvalsByCall?: ReadonlyMap<string, PendingApproval>;
  variant?: "thread" | "dialog";
}

function UserMessageItem({ message }: { message: ChatMessage }) {
  const text = messageText(message);
  if (!text) return null;
  return (
    <article className="message user group flex flex-col items-end gap-1.5" aria-label="你的消息">
      <div className="max-w-[88%] sm:max-w-[82%]">
        <div className="border-line bg-user-bubble text-fg rounded-xl border px-3.5 py-2 text-[14px] leading-[1.65]">
          <div className="break-words whitespace-pre-wrap">{text}</div>
        </div>
      </div>
      <div className="flex items-center gap-1 pr-1">
        <CopyButton text={text} label="复制消息" className="min-h-7" />
      </div>
    </article>
  );
}

function ToolMessageItem({ message }: { message: ChatMessage }) {
  const callId = toolCallIdOf(message);
  const text = messageText(message);
  const isError = message.isError === true;
  return (
    <article
      className={cn(
        "message tool-result rounded-lg border px-3 py-2.5",
        isError ? "border-danger/30 bg-danger-soft" : "border-line bg-surface",
      )}
      aria-label="工具结果"
    >
      <header className="mb-2 flex flex-wrap items-center gap-2 text-xs">
        <Wrench aria-hidden="true" className="text-fg-subtle size-3.5" />
        <span className="text-fg font-medium">工具结果</span>
        {callId ? <span className="text-fg-subtle font-mono text-xs">{callId}</span> : null}
        {isError ? <span className="text-danger text-xs font-medium">执行失败</span> : null}
        {text ? (
          <span className="ml-auto">
            <CopyButton text={text} label="复制工具结果" iconOnly />
          </span>
        ) : null}
      </header>
      {text ? (
        <pre className="tool-pre">{text}</pre>
      ) : (
        <div className="text-fg-subtle text-xs">（空结果）</div>
      )}
    </article>
  );
}

function AssistantMessageItem({
  message,
  presentations,
  approvalsByCall,
}: {
  message: ChatMessage;
  presentations: ReadonlyMap<string, ToolPresentation>;
  approvalsByCall: ReadonlyMap<string, PendingApproval>;
}) {
  const interrupted = message.interrupted === true;
  const text = messageText(message);
  const copyText = stripCitationLinks(text);
  const reasoning = reasoningText(message);
  const calls = toolCallBlocks(message);
  const blocks = contentBlocks(message);
  const model = typeof message.source?.model === "string" ? message.source.model : null;
  const provider = typeof message.source?.provider === "string" ? message.source.provider : null;
  const requestId =
    typeof message.providerRequestId === "string" && message.providerRequestId
      ? message.providerRequestId
      : null;
  const rendered: ReactNode[] = [];

  blocks.forEach((block, index) => {
    if (block.type === "reasoning" && typeof block.text === "string" && block.text.trim()) {
      rendered.push(<ReasoningBlock key={`reasoning-${index}`} text={block.text} />);
      return;
    }
    if (block.type === "text" && typeof block.text === "string" && block.text.trim()) {
      rendered.push(
        <div key={`text-${index}`} className="message-text">
          <Markdown content={block.text} />
        </div>,
      );
      return;
    }
    if (block.type === "tool-call") {
      const presentation = presentations.get(block.id);
      const approval = approvalsByCall.get(block.id);
      rendered.push(
        presentation ? (
          <ToolCard
            key={`tool-${block.id}`}
            presentation={presentation}
            fallback={{ name: block.name, arguments: block.arguments }}
            approvalPending={Boolean(approval)}
          />
        ) : (
          <ToolChip key={`tool-${block.id}`} name={block.name} args={block.arguments} />
        ),
      );
    }
  });

  if (!rendered.length && !reasoning && !calls.length) {
    rendered.push(
      <div key="empty" className="text-fg-subtle text-sm">
        （空响应）
      </div>,
    );
  }

  return (
    <article
      className={cn("message assistant group flex flex-col", interrupted && "interrupted")}
      aria-label={interrupted ? "已中断的回复（未完成）" : "助手回复"}
    >
      <div className="min-w-0">
        <header className="mb-1 flex flex-wrap items-center gap-2">
          <span
            className="text-fg-muted text-xs font-medium"
            title={model && provider ? `${provider} · ${model}` : undefined}
          >
            {model ?? "助手"}
          </span>
          {interrupted ? (
            <span className="text-warning inline-flex items-center gap-1 text-xs font-medium">
              <CircleSlash2 aria-hidden="true" className="size-3" />
              已中断的回复（未完成）
            </span>
          ) : null}
        </header>
        <div className="min-w-0 space-y-0.5">{rendered}</div>
        {copyText || requestId ? (
          <footer className="mt-1 flex flex-wrap items-center gap-1">
            {copyText ? <CopyButton text={copyText} label="复制回复" className="min-h-7" /> : null}
            {requestId ? <MessageCost requestId={requestId} /> : null}
          </footer>
        ) : null}
      </div>
    </article>
  );
}

export const MessageItem = memo(function MessageItem({
  message,
  presentations = new Map(),
  approvalsByCall = new Map(),
}: MessageItemProps) {
  if (message.role === "system" || message.role === "developer") return null;
  if (message.role === "user") return <UserMessageItem message={message} />;
  if (message.role === "tool") return <ToolMessageItem message={message} />;
  return (
    <AssistantMessageItem
      message={message}
      presentations={presentations}
      approvalsByCall={approvalsByCall}
    />
  );
});
