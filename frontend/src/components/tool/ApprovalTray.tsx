import { AlertTriangle, Check, ShieldAlert, X } from "lucide-react";

import type { PendingApproval, ToolPresentation } from "@/api/types";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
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
      className="approval-dock mx-auto w-full max-w-[820px] px-3 pb-2 sm:px-6"
      aria-label="需要你的审批"
    >
      <div className="border-warning/35 bg-surface overflow-hidden rounded-2xl border shadow-[var(--shadow-float)]">
        <div className="border-warning/20 bg-warning-soft flex flex-wrap items-center gap-2 border-b px-3.5 py-2.5 sm:px-4">
          <AlertTriangle aria-hidden="true" className="text-warning size-4 shrink-0" />
          <h2 className="text-fg text-[13px] font-semibold">需要你的审批</h2>
          <Badge tone="warning">{approvals.length}</Badge>
          <p className="text-fg-muted ml-auto hidden text-[11px] sm:block">
            非只读工具默认等待确认；允许一次或拒绝。
          </p>
          <span className="sr-only" role="status">
            有 {approvals.length} 项工具调用等待审批
          </span>
        </div>
        <div className="max-h-[40dvh] space-y-2 overflow-y-auto p-2.5 sm:max-h-[46dvh] sm:p-3">
          {approvals.map((approval) => {
            const presentation = presentationByCall.get(approval.callId);
            const title =
              presentation?.callView?.title ||
              presentation?.resultView?.title ||
              approval.toolName ||
              "工具调用";
            const showToolName = title !== approval.toolName;
            const busy = busyIds.has(approval.id);
            const summary = approvalSummary(approval);
            const args = prettyJson(approval.arguments);
            return (
              <article
                key={approval.id}
                className="approval-card border-line bg-canvas/55 rounded-xl border p-3 sm:p-3.5"
              >
                <header className="flex flex-wrap items-center gap-2">
                  <ShieldAlert aria-hidden="true" className="text-warning size-4 shrink-0" />
                  <strong className="approval-tool text-fg min-w-0 truncate text-[13px] font-semibold">
                    {title}
                  </strong>
                  {showToolName ? (
                    <span className="tool-name text-fg-subtle font-mono text-[11px]">
                      {approval.toolName}
                    </span>
                  ) : null}
                  <SideEffectBadges sideEffects={approval.sideEffects} />
                </header>
                {summary ? (
                  <p className="text-fg-muted mt-1.5 line-clamp-2 text-xs leading-5">{summary}</p>
                ) : null}
                {approval.reason ? (
                  <p className="text-fg-muted mt-1.5 text-xs leading-5">{approval.reason}</p>
                ) : null}
                {args ? (
                  <details className="group mt-2" open>
                    <summary className="text-fg-subtle hover:text-fg inline-flex cursor-pointer items-center gap-1.5 text-[11px] font-medium select-none">
                      调用参数
                    </summary>
                    <pre className="tool-pre approval-args mt-1.5 max-h-40 overflow-y-auto">
                      {args}
                    </pre>
                  </details>
                ) : null}
                <div className="approval-actions mt-3 flex items-center justify-end gap-2">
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
