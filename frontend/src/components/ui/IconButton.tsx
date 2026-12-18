import { forwardRef, type ReactNode } from "react";

import { Button, type ButtonProps } from "./Button";
import { Tooltip } from "./Tooltip";

export interface IconButtonProps extends Omit<ButtonProps, "size" | "children"> {
  label: string;
  tooltip?: string;
  children: ReactNode;
  size?: "icon" | "icon-sm";
  showTooltip?: boolean;
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { label, tooltip, children, size = "icon", showTooltip = true, variant = "ghost", ...props },
  ref,
) {
  const button = (
    <Button
      ref={ref}
      aria-label={label}
      size={size}
      variant={variant}
      title={showTooltip ? undefined : (tooltip ?? label)}
      {...props}
    >
      {children}
    </Button>
  );
  return showTooltip ? <Tooltip content={tooltip ?? label}>{button}</Tooltip> : button;
});
