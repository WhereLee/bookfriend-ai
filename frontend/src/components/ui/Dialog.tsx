import type { ReactNode } from "react";
import { X } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";

import { IconButton } from "./IconButton";

export type DialogSide = "center" | "left" | "right";
export type DialogSize = "sm" | "md" | "lg" | "xl";

const CENTER_SIZE: Record<DialogSize, string> = {
  sm: "max-w-md",
  md: "max-w-xl",
  lg: "max-w-3xl",
  xl: "max-w-5xl",
};

export interface DialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  side?: DialogSide;
  size?: DialogSize;
  children: ReactNode;
  footer?: ReactNode;
  headerActions?: ReactNode;
  hideClose?: boolean;
  hideHeader?: boolean;
  bodyClassName?: string;
}

export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  side = "center",
  size = "md",
  children,
  footer,
  headerActions,
  hideClose = false,
  hideHeader = false,
  bodyClassName,
}: DialogProps) {
  const sideClass =
    side === "left"
      ? "dialog-panel-left"
      : side === "right"
        ? "dialog-panel-right"
        : `dialog-panel-center ${CENTER_SIZE[size]}`;
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="dialog-overlay" />
        <DialogPrimitive.Content className={`dialog-panel ${sideClass}`}>
          {hideHeader ? (
            <>
              <DialogPrimitive.Title className="sr-only">{title}</DialogPrimitive.Title>
              <DialogPrimitive.Description className="sr-only">
                {description ?? title}
              </DialogPrimitive.Description>
              {children}
            </>
          ) : (
            <>
              <header className="border-line flex shrink-0 items-start justify-between gap-3 border-b px-4 py-3">
                <div className="min-w-0">
                  <DialogPrimitive.Title className="text-fg truncate text-[14px] font-semibold">
                    {title}
                  </DialogPrimitive.Title>
                  <DialogPrimitive.Description
                    className={description ? "text-fg-muted mt-0.5 text-xs leading-5" : "sr-only"}
                  >
                    {description ?? title}
                  </DialogPrimitive.Description>
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  {headerActions}
                  {hideClose ? null : (
                    <DialogPrimitive.Close asChild>
                      <IconButton label="关闭" tooltip="关闭" showTooltip={false}>
                        <X aria-hidden="true" className="size-4" />
                      </IconButton>
                    </DialogPrimitive.Close>
                  )}
                </div>
              </header>
              <div className={`min-h-0 flex-1 overflow-y-auto ${bodyClassName ?? "px-4 py-4"}`}>
                {children}
              </div>
              {footer ? (
                <footer className="border-line flex shrink-0 items-center justify-end gap-2 border-t px-4 py-3">
                  {footer}
                </footer>
              ) : null}
            </>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
