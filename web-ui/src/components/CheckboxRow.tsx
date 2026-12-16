import React, { useId } from "react";

export interface CheckboxRowProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: React.ReactNode;
  description?: React.ReactNode;
  disabled?: boolean;
  disabledReason?: React.ReactNode;
  className?: string;
  name?: string;
}

/**
 * 统一 17px 复选框行：文字可自然折行，整行可点击，支持禁用原因说明。
 */
export function CheckboxRow({
  checked,
  onChange,
  label,
  description,
  disabled = false,
  disabledReason,
  className = "",
  name,
}: CheckboxRowProps) {
  const inputId = useId();
  const descId = useId();
  const hasDesc = Boolean(description || (disabled && disabledReason));

  return (
    <label htmlFor={inputId} className={`lk-checkbox-row text-sm ${className}`.trim()}>
      <input
        id={inputId}
        name={name}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        aria-describedby={hasDesc ? descId : undefined}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="lk-checkbox-body">
        <span className="block font-medium text-[var(--text-primary)]">{label}</span>
        {description && (
          <span id={descId} className="mt-0.5 block text-xs text-[var(--text-muted)]">
            {description}
          </span>
        )}
        {disabled && disabledReason && (
          <span id={description ? undefined : descId} className="mt-0.5 block text-xs text-[var(--warn-fg)]">
            {disabledReason}
          </span>
        )}
      </span>
    </label>
  );
}
