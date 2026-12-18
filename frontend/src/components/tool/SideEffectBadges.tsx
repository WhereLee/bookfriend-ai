import { Fragment } from "react";

import type { SideEffects } from "@/api/types";
import { sideEffectBadges } from "@/lib/labels";

const TONE_TEXT: Record<string, string> = {
  neutral: "text-fg-subtle",
  accent: "text-fg-muted",
  success: "text-success",
  warning: "text-warning",
  danger: "text-danger",
  info: "text-info",
};

export function SideEffectBadges({
  sideEffects,
  className,
}: {
  sideEffects?: SideEffects | null;
  className?: string;
}) {
  const badges = sideEffectBadges(sideEffects);
  if (!badges.length) return null;
  return (
    <span
      className={`inline-flex flex-wrap items-center gap-1.5 text-xs leading-4 ${className ?? ""}`}
    >
      {badges.map((badge, index) => (
        <Fragment key={badge.label}>
          {index > 0 ? (
            <span aria-hidden="true" className="text-fg-subtle">
              ·
            </span>
          ) : null}
          <span className={TONE_TEXT[badge.tone] ?? "text-fg-subtle"}>{badge.label}</span>
        </Fragment>
      ))}
    </span>
  );
}
