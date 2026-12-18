import { memo, type ReactNode } from "react";
import { CircleSlash2, Wrench } from "lucide-react";

import type { ChatMessage, PendingApproval, ToolPresentation } from "@/api/types";
import { BrandMark } from "@/components/BrandMark";
import { Markdown } from "@/components/markdown/Markdown";
import { ReasoningBlock } from "@/components/markdown/ReasoningBlock";
import { ToolCard, ToolChip } from "@/components/tool/ToolCard";
import { CopyButton } from "@/components/ui/CopyButton";
import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";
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

function ModelLabel({ message }: { message: ChatMessage }) {
  const model = message.source?.model;
  const provider = message.source?.provider;
  if (typeof model !== "string" || !model) return null;
  return (
    <span
      className="text-fg-subtle hidden font-mono text-[10.5px] sm:inline"
      title={typeof provider === "string" ? `${provider} · ${model}` : model}
    >
      {model}
    </span>
  );
}

function UserMessageItem({ message }: { message: ChatMessage }) {
  const text = messageText(message);
  if (!text) return null;
  return (
    <article className="message user group flex flex-col items-end gap-1.5" aria-label="你的消息">
      <div className="max-w-[88%] sm:max-w-[82%]">
        <div className="border-line bg-user-bubble text-fg rounded-2xl rounded-br-md border px-4 py-2.5 text-[14.5px] leading-[1.65] shadow-[0_1px_0_rgb(255_255_255/0.03)_inset]">
          <div className="break-words whitespace-pre-wrap">{text}</div>
        </div>
      </div>
      <div className="flex items-center gap-1 pr-1 opacity-70 transition-opacity group-hover:opacity-100 focus-within:opacity-100 md:opacity-0">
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
        "message tool-result rounded-xl border px-3.5 py-3",
        isError ? "border-danger/30 bg-danger-soft" : "border-line bg-surface/60",
      )}
      aria-label="工具结果"
    >
      <header className="mb-2 flex flex-wrap items-center gap-2 text-xs">
        <Wrench aria-hidden="true" className="text-fg-subtle size-3.5" />
        <span className="text-fg font-medium">工具结果</span>
        {callId ? <span className="text-fg-subtle font-mono text-[11px]">{callId}</span> : null}
        {isError ? (
          <span className="border-danger/25 bg-surface-strong text-danger rounded-full border px-2 py-0.5 text-[10px] font-medium">
            执行失败
          </span>
        ) : null}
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
  const reasoning = reasoningText(message);
  const calls = toolCallBlocks(message);
  const blocks = contentBlocks(message);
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
      className={cn("message assistant group flex gap-2.5 sm:gap-3", interrupted && "interrupted")}
      aria-label={interrupted ? "已中断的回复（未完成）" : "助手回复"}
    >
      <div className="pt-0.5">
        <BrandMark size="sm" />
      </div>
      <div className="min-w-0 flex-1">
        <header className="mb-1 flex flex-wrap items-center gap-2">
          <span className="text-fg text-[13px] font-semibold tracking-[-0.005em]">Harness</span>
          <ModelLabel message={message} />
          {interrupted ? (
            <span className="border-warning/30 bg-warning-soft text-warning inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium">
              <CircleSlash2 aria-hidden="true" className="size-3" />
              已中断的回复（未完成）
            </span>
          ) : null}
        </header>
        <div className="min-w-0 space-y-0.5">
          {rendered}
          {interrupted ? (
            <div className="border-warning/25 bg-warning-soft text-warning mt-2 rounded-lg border px-3 py-2 text-xs leading-5">
              回复在生成中被中断，以上为已输出内容；发送新消息会开始新回合。
            </div>
          ) : null}
        </div>
        {text ? (
          <footer className="mt-1 flex items-center gap-1 opacity-70 transition-opacity group-hover:opacity-100 focus-within:opacity-100 md:opacity-0">
            <CopyButton text={text} label="复制回复" className="min-h-7" />
            {text.length > 0 ? (
              <span className="text-fg-subtle text-[10.5px]">{formatNumber(text.length)} 字符</span>
            ) : null}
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
