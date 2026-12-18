import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";

import { copyText } from "@/lib/clipboard";
import { cn } from "@/lib/cn";
import { Tooltip } from "./Tooltip";

export function CopyButton({
  text,
  label = "复制",
  copiedLabel = "已复制",
  className,
  iconOnly = false,
}: {
  text: string;
  label?: string;
  copiedLabel?: string;
  className?: string;
  iconOnly?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  async function handleCopy() {
    const ok = await copyText(text);
    if (!ok) return;
    setCopied(true);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 1600);
  }

  const button = (
    <button
      type="button"
      onClick={handleCopy}
      aria-label={copied ? copiedLabel : label}
      className={cn(
        "text-fg-subtle hover:bg-surface-hover hover:text-fg focus-visible:ring-accent inline-flex min-h-8 items-center justify-center gap-1.5 rounded-lg px-2 text-[11px] font-medium transition-colors focus-visible:ring-2 focus-visible:outline-none",
        iconOnly && "size-8 min-h-8 px-0",
        className,
      )}
    >
      {copied ? (
        <Check aria-hidden="true" className="text-success size-3.5" />
      ) : (
        <Copy aria-hidden="true" className="size-3.5" />
      )}
      {iconOnly ? null : <span>{copied ? copiedLabel : label}</span>}
    </button>
  );

  if (iconOnly) {
    return <Tooltip content={copied ? copiedLabel : label}>{button}</Tooltip>;
  }
  return button;
}
