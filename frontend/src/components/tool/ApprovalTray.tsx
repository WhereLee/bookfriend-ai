import { AlertTriangle, Check, X } from "lucide-react";

import type { PendingApproval, ToolPresentation } from "@/api/types";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { buildMemoryApprovalPreview } from "@/features/memoryAdmin/approvalPreview";
import { cn } from "@/lib/cn";
import { prettyJson } from "@/lib/json";
import { approvalSummary } from "@/lib/labels";

import { SideEffectBadges } from "./SideEffectBadges";

export interface ApprovalTrayProps {
  approvals: PendingApproval[];
  presentations: ToolPresentation[];
  busyIds: ReadonlySet<string>;
  onResolve: (approvalId: string, decision: "allow" | "reject") => void;
}

export function ApprovalTray({ approvals, presentations, busyIds, onResolve }: ApprovalTrayProps) {
  if (!approvals.length) return null;
  const presentationByCall = new Map(presentations.map((item) => [item.callId, item]));

  return (
    <section
      className="approval-dock mx-auto w-full max-w-[760px] px-3 pb-2 sm:px-6"
      aria-label="需要审批"
    >
      <div className="border-line bg-surface overflow-hidden rounded-[10px] border shadow-[var(--shadow-float)]">
        <div className="border-line flex items-center gap-2 border-b px-3 py-2 sm:px-3.5">
          <AlertTriangle aria-hidden="true" className="text-warning size-3.5 shrink-0" />
          <h2 className="text-fg text-[12.5px] font-medium">需要审批</h2>
          <span className="text-fg-subtle text-xs">{approvals.length}</span>
          <span className="sr-only" role="status">
            有 {approvals.length} 项工具调用等待审批
          </span>
        </div>
        <div className="divide-line max-h-[42dvh] divide-y overflow-y-auto sm:max-h-[46dvh]">
          {approvals.map((approval) => {
            const presentation = presentationByCall.get(approval.callId);
            const memoryPreview = buildMemoryApprovalPreview(approval.toolName, approval.arguments);
            const title =
              memoryPreview?.title ||
              presentation?.callView?.title ||
              presentation?.resultView?.title ||
              approval.toolName ||
              "工具调用";
            const showToolName = title !== approval.toolName;
            const busy = busyIds.has(approval.id);
            const summary = memoryPreview ? "" : approvalSummary(approval);
            const args = prettyJson(approval.arguments);
            return (
              <article key={approval.id} className="approval-card px-3 py-2.5 sm:px-3.5">
                <header className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <strong className="approval-tool text-fg min-w-0 truncate text-[12.5px] font-medium">
                    {title}
                  </strong>
                  {showToolName ? (
                    <span className="tool-name text-fg-subtle font-mono text-xs">
                      {approval.toolName}
                    </span>
                  ) : null}
                  <SideEffectBadges sideEffects={approval.sideEffects} className="ml-auto" />
                </header>
                {summary ? (
                  <p className="text-fg-muted mt-1 line-clamp-2 text-xs leading-5">{summary}</p>
                ) : null}
                {approval.reason ? (
                  <p className="text-fg-muted mt-1 text-xs leading-5">{approval.reason}</p>
                ) : null}
                {memoryPreview ? (
                  <div
                    data-testid="memory-approval-preview"
                    className="border-line bg-surface/60 mt-2 rounded-md border px-2.5 py-2"
                  >
                    <dl className="space-y-1 text-xs leading-5">
                      {memoryPreview.rows.map((item, index) => (
                        <div
                          key={`${item.label}-${index}`}
                          className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-1.5"
                        >
                          <dt className="text-fg-subtle font-medium">{item.label}：</dt>
                          <dd
                            className={cn(
                              "text-fg min-w-0 break-words",
                              item.multiline && "whitespace-pre-wrap",
                            )}
                          >
                            {item.value}
                          </dd>
                        </div>
                      ))}
                    </dl>
                    {memoryPreview.note ? (
                      <p className="text-fg-muted border-line mt-2 border-t pt-1.5 text-xs leading-5">
                        {memoryPreview.note}
                      </p>
                    ) : null}
                  </div>
                ) : null}
                {args ? (
                  <details className="group mt-1.5" open={memoryPreview ? undefined : true}>
                    <summary className="text-fg-subtle hover:text-fg inline-flex cursor-pointer items-center text-xs select-none">
                      调用参数
                    </summary>
                    <pre className="tool-pre approval-args mt-1.5 max-h-36 overflow-y-auto">
                      {args}
                    </pre>
                  </details>
                ) : null}
                <div className="approval-actions mt-2.5 flex items-center justify-end gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy}
                    onClick={() => onResolve(approval.id, "reject")}
                    className="reject"
                  >
                    {busy ? <Spinner /> : <X aria-hidden="true" className="size-3.5" />}
                    拒绝
                  </Button>
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={busy}
                    onClick={() => onResolve(approval.id, "allow")}
                    className="approve"
                  >
                    {busy ? <Spinner /> : <Check aria-hidden="true" className="size-3.5" />}
                    允许一次
                  </Button>
                </div>
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}
