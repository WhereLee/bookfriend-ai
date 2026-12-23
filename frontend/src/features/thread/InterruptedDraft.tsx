import { CircleSlash2 } from "lucide-react";

import type { InterruptedDraft as InterruptedDraftData } from "@/api/types";
import { Markdown } from "@/components/markdown/Markdown";
import { CopyButton } from "@/components/ui/CopyButton";
import { stripCitationLinks } from "@/lib/citations";
import { draftReasonLabel } from "@/lib/labels";

export function InterruptedDraft({ draft }: { draft: InterruptedDraftData }) {
  if (!draft.text) return null;
  const turn = Number.isFinite(draft.turn) ? `第 ${draft.turn} 轮` : "";
  const reason = draftReasonLabel(draft.reason);
  const copyText = stripCitationLinks(draft.text);
  return (
    <article
      className="message assistant interrupted group flex flex-col"
      aria-label="已中断的回复（未完成）"
    >
      <header className="mb-1 flex flex-wrap items-center gap-2">
        <span className="text-warning inline-flex items-center gap-1 text-xs font-medium">
          <CircleSlash2 aria-hidden="true" className="size-3" />
          已中断的回复（未完成）
        </span>
      </header>
      <div className="message-text">
        <Markdown content={draft.text} />
      </div>
      <div className="text-fg-subtle mt-1.5 text-xs leading-5">
        已保留中断前的内容{turn ? ` · ${turn}` : ""} · {reason}；发送新消息会开始新回合。
      </div>
      <footer className="mt-1 flex items-center gap-1">
        <CopyButton text={copyText} label="复制已输出内容" className="min-h-7" />
      </footer>
    </article>
  );
}
