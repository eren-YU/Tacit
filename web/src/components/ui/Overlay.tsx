import { useEffect, useId, useRef } from "react";
import type { MouseEvent, ReactNode, RefObject } from "react";
import { createPortal } from "react-dom";
import clsx from "clsx";
import { X } from "lucide-react";

export type OverlayVariant = "dialog" | "drawer" | "sheet";
export type OverlaySize = "sm" | "md" | "lg" | "xl";

export interface OverlayProps {
  open: boolean;
  onClose: () => void;
  variant?: OverlayVariant;
  size?: OverlaySize;
  title?: ReactNode;
  description?: ReactNode;
  footer?: ReactNode;
  closeOnBackdrop?: boolean;
  closeOnEscape?: boolean;
  showCloseButton?: boolean;
  closeLabel?: string;
  ariaLabel?: string;
  initialFocusRef?: RefObject<HTMLElement | null>;
  className?: string;
  bodyClassName?: string;
  children: ReactNode;
}

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not(:disabled)",
  "input:not(:disabled)",
  "select:not(:disabled)",
  "textarea:not(:disabled)",
  "[tabindex]:not([tabindex='-1'])",
].join(",");

const openOverlayStack: string[] = [];
let bodyLockCount = 0;
let previousBodyOverflow = "";

function lockBodyScroll(): void {
  if (bodyLockCount === 0) {
    previousBodyOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
  }
  bodyLockCount += 1;
}

function unlockBodyScroll(): void {
  bodyLockCount = Math.max(0, bodyLockCount - 1);
  if (bodyLockCount === 0) {
    document.body.style.overflow = previousBodyOverflow;
  }
}

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) =>
      !el.hasAttribute("disabled") &&
      el.getAttribute("aria-hidden") !== "true" &&
      el.getAttribute("type") !== "hidden" &&
      el.tabIndex !== -1,
  );
}

export function Overlay({
  open,
  onClose,
  variant = "dialog",
  size = "md",
  title,
  description,
  footer,
  closeOnBackdrop = true,
  closeOnEscape = true,
  showCloseButton = true,
  closeLabel = "关闭",
  ariaLabel,
  initialFocusRef,
  className,
  bodyClassName,
  children,
}: OverlayProps) {
  const overlayId = useId();
  const titleId = `${overlayId}-title`;
  const descId = `${overlayId}-desc`;
  const panelRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  const closeOnEscapeRef = useRef(closeOnEscape);
  onCloseRef.current = onClose;
  closeOnEscapeRef.current = closeOnEscape;

  useEffect(() => {
    if (!open) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;

    openOverlayStack.push(overlayId);
    lockBodyScroll();

    const focusInitial = () => {
      const panel = panelRef.current;
      if (!panel) return;
      if (initialFocusRef?.current) {
        initialFocusRef.current.focus();
        return;
      }
      const bodyFocusables = bodyRef.current ? getFocusableElements(bodyRef.current) : [];
      if (bodyFocusables.length > 0) {
        bodyFocusables[0].focus();
        return;
      }
      const panelFocusables = getFocusableElements(panel);
      if (panelFocusables.length > 0) {
        panelFocusables[0].focus();
        return;
      }
      panel.focus();
    };

    const rafId = window.requestAnimationFrame(focusInitial);

    const handleKeyDown = (event: KeyboardEvent) => {
      if (openOverlayStack[openOverlayStack.length - 1] !== overlayId) return;

      if (event.key === "Escape") {
        if (closeOnEscapeRef.current) {
          event.preventDefault();
          event.stopPropagation();
          onCloseRef.current();
        }
        return;
      }

      if (event.key !== "Tab") return;
      const panel = panelRef.current;
      if (!panel) return;

      const focusables = getFocusableElements(panel);
      if (focusables.length === 0) {
        event.preventDefault();
        panel.focus();
        return;
      }

      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;

      if (event.shiftKey) {
        if (active === first || active === panel || !panel.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !panel.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown, true);

    return () => {
      window.cancelAnimationFrame(rafId);
      document.removeEventListener("keydown", handleKeyDown, true);
      const idx = openOverlayStack.lastIndexOf(overlayId);
      if (idx >= 0) openOverlayStack.splice(idx, 1);
      unlockBodyScroll();
      if (previouslyFocused && previouslyFocused.isConnected) {
        previouslyFocused.focus();
      }
    };
  }, [open, overlayId, initialFocusRef]);

  if (!open || typeof document === "undefined") return null;

  const handleBackdropClick = (event: MouseEvent<HTMLDivElement>) => {
    if (closeOnBackdrop && event.target === event.currentTarget) {
      onClose();
    }
  };

  return createPortal(
    <div
      className={clsx("ui-overlay", `ui-overlay--${variant}`)}
      onMouseDown={handleBackdropClick}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title ? titleId : undefined}
        aria-label={!title ? ariaLabel : undefined}
        aria-describedby={description ? descId : undefined}
        tabIndex={-1}
        className={clsx(
          "ui-overlay__panel",
          `ui-overlay__panel--${variant}`,
          `ui-overlay__panel--${size}`,
          className,
        )}
      >
        {(title || showCloseButton) && (
          <div className="ui-overlay__header">
            <div className="ui-overlay__heading">
              {title && (
                <h2 id={titleId} className="ui-overlay__title">
                  {title}
                </h2>
              )}
              {description && (
                <p id={descId} className="ui-overlay__desc">
                  {description}
                </p>
              )}
            </div>
            {showCloseButton && (
              <button
                type="button"
                className="ui-icon-btn ui-icon-btn--sm ui-overlay__close"
                aria-label={closeLabel}
                onClick={onClose}
              >
                <X size={16} aria-hidden="true" />
              </button>
            )}
          </div>
        )}
        <div ref={bodyRef} className={clsx("ui-overlay__body", bodyClassName)}>
          {children}
        </div>
        {footer && <div className="ui-overlay__footer">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}
