import type { HTMLAttributes, ReactNode } from "react";
import clsx from "clsx";

export type BadgeVariant = "neutral" | "ok" | "warn" | "danger" | "info";
export type BadgeSize = "sm" | "md";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
  size?: BadgeSize;
  dot?: boolean;
  icon?: ReactNode;
  children: ReactNode;
}

export function Badge({
  variant = "neutral",
  size = "md",
  dot = false,
  icon,
  className,
  children,
  ...rest
}: BadgeProps) {
  return (
    <span
      className={clsx(
        "ui-badge",
        `ui-badge--${variant}`,
        size === "sm" && "ui-badge--sm",
        className,
      )}
      {...rest}
    >
      {dot && <span className="ui-badge__dot" aria-hidden="true" />}
      {icon && (
        <span className="ui-badge__icon" aria-hidden="true">
          {icon}
        </span>
      )}
      <span className="ui-badge__label">{children}</span>
    </span>
  );
}
