import { forwardRef } from "react";
import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from "react";
import clsx from "clsx";
import { Loader2 } from "lucide-react";
import { usePrefs } from "../../app/prefs";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md";

export interface KbdProps extends HTMLAttributes<HTMLElement> {
  singleKey?: boolean;
  children: ReactNode;
}

export function Kbd({ singleKey = false, className, children, ...rest }: KbdProps) {
  const { singleKeyShortcuts } = usePrefs();
  if (singleKey && !singleKeyShortcuts) {
    return null;
  }
  return (
    <kbd className={clsx("ui-kbd", className)} {...rest}>
      {children}
    </kbd>
  );
}

function isLikelySingleKey(label: string): boolean {
  const trimmed = label.trim();
  if (!trimmed) return false;
  if (/[⌘⌥⌃⇧+]|ctrl|cmd|meta|alt|mod|esc|escape|enter|tab|space/i.test(trimmed)) {
    return false;
  }
  return true;
}

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  fullWidth?: boolean;
  icon?: ReactNode;
  kbd?: string;
  kbdSingleKey?: boolean;
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    variant = "secondary",
    size = "md",
    loading = false,
    fullWidth = false,
    icon,
    kbd,
    kbdSingleKey,
    disabled,
    type = "button",
    className,
    children,
    ...rest
  },
  ref,
) {
  const isDisabled = Boolean(disabled || loading);
  const autoSingleKey = kbd !== undefined ? (kbdSingleKey ?? isLikelySingleKey(kbd)) : false;

  return (
    <button
      ref={ref}
      type={type}
      disabled={isDisabled}
      aria-busy={loading || undefined}
      className={clsx(
        "ui-btn",
        `ui-btn--${variant}`,
        `ui-btn--${size}`,
        fullWidth && "ui-btn--full",
        loading && "is-loading",
        className,
      )}
      {...rest}
    >
      <span className="ui-btn__content">
        {icon && (
          <span className="ui-btn__icon" aria-hidden="true">
            {icon}
          </span>
        )}
        <span>{children}</span>
        {kbd && <Kbd singleKey={autoSingleKey}>{kbd}</Kbd>}
      </span>
      {loading && (
        <span className="ui-btn__spinner" aria-hidden="true">
          <Loader2 size={size === "sm" ? 13 : 15} className="ui-spin" />
        </span>
      )}
    </button>
  );
});

export type IconButtonVariant = "ghost" | "secondary" | "danger";

export interface IconButtonProps
  extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "aria-label"> {
  "aria-label": string;
  variant?: IconButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  children: ReactNode;
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(
  function IconButton(
    {
      variant = "ghost",
      size = "md",
      loading = false,
      disabled,
      type = "button",
      className,
      children,
      ...rest
    },
    ref,
  ) {
    const isDisabled = Boolean(disabled || loading);

    return (
      <button
        ref={ref}
        type={type}
        disabled={isDisabled}
        aria-busy={loading || undefined}
        className={clsx(
          "ui-icon-btn",
          `ui-icon-btn--${size}`,
          variant !== "ghost" && `ui-icon-btn--${variant}`,
          loading && "is-loading",
          className,
        )}
        {...rest}
      >
        {loading ? (
          <Loader2 size={size === "sm" ? 13 : 16} className="ui-spin" aria-hidden="true" />
        ) : (
          children
        )}
      </button>
    );
  },
);
