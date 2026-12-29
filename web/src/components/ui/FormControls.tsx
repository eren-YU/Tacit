import { forwardRef, useEffect, useId, useRef } from "react";
import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";
import clsx from "clsx";
import { Check, ChevronDown, Minus } from "lucide-react";

interface FieldChromeProps {
  label?: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  fieldClassName?: string;
}

function buildDescribedBy(
  existing: string | undefined,
  hintId: string | undefined,
  errorId: string | undefined,
): string | undefined {
  const parts = [existing, hintId, errorId].filter(Boolean);
  return parts.length > 0 ? parts.join(" ") : undefined;
}

export interface InputProps
  extends InputHTMLAttributes<HTMLInputElement>,
    FieldChromeProps {
  mono?: boolean;
  leading?: ReactNode;
  trailing?: ReactNode;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  {
    id,
    label,
    hint,
    error,
    mono = false,
    leading,
    trailing,
    className,
    fieldClassName,
    "aria-describedby": ariaDescribedBy,
    "aria-invalid": ariaInvalid,
    ...rest
  },
  ref,
) {
  const autoId = useId();
  const inputId = id ?? autoId;
  const hintId = hint ? `${inputId}-hint` : undefined;
  const errorId = error ? `${inputId}-error` : undefined;

  return (
    <div className={clsx("ui-field", Boolean(error) && "is-error", fieldClassName)}>
      {label && (
        <label htmlFor={inputId} className="ui-label">
          {label}
        </label>
      )}
      <div
        className={clsx(
          "ui-input-wrap",
          Boolean(leading) && "has-leading",
          Boolean(trailing) && "has-trailing",
        )}
      >
        {leading && (
          <span className="ui-input-adorn ui-input-adorn--lead" aria-hidden="true">
            {leading}
          </span>
        )}
        <input
          ref={ref}
          id={inputId}
          className={clsx("ui-input", mono && "ui-input--mono", className)}
          aria-invalid={ariaInvalid ?? (error ? true : undefined)}
          aria-describedby={buildDescribedBy(ariaDescribedBy, hintId, errorId)}
          {...rest}
        />
        {trailing && (
          <span className="ui-input-adorn ui-input-adorn--trail">{trailing}</span>
        )}
      </div>
      {error ? (
        <p id={errorId} className="ui-field-error" role="alert">
          {error}
        </p>
      ) : hint ? (
        <p id={hintId} className="ui-field-hint">
          {hint}
        </p>
      ) : null}
    </div>
  );
});

export interface TextareaProps
  extends TextareaHTMLAttributes<HTMLTextAreaElement>,
    FieldChromeProps {
  mono?: boolean;
}

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(
  function Textarea(
    {
      id,
      label,
      hint,
      error,
      mono = false,
      className,
      fieldClassName,
      "aria-describedby": ariaDescribedBy,
      "aria-invalid": ariaInvalid,
      ...rest
    },
    ref,
  ) {
    const autoId = useId();
    const areaId = id ?? autoId;
    const hintId = hint ? `${areaId}-hint` : undefined;
    const errorId = error ? `${areaId}-error` : undefined;

    return (
      <div className={clsx("ui-field", Boolean(error) && "is-error", fieldClassName)}>
        {label && (
          <label htmlFor={areaId} className="ui-label">
            {label}
          </label>
        )}
        <textarea
          ref={ref}
          id={areaId}
          className={clsx(
            "ui-input",
            "ui-textarea",
            mono && "ui-input--mono",
            className,
          )}
          aria-invalid={ariaInvalid ?? (error ? true : undefined)}
          aria-describedby={buildDescribedBy(ariaDescribedBy, hintId, errorId)}
          {...rest}
        />
        {error ? (
          <p id={errorId} className="ui-field-error" role="alert">
            {error}
          </p>
        ) : hint ? (
          <p id={hintId} className="ui-field-hint">
            {hint}
          </p>
        ) : null}
      </div>
    );
  },
);

export interface SelectOption {
  value: string;
  label: ReactNode;
  disabled?: boolean;
}

export interface SelectProps
  extends SelectHTMLAttributes<HTMLSelectElement>,
    FieldChromeProps {
  options?: readonly SelectOption[];
}

export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  {
    id,
    label,
    hint,
    error,
    options,
    children,
    className,
    fieldClassName,
    "aria-describedby": ariaDescribedBy,
    "aria-invalid": ariaInvalid,
    ...rest
  },
  ref,
) {
  const autoId = useId();
  const selectId = id ?? autoId;
  const hintId = hint ? `${selectId}-hint` : undefined;
  const errorId = error ? `${selectId}-error` : undefined;

  return (
    <div className={clsx("ui-field", Boolean(error) && "is-error", fieldClassName)}>
      {label && (
        <label htmlFor={selectId} className="ui-label">
          {label}
        </label>
      )}
      <div className="ui-select-wrap">
        <select
          ref={ref}
          id={selectId}
          className={clsx("ui-input", "ui-select", className)}
          aria-invalid={ariaInvalid ?? (error ? true : undefined)}
          aria-describedby={buildDescribedBy(ariaDescribedBy, hintId, errorId)}
          {...rest}
        >
          {options
            ? options.map((opt) => (
                <option key={opt.value} value={opt.value} disabled={opt.disabled}>
                  {opt.label}
                </option>
              ))
            : children}
        </select>
        <ChevronDown className="ui-select__chevron" size={14} aria-hidden="true" />
      </div>
      {error ? (
        <p id={errorId} className="ui-field-error" role="alert">
          {error}
        </p>
      ) : hint ? (
        <p id={hintId} className="ui-field-hint">
          {hint}
        </p>
      ) : null}
    </div>
  );
});

export interface ToggleProps {
  id?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  label?: ReactNode;
  description?: ReactNode;
  error?: ReactNode;
  disabled?: boolean;
  ariaLabel?: string;
  className?: string;
}

export function Toggle({
  id,
  checked,
  onChange,
  label,
  description,
  error,
  disabled = false,
  ariaLabel,
  className,
}: ToggleProps) {
  const autoId = useId();
  const switchId = id ?? autoId;
  const labelId = label ? `${switchId}-label` : undefined;
  const descId = description ? `${switchId}-desc` : undefined;
  const errorId = error ? `${switchId}-error` : undefined;

  return (
    <div className={clsx("ui-field", Boolean(error) && "is-error", className)}>
      <div className={clsx("ui-toggle-row", disabled && "is-disabled")}>
        {(label || description) && (
          <div className="ui-toggle-row__text">
            {label && (
              <label htmlFor={switchId} id={labelId} className="ui-choice-label">
                {label}
              </label>
            )}
            {description && (
              <p id={descId} className="ui-field-hint">
                {description}
              </p>
            )}
          </div>
        )}
        <button
          id={switchId}
          type="button"
          role="switch"
          aria-checked={checked}
          aria-label={!label ? ariaLabel : undefined}
          aria-labelledby={labelId}
          aria-describedby={buildDescribedBy(undefined, descId, errorId)}
          disabled={disabled}
          className={clsx("ui-toggle", checked && "is-checked")}
          onClick={() => {
            if (!disabled) onChange(!checked);
          }}
        >
          <span className="ui-toggle__thumb" aria-hidden="true" />
        </button>
      </div>
      {error && (
        <p id={errorId} className="ui-field-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export interface CheckboxProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, "type"> {
  label?: ReactNode;
  description?: ReactNode;
  error?: ReactNode;
  indeterminate?: boolean;
  fieldClassName?: string;
}

export const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(
  function Checkbox(
    {
      id,
      label,
      description,
      error,
      indeterminate = false,
      checked,
      disabled,
      className,
      fieldClassName,
      "aria-describedby": ariaDescribedBy,
      ...rest
    },
    ref,
  ) {
    const autoId = useId();
    const checkId = id ?? autoId;
    const descId = description ? `${checkId}-desc` : undefined;
    const errorId = error ? `${checkId}-error` : undefined;
    const innerRef = useRef<HTMLInputElement | null>(null);

    useEffect(() => {
      if (innerRef.current) {
        innerRef.current.indeterminate = indeterminate;
      }
    }, [indeterminate]);

    const setRefs = (el: HTMLInputElement | null) => {
      innerRef.current = el;
      if (typeof ref === "function") ref(el);
      else if (ref) ref.current = el;
    };

    return (
      <div className={clsx("ui-field", Boolean(error) && "is-error", fieldClassName)}>
        <label
          htmlFor={checkId}
          className={clsx("ui-checkbox", disabled && "is-disabled", className)}
        >
          <input
            ref={setRefs}
            id={checkId}
            type="checkbox"
            className="ui-checkbox__input"
            checked={checked}
            disabled={disabled}
            aria-invalid={error ? true : undefined}
            aria-describedby={buildDescribedBy(ariaDescribedBy, descId, errorId)}
            {...rest}
          />
          <span
            className={clsx(
              "ui-checkbox__box",
              (checked || indeterminate) && "is-active",
            )}
            aria-hidden="true"
          >
            {indeterminate ? (
              <Minus size={12} strokeWidth={2.5} />
            ) : checked ? (
              <Check size={12} strokeWidth={2.5} />
            ) : null}
          </span>
          {(label || description) && (
            <span className="ui-checkbox__text">
              {label && <span className="ui-choice-label">{label}</span>}
              {description && (
                <span id={descId} className="ui-field-hint">
                  {description}
                </span>
              )}
            </span>
          )}
        </label>
        {error && (
          <p id={errorId} className="ui-field-error" role="alert">
            {error}
          </p>
        )}
      </div>
    );
  },
);
