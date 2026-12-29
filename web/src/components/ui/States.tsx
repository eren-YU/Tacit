import { useEffect, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import clsx from "clsx";
import { AlertTriangle, Inbox, RefreshCw } from "lucide-react";

export interface EmptyStateProps {
  icon?: ReactNode;
  title: ReactNode;
  reason?: ReactNode;
  action?: ReactNode;
  className?: string;
}

export function EmptyState({
  icon,
  title,
  reason,
  action,
  className,
}: EmptyStateProps) {
  return (
    <div className={clsx("ui-state", "ui-empty", className)}>
      <span className="ui-state__icon" aria-hidden="true">
        {icon ?? <Inbox size={20} strokeWidth={1.6} />}
      </span>
      <h3 className="ui-state__title">{title}</h3>
      {reason && <p className="ui-state__desc">{reason}</p>}
      {action && <div className="ui-state__action">{action}</div>}
    </div>
  );
}

export interface SkeletonProps {
  width?: number | string;
  height?: number | string;
  radius?: number | string;
  lines?: number;
  delayMs?: number;
  label?: string;
  className?: string;
}

function toCssSize(value: number | string | undefined): string | undefined {
  if (value === undefined) return undefined;
  return typeof value === "number" ? `${value}px` : value;
}

export function Skeleton({
  width,
  height = 14,
  radius,
  lines = 1,
  delayMs = 300,
  label = "加载中",
  className,
}: SkeletonProps) {
  const [visible, setVisible] = useState(delayMs <= 0);

  useEffect(() => {
    if (delayMs <= 0) {
      setVisible(true);
      return;
    }
    setVisible(false);
    const timer = window.setTimeout(() => {
      setVisible(true);
    }, delayMs);
    return () => window.clearTimeout(timer);
  }, [delayMs]);

  if (!visible) return null;

  const baseStyle: CSSProperties = {
    width: toCssSize(width),
    height: toCssSize(height),
    borderRadius: toCssSize(radius),
  };

  if (lines > 1) {
    return (
      <div
        role="status"
        aria-live="polite"
        aria-busy="true"
        className={clsx("ui-skeleton-group", className)}
      >
        <span className="ui-sr-only">{label}</span>
        {Array.from({ length: lines }, (_, index) => (
          <span
            key={index}
            aria-hidden="true"
            className={clsx("ui-skeleton", index === lines - 1 && "is-last")}
            style={baseStyle}
          />
        ))}
      </div>
    );
  }

  return (
    <span
      role="status"
      aria-live="polite"
      aria-busy="true"
      aria-label={label}
      className={clsx("ui-skeleton", className)}
      style={baseStyle}
    />
  );
}

export interface ErrorStateProps {
  title?: ReactNode;
  message: ReactNode;
  onRetry?: () => void;
  retryLabel?: string;
  retryLoading?: boolean;
  icon?: ReactNode;
  className?: string;
}

export function ErrorState({
  title = "加载失败",
  message,
  onRetry,
  retryLabel = "重试",
  retryLoading = false,
  icon,
  className,
}: ErrorStateProps) {
  return (
    <div role="alert" className={clsx("ui-state", "ui-error", className)}>
      <span className="ui-state__icon ui-state__icon--danger" aria-hidden="true">
        {icon ?? <AlertTriangle size={20} strokeWidth={1.6} />}
      </span>
      <h3 className="ui-state__title">{title}</h3>
      <p className="ui-state__desc">{message}</p>
      {onRetry && (
        <div className="ui-state__action">
          <button
            type="button"
            className={clsx("ui-btn", "ui-btn--secondary", "ui-btn--sm", retryLoading && "is-loading")}
            disabled={retryLoading}
            onClick={onRetry}
          >
            <RefreshCw
              size={14}
              aria-hidden="true"
              className={clsx(retryLoading && "ui-spin")}
            />
            <span>{retryLabel}</span>
          </button>
        </div>
      )}
    </div>
  );
}
