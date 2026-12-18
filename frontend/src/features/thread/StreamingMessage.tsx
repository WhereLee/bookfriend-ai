import { BrandMark } from "@/components/BrandMark";
import { Markdown } from "@/components/markdown/Markdown";

export function StreamingMessage({ liveText }: { liveText: string }) {
  return (
    <article
      className="message assistant streaming flex gap-2.5 sm:gap-3"
      aria-label="正在生成的回复"
      data-testid="streaming-message"
    >
      <div className="pt-0.5">
        <BrandMark size="sm" />
      </div>
      <div className="min-w-0 flex-1">
        <header className="mb-1 flex items-center gap-2">
          <span className="text-fg text-[13px] font-semibold">Harness</span>
          <span className="text-fg-subtle inline-flex items-center gap-1.5 text-[11px]">
            <span className="status-dot text-accent" data-pulse="true" />
            正在生成
          </span>
        </header>
        {liveText ? (
          <div className="message-text live-text">
            <Markdown content={liveText} />
            <span className="cursor" aria-hidden="true" />
          </div>
        ) : (
          <div className="text-fg-muted flex items-center gap-2 py-1 text-[13px]">
            <span className="typing-dots" aria-hidden="true">
              <span />
              <span />
              <span />
            </span>
            <span>模型正在思考并生成回复…</span>
          </div>
        )}
      </div>
    </article>
  );
}
