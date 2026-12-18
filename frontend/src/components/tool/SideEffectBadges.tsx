import type { SideEffects } from "@/api/types";
import { Badge } from "@/components/ui/Badge";
import { sideEffectBadges } from "@/lib/labels";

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
    <span className={`inline-flex flex-wrap items-center gap-1.5 ${className ?? ""}`}>
      {badges.map((badge) => (
        <Badge key={badge.label} tone={badge.tone}>
          {badge.label}
        </Badge>
      ))}
    </span>
  );
}
