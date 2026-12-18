import { LoaderCircle } from "lucide-react";

import { cn } from "@/lib/cn";

export function Spinner({ className, label }: { className?: string; label?: string }) {
  return (
    <span className="inline-flex items-center gap-1.5" role={label ? "status" : undefined}>
      <LoaderCircle
        aria-hidden="true"
        className={cn("size-3.5 animate-spin text-current motion-reduce:animate-none", className)}
      />
      {label ? <span className="text-xs">{label}</span> : null}
    </span>
  );
}
