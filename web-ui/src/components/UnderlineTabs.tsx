import React, { useId } from "react";
import { m } from "motion/react";
import { SPRING_PILL } from "../lib/motion";

export interface UnderlineTabOption<T extends string> {
  value: T;
  label: React.ReactNode;
}

export interface UnderlineTabsProps<T extends string> {
  value: T;
  onChange: (value: T) => void;
  options: Array<UnderlineTabOption<T>>;
  ariaLabel: string;
  className?: string;
}

/**
 * V7 下划线页签栏：支持方向键 / Home / End 切换焦点与选中态。
 */
export function UnderlineTabs<T extends string>({
  value,
  onChange,
  options,
  ariaLabel,
  className = "",
}: UnderlineTabsProps<T>) {
  const tabId = useId();
  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const current = options.findIndex((opt) => opt.value === value);
    if (current < 0 || options.length === 0) return;
    let next = -1;
    if (e.key === "ArrowRight") next = (current + 1) % options.length;
    else if (e.key === "ArrowLeft") next = (current - 1 + options.length) % options.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = options.length - 1;
    if (next < 0) return;
    e.preventDefault();
    onChange(options[next].value);
    const buttons = e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]');
    buttons[next]?.focus();
  };

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={handleKeyDown}
      className={`lk-nav-tabs ${className}`.trim()}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(opt.value)}
            className="lk-nav-tab"
          >
            <span className="relative z-10">{opt.label}</span>
            {active && (
              <m.span
                layoutId={`utab-${tabId}`}
                transition={SPRING_PILL}
                aria-hidden="true"
                className="pointer-events-none absolute inset-x-0 -bottom-px hidden h-0.5 rounded-full bg-[var(--accent)] min-[541px]:block"
              />
            )}
          </button>
        );
      })}
    </div>
  );
}
