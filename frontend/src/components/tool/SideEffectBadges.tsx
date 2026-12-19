import { Fragment } from "react";

import type { SideEffects } from "@/api/types";
import { sideEffectBadges } from "@/lib/labels";
import { SIDE_EFFECT_TONE_TEXT_CLASS } from "@/lib/sessionState";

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
          <span className={SIDE_EFFECT_TONE_TEXT_CLASS[badge.tone]}>{badge.label}</span>
        </Fragment>
      ))}
    </span>
  );
}
