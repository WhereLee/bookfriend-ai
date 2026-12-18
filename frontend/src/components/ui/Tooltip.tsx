import type { ReactNode } from "react";
import { Tooltip as TooltipPrimitive } from "radix-ui";

import { TOOLTIP_DELAY_MS } from "@/lib/constants";

export function Tooltip({
  content,
  children,
  side = "top",
  align = "center",
  disabled = false,
}: {
  content: ReactNode;
  children: ReactNode;
  side?: "top" | "right" | "bottom" | "left";
  align?: "start" | "center" | "end";
  disabled?: boolean;
}) {
  if (disabled || !content) return <>{children}</>;
  return (
    <TooltipPrimitive.Provider delayDuration={TOOLTIP_DELAY_MS} skipDelayDuration={200}>
      <TooltipPrimitive.Root>
        <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
        <TooltipPrimitive.Portal>
          <TooltipPrimitive.Content
            side={side}
            align={align}
            sideOffset={6}
            collisionPadding={10}
            className="tooltip-content border-line-strong bg-surface-strong text-fg z-[70] max-w-72 rounded-lg border px-2.5 py-1.5 text-xs leading-5 shadow-lg"
          >
            {content}
            <TooltipPrimitive.Arrow
              className="fill-[var(--surface-strong)]"
              width={10}
              height={5}
            />
          </TooltipPrimitive.Content>
        </TooltipPrimitive.Portal>
      </TooltipPrimitive.Root>
    </TooltipPrimitive.Provider>
  );
}
