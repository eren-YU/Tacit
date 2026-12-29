import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";
import clsx from "clsx";
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from "lucide-react";

export type ToastTone = "neutral" | "ok" | "warn" | "danger" | "info";

export interface ToastAction {
  label: string;
  onClick: () => void;
}

export interface ToastItem {
  id: string;
  message: ReactNode;
  tone: ToastTone;
  action?: ToastAction;
  duration: number;
  dismissible: boolean;
}

export interface ToastOptions {
  id?: string;
  message: ReactNode;
  tone?: ToastTone;
  action?: ToastAction;
  duration?: number;
  dismissible?: boolean;
}

export interface ToastProps {
  toast: ToastItem;
  onDismiss: (id: string) => void;
  onPauseChange?: (paused: boolean) => void;
  className?: string;
}

const DEFAULT_DURATION_MS = 4000;
const ACTION_DURATION_MS = 6000;

function ToastIcon({ tone }: { tone: ToastTone }) {
  if (tone === "ok") return <CheckCircle2 size={15} aria-hidden="true" />;
  if (tone === "warn") return <AlertTriangle size={15} aria-hidden="true" />;
  if (tone === "danger") return <AlertCircle size={15} aria-hidden="true" />;
  if (tone === "info") return <Info size={15} aria-hidden="true" />;
  return null;
}

export function Toast({ toast, onDismiss, onPauseChange, className }: ToastProps) {
  return (
    <div
      role="status"
      aria-atomic="true"
      className={clsx("ui-toast", `ui-toast--${toast.tone}`, className)}
      onMouseEnter={() => onPauseChange?.(true)}
      onMouseLeave={() => onPauseChange?.(false)}
      onFocus={() => onPauseChange?.(true)}
      onBlur={() => onPauseChange?.(false)}
    >
      {toast.tone !== "neutral" && (
        <span className="ui-toast__icon" aria-hidden="true">
          <ToastIcon tone={toast.tone} />
        </span>
      )}
      <span className="ui-toast__msg">{toast.message}</span>
      {toast.action && (
        <button
          type="button"
          className="ui-toast__action"
          onClick={() => {
            toast.action?.onClick();
            onDismiss(toast.id);
          }}
        >
          {toast.action.label}
        </button>
      )}
      {toast.dismissible && (
        <button
          type="button"
          className="ui-toast__close"
          aria-label="关闭通知"
          onClick={() => onDismiss(toast.id)}
        >
          <X size={14} aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

export interface ToastContextValue {
  showToast: (
    optionsOrMessage: ToastOptions | string,
    overrides?: Omit<ToastOptions, "message">,
  ) => string;
  dismissToast: (id?: string) => void;
  current: ToastItem | null;
}

const ToastContext = createContext<ToastContextValue | null>(null);

export interface ToastProviderProps {
  children: ReactNode;
}

export function ToastProvider({ children }: ToastProviderProps) {
  const [current, setCurrent] = useState<ToastItem | null>(null);
  const [paused, setPaused] = useState(false);
  const seqRef = useRef(0);
  const timerRef = useRef<number | null>(null);
  const startedAtRef = useRef(0);
  const remainingRef = useRef(0);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const dismissToast = useCallback(
    (id?: string) => {
      clearTimer();
      setPaused(false);
      setCurrent((prev) => {
        if (!prev) return null;
        if (id && prev.id !== id) return prev;
        return null;
      });
    },
    [clearTimer],
  );

  const showToast = useCallback(
    (
      optionsOrMessage: ToastOptions | string,
      overrides?: Omit<ToastOptions, "message">,
    ): string => {
      const opts: ToastOptions =
        typeof optionsOrMessage === "string"
          ? { message: optionsOrMessage, ...overrides }
          : optionsOrMessage;

      seqRef.current += 1;
      const id = opts.id ?? `toast-${seqRef.current}`;
      const duration =
        opts.duration ?? (opts.action ? ACTION_DURATION_MS : DEFAULT_DURATION_MS);

      const next: ToastItem = {
        id,
        message: opts.message,
        tone: opts.tone ?? "neutral",
        action: opts.action,
        duration,
        dismissible: opts.dismissible ?? true,
      };

      clearTimer();
      setPaused(false);
      remainingRef.current = duration;
      startedAtRef.current = Date.now();
      setCurrent(next);
      return id;
    },
    [clearTimer],
  );

  useEffect(() => {
    if (!current || current.duration <= 0) return;
    if (paused) {
      const elapsed = Date.now() - startedAtRef.current;
      remainingRef.current = Math.max(0, remainingRef.current - elapsed);
      clearTimer();
      return;
    }
    startedAtRef.current = Date.now();
    timerRef.current = window.setTimeout(() => {
      setCurrent((prev) => (prev?.id === current.id ? null : prev));
    }, remainingRef.current);
    return clearTimer;
  }, [current, paused, clearTimer]);

  const value = useMemo<ToastContextValue>(
    () => ({ showToast, dismissToast, current }),
    [showToast, dismissToast, current],
  );

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="ui-toast-region" aria-live="polite" aria-relevant="additions text">
        {current && (
          <Toast
            key={current.id}
            toast={current}
            onDismiss={dismissToast}
            onPauseChange={setPaused}
          />
        )}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used within a ToastProvider");
  }
  return ctx;
}
