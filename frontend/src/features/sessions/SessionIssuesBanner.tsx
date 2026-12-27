import { AlertTriangle } from "lucide-react";

import type { SessionListIssue } from "@/api/types";
import { cn } from "@/lib/cn";

export function SessionIssuesBanner({
  issues,
  className,
}: {
  issues: readonly SessionListIssue[];
  className?: string;
}) {
  if (issues.length === 0) return null;
  return (
    <section
      role="status"
      aria-label={`部分会话无法显示（${issues.length} 个）`}
      className={cn("border-warning/25 bg-warning-soft rounded-lg border px-3 py-2.5", className)}
    >
      <div className="flex items-start gap-2">
        <AlertTriangle aria-hidden="true" className="text-warning mt-0.5 size-4 shrink-0" />
        <div className="min-w-0 flex-1">
          <h2 className="text-fg text-[13px] font-semibold">
            部分会话无法显示（{issues.length} 个）
          </h2>
          <p className="text-fg-muted mt-1 text-xs leading-5">
            损坏或版本不兼容的会话已跳过，不影响其他会话继续阅读与讨论。
          </p>
          <ul className="text-fg-muted mt-1.5 list-disc space-y-0.5 pl-4 text-xs leading-5">
            {issues.map((issue, index) => (
              <li key={`${issue.id}-${index}`} className="break-words">
                {issue.message}
                {issue.code ? <span className="text-fg-subtle">（{issue.code}）</span> : null}
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
