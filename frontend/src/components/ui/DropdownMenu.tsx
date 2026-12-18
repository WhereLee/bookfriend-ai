import type { ComponentPropsWithoutRef, ReactNode } from "react";
import { DropdownMenu as DropdownMenuPrimitive } from "radix-ui";

import { cn } from "@/lib/cn";

export const Menu = DropdownMenuPrimitive.Root;
export const MenuTrigger = DropdownMenuPrimitive.Trigger;

export function MenuContent({
  className,
  children,
  align = "end",
  side = "bottom",
  ...props
}: ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Content>) {
  return (
    <DropdownMenuPrimitive.Portal>
      <DropdownMenuPrimitive.Content
        align={align}
        side={side}
        sideOffset={6}
        collisionPadding={10}
        className={cn(
          "menu-content border-line-strong bg-surface-strong text-fg z-[60] min-w-48 rounded-xl border p-1.5 text-sm shadow-2xl",
          className,
        )}
        {...props}
      >
        {children}
      </DropdownMenuPrimitive.Content>
    </DropdownMenuPrimitive.Portal>
  );
}

export function MenuItem({
  children,
  icon,
  danger = false,
  shortcut,
  description,
  className,
  ...props
}: ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Item> & {
  icon?: ReactNode;
  danger?: boolean;
  shortcut?: ReactNode;
  description?: string;
}) {
  return (
    <DropdownMenuPrimitive.Item
      className={cn(
        "menu-item flex cursor-default items-center gap-2 rounded-lg px-2.5 py-2 text-sm transition-colors outline-none select-none data-[disabled]:pointer-events-none data-[disabled]:opacity-45",
        danger
          ? "text-danger data-[highlighted]:bg-danger-soft"
          : "text-fg data-[highlighted]:bg-surface-hover",
        className,
      )}
      {...props}
    >
      {icon ? (
        <span aria-hidden="true" className="text-fg-subtle shrink-0">
          {icon}
        </span>
      ) : null}
      <span className="min-w-0 flex-1">
        <span className="block">{children}</span>
        {description ? (
          <span className="text-fg-subtle mt-0.5 block text-[10.5px] leading-4">{description}</span>
        ) : null}
      </span>
      {shortcut ? <span className="text-fg-subtle shrink-0 text-[11px]">{shortcut}</span> : null}
    </DropdownMenuPrimitive.Item>
  );
}

export function MenuSeparator() {
  return <DropdownMenuPrimitive.Separator className="bg-line my-1.5 h-px" />;
}

export function MenuLabel({ children }: { children: ReactNode }) {
  return (
    <DropdownMenuPrimitive.Label className="text-fg-subtle px-2.5 pt-1.5 pb-1 text-[11px] font-medium tracking-[0.08em] uppercase">
      {children}
    </DropdownMenuPrimitive.Label>
  );
}
