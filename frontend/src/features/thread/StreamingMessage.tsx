import { LoaderCircle } from "lucide-react";

import { Markdown } from "@/components/markdown/Markdown";
import { ReasoningBlock } from "@/components/markdown/ReasoningBlock";

import type { LiveToolActivity } from "./threadReducer";

function preparingTitle(name: string, toolLabels?: Readonly<Record<string, string>>): string {
  if (!name) return "正在准备调用";
  return toolLabels?.[name] ?? "正在准备调用";
}

export function StreamingMessage({
  liveText,
  liveReasoning = "",
  liveTools = [],
  toolLabels,
}: {
  liveText: string;
  liveReasoning?: string;
  liveTools?: LiveToolActivity[];
  toolLabels?: Readonly<Record<string, string>>;
}) {
  const reasoning = liveReasoning.trim();
  const reasoningPhase = liveText ? "answer" : "thinking";
  const preparing = liveTools.length > 0;
  return (
    <article
      className="message assistant streaming flex flex-col"
      aria-label="正在生成的回复"
      data-testid="streaming-message"
    >
      <header className="text-fg-muted mb-1 flex items-center gap-2 text-xs">
        <span className="typing-dots" aria-hidden="true">
          <span />
          <span />
          <span />
        </span>
        <span>{preparing ? "正在准备调用" : "正在生成"}</span>
      </header>
      {reasoning ? (
        <ReasoningBlock
          key={reasoningPhase}
          text={reasoning}
          defaultOpen={reasoningPhase === "thinking"}
        />
      ) : null}
      {liveText ? (
        <div className="message-text live-text">
          <Markdown content={liveText} />
          <span className="cursor" aria-hidden="true" />
        </div>
      ) : null}
      {preparing ? (
        <ul
          className="border-line bg-surface/55 mt-2 space-y-1.5 rounded-[10px] border px-3 py-1.5"
          aria-label="正在准备的工具调用"
          data-testid="preparing-tools"
        >
          {liveTools.map((tool) => (
            <li
              key={tool.index}
              className="flex min-w-0 items-center gap-2 text-xs"
              data-testid="preparing-tool"
            >
              <LoaderCircle
                aria-hidden="true"
                className="text-info size-3.5 shrink-0 animate-spin motion-reduce:animate-none"
              />
              <span className="text-fg min-w-0 flex-1 truncate">
                <span className="font-medium">{preparingTitle(tool.name, toolLabels)}</span>
                {tool.detail ? <span className="text-fg-muted"> · {tool.detail}</span> : null}
              </span>
              {tool.name ? (
                <span className="text-fg-subtle hidden shrink-0 font-mono text-xs sm:inline">
                  {tool.name}
                </span>
              ) : null}
              <span className="text-fg-subtle shrink-0 text-xs">
                {tool.argsComplete ? "参数已生成" : "参数生成中"}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </article>
  );
}
