import { useId, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  CircleAlert,
  LoaderCircle,
  Wrench,
  XCircle,
} from "lucide-react";

import type { ToolPresentation } from "@/api/types";
import { Badge } from "@/components/ui/Badge";
import { CopyButton } from "@/components/ui/CopyButton";
import { cn } from "@/lib/cn";
import { prettyJson } from "@/lib/json";
import { toolStatusLabel, toolStatusTone } from "@/lib/labels";

import { SideEffectBadges } from "./SideEffectBadges";
import {
  CallViewBody,
  ResultViewBody,
  ToolErrorBody,
  TruncationNotice,
  callViewCopyText,
  resultViewCopyText,
} from "./ToolViews";

export interface ToolCardProps {
  presentation: ToolPresentation;
  fallback?: { name?: string; arguments?: unknown } | null;
  approvalPending?: boolean;
  defaultOpen?: boolean;
}

function StatusGlyph({ status, approvalPending }: { status: string; approvalPending: boolean }) {
  if (approvalPending) {
    return <CircleAlert aria-hidden="true" className="text-warning size-4 shrink-0" />;
  }
  if (status === "running") {
    return (
      <LoaderCircle
        aria-hidden="true"
        className="text-info size-4 shrink-0 animate-spin motion-reduce:animate-none"
      />
    );
  }
  if (status === "error") {
    return <XCircle aria-hidden="true" className="text-danger size-4 shrink-0" />;
  }
  return <CheckCircle2 aria-hidden="true" className="text-success size-4 shrink-0" />;
}

export function ToolCard({
  presentation,
  fallback = null,
  approvalPending = false,
  defaultOpen,
}: ToolCardProps) {
  const status = presentation.status ?? "running";
  const initialOpen = defaultOpen ?? (status !== "done" || approvalPending);
  const [tracking, setTracking] = useState({
    status,
    approvalPending,
    expanded: initialOpen,
  });
  let expanded = tracking.expanded;
  if (tracking.status !== status || tracking.approvalPending !== approvalPending) {
    // Derive transitions without an effect: open on approval/error, collapse a
    // running card when it completes, and keep any manual toggle otherwise.
    const nextExpanded =
      approvalPending || status === "error"
        ? true
        : status === "done" && tracking.status === "running"
          ? false
          : expanded;
    setTracking({ status, approvalPending, expanded: nextExpanded });
    expanded = nextExpanded;
  }
  const bodyId = useId();
  const name = presentation.name || fallback?.name || "tool";
  const argumentsValue =
    presentation.arguments !== undefined ? presentation.arguments : fallback?.arguments;
  const callView = presentation.callView ?? null;
  const resultView = presentation.resultView ?? null;
  const title = callView?.title || resultView?.title || name;
  const showToolName = title !== name;
  const sideEffects = presentation.sideEffects ?? {};
  const tone = toolStatusTone(status, approvalPending);
  const statusLabel = toolStatusLabel(status, approvalPending);

  const argsText = callViewCopyText(callView, argumentsValue);
  const resultText = resultViewCopyText(presentation, resultView);
  const errorMessage =
    typeof presentation.error === "string"
      ? presentation.error
      : (presentation.error?.message ?? presentation.resultText ?? "");
  const hasResultBody = Boolean(resultView) || Boolean(presentation.error) || Boolean(errorMessage);
  const errorAlreadyShown = Boolean(presentation.error || status === "error");
  const showResultSection = !errorAlreadyShown || Boolean(presentation.resultText);
  const metaEntries =
    presentation.meta && Object.keys(presentation.meta).length > 0
      ? prettyJson(presentation.meta)
      : "";

  return (
    <article
      className={cn(
        "tool-card",
        approvalPending && "tool-awaiting",
        status === "running" && !approvalPending && "tool-running",
        status === "error" && "tool-error",
      )}
      data-status={status}
      data-awaiting={approvalPending ? "true" : undefined}
    >
      <button
        type="button"
        className="tool-card-head"
        aria-expanded={expanded}
        aria-controls={bodyId}
        onClick={() => setTracking((current) => ({ ...current, expanded: !current.expanded }))}
      >
        <StatusGlyph status={status} approvalPending={approvalPending} />
        <span className="tool-title text-fg min-w-0 flex-1 truncate text-[13px] font-medium">
          {title}
        </span>
        {showToolName ? (
          <span className="tool-name text-fg-subtle hidden max-w-40 shrink-0 truncate font-mono text-[11px] sm:inline">
            {name}
          </span>
        ) : null}
        <span className="hidden shrink-0 items-center gap-1 sm:inline-flex">
          <SideEffectBadges sideEffects={sideEffects} />
        </span>
        <Badge tone={tone} className="shrink-0">
          {statusLabel}
        </Badge>
        <ChevronDown
          aria-hidden="true"
          className={cn(
            "text-fg-subtle size-3.5 shrink-0 transition-transform duration-150",
            expanded && "rotate-180",
          )}
        />
      </button>
      {expanded ? (
        <div id={bodyId} className="border-line border-t px-3 py-3">
          <div className="flex flex-col gap-3">
            {callView || argumentsValue !== undefined || fallback?.name ? (
              <section>
                <div className="flex items-center justify-between gap-2">
                  <span className="tool-section-label">调用</span>
                  {argsText ? (
                    <CopyButton text={argsText} label="复制调用参数" iconOnly className="-my-1" />
                  ) : null}
                </div>
                <CallViewBody callView={callView} args={argumentsValue} />
              </section>
            ) : null}

            {presentation.error || status === "error" ? (
              <section>
                <div className="tool-section-label">失败</div>
                <ToolErrorBody error={presentation.error} fallbackText={presentation.resultText} />
              </section>
            ) : null}

            {showResultSection && (resultView || presentation.resultText) ? (
              <section>
                <div className="flex items-center justify-between gap-2">
                  <span className="tool-section-label">结果</span>
                  {resultText ? (
                    <CopyButton text={resultText} label="复制工具结果" iconOnly className="-my-1" />
                  ) : null}
                </div>
                {resultView?.title ? (
                  <div className="result-title text-fg mb-2 text-[13px] font-medium">
                    {resultView.title}
                  </div>
                ) : null}
                {resultView ? (
                  <ResultViewBody view={resultView} />
                ) : (
                  <pre className="tool-pre">{presentation.resultText}</pre>
                )}
              </section>
            ) : null}

            {!hasResultBody && status === "running" && !approvalPending ? (
              <div className="text-fg-subtle text-xs">等待工具结果…</div>
            ) : null}
            {approvalPending ? (
              <div className="border-warning/25 bg-warning-soft text-warning rounded-lg border px-2.5 py-2 text-xs leading-5">
                该调用正在等待你的审批；请在下方审批区选择“允许一次”或“拒绝”。
              </div>
            ) : null}
            <TruncationNotice presentation={presentation} />

            {metaEntries ? (
              <details className="meta-block">
                <summary className="text-fg-subtle hover:text-fg cursor-pointer py-1 text-[11px] font-medium select-none">
                  元数据
                </summary>
                <pre className="tool-pre mt-1.5">{metaEntries}</pre>
              </details>
            ) : null}
          </div>
        </div>
      ) : null}
    </article>
  );
}

export function ToolChip({ name, args }: { name: string; args?: unknown }) {
  const raw = typeof args === "string" ? args : prettyJson(args);
  return (
    <div className="border-line bg-surface-strong text-fg-muted inline-flex max-w-full items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs">
      <Wrench aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
      <span className="text-fg font-mono text-[11px]">{name}</span>
      {raw ? <span className="text-fg-subtle truncate font-mono text-[11px]">{raw}</span> : null}
    </div>
  );
}
