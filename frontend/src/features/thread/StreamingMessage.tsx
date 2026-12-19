import { Markdown } from "@/components/markdown/Markdown";
import { ReasoningBlock } from "@/components/markdown/ReasoningBlock";

export function StreamingMessage({
  liveText,
  liveReasoning = "",
}: {
  liveText: string;
  liveReasoning?: string;
}) {
  const reasoning = liveReasoning.trim();
  const reasoningPhase = liveText ? "answer" : "thinking";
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
        <span>正在生成</span>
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
    </article>
  );
}
