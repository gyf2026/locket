import type { ReactNode } from "react";

export interface SwitchProps {
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  label?: ReactNode;
}

/** 开关型设置：整行可点，开和关一眼可辨；多选和同意勾选仍用复选框。 */
export function Switch({ checked, onChange, disabled = false, label }: SwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="inline-flex items-center gap-2.5 text-left text-sm disabled:cursor-not-allowed disabled:opacity-60"
    >
      <span className={`lk-switch ${checked ? "lk-switch-on" : ""}`}>
        <span className="lk-switch-thumb" />
      </span>
      {label && <span>{label}</span>}
    </button>
  );
}
