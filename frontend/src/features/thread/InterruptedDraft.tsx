import { CircleSlash2 } from "lucide-react";

import type { InterruptedDraft as InterruptedDraftData } from "@/api/types";
import { BrandMark } from "@/components/BrandMark";
import { Markdown } from "@/components/markdown/Markdown";
import { CopyButton } from "@/components/ui/CopyButton";
import { draftReasonLabel } from "@/lib/labels";

export function InterruptedDraft({ draft }: { draft: InterruptedDraftData }) {
  if (!draft.text) return null;
  const turn = Number.isFinite(draft.turn) ? `第 ${draft.turn} 轮` : "";
  const reason = draftReasonLabel(draft.reason);
  return (
    <article
      className="message assistant interrupted group flex gap-2.5 sm:gap-3"
      aria-label="已中断的回复（未完成）"
    >
      <div className="pt-0.5">
        <BrandMark size="sm" />
      </div>
      <div className="min-w-0 flex-1">
        <header className="mb-1 flex flex-wrap items-center gap-2">
          <span className="text-fg text-[13px] font-semibold">Harness</span>
          <span className="border-warning/30 bg-warning-soft text-warning inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium">
            <CircleSlash2 aria-hidden="true" className="size-3" />
            已中断的回复（未完成）
          </span>
        </header>
        <div className="message-text">
          <Markdown content={draft.text} />
        </div>
        <div className="border-warning/25 bg-warning-soft text-warning mt-2 rounded-lg border px-3 py-2 text-xs leading-5">
          半成品已保存在会话中{turn ? ` · ${turn}` : ""} · {reason}；发送新消息会开始新回合。
        </div>
        <footer className="mt-1 flex items-center gap-1 opacity-70 transition-opacity group-hover:opacity-100 focus-within:opacity-100 md:opacity-0">
          <CopyButton text={draft.text} label="复制已输出内容" className="min-h-7" />
        </footer>
      </div>
    </article>
  );
}
