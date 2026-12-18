import { Brain, ChevronDown } from "lucide-react";

import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";

import { Markdown } from "./Markdown";

export function ReasoningBlock({
  text,
  defaultOpen = false,
  className,
}: {
  text: string;
  defaultOpen?: boolean;
  className?: string;
}) {
  const trimmed = text.trim();
  if (!trimmed) return null;
  return (
    <details
      className={cn("reasoning-block group", className)}
      open={defaultOpen ? true : undefined}
    >
      <summary className="reasoning-summary">
        <Brain aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
        <span>思考过程</span>
        <span className="text-fg-subtle text-[11px] font-normal">
          {formatNumber(trimmed.length)} 字符
        </span>
        <ChevronDown
          aria-hidden="true"
          className="text-fg-subtle ml-auto size-3.5 shrink-0 transition-transform group-open:rotate-180"
        />
      </summary>
      <div className="reasoning-body">
        <Markdown content={trimmed} className="md-reasoning" />
      </div>
    </details>
  );
}
