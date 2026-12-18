import type { ReactNode } from "react";

import { cn } from "@/lib/cn";

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <kbd
      className={cn(
        "border-line bg-surface-strong text-fg-subtle inline-flex h-5 min-w-5 items-center justify-center rounded-md border px-1.5 font-sans text-[10px] font-medium",
        className,
      )}
    >
      {children}
    </kbd>
  );
}
