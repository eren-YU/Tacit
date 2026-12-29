import { useRef } from "react";
import type { KeyboardEvent, ReactNode } from "react";
import clsx from "clsx";

export interface TabOption<T extends string = string> {
  value: T;
  label: ReactNode;
  icon?: ReactNode;
  badge?: ReactNode;
  disabled?: boolean;
  id?: string;
  controls?: string;
}

export interface TabsProps<T extends string = string> {
  items: readonly TabOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel?: string;
  size?: "sm" | "md";
  fullWidth?: boolean;
  className?: string;
}

function useTablistKeyboard<T extends string>(
  items: readonly TabOption<T>[],
  onChange: (value: T) => void,
) {
  const btnRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, currentIndex: number) => {
    const enabledIndices = items
      .map((item, idx) => (item.disabled ? -1 : idx))
      .filter((idx) => idx >= 0);

    if (enabledIndices.length === 0) return;

    let targetIndex: number | null = null;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      const pos = enabledIndices.indexOf(currentIndex);
      targetIndex = enabledIndices[(pos + 1) % enabledIndices.length];
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      const pos = enabledIndices.indexOf(currentIndex);
      targetIndex =
        enabledIndices[(pos - 1 + enabledIndices.length) % enabledIndices.length];
    } else if (event.key === "Home") {
      targetIndex = enabledIndices[0];
    } else if (event.key === "End") {
      targetIndex = enabledIndices[enabledIndices.length - 1];
    }

    if (targetIndex === null) return;
    event.preventDefault();
    const nextItem = items[targetIndex];
    if (!nextItem) return;
    btnRefs.current[targetIndex]?.focus();
    onChange(nextItem.value);
  };

  return { btnRefs, handleKeyDown };
}

export function Tabs<T extends string = string>({
  items,
  value,
  onChange,
  ariaLabel,
  size = "md",
  fullWidth = false,
  className,
}: TabsProps<T>) {
  const { btnRefs, handleKeyDown } = useTablistKeyboard(items, onChange);

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={clsx(
        "ui-tabs",
        size === "sm" && "ui-tabs--sm",
        fullWidth && "ui-tabs--full",
        className,
      )}
    >
      {items.map((item, index) => {
        const selected = item.value === value;
        return (
          <button
            key={item.value}
            ref={(el) => {
              btnRefs.current[index] = el;
            }}
            id={item.id}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={item.controls}
            tabIndex={selected ? 0 : -1}
            disabled={item.disabled}
            className={clsx("ui-tabs__item", selected && "is-active")}
            onClick={() => {
              if (!item.disabled) onChange(item.value);
            }}
            onKeyDown={(e) => handleKeyDown(e, index)}
          >
            {item.icon && (
              <span className="ui-tabs__icon" aria-hidden="true">
                {item.icon}
              </span>
            )}
            <span>{item.label}</span>
            {item.badge !== undefined && item.badge !== null && (
              <span className="ui-tabs__badge">{item.badge}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export function Segmented<T extends string = string>({
  items,
  value,
  onChange,
  ariaLabel,
  size = "md",
  fullWidth = false,
  className,
}: TabsProps<T>) {
  const { btnRefs, handleKeyDown } = useTablistKeyboard(items, onChange);

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={clsx(
        "ui-segmented",
        size === "sm" && "ui-segmented--sm",
        fullWidth && "ui-segmented--full",
        className,
      )}
    >
      {items.map((item, index) => {
        const selected = item.value === value;
        return (
          <button
            key={item.value}
            ref={(el) => {
              btnRefs.current[index] = el;
            }}
            id={item.id}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={item.controls}
            tabIndex={selected ? 0 : -1}
            disabled={item.disabled}
            className={clsx("ui-segmented__item", selected && "is-active")}
            onClick={() => {
              if (!item.disabled) onChange(item.value);
            }}
            onKeyDown={(e) => handleKeyDown(e, index)}
          >
            {item.icon && (
              <span className="ui-tabs__icon" aria-hidden="true">
                {item.icon}
              </span>
            )}
            <span>{item.label}</span>
            {item.badge !== undefined && item.badge !== null && (
              <span className="ui-tabs__badge">{item.badge}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
