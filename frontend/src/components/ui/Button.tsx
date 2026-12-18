import { forwardRef, type ButtonHTMLAttributes } from "react";

import { cn } from "@/lib/cn";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "outline" | "danger";
export type ButtonSize = "sm" | "md" | "lg" | "icon" | "icon-sm";

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "border border-transparent bg-accent text-accent-fg shadow-[0_1px_0_rgba(255,255,255,0.12)_inset] hover:bg-accent-strong",
  secondary: "border border-line bg-surface-strong text-fg hover:bg-surface-hover",
  ghost:
    "border border-transparent bg-transparent text-fg-muted hover:bg-surface-hover hover:text-fg",
  outline: "border border-line-strong bg-transparent text-fg hover:bg-surface-hover",
  danger: "border border-transparent bg-danger text-danger-fg hover:bg-danger-strong",
};

const SIZE_CLASSES: Record<ButtonSize, string> = {
  sm: "h-10 gap-1.5 rounded-lg px-2.5 text-xs md:h-8",
  md: "h-11 gap-2 rounded-[10px] px-3.5 text-sm md:h-9",
  lg: "h-12 gap-2 rounded-xl px-4 text-sm md:h-10",
  icon: "h-11 w-11 rounded-[10px] p-0 md:h-9 md:w-9",
  "icon-sm": "h-10 w-10 rounded-lg p-0 md:h-8 md:w-8",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { className, variant = "secondary", size = "md", type = "button", ...props },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={cn(
        "focus-visible:ring-accent focus-visible:ring-offset-canvas inline-flex shrink-0 items-center justify-center font-medium whitespace-nowrap transition-[background-color,border-color,color,opacity] duration-150 select-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50",
        VARIANT_CLASSES[variant],
        SIZE_CLASSES[size],
        className,
      )}
      {...props}
    />
  );
});
