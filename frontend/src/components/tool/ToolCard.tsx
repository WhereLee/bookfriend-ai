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
import { CopyButton } from "@/components/ui/CopyButton";
import { cn } from "@/lib/cn";
import { prettyJson } from "@/lib/json";
import { toolStatusLabel, toolStatusTone } from "@/lib/labels";
import { TONE_TEXT_CLASS } from "@/lib/sessionState";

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

interface ToolCardTracking {
  status: string;
  approvalPending: boolean;
  expanded: boolean;
}

interface ToolCardSections {
  showError: boolean;
  showResult: boolean;
  showWaiting: boolean;
}

function initialTracking(
  status: string,
  approvalPending: boolean,
  defaultOpen: boolean | undefined,
): ToolCardTracking {
  return {
    status,
    approvalPending,
    expanded: defaultOpen ?? (status !== "done" || approvalPending),
  };
}

function resolveToolCardExpanded(
  tracking: ToolCardTracking,
  status: string,
  approvalPending: boolean,
): ToolCardTracking {
  if (tracking.status === status && tracking.approvalPending === approvalPending) {
    return tracking;
  }
  // Derive prop transitions without an effect: open on approval/error, collapse a
  // running card when it completes, and keep any manual toggle otherwise.
  const expanded =
    approvalPending || status === "error"
      ? true
      : status === "done" && tracking.status === "running"
        ? false
        : tracking.expanded;
  return { status, approvalPending, expanded };
}

function deriveToolCardSections(
  presentation: ToolPresentation,
  status: string,
  approvalPending: boolean,
): ToolCardSections {
  const resultView = presentation.resultView ?? null;
  const errorMessage =
    typeof presentation.error === "string"
      ? presentation.error
      : (presentation.error?.message ?? presentation.resultText ?? "");
  const hasResultBody = Boolean(resultView) || Boolean(presentation.error) || Boolean(errorMessage);
  const showError = Boolean(presentation.error || status === "error");
  return {
    showError,
    showResult:
      (!showError || Boolean(presentation.resultText)) &&
      Boolean(resultView || presentation.resultText),
    showWaiting: !hasResultBody && status === "running" && !approvalPending,
  };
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
  return <CheckCircle2 aria-hidden="true" className="text-fg-subtle size-4 shrink-0" />;
}

export function ToolCard({
  presentation,
  fallback = null,
  approvalPending = false,
  defaultOpen,
}: ToolCardProps) {
  const status = presentation.status ?? "running";
  const [tracking, setTracking] = useState<ToolCardTracking>(() =>
    initialTracking(status, approvalPending, defaultOpen),
  );
  const currentTracking = resolveToolCardExpanded(tracking, status, approvalPending);
  if (currentTracking !== tracking) setTracking(currentTracking);
  const expanded = currentTracking.expanded;
  const bodyId = useId();
  const name = presentation.name || fallback?.name || "tool";
  const argumentsValue =
    presentation.arguments !== undefined ? presentation.arguments : fallback?.arguments;
  const callView = presentation.callView ?? null;
  const resultView = presentation.resultView ?? null;
  const title = callView?.title || resultView?.title || name;
  const showToolName = title !== name;
  const sideEffects = presentation.sideEffects ?? {};
  const statusLabel = toolStatusLabel(status, approvalPending);
  const statusTone = toolStatusTone(status, approvalPending);
  // Completed tools keep the quiet status color even though their tone is "success".
  const statusClass = statusTone === "success" ? "text-fg-subtle" : TONE_TEXT_CLASS[statusTone];
  const { showError, showResult, showWaiting } = deriveToolCardSections(
    presentation,
    status,
    approvalPending,
  );

  const argsText = callViewCopyText(callView, argumentsValue);
  const resultText = resultViewCopyText(presentation, resultView);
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
          <span className="tool-name text-fg-subtle hidden max-w-40 shrink-0 truncate font-mono text-xs sm:inline">
            {name}
          </span>
        ) : null}
        <SideEffectBadges sideEffects={sideEffects} className="hidden shrink-0 sm:inline-flex" />
        <span className={cn("tool-status shrink-0 text-xs font-medium", statusClass)}>
          {statusLabel}
        </span>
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

            {showError ? (
              <section>
                <div className="tool-section-label">失败</div>
                <ToolErrorBody error={presentation.error} fallbackText={presentation.resultText} />
              </section>
            ) : null}

            {showResult ? (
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

            {showWaiting ? <div className="text-fg-subtle text-xs">等待工具结果…</div> : null}
            {approvalPending ? (
              <div className="text-warning text-xs leading-5">等待审批后执行。</div>
            ) : null}
            <TruncationNotice presentation={presentation} />

            {metaEntries ? (
              <details className="meta-block">
                <summary className="text-fg-subtle hover:text-fg cursor-pointer py-1 text-xs font-medium select-none">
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
      <span className="text-fg font-mono text-xs">{name}</span>
      {raw ? <span className="text-fg-subtle truncate font-mono text-xs">{raw}</span> : null}
    </div>
  );
}
