import { useId, useState } from "react";
import {
  Check,
  ChevronDown,
  CircleAlert,
  CircleSlash2,
  LoaderCircle,
  Wrench,
  XCircle,
} from "lucide-react";

import type { ToolCallView, ToolPresentation } from "@/api/types";
import { CopyButton } from "@/components/ui/CopyButton";
import { cn } from "@/lib/cn";
import { prettyJson } from "@/lib/json";
import { toolStatusLabel, toolStatusTone } from "@/lib/labels";
import { TONE_TEXT_CLASS } from "@/lib/sessionState";
import { isApprovalRejected } from "@/lib/toolPresentation";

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
  userToggled: boolean;
}

interface ToolCardSections {
  showError: boolean;
  showResult: boolean;
  showWaiting: boolean;
}

function toolErrorInfo(presentation: ToolPresentation): { code: string; message: string } {
  const error = presentation.error;
  const record = typeof error === "object" && error !== null ? error : null;
  const code = typeof record?.code === "string" ? record.code : "";
  const rawMessage = typeof error === "string" ? error : record?.message;
  const message = typeof rawMessage === "string" ? rawMessage : "";
  return { code, message };
}

function isAbortedTool(presentation: ToolPresentation): boolean {
  const { code, message } = toolErrorInfo(presentation);
  return (
    code === "TOOL_ABORTED" ||
    code === "TOOL_ABORTED_BEFORE_DISPATCH" ||
    code === "ABORTED" ||
    /was aborted|was cancelled|cancelled/i.test(message) ||
    /was aborted|was cancelled/i.test(presentation.resultText ?? "")
  );
}

function isAutoOpen(status: string, approvalPending: boolean, quiet: boolean): boolean {
  return approvalPending || (status === "error" && !quiet);
}

function initialTracking(
  status: string,
  approvalPending: boolean,
  quiet: boolean,
  defaultOpen: boolean | undefined,
): ToolCardTracking {
  return {
    status,
    approvalPending,
    expanded: defaultOpen ?? isAutoOpen(status, approvalPending, quiet),
    userToggled: defaultOpen ?? false,
  };
}

function resolveToolCardTracking(
  tracking: ToolCardTracking,
  status: string,
  approvalPending: boolean,
  quiet: boolean,
): ToolCardTracking {
  if (tracking.status === status && tracking.approvalPending === approvalPending) {
    return tracking;
  }
  if (tracking.userToggled) {
    return { status, approvalPending, expanded: tracking.expanded, userToggled: true };
  }
  // Auto-open only for actions that need attention (approval/real error), keep the
  // row open while an approved call is running, then fold it smoothly once done.
  const expanded =
    approvalPending || (status === "error" && !quiet)
      ? true
      : status === "running" && tracking.approvalPending
        ? tracking.expanded
        : false;
  return { status, approvalPending, expanded, userToggled: false };
}

function firstArgumentSummary(args: unknown): string {
  if (args === undefined || args === null) return "";
  if (typeof args === "string") {
    const trimmed = args.trim();
    if (!trimmed) return "";
    if (trimmed.startsWith("{")) {
      try {
        return firstArgumentSummary(JSON.parse(trimmed));
      } catch {
        return trimmed;
      }
    }
    return trimmed;
  }
  if (typeof args !== "object" || Array.isArray(args)) return "";
  const record = args as Record<string, unknown>;
  for (const key of [
    "query",
    "description",
    "path",
    "file",
    "title",
    "label",
    "url",
    "command",
    "text",
  ]) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function toolCallSummary(callView: ToolCallView | null, args: unknown): string {
  const description = callView?.description?.trim();
  if (description) return description;
  return firstArgumentSummary(args);
}

function deriveToolCardSections(
  presentation: ToolPresentation,
  status: string,
  approvalPending: boolean,
  quiet: boolean,
): ToolCardSections {
  if (quiet) return { showError: false, showResult: false, showWaiting: false };
  const resultView = presentation.resultView ?? null;
  const errorMessage = toolErrorInfo(presentation).message;
  const resultText = presentation.resultText ?? "";
  const hasError = Boolean(presentation.error || status === "error");
  const distinctResultText = Boolean(resultText) && resultText !== errorMessage;
  const hasResultBody = Boolean(resultView) || Boolean(presentation.error) || Boolean(errorMessage);
  return {
    showError: hasError,
    showResult: (!hasError || distinctResultText) && Boolean(resultView || distinctResultText),
    showWaiting: !hasResultBody && status === "running" && !approvalPending,
  };
}

function StatusGlyph({
  status,
  approvalPending,
  quiet,
}: {
  status: string;
  approvalPending: boolean;
  quiet: boolean;
}) {
  if (quiet) {
    return <CircleSlash2 aria-hidden="true" className="text-fg-subtle size-4 shrink-0" />;
  }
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
  return <Check aria-hidden="true" className="text-fg-subtle size-4 shrink-0" />;
}

export function ToolCard({
  presentation,
  fallback = null,
  approvalPending = false,
  defaultOpen,
}: ToolCardProps) {
  const rawStatus = presentation.status ?? "running";
  const aborted = isAbortedTool(presentation);
  const rejected = !aborted && isApprovalRejected(presentation);
  const quiet = aborted || rejected;
  const awaitingApproval = approvalPending && !quiet;
  const status = aborted ? "aborted" : rejected ? "rejected" : rawStatus;
  const [tracking, setTracking] = useState<ToolCardTracking>(() =>
    initialTracking(rawStatus, awaitingApproval, quiet, defaultOpen),
  );
  const currentTracking = resolveToolCardTracking(tracking, rawStatus, awaitingApproval, quiet);
  if (currentTracking !== tracking) setTracking(currentTracking);
  const expanded = currentTracking.expanded;
  // Lazily mount the body on first open, then keep it mounted so the collapse
  // can transition smoothly instead of flashing out of the layout.
  const [bodyMounted, setBodyMounted] = useState(expanded);
  if (expanded && !bodyMounted) setBodyMounted(true);
  const bodyId = useId();
  const name = presentation.name || fallback?.name || "tool";
  const argumentsValue =
    presentation.arguments !== undefined ? presentation.arguments : fallback?.arguments;
  const callView = presentation.callView ?? null;
  const resultView = presentation.resultView ?? null;
  const title = callView?.title || resultView?.title || name;
  const summary = toolCallSummary(callView, argumentsValue) || (title !== name ? name : "");
  const sideEffects = presentation.sideEffects ?? {};
  const statusLabel = aborted
    ? "已停止"
    : rejected
      ? "已拒绝"
      : toolStatusLabel(rawStatus, awaitingApproval);
  const statusTone = toolStatusTone(rawStatus, awaitingApproval);
  const statusClass = quiet
    ? "text-fg-subtle"
    : statusTone === "success"
      ? "text-fg-subtle"
      : TONE_TEXT_CLASS[statusTone];
  const showStatusLabel =
    quiet || awaitingApproval || rawStatus === "running" || rawStatus === "error";
  const { showError, showResult, showWaiting } = deriveToolCardSections(
    presentation,
    rawStatus,
    awaitingApproval,
    quiet,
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
        awaitingApproval && "tool-awaiting",
        rawStatus === "running" && !awaitingApproval && !quiet && "tool-running",
        rawStatus === "error" && !quiet && "tool-error",
        aborted && "tool-aborted",
        rejected && "tool-rejected",
      )}
      data-status={status}
      data-expanded={expanded ? "true" : "false"}
      data-awaiting={awaitingApproval ? "true" : undefined}
    >
      <button
        type="button"
        className="tool-card-head"
        aria-expanded={expanded}
        aria-controls={bodyId}
        title={summary || title}
        onClick={() =>
          setTracking((current) => ({
            ...current,
            expanded: !current.expanded,
            userToggled: true,
          }))
        }
      >
        <StatusGlyph status={rawStatus} approvalPending={awaitingApproval} quiet={quiet} />
        <span className="tool-title max-w-[55%] min-w-0 shrink-0 truncate text-[13px]">
          {title}
        </span>
        {summary ? <span className="tool-sep" aria-hidden="true" /> : null}
        <span className="tool-summary min-w-0 flex-1 truncate text-xs">{summary}</span>
        <SideEffectBadges
          sideEffects={sideEffects}
          hidePassive
          className="hidden shrink-0 sm:inline-flex"
        />
        <span
          className={cn(
            "tool-status shrink-0 text-xs",
            showStatusLabel ? cn("font-medium", statusClass) : "sr-only",
          )}
        >
          {statusLabel}
        </span>
        <ChevronDown
          aria-hidden="true"
          className={cn(
            "tool-chevron text-fg-subtle size-3.5 shrink-0 transition-transform duration-200",
            expanded && "rotate-180",
          )}
        />
      </button>
      <div id={bodyId} className="tool-card-body" data-open={expanded ? "true" : "false"}>
        <div className="tool-card-body-inner">
          {bodyMounted ? (
            <div className="tool-card-details" aria-hidden={!expanded} inert={!expanded}>
              {quiet ? (
                <div className={aborted ? "tool-aborted-note" : "tool-rejected-note"}>
                  {aborted
                    ? "已手动停止，本轮没有执行完这次工具调用。"
                    : "已拒绝本次工具调用，未执行。"}
                </div>
              ) : (
                <div className="flex flex-col gap-3">
                  {callView || argumentsValue !== undefined || fallback?.name ? (
                    <section>
                      <div className="flex items-center justify-between gap-2">
                        <span className="tool-section-label">调用</span>
                        {argsText ? (
                          <CopyButton
                            text={argsText}
                            label="复制调用参数"
                            iconOnly
                            className="-my-1"
                          />
                        ) : null}
                      </div>
                      <CallViewBody callView={callView} args={argumentsValue} />
                    </section>
                  ) : null}

                  {showError ? (
                    <section>
                      <div className="tool-section-label">失败</div>
                      <ToolErrorBody
                        error={presentation.error}
                        fallbackText={presentation.resultText}
                      />
                    </section>
                  ) : null}

                  {showResult ? (
                    <section>
                      <div className="flex items-center justify-between gap-2">
                        <span className="tool-section-label">结果</span>
                        {resultText ? (
                          <CopyButton
                            text={resultText}
                            label="复制工具结果"
                            iconOnly
                            className="-my-1"
                          />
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
                      <summary className="tool-section-label cursor-pointer py-1 select-none">
                        元数据
                      </summary>
                      <pre className="tool-pre mt-1.5">{metaEntries}</pre>
                    </details>
                  ) : null}
                </div>
              )}
            </div>
          ) : null}
        </div>
      </div>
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
