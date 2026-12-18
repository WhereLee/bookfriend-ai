import { cn } from "@/lib/cn";

const SIZE = {
  sm: "size-7 rounded-[9px]",
  md: "size-9 rounded-[11px]",
  lg: "size-12 rounded-[14px]",
} as const;

export function BrandMark({
  size = "md",
  className,
}: {
  size?: keyof typeof SIZE;
  className?: string;
}) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "brand-mark text-fg inline-flex shrink-0 items-center justify-center",
        SIZE[size],
        className,
      )}
    >
      <svg viewBox="0 0 64 64" className="size-[72%]" fill="none">
        <path
          d="M20 17v30M44 17v30M20 32h24"
          stroke="currentColor"
          strokeWidth="5"
          strokeLinecap="round"
        />
        <circle cx="46" cy="46" r="3.5" fill="var(--accent)" />
      </svg>
    </span>
  );
}
