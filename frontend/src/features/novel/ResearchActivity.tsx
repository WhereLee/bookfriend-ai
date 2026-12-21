import { useId, useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  CircleSlash2,
  LoaderCircle,
  Users,
} from "lucide-react";

import type { SubagentSummary } from "@/api/types";
import { cn } from "@/lib/cn";
import { subagentStatusLabel, subagentStatusTone } from "@/lib/labels";
import { TONE_TEXT_CLASS } from "@/lib/sessionState";

export interface ResearchActivityProps {
  subagents: SubagentSummary[];
  onOpenSubagent: (childId: string) => void;
}

function isFailedStatus(status: string | undefined): boolean {
  return status === "error" || status === "aborted" || status === "missing";
}

function activityStatusLabel(status: string | undefined): string {
  if (status === "running") return "查证中";
  if (status === "completed") return "已返回";
  if (status === "error") return "未完成";
  if (status === "aborted") return "已停止";
  return subagentStatusLabel(status);
}

function StatusGlyph({ status }: { status: string | undefined }) {
  if (status === "running") {
    return (
      <LoaderCircle
        aria-hidden="true"
        className="text-info size-3.5 shrink-0 animate-spin motion-reduce:animate-none"
      />
    );
  }
  if (status === "completed") {
    return <Check aria-hidden="true" className="text-success size-3.5 shrink-0" />;
  }
  if (status === "aborted" || status === "missing") {
    return <CircleSlash2 aria-hidden="true" className="text-warning size-3.5 shrink-0" />;
  }
  if (status === "error") {
    return <AlertTriangle aria-hidden="true" className="text-danger size-3.5 shrink-0" />;
  }
  return <span aria-hidden="true" className="bg-fg-subtle size-1.5 shrink-0 rounded-full" />;
}

export function ResearchActivity({ subagents, onOpenSubagent }: ResearchActivityProps) {
  const [manualExpanded, setManualExpanded] = useState<boolean | null>(null);
  const listId = useId();
  if (subagents.length === 0) return null;

  const running = subagents.filter((child) => child.status === "running");
  const completed = subagents.filter((child) => child.status === "completed");
  const failed = subagents.filter((child) => isFailedStatus(child.status));
  const active = running.length > 0;
  const expanded = manualExpanded ?? active;
  const ordered = [...running, ...subagents.filter((child) => child.status !== "running")];

  let summary: string;
  if (active) {
    const returned = completed.length + failed.length;
    summary = `研究进展 · ${running.length} 路查证中${
      returned > 0 ? `，${returned} 路已返回` : ""
    }`;
  } else {
    const parts: string[] = [];
    if (completed.length > 0) parts.push(`${completed.length} 路已完成`);
    if (failed.length > 0) parts.push(`${failed.length} 路未完成`);
    summary = `研究记录 · ${parts.join("，") || "暂无结果"}`;
  }

  return (
    <section
      className="mx-auto w-full max-w-[760px] px-3 pb-1.5 sm:px-6"
      aria-label="研究进展"
      data-testid="research-activity"
    >
      <div className="border-line bg-surface/55 rounded-[10px] border">
        <div className="flex min-h-9 items-center gap-2 px-3 py-1.5">
          <Users aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
          <div
            role="status"
            aria-live="polite"
            className="text-fg-muted min-w-0 flex-1 truncate text-xs"
          >
            {summary}
          </div>
          <button
            type="button"
            onClick={() => setManualExpanded(!expanded)}
            aria-expanded={expanded}
            aria-controls={listId}
            aria-label={expanded ? "收起研究进展" : "展开研究进展"}
            className="text-fg-subtle hover:text-fg focus-visible:ring-accent inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none"
          >
            {expanded ? "收起" : "展开"}
            <ChevronDown
              aria-hidden="true"
              className={cn("size-3.5 transition-transform duration-150", expanded && "rotate-180")}
            />
          </button>
        </div>

        {expanded ? (
          <ul
            id={listId}
            className="border-line max-h-56 space-y-0.5 overflow-y-auto border-t px-1.5 py-1.5"
          >
            {ordered.map((child) => {
              const status = child.status || "unknown";
              const label = child.label || child.name || "子代理";
              const name = child.name && child.name !== label ? child.name : null;
              const open = Boolean(child.childId);
              const statusClass = TONE_TEXT_CLASS[subagentStatusTone(status)];
              return (
                <li key={child.childId || `${label}-${child.createdAt ?? 0}`}>
                  <button
                    type="button"
                    onClick={() => {
                      if (child.childId) onOpenSubagent(child.childId);
                    }}
                    disabled={!open}
                    title={child.resultText ? `${label}（点击查看只读记录）` : label}
                    aria-label={`查看子代理记录：${label}`}
                    className="group hover:bg-surface-strong/70 focus-visible:ring-accent flex w-full items-center gap-2.5 rounded-md px-2 py-1.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:cursor-default"
                  >
                    <StatusGlyph status={status} />
                    <span className="min-w-0 flex-1">
                      <span className="text-fg block truncate text-xs font-medium">{label}</span>
                      {name ? (
                        <span className="text-fg-subtle block truncate font-mono text-xs">
                          {name}
                        </span>
                      ) : null}
                    </span>
                    <span className={cn("shrink-0 text-xs", statusClass)}>
                      {activityStatusLabel(status)}
                    </span>
                    <ChevronRight
                      aria-hidden="true"
                      className="text-fg-subtle group-hover:text-fg-muted size-3.5 shrink-0"
                    />
                  </button>
                </li>
              );
            })}
          </ul>
        ) : null}
      </div>
    </section>
  );
}
