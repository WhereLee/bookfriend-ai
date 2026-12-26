import { memo, useState } from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import type { SessionView } from "@/api/types";
import { cn } from "@/lib/cn";
import { formatNumber, formatPercent } from "@/lib/format";

const RING_SIZE = 18;
const RING_STROKE = 2;
const RING_RADIUS = (RING_SIZE - RING_STROKE) / 2;
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

const TONE_TEXT_CLASS = {
  normal: "",
  warning: "text-warning",
  danger: "text-danger",
} as const;

function contextRatio(tokens: number, windowSize: number): number {
  if (!Number.isFinite(tokens) || !Number.isFinite(windowSize) || windowSize <= 0) return 0;
  return Math.min(1, Math.max(0, tokens / windowSize));
}

function ContextRing({ ratio }: { ratio: number }) {
  const offset = RING_CIRCUMFERENCE * (1 - ratio);
  return (
    <svg
      aria-hidden="true"
      viewBox={`0 0 ${RING_SIZE} ${RING_SIZE}`}
      className="size-[18px] shrink-0 -rotate-90"
    >
      <circle
        cx={RING_SIZE / 2}
        cy={RING_SIZE / 2}
        r={RING_RADIUS}
        fill="none"
        stroke="currentColor"
        strokeOpacity={0.22}
        strokeWidth={RING_STROKE}
      />
      <circle
        cx={RING_SIZE / 2}
        cy={RING_SIZE / 2}
        r={RING_RADIUS}
        fill="none"
        stroke="currentColor"
        strokeWidth={RING_STROKE}
        strokeDasharray={RING_CIRCUMFERENCE}
        strokeDashoffset={offset}
        strokeLinecap="round"
      />
    </svg>
  );
}

function StatRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-xs">
      <dt className="text-fg-subtle shrink-0">{label}</dt>
      <dd className="text-fg shrink-0 font-mono tabular-nums">{value}</dd>
    </div>
  );
}

export const ContextUsage = memo(function ContextUsage({ view }: { view: SessionView | null }) {
  const [open, setOpen] = useState(false);

  const tokens = view?.contextTokens;
  const windowSize = view?.contextWindow;
  const hasContext =
    typeof tokens === "number" &&
    Number.isFinite(tokens) &&
    typeof windowSize === "number" &&
    Number.isFinite(windowSize) &&
    windowSize > 0;
  if (!view || !hasContext) return null;

  const ratio = contextRatio(tokens, windowSize);
  const percentText = formatPercent(tokens, windowSize);
  const threshold = view.compactThresholdTokens;
  const thresholdRatio =
    typeof threshold === "number" && Number.isFinite(threshold) && threshold > 0
      ? contextRatio(threshold, windowSize)
      : null;
  const contextWarn =
    view.compactEnabled &&
    typeof threshold === "number" &&
    Number.isFinite(threshold) &&
    threshold > 0 &&
    tokens >= threshold;
  const contextOver = tokens >= windowSize;
  const tone = contextOver ? "danger" : contextWarn ? "warning" : "normal";
  const fillClass = contextOver ? "bg-danger" : contextWarn ? "bg-warning" : "bg-accent";

  return (
    <PopoverPrimitive.Root open={open} onOpenChange={setOpen}>
      <PopoverPrimitive.Trigger asChild>
        <button
          type="button"
          className="context-usage-trigger text-fg-muted hover:bg-surface-hover hover:text-fg focus-visible:ring-accent flex h-8 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none"
          aria-label={`上下文容量，已用 ${percentText}（${formatNumber(tokens)} / ${formatNumber(windowSize)}）`}
          title="查看上下文容量"
        >
          <span className={cn("inline-flex", TONE_TEXT_CLASS[tone])}>
            <ContextRing ratio={ratio} />
          </span>
          <span
            className={cn(
              "font-mono text-xs tabular-nums",
              tone === "normal" ? "text-fg-subtle" : TONE_TEXT_CLASS[tone],
            )}
          >
            {percentText}
          </span>
        </button>
      </PopoverPrimitive.Trigger>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          side="top"
          align="start"
          sideOffset={8}
          collisionPadding={10}
          aria-label="上下文容量"
          className="border-line-strong bg-surface-strong text-fg z-[60] w-[min(320px,calc(100vw-24px))] rounded-xl border p-3 text-xs shadow-[var(--shadow-float)]"
        >
          <div className="flex min-w-0 items-baseline justify-between gap-3">
            <span className="text-fg shrink-0 text-[12.5px] font-medium">上下文容量</span>
            <span className="text-fg-subtle min-w-0 text-right font-mono text-[11.5px] tabular-nums">
              {formatNumber(tokens)} / {formatNumber(windowSize)}（{percentText}）
            </span>
          </div>
          <div
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(ratio * 100)}
            aria-label="上下文占用"
            className="bg-surface relative mt-2.5 h-1.5 overflow-hidden rounded-full"
          >
            <div
              className={cn("h-full rounded-full transition-[width] duration-300", fillClass)}
              style={{
                width: `${Math.min(100, Math.max(ratio * 100, tokens > 0 ? 1 : 0))}%`,
              }}
            />
            {thresholdRatio !== null && thresholdRatio > 0 && thresholdRatio < 1 ? (
              <span
                aria-hidden="true"
                className="bg-fg-subtle/50 absolute inset-y-0 w-px"
                style={{ left: `${thresholdRatio * 100}%` }}
              />
            ) : null}
          </div>
          {contextWarn ? (
            <p
              className={cn("mt-2 text-xs leading-5", contextOver ? "text-danger" : "text-warning")}
            >
              已达到自动压缩阈值，下次压缩时生成摘要。
            </p>
          ) : null}
          <dl className="mt-2.5 space-y-1">
            <StatRow label="自动压缩" value={view.compactEnabled ? "已启用" : "未启用"} />
            {view.compactEnabled && threshold !== null ? (
              <StatRow label="压缩阈值" value={formatNumber(threshold)} />
            ) : null}
            {view.compactRetainTokens !== null ? (
              <StatRow label="保留预算" value={formatNumber(view.compactRetainTokens)} />
            ) : null}
            {view.compactSummaryMaxTokens !== null ? (
              <StatRow label="摘要上限" value={formatNumber(view.compactSummaryMaxTokens)} />
            ) : null}
          </dl>
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
});
