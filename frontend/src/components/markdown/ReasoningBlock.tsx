import { useId, useState } from "react";

import { ChevronDown } from "lucide-react";

import { cn } from "@/lib/cn";

import { Markdown } from "./Markdown";

export function ReasoningBlock({
  text,
  defaultOpen = false,
  open,
  onOpenChange,
  className,
}: {
  text: string;
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
}) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(defaultOpen);
  const bodyId = useId();
  const trimmed = text.trim();
  if (!trimmed) return null;
  const expanded = open ?? uncontrolledOpen;
  function toggle() {
    const next = !expanded;
    if (open === undefined) setUncontrolledOpen(next);
    onOpenChange?.(next);
  }
  return (
    <div className={cn("reasoning-block", className)}>
      <button
        type="button"
        className="reasoning-summary"
        aria-expanded={expanded}
        aria-controls={bodyId}
        onClick={toggle}
      >
        <span>思考过程</span>
        <ChevronDown
          aria-hidden="true"
          className={cn(
            "text-fg-subtle size-3.5 shrink-0 transition-transform",
            expanded && "rotate-180",
          )}
        />
      </button>
      {expanded ? (
        <div id={bodyId} className="reasoning-body">
          <Markdown content={trimmed} className="md-reasoning" />
        </div>
      ) : null}
    </div>
  );
}
